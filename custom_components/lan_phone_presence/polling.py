"""Persist the shared polling and confirmation settings."""

import asyncio
from dataclasses import dataclass, field

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers.singleton import singleton
from homeassistant.helpers.storage import Store
from homeassistant.util.hass_dict import HassKey

from .const import DEFAULT_POLLING_OPTIONS, DOMAIN


@dataclass(slots=True)
class PollingSettings:
    """The timing policy used by every phone entry."""

    store: Store[dict[str, int]]
    values: dict[str, int]
    _save_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def async_update(self, hass: HomeAssistant, values: dict[str, int]) -> None:
        """Save once and apply the settings to active entries."""
        async with self._save_lock:
            if self.values == values:
                return
            await self.store.async_save(values)
            self.values = values
            for entry in hass.config_entries.async_entries(DOMAIN):
                if not entry.disabled_by and entry.state in (
                    ConfigEntryState.LOADED,
                    ConfigEntryState.SETUP_IN_PROGRESS,
                ):
                    hass.config_entries.async_schedule_reload(entry.entry_id)


_POLLING_SETTINGS = HassKey[PollingSettings](f"{DOMAIN}.polling")


@singleton(_POLLING_SETTINGS, async_=True)
async def async_get_polling_settings(hass: HomeAssistant) -> PollingSettings:
    """Load the shared timing policy once per Home Assistant instance."""
    store = Store[dict[str, int]](hass, 1, f"{DOMAIN}.polling", atomic_writes=True)
    saved = await store.async_load()
    return PollingSettings(store, DEFAULT_POLLING_OPTIONS | (saved or {}))
