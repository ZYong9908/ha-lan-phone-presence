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
