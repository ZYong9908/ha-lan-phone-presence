"""Bounded Linux network I/O for one configured IPv4 target."""

import asyncio
import json
import re
import shutil
import socket
import sys
import time
from collections.abc import Callable
from contextlib import ExitStack, suppress
from ipaddress import IPv4Address
from struct import Struct

from .const import MDNS_PORT, UDP_PAYLOAD
from .mdns import matches_service_response, service_query
from .models import ArpAttempt, ArpReply, ArpTrigger, Issue, Neighbor, Route

_COMMAND_TIMEOUT = 2
_ETH_P_ARP = 0x0806
_ETH_P_IP = 0x0800
_ETHERNET = Struct("!6s6sH")
_ARP = Struct("!HHBBH6s4s6s4s")
_FRAME_LENGTH = _ETHERNET.size + _ARP.size
# Linux socket timestamp option with a fixed 64-bit seconds/nanoseconds layout.
_SO_TIMESTAMPNS_NEW = 64
_TIMESPEC = Struct("=qq")
_MAC_PATTERN = re.compile(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}")
_NEIGHBOR_STATES = {
    "NONE",
    "INCOMPLETE",
    "REACHABLE",
    "STALE",
    "DELAY",
    "PROBE",
    "FAILED",
    "NOARP",
    "PERMANENT",
}


class ProbeError(Exception):
    """A network operation failed for a diagnosable reason."""

    def __init__(self, issue: Issue) -> None:
        super().__init__(issue.value)
        self.issue = issue


def parse_mac(value: str) -> bytes:
    """Parse a nonzero unicast Ethernet address."""
    value = value.strip().replace("-", ":")
    if not _MAC_PATTERN.fullmatch(value):
        raise ValueError("Expected six octets in a MAC address")
    mac = bytes.fromhex(value.replace(":", ""))
    if not any(mac) or mac[0] & 1:
        raise ValueError("Expected a unicast MAC address")
    return mac


def match_arp_reply(
    frame: bytes,
    target: IPv4Address,
    route: Route,
    expected_mac: bytes | None,
    timestamp: int,
    trigger: ArpTrigger,
) -> ArpReply | None:
    """Decode a unicast Ethernet/IPv4 ARP reply addressed to this interface."""
    if len(frame) < _FRAME_LENGTH:
        return None
    destination, source, protocol = _ETHERNET.unpack_from(frame)
    if protocol != _ETH_P_ARP or destination != route.mac:
        return None
    hw, proto, hwlen, plen, opcode, sender, ip, recipient, recipient_ip = (
        _ARP.unpack_from(frame, _ETHERNET.size)
    )
    if (hw, proto, hwlen, plen, opcode) != (1, _ETH_P_IP, 6, 4, 2):
        return None
    if ip != target.packed or recipient_ip != route.source.packed:
        return None
    if sender != source or recipient != route.mac or not any(sender) or sender[0] & 1:
        return None
    if expected_mac is not None and sender != expected_mac:
        return None
    return ArpReply(target, sender, timestamp, trigger)


async def _run(command: str, *args: str) -> tuple[int, bytes, bytes]:
    launch = asyncio.create_task(
        asyncio.create_subprocess_exec(
            command,
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    )
    process = None
    try:
        async with asyncio.timeout(_COMMAND_TIMEOUT):
            process = await asyncio.shield(launch)
            stdout, stderr = await process.communicate()
            assert process.returncode is not None
            return process.returncode, stdout, stderr
    finally:
        if process is None:
            # Finish attaching the child watcher before reaping a process whose
            # launch overlapped cancellation.
            with suppress(OSError, TimeoutError, asyncio.CancelledError):
                async with asyncio.timeout(_COMMAND_TIMEOUT):
                    process = await launch
        if process is not None and process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()


def _open_arp(interface: str) -> socket.socket:
    # Protocol zero receives nothing until bind restricts the socket to ARP
    # on the selected interface. AF_PACKET bind takes a host-order protocol.
    capture = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, 0)
    try:
        capture.bind((interface, _ETH_P_ARP))
        capture.setsockopt(socket.SOL_SOCKET, _SO_TIMESTAMPNS_NEW, 1)
        capture.setblocking(False)
    except OSError:
        capture.close()
        raise
    return capture


