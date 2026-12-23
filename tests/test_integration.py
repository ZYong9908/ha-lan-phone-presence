"""Test Home Assistant flows, entity lifecycle, and Recorder behavior."""

import asyncio
from functools import partial
from importlib.util import find_spec
from ipaddress import IPv4Address
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.components.recorder.db_schema import States, StatesMeta
from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER
from homeassistant.const import CONF_HOST, CONF_NAME
from homeassistant.core import State
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.util.dt import utcnow
from sqlalchemy import func, select

from custom_components import lan_phone_presence
from custom_components.lan_phone_presence import coordinator as presence_coordinator
from custom_components.lan_phone_presence.const import (
    ATTR_CONFIRMED_AT,
    ATTR_CONFIRMED_STATE,
    CONF_ARRIVAL_RECHECK_INTERVAL,
    CONF_EXPECTED_MAC,
    CONF_HOME_HITS,
    CONF_HOME_SCAN_INTERVAL,
    CONF_HOME_WINDOW,
    CONF_ICMP,
    CONF_SCAN_INTERVAL,
    CONF_UDP,
    DEFAULT_POLLING_OPTIONS,
    DEFAULT_PROBE_OPTIONS,
    DOMAIN,
)
from custom_components.lan_phone_presence.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.lan_phone_presence.models import (
    ArpAttempt,
    ArpReply,
    ArpTrigger,
    Issue,
    Neighbor,
    Route,
)
from custom_components.lan_phone_presence.network import ProbeError
from custom_components.lan_phone_presence.polling import async_get_polling_settings

if find_spec("pytest_homeassistant"):
    from pytest_homeassistant.common import MockConfigEntry, mock_restore_cache
    from pytest_homeassistant.components.recorder.common import (
        async_wait_recording_done,
    )
else:
    from pytest_homeassistant_custom_component.common import (
        MockConfigEntry,
        mock_restore_cache,
    )
    from pytest_homeassistant_custom_component.components.recorder.common import (
        async_wait_recording_done,
    )

FIRST = "192.0.2.10"
SECOND = "192.0.2.20"
MAC = "02:00:00:00:00:10"
ENTITY = "sensor.example_phone_presence_observation"
ROUTE = Route("test0", IPv4Address("192.0.2.2"), bytes.fromhex("020000000002"))


@pytest.fixture
def backend(monkeypatch, enable_custom_integrations):
    fake = Mock(
        route=AsyncMock(return_value=ROUTE),
        check_arp=Mock(return_value=None),
        neighbor=AsyncMock(
            return_value=Neighbor(("REACHABLE",), bytes.fromhex(MAC.replace(":", "")))
        ),
        ping=AsyncMock(return_value=False),
        arp_probe=AsyncMock(return_value=ArpAttempt(sent=True)),
    )
    monkeypatch.setattr(lan_phone_presence, "LinuxNetwork", lambda: fake)
    return fake


@pytest.fixture
def poll_clock(monkeypatch):
    """Control both the scan clock and the pending poll without wall-clock waits."""
    clock = Mock(return_value=1000.0)
    timers = []

    def schedule(_hass, delay, job):
        cancel = Mock()
        timers.append((delay, job, cancel))
        return cancel

    monkeypatch.setattr(presence_coordinator, "monotonic", clock)
    monkeypatch.setattr(presence_coordinator, "async_call_later", schedule)
    monkeypatch.setattr(
        lan_phone_presence,
        "PhoneScanner",
        partial(lan_phone_presence.PhoneScanner, clock=clock),
    )
    return clock, timers


async def add_phone(hass, host=FIRST, name="Example Phone", **fields):
    form = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert form["type"] == FlowResultType.FORM
    return await hass.config_entries.flow.async_configure(
        form["flow_id"], {CONF_NAME: name, CONF_HOST: host, **fields}
    )


async def open_options(hass, entry, section):
    menu = await hass.config_entries.options.async_init(entry.entry_id)
    assert menu["type"] == FlowResultType.MENU
    form = await hass.config_entries.options.async_configure(
        menu["flow_id"], {"next_step_id": section}
    )
    assert form["type"] == FlowResultType.FORM
    return form


@pytest.mark.parametrize(
    ("host", "mac", "field", "error"),
    [
        ("2001:db8::1", "", CONF_HOST, "invalid_ipv4"),
        ("256.0.2.1", "", CONF_HOST, "invalid_ipv4"),
        ("224.0.0.1", "", CONF_HOST, "invalid_ipv4"),
        (FIRST, "01:00:00:00:00:00", CONF_EXPECTED_MAC, "invalid_mac"),
    ],
)
async def test_config_flow_rejects_invalid_addresses(
    hass, backend, host, mac, field, error
):
    result = await add_phone(hass, host=host, expected_mac=mac)
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {field: error}


