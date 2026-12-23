"""Exercise the real network backend and a clean Home Assistant Core instance."""

import asyncio
import logging
import sys
from ipaddress import IPv4Address

from homeassistant import loader
from homeassistant.bootstrap import async_load_base_functionality
from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER, ConfigEntries
from homeassistant.const import CONF_HOST, CONF_NAME, __version__
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

DOMAIN = "lan_phone_presence"
ENTITY = "sensor.example_phone_presence_observation"
ADDRESS = "192.0.2.10"
NEW_ADDRESS = "192.0.2.20"
MAC = "02:00:00:00:00:10"


async def run(*command):
    process = await asyncio.create_subprocess_exec(*command)
    assert await process.wait() == 0, command


async def smoke_network(config_dir, peer):
    # Import the same copy that the clean instance will load.
    sys.path.insert(0, config_dir)
    from custom_components.lan_phone_presence.const import DEFAULT_PROBE_OPTIONS
    from custom_components.lan_phone_presence.models import (
        ArpTrigger,
        Evidence,
        Presence,
    )
    from custom_components.lan_phone_presence.network import LinuxNetwork, parse_mac
    from custom_components.lan_phone_presence.scanner import PhoneScanner

    network = await asyncio.to_thread(LinuxNetwork)
    target = IPv4Address(ADDRESS)
    mac = parse_mac(MAC)
    route = await network.route(target)
    assert route.interface == "ha-test0"
    assert network.check_arp(route) is None
    assert await network.ping(target, route)
    neighbor = await network.neighbor(target, route)
    assert neighbor is not None and neighbor.reachable_for(mac), neighbor
    assert neighbor.confirmed_age is not None, neighbor
    scanner = PhoneScanner(network, target, mac, DEFAULT_PROBE_OPTIONS)
    quiet = await scanner.scan(Presence.HOME, passive_mac=mac)
    assert quiet.passive_check and not quiet.icmp_attempted, quiet
    assert not quiet.udp_sent and not quiet.direct_arp_sent

    async def peer_icmp(value):
        await run(
            "nsenter",
            "-t",
            peer,
            "-n",
            "sysctl",
            "-qw",
            f"net.ipv4.icmp_echo_ignore_all={value}",
        )

    await peer_icmp(1)
    assert not await network.ping(target, route)
    await run("ip", "-4", "neigh", "del", ADDRESS, "dev", route.interface)
    passive = await scanner.scan(Presence.HOME)
    assert passive.arp_reply and passive.arp_reply.trigger == ArpTrigger.ICMP, passive
    assert passive.icmp_attempted and not passive.icmp_reply
    assert not passive.udp_sent and not passive.direct_arp_sent
    await run("ip", "-4", "neigh", "del", ADDRESS, "dev", route.interface)
    receiver = await asyncio.create_subprocess_exec(
        "nsenter",
        "-t",
        peer,
        "-n",
        sys.executable,
        "-u",
        "-c",
        "import socket, struct\n"
        "with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:\n"
        "    s.bind(('192.0.2.10', 5353))\n"
        "    s.settimeout(5)\n"
        "    print('ready')\n"
        "    for _ in range(2):\n"
        "        query, sender = s.recvfrom(4096)\n"
        "        assert sender[0] == '192.0.2.2' and sender[1] != 5353\n"
        "        assert query[2:12] == struct.pack('!5H', 0, 1, 0, 0, 0)\n"
        "        assert query[12:] == b'\\x09_services\\x07_dns-sd\\x04_udp\\x05local\\0\\0\\x0c\\0\\x01'\n"
        "        header = query[:2] + struct.pack('!5H', 0x8400, 1, 1, 0, 0)\n"
        "        service = b'\\x05_http\\x04_tcp\\x05local\\0'\n"
        "        answer = b'\\xc0\\x0c' + struct.pack('!HHIH', 12, 1, 10, len(service)) + service\n"
        "        s.sendto(header + query[12:] + answer, sender)\n",
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        async with asyncio.timeout(6):
            assert await receiver.stdout.readline() == b"ready\n"
            udp = await network.arp_probe(target, route, mac, ArpTrigger.UDP, 1, 5353)
            assert udp.sent and udp.issue is None and udp.reply is not None, udp
            assert udp.reply.ip == target and udp.reply.mac == mac
            assert udp.reply.trigger is ArpTrigger.UDP
            assert udp.mdns_sent and udp.mdns_reply, udp
            # The IP now has a neighbor mapping. The next scan needs mDNS alone.
            recheck = await scanner.scan(Presence.PENDING_AWAY, departure_recheck=True)
            assert recheck.evidence == Evidence.MDNS_REPLY, recheck
            assert not recheck.direct_arp_sent and not recheck.no_reply
            assert await receiver.wait() == 0
    finally:
        if receiver.returncode is None:
            receiver.kill()
            await receiver.wait()
    direct = await network.arp_probe(target, route, mac, ArpTrigger.DIRECT_ARP, 1, 5353)
    assert direct.sent and direct.issue is None and direct.reply is not None, direct
    assert direct.reply.trigger is ArpTrigger.DIRECT_ARP
    wrong_mac = parse_mac("02:00:00:00:00:99")
    rejected = await network.arp_probe(
        target, route, wrong_mac, ArpTrigger.DIRECT_ARP, 0.1, 5353
    )
    assert rejected.sent and rejected.issue is None and rejected.reply is None
    await peer_icmp(0)
    print(
        "ICMP, ARP during ping, mDNS with and without ARP, direct ARP and MAC filtering passed."
    )


async def state_is(hass, value):
    async with asyncio.timeout(20):
        while (state := hass.states.get(ENTITY)) is None or state.state != value:
            await asyncio.sleep(0.1)
    return state


async def shared_polling_options(hass, entry):
    menu = await hass.config_entries.options.async_init(entry.entry_id)
    assert menu["type"] == FlowResultType.MENU
    form = await hass.config_entries.options.async_configure(
        menu["flow_id"], {"next_step_id": "polling"}
    )
    assert form["type"] == FlowResultType.FORM
    values = {field.schema: field.default() for field in form["data_schema"].schema}
    return form["flow_id"], values


async def smoke_setup(hass, peer):
    peer_ip = ("nsenter", "-t", peer, "-n", "ip", "-4", "addr")
    await run(*peer_ip, "del", f"{ADDRESS}/24", "dev", "phone-test0")
    form = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert form["type"] == FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        form["flow_id"],
        {CONF_NAME: "Example Phone", CONF_HOST: ADDRESS, "expected_mac": MAC},
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY, result
    entry = result["result"]
    await state_is(hass, "unknown")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.runtime_data.last_sample.no_reply
    await run(*peer_ip, "add", f"{ADDRESS}/24", "dev", "phone-test0")
    home = await state_is(hass, "home")
    assert home.attributes["last_confirmation_evidence"] == "icmp_reply"
    flow_id, polling = await shared_polling_options(hass, entry)
    assert polling["home_scan_interval"] == 20
    updated = await hass.config_entries.options.async_configure(
        flow_id, polling | {"home_scan_interval": 25, "away_window": 10}
    )
    assert updated["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)
    await state_is(hass, "home")

    await run(*peer_ip, "add", f"{NEW_ADDRESS}/24", "dev", "phone-test0")
    registry = er.async_get(hass)
    before = registry.async_get(ENTITY)
    form = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )
    result = await hass.config_entries.flow.async_configure(
        form["flow_id"],
        {CONF_NAME: "Example Phone", CONF_HOST: NEW_ADDRESS, "expected_mac": MAC},
    )
    assert result.get("reason") == "reconfigure_successful", result
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.data[CONF_HOST] == NEW_ADDRESS
    assert registry.async_get(ENTITY).id == before.id
    assert await hass.config_entries.async_reload(entry.entry_id)
    await state_is(hass, "home")
    print(
        f"HA {__version__}: offline add, ICMP arrival, shared options, reconfigure and reload passed."
    )


async def smoke_restore(hass):
    from custom_components.lan_phone_presence.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    observation = await state_is(hass, "home")
    assert observation.attributes["last_confirmed_state"] == "home"
    assert "pending_reason" not in observation.attributes
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].data[CONF_HOST] == NEW_ADDRESS
    assert entries[0].runtime_data.decision.pending_reason == "restored_home"
    _, polling = await shared_polling_options(hass, entries[0])
    assert polling["home_scan_interval"] == 25
    assert polling["away_window"] == 10
    await state_is(hass, "away")
    report = await async_get_config_entry_diagnostics(hass, entries[0])
    recheck = report["last_departure_recheck"]
    assert recheck["mdns_sent"] and not recheck["mdns_reply"]
    assert recheck["direct_arp_sent"] and recheck["valid_no_reply"]
    assert recheck["preceding_fresh_reply_at"] is None
    await hass.config_entries.async_remove(entries[0].entry_id)
    assert hass.states.get(ENTITY) is None
    assert not hass.config_entries.async_entries(DOMAIN)
    print(
        f"HA {__version__}: persisted shared options, restoration, departure recheck and removal passed."
    )


async def main(config_dir, phase, peer):
    if phase == "setup":
        await smoke_network(config_dir, peer)
    hass = HomeAssistant(config_dir)
    loader.async_setup(hass)
    hass.config.skip_pip = True
    hass.config_entries = ConfigEntries(hass, {})
    try:
        assert await async_load_base_functionality(hass)
        assert await async_setup_component(hass, "homeassistant", {})
        await hass.async_start()
        if phase == "setup":
            await smoke_setup(hass, peer)
        else:
            [entry] = hass.config_entries.async_entries(DOMAIN)
            assert await hass.config_entries.async_setup(entry.entry_id)
            await smoke_restore(hass)
    finally:
        await hass.async_stop()


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(main(*sys.argv[1:]))
