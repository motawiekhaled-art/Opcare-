"""STUN (RFC 5389 / 8489) for ICE connectivity checks (RFC 8445): Binding requests and responses with USERNAME,
MESSAGE-INTEGRITY, FINGERPRINT, PRIORITY, ICE-CONTROLLING / -CONTROLLED, USE-CANDIDATE and XOR-MAPPED-ADDRESS.
Opcare's own code, standard library only."""
from __future__ import annotations

import binascii
import hashlib
import hmac
import ipaddress
import os
import struct

MAGIC = 0x2112A442
BINDING_REQUEST, BINDING_SUCCESS, BINDING_ERROR, BINDING_INDICATION = 0x0001, 0x0101, 0x0111, 0x0011
USERNAME, MESSAGE_INTEGRITY, ERROR_CODE, XOR_MAPPED_ADDRESS, FINGERPRINT = 0x0006, 0x0008, 0x0009, 0x0020, 0x8028
PRIORITY, USE_CANDIDATE, ICE_CONTROLLED, ICE_CONTROLLING = 0x0024, 0x0025, 0x8029, 0x802A


class StunError(Exception):
    pass


def is_stun(data: bytes) -> bool:
    return len(data) >= 20 and data[0] < 4 and struct.unpack(">I", data[4:8])[0] == MAGIC


def _attr(t: int, v: bytes) -> bytes:
    return struct.pack(">HH", t, len(v)) + v + b"\x00" * (-len(v) % 4)


def xor_address(ip: str, port: int, tid: bytes) -> bytes:
    a = ipaddress.ip_address(ip)
    xport = port ^ (MAGIC >> 16)
    if a.version == 4:
        return struct.pack(">BBH", 0, 1, xport) + struct.pack(">I", int(a) ^ MAGIC)
    key = struct.pack(">I", MAGIC) + tid
    return struct.pack(">BBH", 0, 2, xport) + bytes(x ^ y for x, y in zip(a.packed, key))


def parse_xor_address(v: bytes, tid: bytes) -> tuple[str, int]:
    fam, xport = v[1], struct.unpack(">H", v[2:4])[0]
    port = xport ^ (MAGIC >> 16)
    if fam == 1:
        return str(ipaddress.ip_address(struct.unpack(">I", v[4:8])[0] ^ MAGIC)), port
    key = struct.pack(">I", MAGIC) + tid
    return str(ipaddress.ip_address(bytes(x ^ y for x, y in zip(v[4:20], key)))), port


def build(mtype: int, tid: bytes, attrs: list[tuple[int, bytes]], key: bytes | None = None, fingerprint: bool = True) -> bytes:
    body = b"".join(_attr(t, v) for t, v in attrs)
    if key is not None:
        hdr = struct.pack(">HHI", mtype, len(body) + 24, MAGIC) + tid
        mac = hmac.new(key, hdr + body, hashlib.sha1).digest()
        body += _attr(MESSAGE_INTEGRITY, mac)
    if fingerprint:
        hdr = struct.pack(">HHI", mtype, len(body) + 8, MAGIC) + tid
        crc = (binascii.crc32(hdr + body) ^ 0x5354554E) & 0xFFFFFFFF
        body += _attr(FINGERPRINT, struct.pack(">I", crc))
    return struct.pack(">HHI", mtype, len(body), MAGIC) + tid + body


def parse(data: bytes) -> dict:
    if not is_stun(data):
        raise StunError("not a STUN message")
    mtype, length = struct.unpack(">HH", data[:4])
    tid = data[8:20]
    if 20 + length > len(data):
        raise StunError("short STUN message")
    attrs: dict[int, bytes] = {}
    order = []
    pos = 20
    integrity_at = None
    while pos + 4 <= 20 + length:
        t, ln = struct.unpack(">HH", data[pos:pos + 4])
        v = data[pos + 4:pos + 4 + ln]
        if t == MESSAGE_INTEGRITY:
            integrity_at = pos
        attrs.setdefault(t, v)
        order.append(t)
        pos += 4 + ln + (-ln % 4)
    return {"type": mtype, "tid": tid, "attrs": attrs, "raw": data[:20 + length], "integrity_at": integrity_at}


def check_integrity(msg: dict, key: bytes) -> bool:
    at = msg["integrity_at"]
    if at is None:
        return False
    raw = msg["raw"]
    hdr = struct.pack(">HH", msg["type"], at - 20 + 24) + raw[4:20]
    mac = hmac.new(key, hdr + raw[20:at], hashlib.sha1).digest()
    return hmac.compare_digest(mac, msg["attrs"][MESSAGE_INTEGRITY])


def new_tid() -> bytes:
    return os.urandom(12)


def priority(type_pref: int = 126, local_pref: int = 65535, component: int = 1) -> int:
    return (type_pref << 24) | (local_pref << 8) | (256 - component)
