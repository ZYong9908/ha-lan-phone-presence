"""Exercise the observation rules with a controlled monotonic clock."""

from ipaddress import IPv4Address

import pytest

from custom_components.lan_phone_presence.decision import PresenceDecision
from custom_components.lan_phone_presence.models import (
    ArpReply,
    ArpTrigger,
    Evidence,
    Issue,
    Neighbor,
    Presence,
    Sample,
)

MAC = bytes.fromhex("020000000010")
CACHED = Neighbor(("REACHABLE",), MAC)
ARP_REPLY = ArpReply(IPv4Address("192.0.2.10"), MAC, 1000, ArpTrigger.UDP)


def test_arp_and_mdns_in_one_scan_count_once_then_mdns_can_confirm_home():
    machine = PresenceDecision(2, 30, 90)
    combined = Sample(
        0, udp_sent=True, mdns_sent=True, mdns_reply=True, arp_reply=ARP_REPLY
    )
    assert machine.observe(combined, "a").state == Presence.PENDING_HOME
    assert machine.confirmed_decision.state == Presence.UNKNOWN
    only_mdns = Sample(15, udp_sent=True, mdns_sent=True, mdns_reply=True)
    confirmed = machine.observe(only_mdns, "b")
    assert confirmed.state == Presence.HOME
    assert confirmed.confirmation_evidence == Evidence.MDNS_REPLY


def test_arrival_needs_distinct_fresh_scans():
    machine = PresenceDecision(2, 30, 90)
    assert machine.observe(Sample(0, udp_sent=True), "a").state == Presence.UNKNOWN
    assert (
        machine.observe(Sample(5, icmp_reply=True), "b").state == Presence.PENDING_HOME
    )
    assert (
        machine.observe(Sample(5, arp_reply=ARP_REPLY), "c").state
        == Presence.PENDING_HOME
    )
    assert (
        machine.observe(Sample(8, arp_reply=ARP_REPLY), "d").state
        == Presence.PENDING_HOME
    )
    for now in (10, 15, 20):
        sample = Sample(now, udp_sent=True, neighbor_after=CACHED, no_reply=True)
        assert sample.evidence == Evidence.NEIGHBOR_CACHE
        assert machine.observe(sample, "e").state == Presence.PENDING_HOME
    confirmed = machine.observe(Sample(25, arp_reply=ARP_REPLY), "f")
    assert confirmed.state == Presence.HOME
    assert confirmed.confirmation_evidence == Evidence.ARP_REPLY
    assert machine.observe(Sample(30, icmp_reply=True), "g") is confirmed


def test_configurable_window_falls_back_and_discards_expired_arrivals():
    machine = PresenceDecision(3, 30, 90)
    machine.restore(Presence.AWAY, "before", Evidence.NO_REPLY, 0)
    assert (
        machine.observe(Sample(5, icmp_reply=True), "a").state == Presence.PENDING_HOME
    )
    assert (
        machine.observe(Sample(20, icmp_reply=True), "b").state == Presence.PENDING_HOME
    )
    assert (
        machine.observe(Sample(35, issues=(Issue.PING_MISSING,)), "c").state
        == Presence.PENDING_HOME
    )
    assert machine.observe(Sample(40, no_reply=True), "d").state == Presence.AWAY
    for now in (45, 50):
        assert (
            machine.observe(Sample(now, icmp_reply=True), "e").state
            == Presence.PENDING_HOME
        )
    assert machine.observe(Sample(55, icmp_reply=True), "f").state == Presence.HOME


def test_departure_requires_an_active_recheck_after_the_window():
    machine = PresenceDecision(2, 30, 90)
    machine.observe(Sample(0, icmp_reply=True), "a")
    machine.observe(Sample(6, icmp_reply=True), "b")
    assert (
        machine.observe(Sample(10, no_reply=True), "c").state == Presence.PENDING_AWAY
    )
    assert (
        machine.observe(Sample(26, no_reply=True, neighbor_after=CACHED), "d").state
        == Presence.PENDING_AWAY
    )
    assert (
        machine.observe(Sample(96, no_reply=True, neighbor_after=CACHED), "e").state
        == Presence.PENDING_AWAY
    )
    assert machine.departure_due_at == 96
    # A throttled round cannot finalize a departure.
    assert (
        machine.observe(
            Sample(97, neighbor_after=CACHED, departure_recheck=True), "f"
        ).state
        == Presence.PENDING_AWAY
    )
    away = machine.observe(
        Sample(101, no_reply=True, neighbor_after=CACHED, departure_recheck=True), "g"
    )
    assert away.state == Presence.AWAY
    assert away.confirmation_evidence == Evidence.NO_REPLY
    assert machine.departure_due_at is None


