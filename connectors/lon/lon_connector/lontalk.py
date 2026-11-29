"""LonTalk (ISO/IEC 14908-1, ANSI/CEA-709.1) over IP channels (ISO/IEC 14908-4, ANSI/CEA-852): Opcare code on
the standard library.

Packet layouts follow the LonTalk Protocol Specification 3.0 (address formats, SPDU request/response, network
management and diagnostic message codes) and the CEA-852 common header as Wireshark decodes it (length, version,
packet type, extended header size, protocol flags, vendor code, session ID, sequence number, timestamp: 20 bytes).

Read-only by construction: the only APDUs this module builds are Network Variable Fetch (network management
command 0x73) and Query Status (network diagnostic 0x51), each as an SPDU request. There is no builder for
network variable updates, memory writes, address or domain updates, node mode, wink or any other command.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

PORT = 1628
CNIP_VERSION = 1
PKT_DATA = 0x01

NM_NV_FETCH = 0x73
ND_QUERY_STATUS = 0x51
# responses (spec 3.0 section 10/11): network management 00pxxxxx, diagnostics 00p1xxxx; p = success
NV_FETCH_OK, NV_FETCH_FAIL = 0x20 | (NM_NV_FETCH & 0x1F), NM_NV_FETCH & 0x1F
QUERY_STATUS_OK, QUERY_STATUS_FAIL = 0x20 | (ND_QUERY_STATUS & 0x1F), ND_QUERY_STATUS & 0x1F

SPDU_REQUEST, SPDU_RESPONSE = 0, 2
PDU_TPDU, PDU_SPDU, PDU_AUTH, PDU_APDU = 0, 1, 2, 3
NODE_STATES = {0x02: "unconfigured (no application)", 0x03: "unconfigured", 0x04: "configured, hard offline",
               0x06: "configured, soft offline", 0x0C: "configured, bypass mode", 0x0E: "configured, online"}
RESET_CAUSES = {0x00: "cleared", 0x01: "power-up reset", 0x02: "external reset", 0x0C: "watchdog reset", 0x14: "software reset"}


class LonError(Exception):
    pass


# ---------------------------------------------------------------- CEA-852 (CN/IP) common header
def cnip_packet(payload: bytes, session: int, seq: int, ptype: int = PKT_DATA, vendor: int = 0) -> bytes:
    """Data packet: the LonTalk frame (layer 2 header onwards, no CRC) after a 20-byte header; no extended header.
    Timestamp 0: this member is not time-synchronised (no CEA-852 time server)."""
    return struct.pack(">HBBBBHIII", 20 + len(payload), CNIP_VERSION, ptype, 0, 0, vendor, session & 0xFFFFFFFF,
                       seq & 0xFFFFFFFF, 0) + payload


@dataclass
class CnipHeader:
    length: int
    version: int
    ptype: int
    flags: int
    vendor: int
    session: int
    seq: int
    timestamp: int
    payload: bytes


def parse_cnip(data: bytes) -> CnipHeader:
    if len(data) < 20:
        raise LonError("short CN/IP packet")
    length, ver, ptype, exth, flags, vendor, session, seq, ts = struct.unpack_from(">HBBBBHIII", data)
    if length > len(data) or length < 20:
        raise LonError("CN/IP length does not match the datagram")
    start = 20 + 4 * exth
    if start > length:
        raise LonError("CN/IP extended header is longer than the packet")
    end = length - 16 if flags & 0x20 else length            # an authenticated packet ends with a 16-byte digest
    return CnipHeader(length, ver, ptype, flags, vendor, session, seq, ts, data[start:end])


# ---------------------------------------------------------------- addresses
@dataclass(frozen=True)
class Domain:
    id: bytes = b""
    subnet: int = 1
    node: int = 1

    @property
    def length_code(self) -> int:
        try:
            return {0: 0, 1: 1, 3: 2, 6: 3}[len(self.id)]
        except KeyError:
            raise LonError("a domain ID has 0, 1, 3 or 6 bytes") from None


@dataclass(frozen=True)
class Target:
    subnet: int = 0
    node: int = 0
    neuron_id: bytes | None = None

    def label(self) -> str:
        return f"neuron {self.neuron_id.hex()}" if self.neuron_id else f"subnet {self.subnet} node {self.node}"


def _npdu(me: Domain, to: Target, pdu_format: int) -> bytes:
    if to.neuron_id:                                            # format 3: (domain, subnet, Neuron_ID)
        addr = bytes([me.subnet, 0x80 | me.node, to.subnet & 0xFF]) + to.neuron_id
        fmt = 3
    else:                                                        # format 2a: (domain, subnet, node)
        addr = bytes([me.subnet, 0x80 | me.node, to.subnet, 0x80 | to.node])
        fmt = 2
    return bytes([(pdu_format << 4) | (fmt << 2) | me.length_code]) + addr + me.id


def request(me: Domain, to: Target, trans: int, apdu: bytes, priority: bool = False) -> bytes:
    """Layer 2 header (delta backlog 1: one response expected) + NPDU + SPDU request + APDU."""
    l2 = (0x80 if priority else 0) | 0x01
    return bytes([l2]) + _npdu(me, to, PDU_SPDU) + bytes([(SPDU_REQUEST << 4) | (trans & 0x0F)]) + apdu


def nv_fetch(index: int) -> bytes:
    if not 0 <= index <= 4095:
        raise LonError("a network variable index is 0..4095")
    return bytes([NM_NV_FETCH, index]) if index < 255 else bytes([NM_NV_FETCH, 0xFF]) + struct.pack(">H", index)


def query_status() -> bytes:
    return bytes([ND_QUERY_STATUS])


# ---------------------------------------------------------------- received frames
@dataclass
class Frame:
    priority: bool
    pdu_format: int
    addr_format: int
    src_subnet: int
    src_node: int
    dst_subnet: int | None
    dst_node: int | None
    domain: bytes
    spdu_type: int | None
    trans: int | None
    apdu: bytes


def parse_frame(b: bytes) -> Frame:
    if len(b) < 2:
        raise LonError("short LonTalk frame")
    l2, np = b[0], b[1]
    if np >> 6:
        raise LonError("unknown LonTalk protocol version")
    pdu_format, fmt, dl = (np >> 4) & 3, (np >> 2) & 3, np & 3
    i = 2
    if fmt == 0:
        src_sub, src_node, dst_sub, dst_node = b[i], b[i + 1] & 0x7F, b[i + 2], None
        i += 3
    elif fmt == 1:
        src_sub, src_node, dst_sub, dst_node = b[i], b[i + 1] & 0x7F, None, None
        i += 3
    elif fmt == 2:
        if len(b) < i + 4:
            raise LonError("short address")
        src_sub, src_node = b[i], b[i + 1] & 0x7F
        if b[i + 1] & 0x80:                                     # 2a: subnet/node
            dst_sub, dst_node = b[i + 2], b[i + 3] & 0x7F
            i += 4
        else:                                                    # 2b: group acknowledgement
            dst_sub, dst_node = b[i + 2], b[i + 3] & 0x7F
            i += 6
    else:
        src_sub, src_node, dst_sub, dst_node = b[i], b[i + 1] & 0x7F, b[i + 2], None
        i += 9
    dlen = (0, 1, 3, 6)[dl]
    domain = b[i:i + dlen]
    i += dlen
    if len(b) < i:
        raise LonError("short LonTalk frame")
    spdu_type = trans = None
    if pdu_format in (PDU_SPDU, PDU_TPDU):
        if len(b) < i + 1:
            raise LonError("missing transport/session header")
        spdu_type, trans = (b[i] >> 4) & 7, b[i] & 0x0F
        i += 1
    elif pdu_format == PDU_AUTH:
        raise LonError("authenticated LonTalk (challenge/reply) is not used by this client")
    return Frame(bool(l2 & 0x80), pdu_format, fmt, src_sub, src_node, dst_sub, dst_node, bytes(domain), spdu_type, trans, bytes(b[i:]))


def parse_nv_fetch(apdu: bytes, index: int) -> bytes:
    """Response APDU -> the variable's bytes; LonError when the node refused (no such index)."""
    if not apdu:
        raise LonError("empty response")
    if apdu[0] == NV_FETCH_FAIL:
        raise LonError(f"the node has no network variable {index}")
    if apdu[0] != NV_FETCH_OK:
        raise LonError(f"unexpected response 0x{apdu[0]:02x} to NV fetch")
    if len(apdu) >= 2 and apdu[1] == 0xFF:
        got, data = struct.unpack_from(">H", apdu, 2)[0], apdu[4:]
    else:
        got, data = apdu[1], apdu[2:]
    if got != index:
        raise LonError(f"response for NV {got}, expected {index}")
    return data


def parse_query_status(apdu: bytes) -> dict:
    if not apdu or apdu[0] != QUERY_STATUS_OK:
        raise LonError("query status refused" if apdu and apdu[0] == QUERY_STATUS_FAIL else "unexpected query status answer")
    d = apdu[1:]
    if len(d) < 15:
        raise LonError("short query status response")
    tx_err, timeouts, rx_full, lost, missed = struct.unpack_from(">HHHHH", d)
    reset, state, version, err_log, model = d[10:15]
    return {"node_state": NODE_STATES.get(state & 0x0F, f"0x{state:02x}"),
            "online": (state & 0x0F) == 0x0E, "reset_cause": RESET_CAUSES.get(reset, f"0x{reset:02x}"), "version": version,
            "error_log": err_log, "model_number": model, "transmission_errors": tx_err, "transaction_timeouts": timeouts,
            "receive_transaction_full": rx_full, "lost_messages": lost, "missed_messages": missed}
