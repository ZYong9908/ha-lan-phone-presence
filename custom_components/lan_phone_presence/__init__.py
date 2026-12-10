"""Set up LAN Phone Presence."""

from ipaddress import IPv4Address

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant

from .const import CONF_EXPECTED_MAC, DEFAULT_OPTIONS
from .coordinator import PresenceCoordinator
from .network import LinuxNetwork, parse_mac
from .scanner import PhoneScanner

type PresenceEntry = ConfigEntry[PresenceCoordinator]

PLATFORMS = [Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: PresenceEntry) -> bool:
    """Set up one coordinator for the configured phone."""
    options = DEFAULT_OPTIONS | entry.options
    network = await hass.async_add_executor_job(LinuxNetwork)
    mac = entry.data.get(CONF_EXPECTED_MAC)
    scanner = PhoneScanner(
        network,
        IPv4Address(entry.data[CONF_HOST]),
        parse_mac(mac) if mac else None,
        options,
    )
    entry.runtime_data = coordinator = PresenceCoordinator(
        hass, entry, scanner, options
    )
    await coordinator.async_check_environment()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: PresenceEntry) -> bool:
    """Unload the sensor and let the entry cancel its probe tasks."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
