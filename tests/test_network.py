"""Test ARP filtering, Linux command failures, and the per-phone probe schedule."""

import asyncio
import socket
from ipaddress import IPv4Address
from struct import pack
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from custom_components.lan_phone_presence import network
from custom_components.lan_phone_presence.const import (
    CONF_DIRECT_ARP,
    CONF_ICMP,
    CONF_UDP,
    DEFAULT_PROBE_OPTIONS,
    MDNS_PORT,
)
from custom_components.lan_phone_presence.decision import PresenceDecision
from custom_components.lan_phone_presence.mdns import (
    matches_service_response,
    service_query,
)
from custom_components.lan_phone_presence.models import (
    ArpAttempt,
    ArpReply,
    ArpTrigger,
    Evidence,
    Issue,
    Neighbor,
    Presence,
    Route,
    Sample,
)
from custom_components.lan_phone_presence.scanner import PhoneScanner

TARGET = IPv4Address("192.0.2.10")
PHONE_MAC = bytes.fromhex("020000000010")
OTHER_MAC = bytes.fromhex("020000000020")
ROUTE = Route("test0", IPv4Address("192.0.2.2"), bytes.fromhex("020000000002"))


def service_response(query: bytes, *, ttl: int = 10) -> bytes:
    service = b"\x05_http\x04_tcp\x05local\0"
    return (
        query[:2]
        + pack("!5H", 0x8400, 1, 1, 0, 0)
        + query[12:]
        + b"\xc0\x0c"
        + pack("!HHIH", 12, 1, ttl, len(service))
        + service
    )


def test_mdns_requires_a_fresh_matching_service_answer():
    query = service_query()
    assert query[2:12] == pack("!5H", 0, 1, 0, 0, 0)
    assert query[12:] == b"\x09_services\x07_dns-sd\x04_udp\x05local\0\0\x0c\0\x01"
    response = service_response(query)
    assert matches_service_response(response, query)
    assert not matches_service_response(query, query)
    assert not matches_service_response(bytes([response[0] ^ 1]) + response[1:], query)
    assert not matches_service_response(response[:-1], query)
    assert not matches_service_response(service_response(query, ttl=0), query)
    assert not matches_service_response(
        response.replace(b"_services", b"_unrelated"), query
    )
    assert not matches_service_response(response.replace(b"_tcp", b"_bad"), query)
    assert not matches_service_response(
        response[:2] + b"\x86\x00" + response[4:], query
    )
    assert not matches_service_response(
        response[: len(query)]
        + pack("!H", 0xC000 | len(query))
        + response[len(query) + 2 :],
        query,
    )


def test_mdns_accepts_compressed_service_name():
    query = service_query()
    local = query.index(b"\x05local")
    compressed = b"\x05_http\x04_tcp" + pack("!H", 0xC000 | local)
    header = query[:2] + pack("!5H", 0x8400, 1, 1, 0, 0)
    answer = b"\xc0\x0c" + pack("!HHIH", 12, 1, 10, len(compressed)) + compressed
    assert matches_service_response(header + query[12:] + answer, query)


async def test_mdns_only_accepts_the_configured_source(monkeypatch):
    query = service_query()
    response = service_response(query)
    target = (str(TARGET), MDNS_PORT)
    receive = AsyncMock(
        side_effect=[
            (response, ("192.0.2.20", MDNS_PORT)),
            (response, (str(TARGET), 49152)),
            (response[:-1], target),
            (response, target),
        ]
    )
    monkeypatch.setattr(asyncio.get_running_loop(), "sock_recvfrom", receive)
    assert await network._receive_mdns(Mock(), TARGET, query, 1) == (True, None)
    assert receive.await_count == 4


@pytest.mark.parametrize(
    ("error", "issue"),
    [(TimeoutError(), None), (OSError(), Issue.MDNS_RECEIVE_FAILED)],
)
async def test_mdns_distinguishes_silence_from_receive_errors(
    monkeypatch, error, issue
):
    monkeypatch.setattr(
        asyncio.get_running_loop(), "sock_recvfrom", AsyncMock(side_effect=error)
    )
    assert await network._receive_mdns(Mock(), TARGET, service_query(), 1) == (
        False,
        issue,
    )


