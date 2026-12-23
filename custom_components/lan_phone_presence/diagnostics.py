"""Local diagnostics with the phone's identifying details omitted."""

from homeassistant.core import HomeAssistant

from . import PresenceEntry
from .const import CONF_EXPECTED_MAC, DEFAULT_PROBE_OPTIONS
from .models import Sample
from .polling import async_get_polling_settings


def _scan_diagnostics(sample: Sample, expected_mac: bytes | None) -> dict:
    neighbor = sample.neighbor_after
    return {
        "evidence": sample.evidence,
        "passive_check": sample.passive_check,
        "neighbor_confirmed_age_s": neighbor.confirmed_age if neighbor else None,
        "neighbor_matches_expected_mac": (
            neighbor.mac == expected_mac
            if neighbor and neighbor.mac and expected_mac
            else None
        ),
        "icmp_attempted": sample.icmp_attempted,
        "icmp_reply": sample.icmp_reply,
        "udp_sent": sample.udp_sent,
        "mdns_sent": sample.mdns_sent,
        "mdns_reply": sample.mdns_reply,
        "direct_arp_sent": sample.direct_arp_sent,
        "arp_observed_in": sample.arp_reply.trigger if sample.arp_reply else None,
        "arp_observed_at_unix_ns": (
            sample.arp_reply.observed_at_ns if sample.arp_reply else None
        ),
        "neighbor_before": (
            list(sample.neighbor_before.states) if sample.neighbor_before else []
        ),
        "neighbor_after": (
            list(sample.neighbor_after.states) if sample.neighbor_after else []
        ),
        "valid_no_reply": sample.no_reply,
        "departure_recheck": sample.departure_recheck,
        "issues": list(sample.issues),
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: PresenceEntry
) -> dict:
    """Return the latest route, health and evidence without target addresses."""
    coordinator = entry.runtime_data
    scanner = coordinator.scanner
    route = scanner.route
    sample = coordinator.last_sample
    polling = await async_get_polling_settings(hass)
    recheck = None
    if coordinator.last_departure_recheck is not None:
        checked_at, checked_sample, preceding_reply_at = (
            coordinator.last_departure_recheck
        )
        recheck = _scan_diagnostics(checked_sample, scanner.expected_mac) | {
            "checked_at": checked_at,
            "preceding_fresh_reply_at": preceding_reply_at,
        }
    return {
        "options": DEFAULT_PROBE_OPTIONS | entry.options | polling.values,
        "interface": route.interface if route else None,
        "expected_mac_configured": bool(entry.data.get(CONF_EXPECTED_MAC)),
        "arp_capture_issue": scanner.capture_issue,
        "issues": list(coordinator.issues),
        "decision": coordinator.decision.state,
        "confirmed_state": coordinator.decision.confirmed_state,
        "pending_reason": coordinator.decision.pending_reason,
        "last_fresh_reply_at": coordinator.last_fresh_reply_at,
        "last_neighbor_renewal_at": coordinator.last_neighbor_renewal_at,
        "icmp_attempts": coordinator.icmp_attempts,
        "passive_checks": coordinator.passive_checks,
        "latest_scan": (
            _scan_diagnostics(sample, scanner.expected_mac)
            if sample is not None
            else None
        ),
        "last_departure_recheck": recheck,
        "last_departure_scans": [
            _scan_diagnostics(scan, scanner.expected_mac) | {"checked_at": observed_at}
            for observed_at, scan in coordinator.last_departure_scans
        ],
    }
