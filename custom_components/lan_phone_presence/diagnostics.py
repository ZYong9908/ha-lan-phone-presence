"""Local diagnostics with the phone's identifying details omitted."""

from homeassistant.core import HomeAssistant

from . import PresenceEntry
from .const import CONF_EXPECTED_MAC, DEFAULT_PROBE_OPTIONS
from .polling import async_get_polling_settings


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: PresenceEntry
) -> dict:
    """Return the latest route, health and evidence without target addresses."""
    coordinator = entry.runtime_data
    scanner = coordinator.scanner
    route = scanner.route
    sample = coordinator.last_sample
    polling = await async_get_polling_settings(hass)
    result = {
        "options": DEFAULT_PROBE_OPTIONS | entry.options | polling.values,
        "interface": route.interface if route else None,
        "expected_mac_configured": bool(entry.data.get(CONF_EXPECTED_MAC)),
        "arp_capture_issue": scanner.capture_issue,
        "issues": list(coordinator.issues),
        "decision": coordinator.data.state,
        "latest_scan": None,
    }
    if sample is not None:
        result["latest_scan"] = {
            "evidence": sample.evidence,
            "icmp_reply": sample.icmp_reply,
            "udp_sent": sample.udp_sent,
            "direct_arp_sent": sample.direct_arp_sent,
            "arp_observed_in": sample.arp_reply.trigger if sample.arp_reply else None,
            "arp_observed_at_unix_ns": sample.arp_reply.observed_at_ns
            if sample.arp_reply
            else None,
            "neighbor_before": list(sample.neighbor_before.states)
            if sample.neighbor_before
            else [],
            "neighbor_after": list(sample.neighbor_after.states)
            if sample.neighbor_after
            else [],
            "valid_no_reply": sample.no_reply,
        }
    return result