def arp_frame(*, opcode=2, ip=TARGET, mac=PHONE_MAC, protocol=0x0806, recipient=ROUTE):
    return pack(
        "!6s6sHHHBBH6s4s6s4s",
        recipient.mac,
        mac,
        protocol,
        1,
        0x0800,
        6,
        4,
        opcode,
        mac,
        ip.packed,
        recipient.mac,
        recipient.source.packed,
    )


@pytest.mark.parametrize(
    "frame",
    [
        arp_frame(opcode=1),
        arp_frame(ip=IPv4Address("192.0.2.20")),
        arp_frame(mac=OTHER_MAC),
        arp_frame(protocol=0x0800),
        arp_frame(recipient=Route("test0", ROUTE.source, OTHER_MAC)),
        arp_frame()[:-1],
    ],
)
def test_arp_filters_unrelated_frames(frame):
    assert (
        network.match_arp_reply(frame, TARGET, ROUTE, PHONE_MAC, 110, ArpTrigger.UDP)
        is None
    )


@pytest.mark.parametrize("expected", [PHONE_MAC, None])
def test_arp_accepts_expected_phone(expected):
    matched = network.match_arp_reply(
        arp_frame(), TARGET, ROUTE, expected, 110, ArpTrigger.UDP
    )
    assert matched == ArpReply(TARGET, PHONE_MAC, 110, ArpTrigger.UDP)


async def test_arp_kernel_timestamp_filters_queued_and_late_frames():
    reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
    now = 10_000
    capture = Mock()
    capture.fileno.return_value = reader.fileno()
    timestamps = iter((now - 1, now + 1_000_000_000, now + 10))

    def recv(*_args):
        reader.recv(1)
        stamp = pack("=qq", 0, next(timestamps))
        return (
            arp_frame(),
            [(socket.SOL_SOCKET, network._SO_TIMESTAMPNS_NEW, stamp)],
            0,
            None,
        )

    capture.recvmsg.side_effect = recv
    with reader, writer:
        for _ in range(3):
            writer.send(b"x")
        found = await network._receive_arp(
            capture, TARGET, ROUTE, PHONE_MAC, now, 0.1, ArpTrigger.UDP
        )
    assert found is not None
    assert found.observed_at_ns == now + 10
    assert capture.recvmsg.call_count == 3


async def test_raw_permission_uses_cache_without_claiming_a_reply(monkeypatch):
    monkeypatch.setattr(network, "_open_arp", Mock(side_effect=PermissionError))
    transport = MagicMock()
    transport.__enter__.return_value = transport
    monkeypatch.setattr(network, "_open_udp", Mock(return_value=transport))
    send = AsyncMock()
    monkeypatch.setattr(network, "_send_udp", send)
    backend = network.LinuxNetwork()
    udp = await backend.arp_probe(TARGET, ROUTE, PHONE_MAC, ArpTrigger.UDP, 1, 9999)
    direct = await backend.arp_probe(
        TARGET, ROUTE, PHONE_MAC, ArpTrigger.DIRECT_ARP, 1, 5353
    )
    assert udp == ArpAttempt(sent=True, issue=Issue.ARP_CAPTURE_DENIED)
    assert direct == ArpAttempt(issue=Issue.ARP_CAPTURE_DENIED)
    send.assert_awaited_once_with(transport, TARGET, 9999, b"ping")


async def test_cancel_ping_closes_passive_arp_window(monkeypatch):
    backend = network.LinuxNetwork()
    capture = MagicMock()
    monkeypatch.setattr(network, "_open_arp", Mock(return_value=capture))
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def listen(*args):
        started.set()
        try:
            await asyncio.Future()
        finally:
            stopped.set()

    monkeypatch.setattr(network, "_receive_arp", listen)

    async def silent_ping(*args):
        await asyncio.Future()

    monkeypatch.setattr(backend, "ping", silent_ping)
    task = asyncio.create_task(backend.ping_with_arp(TARGET, ROUTE, PHONE_MAC, 1))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped.is_set()
    capture.__exit__.assert_called_once()


