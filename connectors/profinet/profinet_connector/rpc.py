"""PROFINET context management over DCE/RPC (connectionless, UDP 34964): Read Implicit only, Opcare code.

Read Implicit (opnum 5) reads a record from a device without an application relationship (AR), so it never
disturbs the controller's own connection. Records read here: I&M0 (index 0xAFF0) and diagnosis
(0xF80C the whole device, 0xF00C one API, 0xC00C one slot, 0x800C one subslot). There is no builder for Connect, Write, Control,
Release or any other operation.
"""
from __future__ import annotations

import asyncio
import os
import struct
import uuid as uuidlib
from dataclasses import dataclass

PORT = 34964
OP_READ_IMPLICIT = 5
IF_IO_DEVICE = uuidlib.UUID("dea00001-6c97-11d1-8271-00a02442df7d")
IM0, DIAG_DEVICE, DIAG_API, DIAG_SLOT, DIAG_SUBSLOT = 0xAFF0, 0xF80C, 0xF00C, 0xC00C, 0x800C

ERROR_TYPES = {0x0001: "short circuit", 0x0002: "undervoltage", 0x0003: "overvoltage", 0x0004: "overload", 0x0005: "overtemperature",
               0x0006: "line break", 0x0007: "upper limit value exceeded", 0x0008: "lower limit value exceeded", 0x0009: "error",
               0x000A: "simulation active", 0x0010: "parameterization fault", 0x0011: "power supply fault", 0x0012: "fuse blown / open",
               0x0013: "communication fault", 0x0014: "ground fault", 0x0015: "reference point lost", 0x0016: "process event lost",
               0x0017: "threshold warning", 0x0018: "output disabled", 0x0019: "functional safety event", 0x001A: "external fault",
               0x001F: "temporary fault", 0x8000: "data transmission impossible", 0x8001: "remote mismatch",
               0x8002: "media redundancy mismatch", 0x8003: "sync mismatch", 0x8004: "isochronous mode mismatch",
               0x8005: "multicast CR mismatch", 0x8007: "fiber optic mismatch", 0x8008: "network component function mismatch",
               0x8009: "time mismatch"}
MAINTENANCE = {0: "fault", 1: "maintenance required", 2: "maintenance demanded", 3: "qualified"}
SPECIFIER = {0: "all disappear", 1: "appears", 2: "disappears", 3: "disappears, others remain"}


class RpcError(Exception):
    def __init__(self, message: str, status: bytes = b""):
        super().__init__(message)
        self.status = status


def object_uuid(vendor_id: int, device_id: int, instance: int = 1) -> uuidlib.UUID:
    """DEA00000-6C97-11D1-8271-{instance, device ID, vendor ID} (IEC 61158-6-10, PNIO object UUID)."""
    return uuidlib.UUID(bytes=bytes.fromhex("dea000006c9711d18271") + struct.pack(">HHH", instance, device_id, vendor_id))


def read_implicit(seq: int, activity: uuidlib.UUID, obj: uuidlib.UUID, api: int, slot: int, subslot: int, index: int,
                  max_len: int = 1400, rpc_seq: int = 0) -> bytes:
    """DCE/RPC request PDU (little-endian data representation) carrying IODReadReqHeader."""
    block = struct.pack(">HHBBH", 0x0009, 60, 1, 0, seq) + bytes(16) + struct.pack(">IHH2xHI", api, slot, subslot, index, max_len) \
        + bytes(16) + bytes(8)
    ndr = struct.pack("<IIIII", max_len + 64, len(block), max_len + 64, 0, len(block)) + block
    hdr = struct.pack("<BBBB3sB", 4, 0, 0x20, 0, b"\x10\x00\x00", 0) + obj.bytes_le + IF_IO_DEVICE.bytes_le + activity.bytes_le \
        + struct.pack("<IIIHHHHHBB", 0, 1, rpc_seq, OP_READ_IMPLICIT, 0xFFFF, 0xFFFF, len(ndr), 0, 0, 0)
    return hdr + ndr