@pytest.mark.parametrize("issue", [Issue.ROUTE_UNAVAILABLE, Issue.NOT_ON_LINK])
async def test_route_failure_is_reported_after_saving_phone(hass, backend, issue):
    allow_route_lookup = asyncio.Event()

    async def unavailable_route(target):
        await allow_route_lookup.wait()
        raise ProbeError(issue)

    backend.route.side_effect = unavailable_route
    try:
        async with asyncio.timeout(3):
            result = await add_phone(hass, expected_mac=MAC)
        assert result["type"] == FlowResultType.CREATE_ENTRY
    finally:
        allow_route_lookup.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    entry = result["result"]
    backend.route.assert_awaited_with(IPv4Address(FIRST))
    assert hass.states.get(ENTITY).state == "unknown"
    assert entry.runtime_data.issues == (issue,)
    backend.ping.assert_not_awaited()


async def test_duplicate_and_concurrent_add(hass, backend):
    one, two = await asyncio.gather(
        add_phone(hass, expected_mac=MAC.upper().replace(":", "-")),
        add_phone(hass, name="Same address"),
    )
    assert {one["type"], two["type"]} == {
        FlowResultType.CREATE_ENTRY,
        FlowResultType.FORM,
    }
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    duplicate = await add_phone(hass, host=f" {FIRST} ")
    assert duplicate["errors"] == {CONF_HOST: "already_configured"}


async def test_reconfigure_keeps_entity_and_duplicate_check(hass, backend):
    result = await add_phone(hass, expected_mac=MAC)
    assert result["type"] == FlowResultType.CREATE_ENTRY
    entry = result["result"]
    await hass.async_block_till_done(wait_background_tasks=True)
    identity = entry.unique_id
    registry = er.async_get(hass)
    previous = registry.async_get(ENTITY)
    assert previous is not None
    await add_phone(hass, host=SECOND, name="Second Phone")
    form = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )
    duplicate = await hass.config_entries.flow.async_configure(
        form["flow_id"], {CONF_NAME: "Renamed Phone", CONF_HOST: SECOND}
    )
    assert duplicate["errors"] == {CONF_HOST: "already_configured"}
    updated = await hass.config_entries.flow.async_configure(
        form["flow_id"], {CONF_NAME: "Renamed Phone", CONF_HOST: "192.0.2.30"}
    )
    assert updated["reason"] == "reconfigure_successful"
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.unique_id == identity
    assert entry.data[CONF_HOST] == "192.0.2.30"
    assert CONF_EXPECTED_MAC not in entry.data
    assert registry.async_get(ENTITY).id == previous.id
    assert len(er.async_entries_for_config_entry(registry, entry.entry_id)) == 1
    backend.route.assert_any_await(IPv4Address("192.0.2.30"))