@pytest.mark.parametrize(
    ("result", "issue"),
    [
        ((1, b"", b""), None),
        ((1, b"", b"Permission denied"), Issue.PING_FAILED),
        ((2, b"", b""), Issue.PING_FAILED),
        (TimeoutError(), Issue.PING_TIMEOUT),
        (FileNotFoundError(), Issue.PING_FAILED),
    ],
)
async def test_ping_distinguishes_no_reply_from_os_errors(monkeypatch, result, issue):
    backend = network.LinuxNetwork()
    backend._ping = "/usr/bin/ping"
    if isinstance(result, tuple):
        run = AsyncMock(return_value=result)
    else:
        run = AsyncMock(side_effect=result)
    monkeypatch.setattr(network, "_run", run)
    if issue:
        with pytest.raises(network.ProbeError) as err:
            await backend.ping(TARGET, ROUTE)
        assert err.value.issue == issue
    else:
        assert await backend.ping(TARGET, ROUTE) is False


async def test_probe_process_is_killed_on_cancellation(monkeypatch):
    started = asyncio.Event()

    async def communicate():
        started.set()
        await asyncio.Future()

    process = Mock(returncode=None, communicate=communicate, wait=AsyncMock())
    monkeypatch.setattr(
        asyncio, "create_subprocess_exec", AsyncMock(return_value=process)
    )
    task = asyncio.create_task(network._run("ping"))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    process.kill.assert_called_once()
    process.wait.assert_awaited_once()


async def test_probe_process_is_reaped_when_cancelled_during_launch(monkeypatch):
    launching = asyncio.Event()
    launch_finished = asyncio.Event()
    process = Mock(returncode=None, communicate=AsyncMock(), wait=AsyncMock())

    async def spawn(*_args, **_kwargs):
        launching.set()
        await launch_finished.wait()
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    task = asyncio.create_task(network._run("ping"))
    await launching.wait()
    task.cancel()
    await asyncio.sleep(0)
    launch_finished.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    process.communicate.assert_not_awaited()
    process.kill.assert_called_once()
    process.wait.assert_awaited_once()


@pytest.fixture
def backend():
    return Mock(
        route=AsyncMock(return_value=ROUTE),
        neighbor=AsyncMock(return_value=Neighbor(("DELAY",), PHONE_MAC)),
        ping=AsyncMock(return_value=False),
        arp_probe=AsyncMock(return_value=ArpAttempt(sent=True)),
        check_arp=Mock(return_value=None),
    )


async def test_probe_schedule_and_cache_have_distinct_evidence(backend):
    now = 0
    scanner = PhoneScanner(
        backend, TARGET, PHONE_MAC, DEFAULT_PROBE_OPTIONS, lambda: now
    )
    first = await scanner.scan(Presence.HOME)
    assert first.udp_sent and not first.direct_arp_sent
    assert first.no_reply and first.evidence == Evidence.NEIGHBOR_CACHE
    now = 15
    assert not (await scanner.scan(Presence.HOME)).udp_sent
    now = 16
    candidate = await scanner.scan(Presence.PENDING_AWAY)
    assert candidate.udp_sent and candidate.direct_arp_sent
    now = 25
    cooled = await scanner.scan(Presence.PENDING_AWAY)
    assert not cooled.udp_sent and not cooled.direct_arp_sent
    final = await scanner.scan(Presence.PENDING_AWAY, departure_recheck=True)
    assert final.departure_recheck and final.no_reply
    assert final.direct_arp_sent and final.udp_sent
    backend.ping.return_value = True
    now = 61
    direct_ping = await scanner.scan(Presence.HOME)
    assert direct_ping.evidence == Evidence.ICMP_REPLY
    assert not direct_ping.udp_sent and not direct_ping.direct_arp_sent


async def test_passive_home_skips_all_packets_and_never_skips_final_check(backend):
    backend.neighbor.return_value = Neighbor(("REACHABLE",), PHONE_MAC, 4)
    scanner = PhoneScanner(backend, TARGET, PHONE_MAC, DEFAULT_PROBE_OPTIONS)
    sample = await scanner.scan(Presence.HOME, passive_mac=PHONE_MAC)
    assert sample.passive_check and sample.evidence == Evidence.NEIGHBOR_CACHE
    assert not sample.icmp_attempted and not sample.no_reply
    backend.ping.assert_not_awaited()
    backend.arp_probe.assert_not_awaited()
    backend.neighbor.assert_awaited_once()
    check = await scanner.scan(
        Presence.HOME, passive_mac=PHONE_MAC, departure_recheck=True
    )
    assert check.icmp_attempted and not check.passive_check
    assert check.udp_sent and check.direct_arp_sent and check.no_reply
    backend.ping.assert_awaited_once()