@dataclass
class RpcReply:
    ptype: int
    activity: uuidlib.UUID
    seq: int
    body: bytes


def parse_rpc(data: bytes) -> RpcReply:
    if len(data) < 80 or data[0] != 4:
        raise RpcError("not a DCE/RPC (connectionless) PDU")
    le = data[4] & 0x10
    u = (lambda b: uuidlib.UUID(bytes_le=b)) if le else (lambda b: uuidlib.UUID(bytes=b))
    fmt = "<" if le else ">"
    seq = struct.unpack_from(fmt + "I", data, 64)[0]
    blen = struct.unpack_from(fmt + "H", data, 74)[0]
    return RpcReply(data[1], u(data[40:56]), seq, data[80:80 + blen])


def parse_read_response(body: bytes) -> tuple[int, bytes]:
    """NDR body of a Read Implicit response -> (index, record data). RpcError with the PNIO status if refused."""
    if len(body) < 20:
        raise RpcError("short response")
    status = body[:4]
    if status != b"\x00\x00\x00\x00":
        code, decode, code1, code2 = status
        what = {0xB0: "invalid index", 0xB2: "invalid slot / subslot", 0xB6: "access denied", 0xB8: "invalid range",
                0xBA: "access denied (resource busy)"}.get(code1, f"error 0x{code1:02x}")
        raise RpcError(f"record read refused: {what} (PNIO status {status.hex()})", status)
    blk = body[20:]
    if len(blk) < 64 or struct.unpack_from(">H", blk)[0] != 0x8009:
        raise RpcError("missing IODReadResHeader")
    index = struct.unpack_from(">H", blk, 34)[0]
    rlen = struct.unpack_from(">I", blk, 36)[0]
    return index, blk[64:64 + rlen]


# ---------------------------------------------------------------- records
def parse_im0(data: bytes) -> dict:
    if len(data) < 60 or struct.unpack_from(">H", data)[0] != 0x0020:
        raise RpcError("not an I&M0 record")
    d = data[6:]
    vendor = struct.unpack_from(">H", d)[0]
    order = d[2:22].decode("ascii", "replace").strip()
    serial = d[22:38].decode("ascii", "replace").strip()
    hw = struct.unpack_from(">H", d, 38)[0]
    sw = f"{chr(d[40]) if 32 < d[40] < 127 else 'V'}{d[41]}.{d[42]}.{d[43]}"
    rev_counter, profile, ptype = struct.unpack_from(">HHH", d, 44)
    return {"vendor_id": vendor, "order_id": order, "serial_number": serial, "hardware_revision": hw, "software_revision": sw,
            "revision_counter": rev_counter, "profile_id": profile, "profile_specific_type": ptype,
            "im_version": f"{d[50]}.{d[51]}", "im_supported": struct.unpack_from(">H", d, 52)[0]}


@dataclass
class Diagnosis:
    api: int
    slot: int
    subslot: int
    channel: int
    error_type: int
    maintenance: str
    specifier: str
    direction: int
    ext_error_type: int | None = None
    ext_value: int | None = None

    @property
    def key(self) -> tuple:
        return (self.api, self.slot, self.subslot, self.channel, self.error_type, self.ext_error_type)

    @property
    def text(self) -> str:
        where = f"slot {self.slot}.{self.subslot}" + ("" if self.channel == 0x8000 else f" channel {self.channel}")
        what = ERROR_TYPES.get(self.error_type, f"error type 0x{self.error_type:04x}" if self.error_type < 0x0100 or self.error_type >= 0x8000
                               else f"manufacturer error 0x{self.error_type:04x}")
        return f"{where}: {what}" + (f" (ext 0x{self.ext_error_type:04x})" if self.ext_error_type else "")


