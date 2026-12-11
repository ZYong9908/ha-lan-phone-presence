"""Monotonic presence confirmation independent of Home Assistant and network I/O."""

from dataclasses import replace

from .const import MIN_HOME_SAMPLE_INTERVAL
from .models import Decision, Evidence, Presence, Sample


class PresenceDecision:
    """Convert independent samples into a stable, restorable observation."""

    def __init__(
        self,
        home_hits: int,
        home_window: int,
        away_window: int,
        *,
        home_sample_interval: int = MIN_HOME_SAMPLE_INTERVAL,
    ) -> None:
        self.decision = Decision()
        self._home_hits = home_hits
        self._home_window = home_window
        self._away_window = away_window
        self._home_sample_interval = home_sample_interval
        self._arrivals: list[float] = []
        self._absence_since: float | None = None
        self._last_fresh: float | None = None
        self._last_sample = float("-inf")

    @property
    def arrival_started_at(self) -> float | None:
        """Return the monotonic time of the first reply in the current window."""
        return self._arrivals[0] if self._arrivals else None

    @property
    def departure_due_at(self) -> float | None:
        """Return the deadline for actively rechecking a suspected departure."""
        if self._absence_since is None:
            return None
        return self._absence_since + self._away_window

    @property
    def confirmed_decision(self) -> Decision:
        """Return the confirmed observation published by the sensor."""
        decision = self.decision
        if decision.pending_reason is None:
            return decision
        return replace(
            decision,
            state=decision.confirmed_state or Presence.UNKNOWN,
            pending_reason=None,
        )

    def restore(
        self,
        state: Presence,
        confirmed_at: str | None,
        evidence: Evidence | None,
        now: float,
    ) -> None:
        """Restore a confirmed state with a new monotonic clock anchor."""
        self.decision = Decision(state, state, confirmed_at, evidence)
        if state == Presence.HOME:
            self._last_fresh = now
            self._pending(Presence.PENDING_AWAY, "restored_home")

    def observe(self, sample: Sample, observed_at: str) -> Decision:
        """Apply a scan once and publish only when the decision changes."""
        now = sample.monotonic
        if now <= self._last_sample:
            return self.decision
        self._last_sample = now
        evidence = sample.evidence

        if evidence in (Evidence.ICMP_REPLY, Evidence.ARP_REPLY):
            self._observe_reply(now, observed_at, evidence)
        elif evidence == Evidence.PROBE_ERROR:
            self._last_fresh = None
            self._absence_since = None
        else:
            if self._arrivals and now - self._arrivals[0] >= self._home_window:
                self._arrivals.clear()
                self._last_fresh = None
                self.decision = replace(
                    self.decision,
                    state=self.decision.confirmed_state or Presence.UNKNOWN,
                    pending_reason=None,
                )
            if sample.no_reply and self.decision.state != Presence.PENDING_HOME:
                self._observe_miss(sample, observed_at, evidence)
        return self.decision

    def _observe_reply(self, now: float, when: str, evidence: Evidence) -> None:
        self._last_fresh = now
        self._absence_since = None
        if self.decision.confirmed_state == Presence.HOME:
            if self.decision.state == Presence.PENDING_AWAY:
                self.decision = replace(
                    self.decision, state=Presence.HOME, pending_reason=None
                )
            return

        if self._arrivals and now - self._arrivals[0] > self._home_window:
            self._arrivals.clear()
        if not self._arrivals or now - self._arrivals[-1] >= self._home_sample_interval:
            self._arrivals.append(now)
        if len(self._arrivals) >= self._home_hits:
            self._arrivals.clear()
            self.decision = Decision(Presence.HOME, Presence.HOME, when, evidence)
        else:
            self._pending(Presence.PENDING_HOME, "awaiting_fresh_reply")

    def _observe_miss(
        self, sample: Sample, when: str, evidence: Evidence | None
    ) -> None:
        if self.decision.confirmed_state == Presence.AWAY:
            return
        if self._absence_since is None:
            self._absence_since = (
                self._last_fresh if self._last_fresh is not None else sample.monotonic
            )
        if (
            sample.departure_recheck
            and sample.monotonic >= self._absence_since + self._away_window
        ):
            self._absence_since = None
            self.decision = Decision(
                Presence.AWAY, Presence.AWAY, when, Evidence.NO_REPLY
            )
        elif self.decision.confirmed_state == Presence.HOME:
            self._pending(
                Presence.PENDING_AWAY,
                "cached_neighbor"
                if evidence == Evidence.NEIGHBOR_CACHE
                else "no_reply",
            )

    def _pending(self, state: Presence, reason: str) -> None:
        if self.decision.state != state:
            self.decision = replace(self.decision, state=state, pending_reason=reason)