async def test_quiet_home_then_silent_phone_with_aging_cache(backend):
    """Run both layers with a clock, including the actual probe count."""
    now = 0
    scanner = PhoneScanner(
        backend, TARGET, PHONE_MAC, DEFAULT_PROBE_OPTIONS, lambda: now
    )
    machine = PresenceDecision(2, 30, 90, expected_mac=PHONE_MAC)
    machine.observe(Sample(-5, icmp_reply=True), "first")
    machine.observe(Sample(0, icmp_reply=True), "home")

    async def poll(age):
        backend.neighbor.return_value = Neighbor(("REACHABLE",), PHONE_MAC, age)
        due = machine.active_check_due_at
        sample = await scanner.scan(
            machine.decision.state,
            passive_mac=machine.passive_mac(now),
            departure_recheck=due is not None and now >= due,
        )
        machine.observe(sample, str(now))
        return sample

    backend.ping.return_value = True
    for now in range(20, 601, 20):
        # One stable mapping between successful echoes. The clock advances
        # even if the neighbor table does not transition through STALE.
        await poll(now % 60 or 60)
        assert machine.confirmed_decision.state == Presence.HOME
    assert backend.ping.await_count == 10
    backend.arp_probe.assert_not_awaited()

    backend.ping.return_value = False
    for now in (620, 640, 660, 665, 670, 675, 680, 685):
        await poll(now - 600)
        assert machine.confirmed_decision.state == Presence.HOME
    assert machine.active_check_due_at == 690
    now = 690
    final = await poll(90)
    assert final.departure_recheck and final.icmp_attempted
    assert final.udp_sent and final.direct_arp_sent
    assert machine.decision.state == Presence.AWAY


async def test_kernel_renewals_without_echo_then_confirmed_loss(backend):
    now = 0
    scanner = PhoneScanner(
        backend, TARGET, PHONE_MAC, DEFAULT_PROBE_OPTIONS, lambda: now
    )
    machine = PresenceDecision(2, 30, 90, expected_mac=PHONE_MAC)
    machine.observe(Sample(-5, icmp_reply=True), "first")
    machine.observe(Sample(0, icmp_reply=True), "home")
    for now in range(20, 601, 20):
        # Each read sees a different confirmation, one second before the poll.
        backend.neighbor.return_value = Neighbor(("REACHABLE",), PHONE_MAC, 1)
        sample = await scanner.scan(
            machine.decision.state, passive_mac=machine.passive_mac(now)
        )
        machine.observe(sample, str(now))
        assert sample.passive_check
        assert machine.decision.state == Presence.HOME
    backend.ping.assert_not_awaited()
    backend.arp_probe.assert_not_awaited()
    backend.neighbor.return_value = Neighbor(("FAILED",), None)
    backend.ping_with_arp = AsyncMock(return_value=(False, ArpAttempt()))
    assert machine.active_check_due_at == 689
    for now in (620, 640, 660, 680, 689):
        sample = await scanner.scan(
            machine.decision.state,
            passive_mac=machine.passive_mac(now),
            departure_recheck=now >= machine.active_check_due_at,
        )
        machine.observe(sample, str(now))
        assert sample.icmp_attempted
        assert machine.confirmed_decision.state == (
            Presence.HOME if now < 689 else Presence.AWAY
        )


@pytest.mark.parametrize(
    ("state", "neighbor"),
    [
        (Presence.AWAY, Neighbor(("REACHABLE",), PHONE_MAC)),
        (Presence.PENDING_HOME, Neighbor(("REACHABLE",), PHONE_MAC)),
        (Presence.PENDING_AWAY, Neighbor(("REACHABLE",), PHONE_MAC)),
        (Presence.HOME, Neighbor(("DELAY",), PHONE_MAC)),
        (Presence.HOME, Neighbor(("STALE",), PHONE_MAC)),
        (Presence.HOME, Neighbor(("REACHABLE",), OTHER_MAC)),
    ],
)
async def test_active_probe_needed_without_stable_matching_home(
    backend, state, neighbor
):
    backend.neighbor.return_value = neighbor
    scanner = PhoneScanner(backend, TARGET, PHONE_MAC, DEFAULT_PROBE_OPTIONS)
    sample = await scanner.scan(state, passive_mac=PHONE_MAC)
    assert sample.icmp_attempted and not sample.passive_check
    backend.ping.assert_awaited_once()


