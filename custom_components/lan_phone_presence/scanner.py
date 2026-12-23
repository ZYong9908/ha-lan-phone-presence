"""Probe scheduling and evidence collection for one phone."""

from collections.abc import Callable, Mapping
from ipaddress import IPv4Address
from time import monotonic
from typing import Any

from .const import (
    CONF_ARP_WAIT,
    CONF_DIRECT_ARP,
    CONF_ICMP,
    CONF_UDP,
    CONF_UDP_INTERVAL,
    CONF_UDP_PORT,
    DIRECT_ARP_INTERVAL,
    MDNS_PORT,
)
from .models import ArpAttempt, ArpTrigger, Issue, Neighbor, Presence, Route, Sample
from .network import LinuxNetwork, ProbeError

_CAPTURE_ISSUES = (Issue.ARP_CAPTURE_DENIED, Issue.ARP_CAPTURE_FAILED)


class PhoneScanner:
    """Collect samples while applying per-device probe cooldowns."""

    def __init__(
        self,
        network: LinuxNetwork,
        target: IPv4Address,
        expected_mac: bytes | None,
        options: Mapping[str, Any],
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._network = network
        self._target = target
        self._mac = expected_mac
        self._options = options
        self._clock = clock
        self._last_udp = float("-inf")
        self._last_direct = float("-inf")
        self.route: Route | None = None
        self.capture_issue: Issue | None = None

    @property
    def expected_mac(self) -> bytes | None:
        """Return the optional identity pinned in the phone settings."""
        return self._mac

    async def _get_route(self) -> Route:
        try:
            route = await self._network.route(self._target)
        except ProbeError:
            self.route = None
            self.capture_issue = None
            raise
        if route != self.route:
            if self._options[CONF_UDP] or self._options[CONF_DIRECT_ARP]:
                self.capture_issue = self._network.check_arp(route)
            self.route = route
        return route

    async def _neighbor(self, route: Route, issues: list[Issue]) -> Neighbor | None:
        try:
            return await self._network.neighbor(self._target, route)
        except ProbeError as err:
            issues.append(err.issue)
            return None

    async def _arp(self, route: Route, trigger: ArpTrigger) -> ArpAttempt:
        result = await self._network.arp_probe(
            self._target,
            route,
            self._mac,
            trigger,
            self._options[CONF_ARP_WAIT],
            self._options[CONF_UDP_PORT],
        )
        self.capture_issue = result.issue if result.issue in _CAPTURE_ISSUES else None
        return result

    async def scan(
        self,
        state: Presence,
        *,
        departure_recheck: bool = False,
        passive_mac: bytes | None = None,
    ) -> Sample:
        """Combine current ICMP, ARP and mDNS replies into one sample."""
        try:
            route = await self._get_route()
        except ProbeError as err:
            return Sample(
                self._clock(), issues=(err.issue,), departure_recheck=departure_recheck
            )

        issues: list[Issue] = []
        before = await self._neighbor(route, issues)
        if (
            state == Presence.HOME
            and not departure_recheck
            and before is not None
            and before.reachable_for(passive_mac)
            and (self._mac is None or self._mac == passive_mac)
        ):
            return Sample(
                self._clock(),
                neighbor_before=before,
                neighbor_after=before,
                passive_check=True,
            )
        after = None
        ping_reply = False
        ping_miss = False
        passive = ArpAttempt()
        if self._options[CONF_ICMP]:
            try:
                # A silent phone can answer address resolution before ping times out.
                # Avoid opening a packet socket on every healthy, cached ping.
                if (self._options[CONF_UDP] or self._options[CONF_DIRECT_ARP]) and (
                    before is None
                    or before.mac is None
                    or not {"FAILED", "INCOMPLETE", "PROBE"}.isdisjoint(before.states)
                ):
                    ping_reply, passive = await self._network.ping_with_arp(
                        self._target, route, self._mac, self._options[CONF_ARP_WAIT]
                    )
                    self.capture_issue = passive.issue
                else:
                    ping_reply = await self._network.ping(self._target, route)
                ping_miss = not ping_reply
            except ProbeError as err:
                issues.append(err.issue)

        if ping_reply and self._mac is not None:
            after = await self._neighbor(route, issues)
            if after is None or after.mac != self._mac:
                ping_reply = False
                issues.append(Issue.ICMP_MAC_UNVERIFIED)

        udp = ArpAttempt()
        direct = ArpAttempt()
        mdns_reply = False
        if not ping_reply and passive.reply is None:
            direct_enabled = self._options[CONF_DIRECT_ARP]
            udp_port = self._options[CONF_UDP_PORT]
            udp_interval = self._options[CONF_UDP_INTERVAL] * (
                2 if state == Presence.HOME else 1
            )
            if self._options[CONF_UDP] and (
                (departure_recheck and (udp_port == MDNS_PORT or not direct_enabled))
                or self._clock() - self._last_udp >= udp_interval
            ):
                self._last_udp = self._clock()
                udp = await self._arp(route, ArpTrigger.UDP)
                if udp.sent:
                    after = None
                mdns_reply = udp.mdns_reply
                if mdns_reply and self._mac is not None:
                    after = await self._neighbor(route, issues)
                    if after is None or after.mac != self._mac:
                        mdns_reply = False
                        issues.append(Issue.MDNS_MAC_UNVERIFIED)
            if (
                direct_enabled
                and udp.reply is None
                and not mdns_reply
                and (
                    departure_recheck
                    or (
                        state in (Presence.PENDING_HOME, Presence.PENDING_AWAY)
                        and self._clock() - self._last_direct >= DIRECT_ARP_INTERVAL
                    )
                )
            ):
                self._last_direct = self._clock()
                direct = await self._arp(route, ArpTrigger.DIRECT_ARP)

        if after is None or direct.sent:
            after = await self._neighbor(route, issues)
        issues.extend(
            issue
            for issue in (passive.issue, udp.issue, direct.issue, self.capture_issue)
            if issue
        )
        arp_reply = passive.reply or udp.reply or direct.reply
        return Sample(
            monotonic=self._clock(),
            icmp_attempted=self._options[CONF_ICMP],
            icmp_reply=ping_reply,
            udp_sent=udp.sent,
            direct_arp_sent=direct.sent,
            arp_reply=arp_reply,
            neighbor_before=before,
            neighbor_after=after,
            no_reply=not issues
            and (ping_miss or udp.sent or direct.sent)
            and not (ping_reply or arp_reply or mdns_reply),
            issues=tuple(dict.fromkeys(issues)),
            departure_recheck=departure_recheck,
            mdns_sent=udp.mdns_sent,
            mdns_reply=mdns_reply,
        )
