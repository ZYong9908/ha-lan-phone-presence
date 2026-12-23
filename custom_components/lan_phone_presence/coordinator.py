"""Home Assistant polling and lifecycle for a phone observation."""

import asyncio
import logging
from collections import deque
from collections.abc import Callable, Mapping
from datetime import datetime
from time import monotonic

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HassJob, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util.dt import utcnow

from .const import (
    CONF_ARRIVAL_RECHECK_INTERVAL,
    CONF_AWAY_WINDOW,
    CONF_HOME_HITS,
    CONF_HOME_SCAN_INTERVAL,
    CONF_HOME_WINDOW,
    CONF_SCAN_INTERVAL,
    MIN_HOME_SAMPLE_INTERVAL,
)
from .decision import PresenceDecision
from .models import FRESH_EVIDENCE, Decision, Evidence, Issue, Presence, Sample
from .scanner import PhoneScanner

_LOGGER = logging.getLogger(__name__)
_SCAN_HISTORY_SECONDS = 180
_SCAN_HISTORY_LIMIT = 120


class PresenceCoordinator(DataUpdateCoordinator[Decision]):
    """Keep transient probe data out of the sensor's state updates."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        scanner: PhoneScanner,
        options: Mapping[str, int],
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"LAN Phone Presence {entry.entry_id}",
            always_update=False,
        )
        self.scanner = scanner
        self.last_sample: Sample | None = None
        self.last_fresh_reply_at: str | None = None
        self.icmp_attempts = 0
        self.passive_checks = 0
        self.last_departure_recheck: tuple[str, Sample, str | None] | None = None
        self.last_departure_scans: tuple[tuple[str, Sample], ...] = ()
        self._recent_scans: deque[tuple[str, Sample]] = deque(
            maxlen=_SCAN_HISTORY_LIMIT
        )
        self.issues: tuple[Issue, ...] = ()
        self._scan_interval: int = options[CONF_SCAN_INTERVAL]
        self._home_scan_interval: int = options[CONF_HOME_SCAN_INTERVAL]
        self._arrival_recheck_interval: int = options[CONF_ARRIVAL_RECHECK_INTERVAL]
        self._machine = PresenceDecision(
            options[CONF_HOME_HITS],
            options[CONF_HOME_WINDOW],
            options[CONF_AWAY_WINDOW],
            expected_mac=scanner.expected_mac,
            home_sample_interval=(
                self._arrival_recheck_interval or MIN_HOME_SAMPLE_INTERVAL
            ),
        )
        self.data = self._machine.decision
        self._initialized = False
        self._scan_task: asyncio.Task[Sample] | None = None
        self._polling = False
        self._cancel_poll: Callable[[], None] | None = None
        self._arrival_recheck_at: float | None = None
        self._poll_job = HassJob(
            self._async_poll, f"{self.name} refresh interval", cancel_on_shutdown=True
        )

    @property
    def decision(self) -> Decision:
        """Return the current decision, including its confirmation phase."""
        return self._machine.decision

    @property
    def last_neighbor_renewal_at(self) -> str | None:
        """Return when the kernel last helped maintain the home state."""
        return self._machine.last_neighbor_renewal_at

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
            self.async_set_updated_data(self._machine.confirmed_decision)

    @callback
    def async_start_polling(self) -> None:
        """Start the initial scan once the sensor has been added."""
        self._polling = True
        self._async_start_refresh()

    @callback
    def async_stop_polling(self) -> None:
        """Stop scheduling when the sensor is removed."""
        self._polling = False
        self._async_cancel_poll()

    async def async_shutdown(self) -> None:
        """Cancel the adaptive timer on config entry unload."""
        self.async_stop_polling()
        await super().async_shutdown()

    @callback
    def _async_cancel_poll(self) -> None:
        if self._cancel_poll is not None:
            self._cancel_poll()
            self._cancel_poll = None

    @callback
    def _async_start_refresh(self) -> None:
        assert self.config_entry is not None
        self.config_entry.async_create_background_task(
            self.hass, self.async_refresh(), f"{self.name} refresh"
        )

    def _polling_enabled(self) -> bool:
        assert self.config_entry is not None
        return (
            self._polling
            and not self.config_entry.pref_disable_polling
            and not self.hass.is_stopping
        )

    @callback
    def _async_poll(self, _now: datetime) -> None:
        self._cancel_poll = None
        if self._polling_enabled():
            self._async_start_refresh()

    @callback
    def _async_schedule_poll(self) -> None:
        if not self._polling_enabled():
            return
        now = monotonic()
        if self._arrival_recheck_at is not None:
            delay = max(0.0, self._arrival_recheck_at - now)
        elif self.decision.state == Presence.HOME:
            delay = self._home_scan_interval
        else:
            delay = self._scan_interval
        departure_due = self._machine.active_check_due_at
        if departure_due is not None and departure_due > now:
            delay = min(delay, departure_due - now)
        self._cancel_poll = async_call_later(self.hass, delay, self._poll_job)

    async def _async_update_data(self) -> Decision:
        if not self._initialized or self._scan_task is not None:
            return self.data

        self._async_cancel_poll()
        now = monotonic()
        if self._arrival_recheck_at is not None and now >= self._arrival_recheck_at:
            self._arrival_recheck_at = None

        previous_arrival = self._machine.arrival_started_at
        departure_due = self._machine.active_check_due_at
        assert self.config_entry is not None
        self._scan_task = self.config_entry.async_create_background_task(
            self.hass,
            self.scanner.scan(
                self.decision.state,
                departure_recheck=departure_due is not None and now >= departure_due,
                passive_mac=self._machine.passive_mac(now),
            ),
            "LAN Phone Presence scan",
        )
        try:
            sample = await self._scan_task
            self.last_sample = sample
            self.icmp_attempts += int(sample.icmp_attempted)
            self.passive_checks += int(sample.passive_check)
            self._report_issues(sample.issues)
            observed_at = utcnow().isoformat()
            if sample.departure_recheck:
                self.last_departure_recheck = (
                    observed_at,
                    sample,
                    self.last_fresh_reply_at,
                )
            if sample.evidence in FRESH_EVIDENCE:
                self.last_fresh_reply_at = observed_at
            previous_state = self.decision.confirmed_state
            self._machine.observe(sample, observed_at)
            self._recent_scans.append((observed_at, sample))
            cutoff = sample.monotonic - _SCAN_HISTORY_SECONDS
            while self._recent_scans[0][1].monotonic < cutoff:
                self._recent_scans.popleft()
            if (
                previous_state != Presence.AWAY
                and self.decision.confirmed_state == Presence.AWAY
            ):
                self.last_departure_scans = tuple(self._recent_scans)
            arrival = self._machine.arrival_started_at
            if arrival is None:
                self._arrival_recheck_at = None
            elif arrival != previous_arrival and self._arrival_recheck_interval:
                self._arrival_recheck_at = arrival + self._arrival_recheck_interval
            return self._machine.confirmed_decision
        finally:
            self._scan_task = None
            self._async_schedule_poll()

    def _report_issues(self, issues: tuple[Issue, ...]) -> None:
        new_issues = sorted(set(issues) - set(self.issues))
        if new_issues:
            _LOGGER.warning("%s probe issues: %s", self.name, ", ".join(new_issues))
        self.issues = issues