async def _receive_arp(
    capture: socket.socket,
    target: IPv4Address,
    route: Route,
    expected_mac: bytes | None,
    started_ns: int,
    window: float,
    trigger: ArpTrigger,
) -> ArpReply | None:
    loop = asyncio.get_running_loop()
    reply = loop.create_future()
    end_ns = started_ns + int(window * 1_000_000_000)

    def packet_ready() -> None:
        if reply.done():
            return
        try:
            frame, ancillary, _, _ = capture.recvmsg(
                _FRAME_LENGTH, socket.CMSG_SPACE(_TIMESPEC.size)
            )
        except BlockingIOError:
            return
        except OSError as err:
            reply.set_exception(err)
            return
        for level, kind, data in ancillary:
            if level != socket.SOL_SOCKET or kind != _SO_TIMESTAMPNS_NEW:
                continue
            if len(data) < _TIMESPEC.size:
                continue
            seconds, nanoseconds = _TIMESPEC.unpack_from(data)
            observed_ns = seconds * 1_000_000_000 + nanoseconds
            if started_ns <= observed_ns <= end_ns:
                if matched := match_arp_reply(
                    frame, target, route, expected_mac, observed_ns, trigger
                ):
                    reply.set_result(matched)
            return

    fd = capture.fileno()
    loop.add_reader(fd, packet_ready)
    try:
        async with asyncio.timeout(window):
            return await reply
    except TimeoutError:
        return None
    finally:
        loop.remove_reader(fd)


def _send_arp(capture: socket.socket, target: IPv4Address, route: Route) -> None:
    ethernet = _ETHERNET.pack(b"\xff" * 6, route.mac, _ETH_P_ARP)
    arp = _ARP.pack(
        1, _ETH_P_IP, 6, 4, 1, route.mac, route.source.packed, b"\0" * 6, target.packed
    )
    if capture.send(ethernet + arp) != _FRAME_LENGTH:
        raise OSError("Short ARP send")


def _open_udp(route: Route) -> socket.socket:
    transport = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        transport.setsockopt(
            socket.SOL_SOCKET, socket.SO_BINDTODEVICE, route.interface.encode() + b"\0"
        )
        transport.bind((str(route.source), 0))
        transport.setblocking(False)
    except OSError:
        transport.close()
        raise
    return transport


async def _send_udp(
    transport: socket.socket, target: IPv4Address, port: int, payload: bytes
) -> int:
    async with asyncio.timeout(_COMMAND_TIMEOUT):
        started_ns = time.time_ns()
        await asyncio.get_running_loop().sock_sendto(
            transport, payload, (str(target), port)
        )
    return started_ns


async def _receive_mdns(
    transport: socket.socket, target: IPv4Address, query: bytes, window: float
) -> tuple[bool, Issue | None]:
    loop = asyncio.get_running_loop()
    peer = (str(target), MDNS_PORT)
    deadline = loop.time() + window
    try:
        async with asyncio.timeout_at(deadline):
            while loop.time() < deadline:
                packet, source = await loop.sock_recvfrom(transport, 65535)
                if source == peer and matches_service_response(packet, query):
                    return True, None
    except TimeoutError, ConnectionRefusedError:
        pass
    except OSError:
        return False, Issue.MDNS_RECEIVE_FAILED
    return False, None


def _text_route(output: str) -> list[dict]:
    line = output.strip().partition("\n")[0]
    if not line:
        return []
    first, _, fields = line.partition(" ")
    route_type = "unicast" if first[0].isdigit() else first
    route = dict(re.findall(r"(?<!\S)(dev|via|src|prefsrc)\s+(\S+)", fields))
    return [{"type": route_type, **route}]


def _text_link(output: str) -> list[dict]:
    links = output.strip()
    header = re.match(r"\d+:\s+\S+:\s+<([^>]*)>([^\r\n]*)", links)
    media = re.search(r"(?m)^[ \t]+link/(\S+)(?:[ \t]+(\S+))?", links)
    if header is None or media is None:
        return []
    state = re.search(r"\bstate\s+(\S+)", header[2])
    return [
        {
            "flags": header[1].split(","),
            "operstate": state[1] if state else None,
            "link_type": media[1],
            "address": media[2],
        }
    ]


def _text_neighbors(output: str) -> list[dict]:
    rows = []
    for line in output.splitlines():
        fields = line.split()
        if not fields:
            continue
        mac = re.search(r"(?<!\S)lladdr\s+(\S+)", line)
        # BusyBox prints seconds since used/confirmed/updated, in that order.
        ages = re.search(r"\bused\s+\d+/(\d+)/\d+\b", line)
        rows.append(
            {
                "dst": fields[0],
                "lladdr": mac[1] if mac else None,
                "confirmed": int(ages[1]) if ages else None,
                "state": [field for field in fields if field in _NEIGHBOR_STATES],
            }
        )
    return rows