async def test_mdns_reply_with_wrong_mac_falls_back_to_direct_arp(backend):
    backend.neighbor.return_value = Neighbor(("REACHABLE",), OTHER_MAC)
    backend.arp_probe.side_effect = [
        ArpAttempt(sent=True, mdns_sent=True, mdns_reply=True),
        ArpAttempt(sent=True),
    ]
    scanner = PhoneScanner(backend, TARGET, PHONE_MAC, DEFAULT_PROBE_OPTIONS)
    sample = await scanner.scan(Presence.PENDING_AWAY, departure_recheck=True)
    assert sample.mdns_sent and not sample.mdns_reply
    assert sample.direct_arp_sent
    assert sample.evidence == Evidence.PROBE_ERROR
    assert sample.issues == (Issue.MDNS_MAC_UNVERIFIED,)


async def test_arp_during_ping_can_cancel_the_departure_recheck(backend):
    backend.neighbor.return_value = None
    reply = ArpReply(TARGET, PHONE_MAC, 1000, ArpTrigger.ICMP)
    backend.ping_with_arp = AsyncMock(return_value=(False, ArpAttempt(reply=reply)))
    scanner = PhoneScanner(backend, TARGET, PHONE_MAC, DEFAULT_PROBE_OPTIONS)
    sample = await scanner.scan(Presence.PENDING_AWAY, departure_recheck=True)
    assert sample.icmp_attempted and not sample.icmp_reply
    assert sample.arp_reply == reply and sample.evidence == Evidence.ARP_REPLY
    assert not sample.no_reply and not sample.udp_sent and not sample.direct_arp_sent
    backend.arp_probe.assert_not_awaited()
    backend.ping.assert_not_awaited()


async def test_icmp_only_never_requests_arp_even_without_a_neighbor(backend):
    backend.neighbor.return_value = None
    options = DEFAULT_PROBE_OPTIONS | {CONF_UDP: False, CONF_DIRECT_ARP: False}
    scanner = PhoneScanner(backend, TARGET, PHONE_MAC, options)
    sample = await scanner.scan(Presence.HOME)
    assert sample.icmp_attempted and sample.no_reply
    backend.ping.assert_awaited_once()
    backend.check_arp.assert_not_called()
    backend.arp_probe.assert_not_awaited()


async def test_udp_only_departure_recheck_probes_during_cooldown(backend):
    now = 0
    scanner = PhoneScanner(
        backend,
        TARGET,
        PHONE_MAC,
        DEFAULT_PROBE_OPTIONS | {CONF_ICMP: False, CONF_DIRECT_ARP: False},
        lambda: now,
    )
    assert (await scanner.scan(Presence.HOME)).udp_sent
    now = 5
    assert not (await scanner.scan(Presence.PENDING_AWAY)).no_reply
    final = await scanner.scan(Presence.PENDING_AWAY, departure_recheck=True)
    assert final.udp_sent and final.no_reply
    assert not final.direct_arp_sent
    backend.ping.assert_not_awaited()


async def test_mac_conflict_and_capability_failure_cannot_confirm(backend):
    backend.neighbor.return_value = Neighbor(("REACHABLE",), OTHER_MAC)
    backend.ping.return_value = True
    backend.check_arp.return_value = Issue.ARP_CAPTURE_DENIED
    backend.arp_probe.return_value = ArpAttempt(
        sent=True, issue=Issue.ARP_CAPTURE_DENIED
    )
    scanner = PhoneScanner(backend, TARGET, PHONE_MAC, DEFAULT_PROBE_OPTIONS)
    sample = await scanner.scan(Presence.UNKNOWN)
    assert sample.udp_sent
    assert sample.evidence == Evidence.PROBE_ERROR
    assert not sample.no_reply
    assert sample.issues == (Issue.ICMP_MAC_UNVERIFIED, Issue.ARP_CAPTURE_DENIED)


