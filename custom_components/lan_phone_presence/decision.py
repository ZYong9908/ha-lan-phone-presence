"""Monotonic presence confirmation independent of Home Assistant and network I/O."""

from dataclasses import replace

from .const import MIN_HOME_SAMPLE_INTERVAL
from .models import FRESH_EVIDENCE, Decision, Evidence, Neighbor, Presence, Sample


class PresenceDecision:
    """Convert independent samples into a stable, restorable observation."""

    def __init__(
        self,
        home_hits: int,
        home_window: int,
        away_window: int,
        *,
        home_sample_interval: int = MIN_HOME_SAMPLE_INTERVAL,
        expected_mac: bytes | None = None,
    ) -> None:
        self.decision = Decision()
        self._home_hits = home_hits
        self._home_window = home_window
        self._away_window = away_window
        self._home_sample_interval = home_sample_interval
        self._arrivals: list[float] = []
        self._absence_since: float | None = None
        self._last_seen: float | None = None
        self._expected_mac = expected_mac
        self._home_mac = expected_mac
        self._previous_neighbor: Neighbor | None = None
        self.last_neighbor_renewal_at: str | None = None
        self._last_sample = float("-inf")

    def passive_mac(self, now: float) -> bytes | None:
        """Allow quiet checks only in the first half of a known home window."""
        if (
            self.decision.state == Presence.HOME
            and self._last_seen is not None
            and now - self._last_seen < self._away_window / 2
        ):
            return self._home_mac
        return None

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
    def active_check_due_at(self) -> float | None:
        """Keep a long home poll from skipping the departure deadline."""
        if self.decision.state == Presence.HOME and self._last_seen is not None:
            return self._last_seen + self._away_window
        return self.departure_due_at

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
            self._last_seen = now
            self._pending(Presence.PENDING_AWAY, "restored_home")

    def observe(self, sample: Sample, observed_at: str) -> Decision:
        """Apply a scan once and publish only when the decision changes."""
        now = sample.monotonic
        if now <= self._last_sample:
            return self.decision
        self._last_sample = now
        evidence = sample.evidence

        if evidence in FRESH_EVIDENCE:
            self._observe_reply(now, observed_at, evidence)
            if self.decision.confirmed_state == Presence.HOME:
                self._home_mac = self._expected_mac
                if self._home_mac is None:
                    if sample.arp_reply is not None:
                        self._home_mac = sample.arp_reply.mac
                    elif sample.neighbor_after is not None:
                        self._home_mac = sample.neighbor_after.mac
            self._previous_neighbor = sample.neighbor_after
        elif evidence == Evidence.PROBE_ERROR:
            self._previous_neighbor = None
            self._last_seen = None
            self._absence_since = None
        else:
            if self.decision.confirmed_state == Presence.HOME:
                renewal = self._neighbor_renewal(sample)
                self._previous_neighbor = sample.neighbor_after
                if renewal is not None:
                    self.last_neighbor_renewal_at = observed_at
                    self._maintain_home(renewal)
                    # A late discovery of an older confirmation moves the
                    # deadline, but must not suspend active checks near it.
                    if now - renewal < self._away_window / 2:
                        return self.decision
            if self._arrivals and now - self._arrivals[0] >= self._home_window:
                self._arrivals.clear()
                self._last_seen = None
                self.decision = replace(
                    self.decision,
                    state=self.decision.confirmed_state or Presence.UNKNOWN,
                    pending_reason=None,
                )
            if sample.no_reply and self.decision.state != Presence.PENDING_HOME:
                self._observe_miss(sample, observed_at, evidence)
        return self.decision

    def _maintain_home(self, seen_at: float) -> None:
        self._last_seen = seen_at
        self._absence_since = None
        if self.decision.state == Presence.PENDING_AWAY:
            self.decision = replace(
                self.decision, state=Presence.HOME, pending_reason=None
            )

    def _observe_reply(self, now: float, when: str, evidence: Evidence) -> None:
        if self.decision.confirmed_state == Presence.HOME:
            self._maintain_home(now)
            return
        self._last_seen = now
        self._absence_since = None
        if self._arrivals and now - self._arrivals[0] > self._home_window:
            self._arrivals.clear()
        if not self._arrivals or now - self._arrivals[-1] >= self._home_sample_interval:
            self._arrivals.append(now)
        if len(self._arrivals) >= self._home_hits:
            self._arrivals.clear()
            self.decision = Decision(Presence.HOME, Presence.HOME, when, evidence)
        else:
            self._pending(Presence.PENDING_HOME, "awaiting_fresh_reply")

    def _neighbor_renewal(self, sample: Sample) -> float | None:
        """Date a new kernel confirmation of an already identified home phone."""
        after = sample.neighbor_after
        if after is None or not after.reachable_for(self._home_mac):
            return None
        before = sample.neighbor_before
        if before is not None and before.mac not in (None, self._home_mac):
            return None
        if after.confirmed_age is not None:
            # ip reports whole seconds. Re-reading one confirmation must never
            # move the deadline, even if rounding changes between scans.
            seen = sample.monotonic - after.confirmed_age
            anchor = (
                self._last_seen if self._last_seen is not None else self._absence_since
            )
            if (
                anchor is not None
                and seen > anchor + 1
                and after.confirmed_age < self._away_window
            ):
                return seen
            return None

        # Without ages, require an actual state transition on the same MAC.
        if before is None or before.mac != self._home_mac:
            return None
        previous = (
            self._previous_neighbor if before.reachable_for(self._home_mac) else before
        )
        if (
            previous is not None
            and previous.mac == self._home_mac
            and previous.states in (("DELAY",), ("PROBE",), ("STALE",))
        ):
            return sample.monotonic
        return None

    def _observe_miss(
        self, sample: Sample, when: str, evidence: Evidence | None
    ) -> None:
        if self.decision.confirmed_state == Presence.AWAY:
            return
        if self._absence_since is None:
            self._absence_since = (
                self._last_seen if self._last_seen is not None else sample.monotonic
            )
        due = self.departure_due_at
        if sample.departure_recheck and due is not None and sample.monotonic >= due:
            self._previous_neighbor = None
            self._home_mac = self._expected_mac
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