class LinuxNetwork:
    """Perform route lookups and probes using the host's Linux networking."""

    def __init__(self) -> None:
        self._ip = shutil.which("ip")
        self._ping = shutil.which("ping")
        self._ip_text = False

    async def _ip_rows(
        self,
        issue: Issue,
        *args: str,
        parse_text: Callable[[str], list[dict]],
        statistics: bool = False,
    ) -> list[dict]:
        if sys.platform != "linux":
            raise ProbeError(Issue.UNSUPPORTED_PLATFORM)
        if self._ip is None:
            raise ProbeError(Issue.IP_MISSING)
        try:
            # BusyBox already includes neighbor ages in its plain text output.
            flags = ("-j", "-s") if statistics else ("-j",)
            command_args = args if self._ip_text else (*flags, *args)
            code, stdout, stderr = await _run(self._ip, *command_args)
            if not self._ip_text and code:
                error = stdout + stderr
                if b"BusyBox " in error and b"Usage: ip " in error:
                    self._ip_text = True
                    code, stdout, _ = await _run(self._ip, *args)
            if code:
                raise ProbeError(issue)
            if self._ip_text:
                return parse_text(stdout.decode())
            rows = json.loads(stdout)
        except (OSError, TimeoutError, ValueError) as err:
            raise ProbeError(issue) from err
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ProbeError(issue)
        return rows

    async def route(self, target: IPv4Address) -> Route:
        """Resolve the selected interface and reject routed and local targets."""
        rows = await self._ip_rows(
            Issue.ROUTE_UNAVAILABLE,
            "-4",
            "route",
            "get",
            str(target),
            parse_text=_text_route,
        )
        if not rows:
            raise ProbeError(Issue.ROUTE_UNAVAILABLE)
        route = rows[0]
        if (
            route.get("gateway")
            or route.get("via")
            or route.get("type", "unicast") != "unicast"
            or route.get("dev") == "lo"
        ):
            raise ProbeError(Issue.NOT_ON_LINK)
        interface = route.get("dev")
        if not isinstance(interface, str) or not interface:
            raise ProbeError(Issue.INTERFACE_UNAVAILABLE)
        links = await self._ip_rows(
            Issue.INTERFACE_UNAVAILABLE,
            "link",
            "show",
            "dev",
            interface,
            parse_text=_text_link,
        )
        if not links:
            raise ProbeError(Issue.INTERFACE_UNAVAILABLE)
        link = links[0]
        flags = link.get("flags", ())
        if link.get("link_type") != "ether" or "NOARP" in flags:
            raise ProbeError(Issue.NOT_ETHERNET)
        if "UP" not in flags or link.get("operstate") in {
            "DOWN",
            "LOWERLAYERDOWN",
            "NOTPRESENT",
        }:
            raise ProbeError(Issue.INTERFACE_UNAVAILABLE)
        try:
            source = IPv4Address(route.get("prefsrc") or route["src"])
            mac = parse_mac(link["address"])
        except (KeyError, TypeError, ValueError) as err:
            raise ProbeError(Issue.INTERFACE_UNAVAILABLE) from err
        return Route(interface, source, mac)

    async def neighbor(self, target: IPv4Address, route: Route) -> Neighbor | None:
        """Read the target's kernel neighbor record on this interface."""
        rows = await self._ip_rows(
            Issue.NEIGHBOR_LOOKUP_FAILED,
            "-4",
            "neigh",
            "show",
            "to",
            str(target),
            "dev",
            route.interface,
            parse_text=_text_neighbors,
            statistics=True,
        )
        for row in rows:
            if row.get("dst") != str(target):
                continue
            states = row.get("state", ())
            if isinstance(states, str):
                states = states.split()
            try:
                mac = parse_mac(row["lladdr"]) if row.get("lladdr") else None
                age = row.get("confirmed")
                if type(age) is not int or age < 0:
                    age = None
                return Neighbor(tuple(states), mac, age)
            except (TypeError, ValueError) as err:
                raise ProbeError(Issue.NEIGHBOR_LOOKUP_FAILED) from err
        return None

    async def ping(self, target: IPv4Address, route: Route) -> bool:
        """Run one echo request with a one-second reply deadline."""
        if self._ping is None:
            raise ProbeError(Issue.PING_MISSING)
        try:
            code, _, stderr = await _run(
                self._ping,
                "-n",
                "-q",
                "-I",
                route.interface,
                "-c",
                "1",
                "-W",
                "1",
                "-w",
                "1",
                str(target),
            )
        except TimeoutError as err:
            raise ProbeError(Issue.PING_TIMEOUT) from err
        except OSError as err:
            raise ProbeError(Issue.PING_FAILED) from err
        if code == 0:
            return True
        if code == 1 and not stderr.strip():
            return False
        raise ProbeError(Issue.PING_FAILED)

    def check_arp(self, route: Route) -> Issue | None:
        """Check ARP capture support without sending a packet."""
        try:
            with _open_arp(route.interface):
                return None
        except PermissionError:
            return Issue.ARP_CAPTURE_DENIED
        except OSError:
            return Issue.ARP_CAPTURE_FAILED

    async def ping_with_arp(
        self,
        target: IPv4Address,
        route: Route,
        expected_mac: bytes | None,
        window: float,
    ) -> tuple[bool, ArpAttempt]:
        """Observe address resolution during ping, without sending extra traffic."""
        try:
            capture = _open_arp(route.interface)
        except OSError as err:
            issue = (
                Issue.ARP_CAPTURE_DENIED
                if isinstance(err, PermissionError)
                else Issue.ARP_CAPTURE_FAILED
            )
            return await self.ping(target, route), ArpAttempt(issue=issue)

        with capture:
            listener = asyncio.create_task(
                _receive_arp(
                    capture,
                    target,
                    route,
                    expected_mac,
                    time.time_ns(),
                    window,
                    ArpTrigger.ICMP,
                )
            )
            try:
                echo = await self.ping(target, route)
            finally:
                # End the passive window with the ping, even on a quick echo or unload.
                listener.cancel()
                await asyncio.gather(listener, return_exceptions=True)
            if listener.cancelled():
                return echo, ArpAttempt()
            try:
                return echo, ArpAttempt(reply=listener.result())
            except OSError:
                return echo, ArpAttempt(issue=Issue.ARP_CAPTURE_FAILED)

    async def arp_probe(
        self,
        target: IPv4Address,
        route: Route,
        expected_mac: bytes | None,
        trigger: ArpTrigger,
        window: float,
        udp_port: int,
    ) -> ArpAttempt:
        """Send one probe and listen for fresh ARP and mDNS replies."""
        with ExitStack() as stack:
            capture = None
            issue = None
            try:
                capture = stack.enter_context(_open_arp(route.interface))
            except PermissionError:
                issue = Issue.ARP_CAPTURE_DENIED
            except OSError:
                issue = Issue.ARP_CAPTURE_FAILED

            if trigger == ArpTrigger.DIRECT_ARP and capture is None:
                return ArpAttempt(issue=issue)

            query = None
            transport = None
            try:
                if trigger == ArpTrigger.UDP:
                    if udp_port == MDNS_PORT:
                        query = service_query()
                    transport = stack.enter_context(_open_udp(route))
                    started_ns = await _send_udp(
                        transport, target, udp_port, query or UDP_PAYLOAD
                    )
                else:
                    assert capture is not None
                    started_ns = time.time_ns()
                    _send_arp(capture, target, route)
            except OSError, TimeoutError:
                send_issue = (
                    Issue.UDP_FAILED
                    if trigger == ArpTrigger.UDP
                    else Issue.ARP_SEND_FAILED
                )
                return ArpAttempt(issue=issue or send_issue)

            reply = None
            async with asyncio.TaskGroup() as receivers:
                mdns_task = None
                if query is not None:
                    assert transport is not None
                    mdns_task = receivers.create_task(
                        _receive_mdns(transport, target, query, window)
                    )
                if capture is not None:
                    try:
                        reply = await _receive_arp(
                            capture,
                            target,
                            route,
                            expected_mac,
                            started_ns,
                            window,
                            trigger,
                        )
                    except OSError:
                        issue = Issue.ARP_CAPTURE_FAILED
            mdns_reply, mdns_issue = mdns_task.result() if mdns_task else (False, None)
            return ArpAttempt(
                sent=True,
                reply=reply,
                issue=issue or mdns_issue,
                mdns_sent=query is not None,
                mdns_reply=mdns_reply,
            )
