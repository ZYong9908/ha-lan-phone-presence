"""One-shot DNS-SD enumeration using RFC 6762 legacy unicast replies."""

from secrets import randbits
from struct import Struct

_HEADER = Struct("!6H")
_RECORD = Struct("!HHIH")
_SERVICES = (b"_services", b"_dns-sd", b"_udp", b"local")
_PTR = 12
_IN = 1
# Check QR, opcode, truncation and response code. The responder may set AA.
_RESPONSE_MASK = 0xFA0F
_RESPONSE = 0x8000
_QUESTION = b"".join(bytes([len(label)]) + label for label in _SERVICES) + (
    b"\0\0\x0c\0\x01"
)


def service_query() -> bytes:
    """Query the DNS-SD service types advertised by the target."""
    return _HEADER.pack(randbits(16), 0, 1, 0, 0, 0) + _QUESTION


def _read_name(packet: bytes, offset: int) -> tuple[tuple[bytes, ...], int]:
    labels: list[bytes] = []
    pointer_limit = offset
    resume_at = None
    expanded_length = 1
    while offset < len(packet):
        size = packet[offset]
        offset += 1
        if size == 0:
            return tuple(labels), resume_at if resume_at is not None else offset
        if size & 0xC0 == 0xC0 and offset < len(packet):
            target = ((size & 0x3F) << 8) | packet[offset]
            # A compression chain must move backwards and stay out of the header.
            if not _HEADER.size <= target < pointer_limit:
                break
            if resume_at is None:
                resume_at = offset + 1
            pointer_limit = target
            offset = target
            continue
        expanded_length += size + 1
        if size > 63 or offset + size > len(packet) or expanded_length > 255:
            break
        labels.append(packet[offset : offset + size].lower())
        offset += size
    raise ValueError("Invalid DNS name")


def matches_service_response(packet: bytes, query: bytes) -> bool:
    """Require an echoed question and a current service-type PTR answer."""
    if len(packet) < len(query):
        return False
    _, flags, questions, answers, _, _ = _HEADER.unpack_from(packet)
    if (
        packet[:2] != query[:2]
        or flags & _RESPONSE_MASK != _RESPONSE
        or questions != 1
        or packet[_HEADER.size : len(query)].lower() != _QUESTION
    ):
        return False

    offset = len(query)
    matched = False
    try:
        for _ in range(answers):
            owner, offset = _read_name(packet, offset)
            if offset + _RECORD.size > len(packet):
                return False
            kind, record_class, ttl, length = _RECORD.unpack_from(packet, offset)
            offset += _RECORD.size
            end = offset + length
            if end > len(packet):
                return False
            if owner == _SERVICES and kind == _PTR and record_class == _IN and ttl:
                service, service_end = _read_name(packet, offset)
                if service_end != end:
                    return False
                if (
                    len(service) == 3
                    and service[0].startswith(b"_")
                    and service[1] in (b"_tcp", b"_udp")
                    and service[2] == b"local"
                ):
                    matched = True
            offset = end
    except ValueError:
        return False
    return matched