def _home_phone():
    machine = PresenceDecision(2, 30, 90)
    machine.observe(Sample(0, icmp_reply=True, neighbor_after=CACHED), "first")
    machine.observe(Sample(5, icmp_reply=True, neighbor_after=CACHED), "home")
    return machine


def _miss(now, before, after, *, recheck=False):
    return Sample(
        now,
        neighbor_before=before,
        neighbor_after=after,
        no_reply=True,
        departure_recheck=recheck,
    )


@pytest.mark.parametrize("probing", ["PROBE", "DELAY", "STALE"])
def test_repeated_neighbor_renewals_keep_sleeping_phone_home(probing):
    machine = _home_phone()
    published = machine.confirmed_decision
    waiting = Neighbor((probing,), MAC)
    for t in range(60, 1260, 60):
        machine.observe(_miss(t, CACHED, waiting), "waiting")
        machine.observe(_miss(t + 6, CACHED, CACHED), "renewed")
        assert machine.decision.state == Presence.HOME
        assert machine.confirmed_decision == published
        assert machine.departure_due_at is None
    # Last renewal was at 1206. Losing the phone starts a normal departure.
    failed = Neighbor(("FAILED",), None)
    machine.observe(_miss(1226, failed, failed), "gone")
    assert machine.departure_due_at == 1296
    machine.observe(_miss(1296, failed, failed, recheck=True), "check")
    assert machine.confirmed_decision.state == Presence.AWAY


def test_age_dates_renewal_without_counting_repeated_cache_reads():
    machine = _home_phone()
    machine.observe(_miss(60, CACHED, CACHED), "quiet")
    recent = Neighbor(("REACHABLE",), MAC, 10)
    machine.observe(_miss(95, recent, recent, recheck=True), "renewed")
    assert machine.decision.state == Presence.HOME
    assert machine.last_neighbor_renewal_at == "renewed"
    assert machine.passive_mac(129) == MAC
    assert machine.passive_mac(130) is None
    old = Neighbor(("REACHABLE",), MAC, 46)
    machine.observe(_miss(131.9, old, old), "same confirmation")
    assert machine.departure_due_at == 175
    expired = Neighbor(("REACHABLE",), MAC, 90)
    machine.observe(_miss(175, expired, expired, recheck=True), "gone")
    assert machine.confirmed_decision.state == Presence.AWAY
    assert machine.passive_mac(176) is None


def test_passive_scan_is_neither_a_reply_nor_a_miss():
    machine = _home_phone()
    published = machine.confirmed_decision
    for t in (25, 45):
        assert machine.passive_mac(t) == MAC
        sample = Sample(t, neighbor_after=CACHED, passive_check=True)
        machine.observe(sample, "cached")
        assert machine.decision is published
        assert machine.departure_due_at is None
    assert machine.passive_mac(50) is None
    machine.observe(_miss(65, CACHED, CACHED), "quiet")
    assert machine.departure_due_at == 95


def test_reachable_renewal_cannot_confirm_arrival_or_reuse_another_mac():
    machine = PresenceDecision(2, 30, 90, expected_mac=MAC)
    machine.restore(Presence.AWAY, "prior", Evidence.NO_REPLY, 0)
    recent = Neighbor(("REACHABLE",), MAC, 1)
    machine.observe(_miss(10, CACHED, recent), "quiet")
    assert machine.decision.state == Presence.AWAY
    machine.observe(Sample(15, icmp_reply=True), "first")
    machine.observe(_miss(20, CACHED, recent), "quiet")
    assert machine.decision.state == Presence.PENDING_HOME
    machine.observe(Sample(25, icmp_reply=True), "second")
    wrong = Neighbor(("REACHABLE",), bytes.fromhex("020000000011"), 0)
    machine.observe(_miss(50, wrong, wrong), "conflict")
    assert machine.departure_due_at == 115
    machine.observe(_miss(115, wrong, recent, recheck=True), "conflict")
    assert machine.decision.state == Presence.AWAY


def test_restored_phone_uses_only_pinned_identity_for_neighbor_renewal():
    for mac in (None, MAC):
        machine = PresenceDecision(2, 30, 90, expected_mac=mac)
        machine.restore(Presence.HOME, "prior", Evidence.ICMP_REPLY, 0)
        assert machine.passive_mac(1) is None
        machine.observe(_miss(10, CACHED, CACHED), "quiet")
        recent = Neighbor(("REACHABLE",), MAC, 3)
        machine.observe(_miss(90, recent, recent, recheck=True), "check")
        assert machine.decision.state == (Presence.HOME if mac else Presence.AWAY)