async def test_probe_options_validation_and_reload(hass, backend):
    entry = (await add_phone(hass))["result"]
    await hass.async_block_till_done(wait_background_tasks=True)
    previous = entry.runtime_data
    form = await open_options(hass, entry, "probe")
    disabled = DEFAULT_PROBE_OPTIONS | {CONF_ICMP: False, CONF_UDP: False}
    invalid = await hass.config_entries.options.async_configure(
        form["flow_id"], disabled
    )
    assert invalid["errors"] == {"base": "no_initial_probe"}
    valid = DEFAULT_PROBE_OPTIONS | {CONF_UDP: False}
    result = await hass.config_entries.options.async_configure(form["flow_id"], valid)
    assert result["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.options == valid
    assert entry.runtime_data is not previous


async def test_shared_polling_validates_saves_and_reloads_all_phones(
    hass, backend, poll_clock
):
    _, timers = poll_clock
    first = (await add_phone(hass))["result"]
    second = (await add_phone(hass, host=SECOND, name="Second Phone"))["result"]
    await hass.async_block_till_done(wait_background_tasks=True)
    previous = (first.runtime_data, second.runtime_data)
    form = await open_options(hass, first, "polling")
    invalid_recheck = DEFAULT_POLLING_OPTIONS | {CONF_ARRIVAL_RECHECK_INTERVAL: 5}
    invalid = await hass.config_entries.options.async_configure(
        form["flow_id"], invalid_recheck
    )
    assert invalid["errors"] == {
        CONF_ARRIVAL_RECHECK_INTERVAL: "arrival_recheck_too_long"
    }
    short_window = DEFAULT_POLLING_OPTIONS | {
        CONF_HOME_HITS: 3,
        CONF_SCAN_INTERVAL: 8,
        CONF_HOME_WINDOW: 11,
    }
    invalid = await hass.config_entries.options.async_configure(
        form["flow_id"], short_window
    )
    assert invalid["errors"] == {CONF_HOME_WINDOW: "home_window_too_short"}
    valid = short_window | {CONF_HOME_WINDOW: 12, CONF_HOME_SCAN_INTERVAL: 24}
    result = await hass.config_entries.options.async_configure(form["flow_id"], valid)
    assert result["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)
    for entry, old_coordinator in zip((first, second), previous, strict=True):
        assert entry.runtime_data is not old_coordinator
        assert not entry.options
    assert [delay for delay, _, _ in timers[-2:]] == [8, 8]
    assert await (await async_get_polling_settings(hass)).store.async_load() == valid
    form = await open_options(hass, second, "polling")
    assert {
        field.schema: field.default() for field in form["data_schema"].schema
    } == valid


@pytest.mark.parametrize("early_recheck_replies", [True, False])
async def test_adaptive_polling_from_arrival_to_departure(
    hass, backend, poll_clock, early_recheck_replies
):
    clock, timers = poll_clock
    entry = (await add_phone(hass))["result"]
    await hass.async_block_till_done(wait_background_tasks=True)

    async def advance(delay, reply, decision, published, next_delay):
        scheduled_delay, job, _ = timers[-1]
        assert scheduled_delay == delay
        clock.return_value += delay
        backend.ping.return_value = reply
        job.target(utcnow())
        await hass.async_block_till_done(wait_background_tasks=True)
        assert entry.runtime_data.decision.state == decision
        assert hass.states.get(ENTITY).state == published
        assert timers[-1][0] == next_delay

    assert hass.states.get(ENTITY).state == "unknown"
    await advance(5, True, "pending_home", "unknown", 3)
    _, _, cancel = timers[-1]
    clock.return_value += 1
    await entry.runtime_data.async_refresh()
    cancel.assert_called_once()
    assert hass.states.get(ENTITY).state == "unknown"
    assert entry.runtime_data.decision.state == "pending_home"

    if early_recheck_replies:
        await advance(2, True, "home", "home", 20)
    else:
        await advance(2, False, "pending_home", "unknown", 5)
        await advance(5, True, "home", "home", 20)
    before = backend.ping.await_count
    await advance(20, False, "home", "home", 20)
    await advance(20, False, "home", "home", 20)
    assert backend.ping.await_count == before
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["passive_checks"] == 2
    assert diagnostics["icmp_attempts"] == before
    assert diagnostics["latest_scan"]["passive_check"]
    await advance(20, False, "pending_away", "home", 5)
    await advance(5, True, "home", "home", 20)
    _, _, cancel = timers[-1]
    assert await hass.config_entries.async_unload(entry.entry_id)
    cancel.assert_called_once()


@pytest.mark.parametrize(
    ("probe_result", "published", "evidence"),
    [
        ("reply", "home", "arp_reply"),
        ("mdns", "home", "mdns_reply"),
        ("miss", "away", "neighbor_cache"),
        ("failure", "home", "probe_error"),
    ],
)
async def test_departure_recheck_preserves_its_diagnostics(
    hass, backend, poll_clock, probe_result, published, evidence
):
    clock, timers = poll_clock
    backend.ping.return_value = True
    mock_restore_cache(hass, [State(ENTITY, "home", {ATTR_CONFIRMED_AT: "prior"})])
    entry = (await add_phone(hass, expected_mac=MAC))["result"]
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator = entry.runtime_data
    clock.return_value += 300
    await coordinator.async_refresh()
    assert coordinator.last_sample.departure_recheck
    last_reply = coordinator.last_fresh_reply_at
    assert last_reply is not None
    assert hass.states.get(ENTITY).state == "home"

    backend.ping.return_value = False
    clock.return_value = 1360
    await coordinator.async_refresh()
    assert coordinator.decision.state == "pending_away"
    clock.return_value = 1387
    await coordinator.async_refresh()
    assert coordinator.last_sample.direct_arp_sent
    assert hass.states.get(ENTITY).state == "home"
    delay, job, _ = timers[-1]
    assert delay == 3

    backend.arp_probe.reset_mock()

    def replay_probe(target, route, mac, trigger, window, port):
        if trigger == ArpTrigger.UDP:
            return ArpAttempt(
                sent=True, mdns_sent=True, mdns_reply=probe_result == "mdns"
            )
        if probe_result == "reply":
            return ArpAttempt(
                sent=True, reply=ArpReply(target, mac, 1000, ArpTrigger.DIRECT_ARP)
            )
        if probe_result == "failure":
            return ArpAttempt(issue=Issue.ARP_SEND_FAILED)
        return ArpAttempt(sent=True)

    backend.arp_probe.side_effect = replay_probe

    clock.return_value += delay
    job.target(utcnow())
    await hass.async_block_till_done(wait_background_tasks=True)
    triggers = [ArpTrigger.UDP]
    if probe_result != "mdns":
        triggers.append(ArpTrigger.DIRECT_ARP)
    assert [call.args[3] for call in backend.arp_probe.await_args_list] == triggers
    assert hass.states.get(ENTITY).state == published
    report = await async_get_config_entry_diagnostics(hass, entry)
    recheck = report["last_departure_recheck"]
    assert recheck["evidence"] == evidence
    assert recheck["neighbor_after"] == ["REACHABLE"]
    assert recheck["neighbor_matches_expected_mac"] is True
    assert recheck["preceding_fresh_reply_at"] == last_reply
    assert recheck["valid_no_reply"] == (probe_result == "miss")
    assert recheck["mdns_sent"] and recheck["mdns_reply"] == (probe_result == "mdns")
    assert recheck["checked_at"] is not None
    if probe_result == "failure":
        assert recheck["issues"] == [Issue.ARP_SEND_FAILED]
    if probe_result in ("reply", "mdns"):
        assert report["last_fresh_reply_at"] == recheck["checked_at"]
        assert hass.states.get(ENTITY).attributes[ATTR_CONFIRMED_AT] == "prior"

    departure_scans = report["last_departure_scans"]
    if probe_result == "miss":
        assert len(departure_scans) == 4
        assert departure_scans[0]["checked_at"] == last_reply
        assert departure_scans[-1]["departure_recheck"]
    else:
        assert departure_scans == []

    clock.return_value += 5
    backend.arp_probe.side_effect = None
    backend.arp_probe.return_value = ArpAttempt(sent=True)
    await coordinator.async_refresh()
    report = await async_get_config_entry_diagnostics(hass, entry)
    assert report["last_departure_recheck"] == recheck
    assert report["last_departure_scans"] == departure_scans
    assert FIRST not in str(report)
    assert MAC not in str(report)


async def test_legacy_polling_options_adopt_the_shared_defaults(
    hass, backend, poll_clock
):
    _, timers = poll_clock
    backend.ping.return_value = True
    mock_restore_cache(hass, [State(ENTITY, "home", {ATTR_CONFIRMED_AT: "prior"})])
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Example Phone",
        data={CONF_HOST: FIRST, CONF_NAME: "Example Phone"},
        options={CONF_SCAN_INTERVAL: 12},
        unique_id="synthetic-phone",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(ENTITY).state == "home"
    assert timers[-1][0] == 20
    assert er.async_get(hass).async_get(ENTITY).unique_id == "synthetic-phone"
    form = await open_options(hass, entry, "polling")
    assert {
        field.schema: field.default() for field in form["data_schema"].schema
    } == DEFAULT_POLLING_OPTIONS


async def test_polling_preference_prevents_automatic_recheck(hass, backend, poll_clock):
    _, timers = poll_clock
    backend.ping.return_value = True
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Example Phone",
        data={CONF_HOST: FIRST, CONF_NAME: "Example Phone"},
        unique_id="synthetic-phone",
        pref_disable_polling=True,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(ENTITY).state == "unknown"
    assert entry.runtime_data.decision.state == "pending_home"
    assert backend.ping.await_count == 1
    assert not timers


async def test_unload_cancels_only_its_phone_and_coalesces_refreshes(hass, backend):
    first = (await add_phone(hass))["result"]
    others = await asyncio.gather(
        *(
            add_phone(hass, host=f"192.0.2.{index}", name=f"Phone {index}")
            for index in range(20, 29)
        )
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def ping(target, _route):
        if str(target) != FIRST:
            return True
        started.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    backend.ping.side_effect = ping
    backend.ping.reset_mock()
    coordinator = first.runtime_data
    in_flight = asyncio.create_task(coordinator.async_refresh())
    await started.wait()
    concurrent = asyncio.create_task(coordinator.async_refresh())
    await asyncio.sleep(0)
    assert backend.ping.await_count == 1
    async with asyncio.timeout(3):
        await asyncio.gather(
            *(result["result"].runtime_data.async_refresh() for result in others)
        )
    assert backend.ping.await_count == 10
    assert not in_flight.done()
    assert all(
        result["result"].runtime_data.decision.state == "pending_home"
        for result in others
    )
    await hass.config_entries.async_remove(first.entry_id)
    await asyncio.gather(in_flight, concurrent, return_exceptions=True)
    assert cancelled.is_set()
    assert hass.states.get("sensor.phone_20_presence_observation").state == "unknown"
    assert hass.states.get(ENTITY) is None


@pytest.mark.parametrize(
    ("restored", "phase", "confirmed"),
    [
        (None, "unknown", None),
        ("home", "pending_away", "home"),
        ("pending_away", "pending_away", "home"),
        ("away", "away", "away"),
    ],
)
async def test_restore_uses_only_this_observation(
    hass, backend, restored, phase, confirmed
):
    hass.states.async_set("binary_sensor.example_phone_presence", "on")
    if restored:
        mock_restore_cache(
            hass, [State(ENTITY, restored, {ATTR_CONFIRMED_AT: "prior"})]
        )
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Example Phone",
        data={CONF_HOST: FIRST, CONF_NAME: "Example Phone"},
        unique_id="synthetic-phone",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(ENTITY)
    assert state.state == (confirmed or "unknown")
    assert entry.runtime_data.decision.state == phase
    assert "pending_reason" not in state.attributes
    assert state.attributes.get(ATTR_CONFIRMED_STATE) == confirmed
    assert hass.states.get("binary_sensor.example_phone_presence").state == "on"


async def test_recorder_gets_rows_only_for_confirmed_states(
    recorder_mock, hass, backend, poll_clock
):
    clock, _ = poll_clock
    entry = (await add_phone(hass))["result"]
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator = entry.runtime_data
    clock.return_value += 5
    backend.ping.return_value = True
    await coordinator.async_refresh()
    clock.return_value += 5
    await coordinator.async_refresh()
    state = hass.states.get(ENTITY)
    assert state.state == "home"

    def count_rows():
        with recorder_mock.get_session() as session:
            return session.scalar(
                select(func.count())
                .select_from(States)
                .join(StatesMeta, States.metadata_id == StatesMeta.metadata_id)
                .where(StatesMeta.entity_id == ENTITY)
            )

    await async_wait_recording_done(hass)
    rows = await hass.async_add_executor_job(count_rows)
    assert rows == 2
    clock.return_value += 20
    backend.ping.return_value = False
    original = backend.neighbor.return_value
    backend.neighbor.return_value = Neighbor(("DELAY",), original.mac)
    await coordinator.async_refresh()
    assert coordinator.decision.state == "pending_away"
    assert hass.states.get(ENTITY) is state
    backend.neighbor.return_value = Neighbor(("REACHABLE",), original.mac, 1)
    clock.return_value += 5
    await coordinator.async_refresh()
    assert coordinator.decision.state == "home"
    assert coordinator.last_neighbor_renewal_at is not None
    report = await async_get_config_entry_diagnostics(hass, entry)
    assert report["latest_scan"]["neighbor_confirmed_age_s"] == 1
    assert report["latest_scan"]["neighbor_matches_expected_mac"] is None
    assert hass.states.get(ENTITY) is state
    backend.ping.return_value = True
    for _ in range(5):
        clock.return_value += 5
        await coordinator.async_refresh()
    assert hass.states.get(ENTITY) is state
    await async_wait_recording_done(hass)
    assert await hass.async_add_executor_job(count_rows) == rows


async def test_diagnostics_redact_device_addresses_and_report_capability(
    hass, backend, caplog
):
    backend.check_arp.return_value = Issue.ARP_CAPTURE_DENIED
    backend.arp_probe.return_value = ArpAttempt(
        sent=True, issue=Issue.ARP_CAPTURE_DENIED
    )
    entry = (await add_phone(hass, expected_mac=MAC))["result"]
    await hass.async_block_till_done(wait_background_tasks=True)
    for _ in range(3):
        await entry.runtime_data.async_refresh()
    report = await async_get_config_entry_diagnostics(hass, entry)
    assert report["interface"] == ROUTE.interface
    assert report["arp_capture_issue"] == Issue.ARP_CAPTURE_DENIED
    assert report["latest_scan"]["evidence"] == "probe_error"
    assert FIRST not in str(report)
    assert MAC not in str(report)
    assert caplog.text.count(Issue.ARP_CAPTURE_DENIED) == 1
