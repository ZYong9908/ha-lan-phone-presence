"""Home Assistant polling and lifecycle for a phone observation."""

import asyncio
import logging
from collections.abc import Mapping
from datetime import timedelta
from time import monotonic
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util.dt import utcnow

from .const import (
    CONF_AWAY_WINDOW,
    CONF_HOME_HITS,
    CONF_HOME_WINDOW,
    CONF_SCAN_INTERVAL,
)
from .decision import PresenceDecision
from .models import Decision, Evidence, Issue, Presence, Sample
from .scanner import PhoneScanner

_LOGGER = logging.getLogger(__name__)


class PresenceCoordinator(DataUpdateCoordinator[Decision]):
    """Keep transient probe data out of the sensor's state updates."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        scanner: PhoneScanner,
        options: Mapping[str, Any],
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"LAN Phone Presence {entry.entry_id}",
            update_interval=timedelta(seconds=options[CONF_SCAN_INTERVAL]),
            always_update=False,
        )
        self.scanner = scanner
        self.last_sample: Sample | None = None
        self.issues: tuple[Issue, ...] = ()
        self._machine = PresenceDecision(
            options[CONF_HOME_HITS],
            options[CONF_HOME_WINDOW],
            options[CONF_AWAY_WINDOW],
        )
        self.data = self._machine.decision
        self._initialized = False
        self._scan_task: asyncio.Task[Sample] | None = None

    async def async_check_environment(self) -> None:
        """Report dependency or permission problems when setting up."""
        self._report_issues(await self.scanner.check_environment())

    @callback
    def async_restore(
        self,
        state: Presence | None,
        confirmed_at: str | None,
        evidence: Evidence | None,
    ) -> None:
        """Apply the sensor's own restored decision before the first scan."""
        if self._initialized:
            return
        self._initialized = True
        if state is not None:
            self._machine.restore(state, confirmed_at, evidence, monotonic())
            self.async_set_updated_data(self._machine.decision)

    async def _async_update_data(self) -> Decision:
        if not self._initialized or self._scan_task is not None:
            return self._machine.decision

        assert self.config_entry is not None
        self._scan_task = self.config_entry.async_create_background_task(
            self.hass, self.scanner.scan(self.data.state), "LAN Phone Presence scan"
        )
        try:
            sample = await self._scan_task
        finally:
            self._scan_task = None
        self.last_sample = sample
        self._report_issues(sample.issues)
        return self._machine.observe(sample, utcnow().isoformat())

    def _report_issues(self, issues: tuple[Issue, ...]) -> None:
        new_issues = sorted(set(issues) - set(self.issues))
        if new_issues:
            _LOGGER.warning("%s probe issues: %s", self.name, ", ".join(new_issues))
        self.issues = issues