def test_old_confirmed_age_overrides_apparent_state_transition():
    machine = _home_phone()
    probe = Neighbor(("PROBE",), MAC)
    old = Neighbor(("REACHABLE",), MAC, 100)
    machine.observe(_miss(60, CACHED, probe), "quiet")
    machine.observe(_miss(95, probe, old, recheck=True), "old")
    assert machine.decision.state == Presence.AWAY


def test_late_discovery_does_not_grant_an_extra_home_poll():
    machine = _home_phone()
    machine.observe(_miss(65, CACHED, CACHED), "quiet")
    recent = Neighbor(("REACHABLE",), MAC, 85)
    machine.observe(_miss(95, recent, recent, recheck=True), "late")
    assert machine.confirmed_decision.state == Presence.HOME
    assert machine.decision.state == Presence.PENDING_AWAY
    assert machine.departure_due_at == 100
    failed = Neighbor(("FAILED",), None)
    machine.observe(_miss(100, failed, failed, recheck=True), "gone")
    assert machine.decision.state == Presence.AWAY


def test_broken_mapping_cannot_bridge_a_transition_without_ages():
    machine = _home_phone()
    machine.observe(_miss(50, CACHED, Neighbor(("PROBE",), MAC)), "probe")
    machine.observe(_miss(95, None, CACHED, recheck=True), "lost")
    assert machine.decision.state == Presence.AWAY


@pytest.mark.parametrize(
    "neighbor",
    [
        CACHED,
        Neighbor(("DELAY",), MAC),
        Neighbor(("PROBE",), MAC),
        Neighbor(("PERMANENT",), MAC),
        Neighbor(("STALE",), MAC),
        Neighbor(("DELAY",), bytes.fromhex("020000000011")),
        Neighbor(("INCOMPLETE",), None),
    ],
)
def test_static_or_unmatched_neighbor_does_not_extend_departure(neighbor):
    machine = _home_phone()
    machine.observe(_miss(20, neighbor, neighbor), "miss")
    machine.observe(_miss(95, neighbor, neighbor, recheck=True), "expired")
    assert machine.confirmed_decision.state == Presence.AWAY


def test_mismatched_renewal_cannot_hold_home():
    machine = _home_phone()
    other_mac = bytes.fromhex("020000000011")
    machine.observe(_miss(20, CACHED, Neighbor(("PROBE",), MAC)), "probing")
    machine.observe(_miss(50, CACHED, Neighbor(("REACHABLE",), other_mac)), "changed")
    machine.observe(_miss(95, CACHED, CACHED, recheck=True), "expired")
    assert machine.confirmed_decision.state == Presence.AWAY


@pytest.mark.parametrize("start", [Presence.UNKNOWN, Presence.HOME])
def test_fault_breaks_the_no_reply_window(start):
    machine = PresenceDecision(2, 30, 90)
    if start == Presence.HOME:
        machine.restore(start, "prior", Evidence.ICMP_REPLY, 0)
    machine.observe(Sample(1, no_reply=True), "a")
    machine.observe(
        Sample(91, issues=(Issue.ARP_CAPTURE_DENIED,), departure_recheck=True), "b"
    )
    assert machine.departure_due_at is None
    decision = machine.observe(Sample(105, no_reply=True), "c")
    assert decision.confirmed_state == (
        Presence.HOME if start == Presence.HOME else None
    )
    assert machine.observe(Sample(194, no_reply=True), "d").state != Presence.AWAY
    assert (
        machine.observe(Sample(195, no_reply=True, departure_recheck=True), "e").state
        == Presence.AWAY
    )


def test_intervening_reply_clears_departure_window_and_stale_samples():
    machine = PresenceDecision(2, 30, 90)
    machine.restore(Presence.HOME, "prior", Evidence.ICMP_REPLY, 250)
    assert machine.decision.state == Presence.PENDING_AWAY
    restored = machine.confirmed_decision
    assert (
        machine.observe(Sample(315, no_reply=True), "a").state == Presence.PENDING_AWAY
    )
    confirmed = machine.observe(Sample(320, arp_reply=ARP_REPLY), "b")
    assert confirmed.state == Presence.HOME
    assert confirmed == restored
    assert machine.observe(Sample(319, no_reply=True), "c") is confirmed
    assert (
        machine.observe(Sample(400, no_reply=True), "d").state == Presence.PENDING_AWAY
    )
    assert (
        machine.observe(Sample(410, no_reply=True, departure_recheck=True), "e").state
        == Presence.AWAY
    )
