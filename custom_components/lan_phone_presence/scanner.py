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

    async def check_environment(self) -> tuple[Issue, ...]:
        """Evaluate runtime dependencies when loading an entry."""
        try:
            await self._get_route()
        except ProbeError as err:
            return (err.issue,)
        issues = []
        if self._options[CONF_ICMP] and (issue := self._network.check_ping()):
            issues.append(issue)
        if self.capture_issue:
            issues.append(self.capture_issue)
        return tuple(issues)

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

    async def scan(self, state: Presence) -> Sample:
        """Sample ICMP, a rate-limited ARP window, and the neighbor cache."""
        try:
            route = await self._get_route()
        except ProbeError as err:
            return Sample(self._clock(), issues=(err.issue,))

        issues: list[Issue] = []
        before = await self._neighbor(route, issues)
        after = None
        ping_reply = False
        ping_miss = False
        if self._options[CONF_ICMP]:
            try:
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
        if not ping_reply:
            udp_interval = self._options[CONF_UDP_INTERVAL] * (
                2 if state == Presence.HOME else 1
            )
            if (
                self._options[CONF_UDP]
                and self._clock() - self._last_udp >= udp_interval
            ):
                self._last_udp = self._clock()
                udp = await self._arp(route, ArpTrigger.UDP)
            if (
                self._options[CONF_DIRECT_ARP]
                and state in (Presence.PENDING_HOME, Presence.PENDING_AWAY)
                and udp.reply is None
                and self._clock() - self._last_direct >= DIRECT_ARP_INTERVAL
            ):
                self._last_direct = self._clock()
                direct = await self._arp(route, ArpTrigger.DIRECT_ARP)

        if after is None or udp.sent or direct.sent:
            after = await self._neighbor(route, issues)
        issues.extend(
            issue for issue in (udp.issue, direct.issue, self.capture_issue) if issue
        )
        return Sample(
            monotonic=self._clock(),
            icmp_reply=ping_reply,
            udp_sent=udp.sent,
            direct_arp_sent=direct.sent,
            arp_reply=udp.reply or direct.reply,
            neighbor_before=before,
            neighbor_after=after,
            no_reply=not issues
            and (ping_miss or udp.sent or direct.sent)
            and not (ping_reply or udp.reply or direct.reply),
            issues=tuple(dict.fromkeys(issues)),
        )
