"""Network observations and the sensor's published decision."""

from dataclasses import dataclass
from enum import StrEnum
from ipaddress import IPv4Address


class Presence(StrEnum):
    """Confirmed observations and internal confirmation phases."""

    UNKNOWN = "unknown"
    HOME = "home"
    AWAY = "away"
    PENDING_HOME = "pending_home"
    PENDING_AWAY = "pending_away"


class Evidence(StrEnum):
    """Evidence categories from a single scan."""

    ICMP_REPLY = "icmp_reply"
    ARP_REPLY = "arp_reply"
    MDNS_REPLY = "mdns_reply"
    NEIGHBOR_CACHE = "neighbor_cache"
    NO_REPLY = "no_reply"
    PROBE_ERROR = "probe_error"


FRESH_EVIDENCE = (Evidence.ICMP_REPLY, Evidence.ARP_REPLY, Evidence.MDNS_REPLY)


class Issue(StrEnum):
    """Stable error codes for logs and diagnostics."""

    UNSUPPORTED_PLATFORM = "unsupported_platform"
    IP_MISSING = "ip_missing"
    ROUTE_UNAVAILABLE = "route_unavailable"
    NOT_ON_LINK = "not_on_link"
    INTERFACE_UNAVAILABLE = "interface_unavailable"
    NOT_ETHERNET = "not_ethernet"
    NEIGHBOR_LOOKUP_FAILED = "neighbor_lookup_failed"
    PING_MISSING = "ping_missing"
    PING_FAILED = "ping_failed"
    PING_TIMEOUT = "ping_timeout"
    ICMP_MAC_UNVERIFIED = "icmp_mac_unverified"
    ARP_CAPTURE_DENIED = "arp_capture_denied"
    ARP_CAPTURE_FAILED = "arp_capture_failed"
    UDP_FAILED = "udp_failed"
    MDNS_RECEIVE_FAILED = "mdns_receive_failed"
    MDNS_MAC_UNVERIFIED = "mdns_mac_unverified"
    ARP_SEND_FAILED = "arp_send_failed"


class ArpTrigger(StrEnum):
    """The probe whose receive window contained the reply."""

    ICMP = "icmp"
    UDP = "udp"
    DIRECT_ARP = "direct_arp"


@dataclass(frozen=True, slots=True)
class Route:
    """An on-link route on an Ethernet interface."""

    interface: str
    source: IPv4Address
    mac: bytes


@dataclass(frozen=True, slots=True)
class Neighbor:
    """A kernel neighbor snapshot."""

    states: tuple[str, ...]
    mac: bytes | None
    confirmed_age: int | None = None

    def reachable_for(self, mac: bytes | None) -> bool:
        """Check a dynamic, reachable mapping for one known phone."""
        return mac is not None and self.mac == mac and self.states == ("REACHABLE",)


@dataclass(frozen=True, slots=True)
class ArpReply:
    """A matching ARP frame observed in a single probe window."""

    ip: IPv4Address
    mac: bytes
    observed_at_ns: int
    trigger: ArpTrigger


@dataclass(frozen=True, slots=True)
class ArpAttempt:
    """Result of an ARP observation window and any associated UDP probe."""

    sent: bool = False
    reply: ArpReply | None = None
    issue: Issue | None = None
    mdns_sent: bool = False
    mdns_reply: bool = False


@dataclass(frozen=True, slots=True)
class Sample:
    """Evidence gathered in one scan, timestamped on the monotonic clock."""

    monotonic: float
    icmp_reply: bool = False
    udp_sent: bool = False
    direct_arp_sent: bool = False
    arp_reply: ArpReply | None = None
    neighbor_before: Neighbor | None = None
    neighbor_after: Neighbor | None = None
    no_reply: bool = False
    issues: tuple[Issue, ...] = ()
    departure_recheck: bool = False
    icmp_attempted: bool = False
    mdns_sent: bool = False
    mdns_reply: bool = False
    passive_check: bool = False

    @property
    def evidence(self) -> Evidence | None:
        """Return the evidence used in the decision, if any."""
        if self.icmp_reply:
            return Evidence.ICMP_REPLY
        if self.arp_reply is not None:
            return Evidence.ARP_REPLY
        if self.mdns_reply:
            return Evidence.MDNS_REPLY
        if self.issues:
            return Evidence.PROBE_ERROR
        if (
            self.neighbor_after
            and self.neighbor_after.mac
            and not set(self.neighbor_after.states).isdisjoint(
                ("REACHABLE", "DELAY", "STALE", "PROBE", "PERMANENT")
            )
        ):
            return Evidence.NEIGHBOR_CACHE
        if self.no_reply:
            return Evidence.NO_REPLY
        return None


@dataclass(frozen=True, slots=True)
class Decision:
    """A presence decision and the evidence used to confirm it."""

    state: Presence = Presence.UNKNOWN
    confirmed_state: Presence | None = None
    confirmed_at: str | None = None
    confirmation_evidence: Evidence | None = None
    pending_reason: str | None = None