async def test_missing_ping_is_a_probe_error(backend):
    backend.ping.side_effect = network.ProbeError(Issue.PING_MISSING)
    sample = await PhoneScanner(backend, TARGET, None, DEFAULT_PROBE_OPTIONS).scan(
        Presence.UNKNOWN
    )
    assert sample.evidence == Evidence.PROBE_ERROR
    assert not sample.no_reply


@pytest.mark.parametrize(
    ("routes", "issue"),
    [
        ([], Issue.ROUTE_UNAVAILABLE),
        ([{"gateway": "192.0.2.1", "dev": "test0"}], Issue.NOT_ON_LINK),
        ([{"type": "local", "dev": "lo"}], Issue.NOT_ON_LINK),
        ([{"dst": str(TARGET)}], Issue.INTERFACE_UNAVAILABLE),
    ],
)
async def test_linux_route_must_be_on_link(monkeypatch, routes, issue):
    backend = network.LinuxNetwork()
    monkeypatch.setattr(backend, "_ip_rows", AsyncMock(return_value=routes))
    with pytest.raises(network.ProbeError) as err:
        await backend.route(TARGET)
    assert err.value.issue == issue


@pytest.fixture
def busybox_ip(monkeypatch):
    # The command and its output are mocked here, including the target OS.
    monkeypatch.setattr(network, "sys", Mock(platform="linux"))
    calls = AsyncMock()
    monkeypatch.setattr(network, "_run", calls)
    backend = network.LinuxNetwork()
    backend._ip = "/sbin/ip"
    return backend, calls


_BUSYBOX_USAGE = (
    1,
    b"",
    b"BusyBox v1.37.0 multi-call binary.\n\nUsage: ip [OPTIONS] ...",
)


async def test_busybox_ip_queries_interface_and_neighbor(busybox_ip):
    backend, calls = busybox_ip
    calls.side_effect = [
        _BUSYBOX_USAGE,
        (0, b"192.0.2.10 dev test0  src 192.0.2.2 \n", b""),
        (
            0,
            b"3: test0@peer: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 state UP\n"
            b"    link/ether 02:00:00:00:00:02 brd ff:ff:ff:ff:ff:ff\n",
            b"",
        ),
        (
            0,
            b"192.0.2.10 lladdr 02:00:00:00:00:10 used 1/7/3 probes 0 REACHABLE\n",
            b"",
        ),
    ]
    route = await backend.route(TARGET)
    assert route == ROUTE
    assert await backend.neighbor(TARGET, route) == Neighbor(
        ("REACHABLE",), PHONE_MAC, 7
    )
    assert [call.args[1:3] for call in calls.await_args_list] == [
        ("-j", "-4"),
        ("-4", "route"),
        ("link", "show"),
        ("-4", "neigh"),
    ]


async def test_iproute_neighbor_confirmation_uses_statistics(busybox_ip):
    backend, calls = busybox_ip
    calls.return_value = (
        0,
        b'[{"dst":"192.0.2.10","lladdr":"02:00:00:00:00:10","used":0,'
        b'"confirmed":12,"updated":2,"state":["REACHABLE"]}]',
        b"",
    )
    assert await backend.neighbor(TARGET, ROUTE) == Neighbor(
        ("REACHABLE",), PHONE_MAC, 12
    )
    assert calls.await_args.args[1:4] == ("-j", "-s", "-4")


@pytest.mark.parametrize(
    "output",
    [
        b"192.0.2.10 via 192.0.2.1 dev test0 src 192.0.2.2\n",
        b"local 192.0.2.10 dev lo src 192.0.2.10\n",
        b"broadcast 192.0.2.10 dev test0 src 192.0.2.2\n",
    ],
)
async def test_busybox_ip_rejects_targets_without_unicast_on_link_route(
    busybox_ip, output
):
    backend, calls = busybox_ip
    calls.side_effect = [_BUSYBOX_USAGE, (0, output, b"")]
    with pytest.raises(network.ProbeError) as err:
        await backend.route(TARGET)
    assert err.value.issue == Issue.NOT_ON_LINK