def parse_diagnosis(data: bytes) -> list[Diagnosis]:
    """DiagnosisData blocks (type 0x0010, version 1.0 without / 1.1 with API) -> channel diagnosis entries."""
    out, i = [], 0
    while i + 6 <= len(data):
        btype, blen, vh, vl = struct.unpack_from(">HHBB", data, i)
        end = i + 4 + blen
        if btype != 0x0010:
            i = end
            continue
        j = i + 6
        api = 0
        if vl >= 1:
            api = struct.unpack_from(">I", data, j)[0]
            j += 4
        slot, subslot, ch, props, usi = struct.unpack_from(">HHHHH", data, j)
        j += 10
        entry = {0x8000: 6, 0x8002: 12, 0x8003: 16}.get(usi)
        if entry is None:                                        # manufacturer data or maintenance only: one entry
            m = (props >> 9) & 3
            out.append(Diagnosis(api, slot, subslot, ch, usi, MAINTENANCE[m], SPECIFIER[(props >> 11) & 3], (props >> 13) & 7))
            i = end
            continue
        while j + entry <= end:
            ch2, props2, err = struct.unpack_from(">HHH", data, j)
            ext = struct.unpack_from(">HI", data, j + 6) if entry >= 12 else (None, None)
            out.append(Diagnosis(api, slot, subslot, ch2, err, MAINTENANCE[(props2 >> 9) & 3], SPECIFIER[(props2 >> 11) & 3],
                                 (props2 >> 13) & 7, ext[0], ext[1]))
            j += entry
        i = end
    return out                                                   # a diagnosis record holds the entries present now


class RpcClient:
    """One UDP socket; requests go to the device's IP address on port 34964."""

    def __init__(self, guard, port: int = PORT, timeout_s: float = 2.0, retries: int = 2):
        self.guard, self.port, self.timeout_s, self.retries = guard, port, timeout_s, retries
        self.transport = None
        self.waiters: dict[uuidlib.UUID, asyncio.Future] = {}
        self.seq = 0
        self.stats = {"reads": 0, "timeouts": 0, "refused": 0}

    async def open(self) -> None:
        loop = asyncio.get_running_loop()
        client = self

        class P(asyncio.DatagramProtocol):
            def datagram_received(self, data, addr):
                try:
                    r = parse_rpc(data)
                except RpcError:
                    return
                f = client.waiters.get(r.activity)
                if f and not f.done() and r.ptype in (2, 3, 9):  # response, fault, reject
                    f.set_result(r)
        self.transport, _ = await loop.create_datagram_endpoint(P, local_addr=("0.0.0.0", 0))

    def close(self) -> None:
        if self.transport:
            self.transport.close()
            self.transport = None

    async def read(self, ip: str, vendor_id: int, device_id: int, instance: int, index: int, slot: int = 0, subslot: int = 1,
                   api: int = 0) -> bytes:
        self.guard.check("RPC_READ_IMPLICIT")
        if self.transport is None:
            await self.open()
        activity = uuidlib.UUID(bytes=os.urandom(16))
        self.seq = (self.seq + 1) & 0xFFFF
        pdu = read_implicit(self.seq, activity, object_uuid(vendor_id, device_id, instance), api, slot, subslot, index)
        fut = asyncio.get_running_loop().create_future()
        self.waiters[activity] = fut
        try:
            for _ in range(self.retries + 1):
                self.transport.sendto(pdu, (ip, self.port))
                try:
                    r = await asyncio.wait_for(asyncio.shield(fut), self.timeout_s)
                    break
                except asyncio.TimeoutError:
                    continue
            else:
                self.stats["timeouts"] += 1
                raise RpcError(f"{ip}: no answer to Read Implicit (UDP {self.port})")
        finally:
            self.waiters.pop(activity, None)
        if r.ptype != 2:
            self.stats["refused"] += 1
            raise RpcError(f"{ip}: the device rejected the request ({'fault' if r.ptype == 3 else 'reject'})")
        self.stats["reads"] += 1
        try:
            got, data = parse_read_response(r.body)
        except RpcError:
            self.stats["refused"] += 1
            raise
        return data
