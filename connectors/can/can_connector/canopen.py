"""CANopen (CiA 301) for the CAN connector, read-only: node states from heartbeats and boot-up messages,
emergency messages, PDO listening, and SDO upload (expedited and segmented) to read object-dictionary entries.

Nothing here sends NMT commands, SYNC, SDO download (write) or RPDOs: the only frames sent are SDO upload requests
(spec 12 rule 7), and only when a point or a browse needs one.
"""
from __future__ import annotations

import asyncio
import struct

from opcare_connector_sdk import ConnectorError
from opcare_connector_sdk.canbus import CanFrame

NMT, SYNC, EMCY, TPDO, SDO_TX, SDO_RX, HEARTBEAT = 0x000, 0x080, 0x080, (0x180, 0x280, 0x380, 0x480), 0x580, 0x600, 0x700
STATES = {0: "boot-up", 4: "stopped", 5: "operational", 0x7F: "pre-operational"}
TYPES = {"u8": ("<B", 1), "i8": ("<b", 1), "u16": ("<H", 2), "i16": ("<h", 2), "u32": ("<I", 4), "i32": ("<i", 4),
         "u64": ("<Q", 8), "i64": ("<q", 8), "f32": ("<f", 4), "f64": ("<d", 8)}
ABORTS = {0x05030000: "toggle bit not alternated", 0x05040000: "SDO protocol timed out", 0x05040001: "command specifier not valid",
          0x06010000: "unsupported access to an object", 0x06010001: "attempt to read a write-only object",
          0x06020000: "object does not exist in the object dictionary", 0x06040041: "object cannot be mapped to the PDO",
          0x06060000: "access failed due to a hardware error", 0x06070010: "data type does not match",
          0x06090011: "sub-index does not exist", 0x08000000: "general error", 0x08000020: "data cannot be transferred or stored",
          0x08000021: "data cannot be transferred because of local control", 0x08000022: "data cannot be transferred in the present device state"}
STANDARD_OBJECTS = [(0x1000, 0, "u32", "Device type"), (0x1001, 0, "u8", "Error register"), (0x1008, 0, "string", "Manufacturer device name"),
                    (0x1009, 0, "string", "Manufacturer hardware version"), (0x100A, 0, "string", "Manufacturer software version"),
                    (0x1018, 1, "u32", "Identity: vendor ID"), (0x1018, 2, "u32", "Identity: product code"),
                    (0x1018, 3, "u32", "Identity: revision number"), (0x1018, 4, "u32", "Identity: serial number")]
EMCY_CLASSES = {0x00: "error reset or no error", 0x10: "generic error", 0x20: "current", 0x30: "voltage", 0x40: "temperature",
                0x50: "device hardware", 0x60: "device software", 0x70: "additional modules", 0x80: "monitoring / communication",
                0x90: "external error", 0xF0: "additional functions", 0xFF: "device specific"}


def classify(can_id: int) -> tuple[str, int] | None:
    """An 11-bit identifier -> (function, node id), for the pre-defined connection set."""
    fn, node = can_id & 0x780, can_id & 0x7F
    if can_id == NMT:
        return "nmt", 0
    if can_id == SYNC:
        return "sync", 0
    if node == 0:
        return None
    return {0x080: ("emcy", node), 0x180: ("tpdo1", node), 0x280: ("tpdo2", node), 0x380: ("tpdo3", node), 0x480: ("tpdo4", node),
            0x580: ("sdo_tx", node), 0x600: ("sdo_rx", node), 0x700: ("heartbeat", node),
            0x200: ("rpdo1", node), 0x300: ("rpdo2", node), 0x400: ("rpdo3", node), 0x500: ("rpdo4", node)}.get(fn)


def decode_value(raw: bytes, kind: str):
    if kind == "string":
        return raw.split(b"\x00", 1)[0].decode("latin-1").strip()
    if kind == "bytes":
        return raw.hex()
    fmt, n = TYPES[kind]
    if len(raw) < n:
        raise ConnectorError("TYPE_MISMATCH", f"{len(raw)} byte(s) received for a {kind}")
    return struct.unpack(fmt, raw[:n])[0]


def emcy_text(data: bytes) -> tuple[int, int, str]:
    code = data[0] | data[1] << 8 if len(data) >= 2 else 0
    reg = data[2] if len(data) >= 3 else 0
    return code, reg, f"EMCY 0x{code:04X} ({EMCY_CLASSES.get(code >> 8, EMCY_CLASSES.get((code >> 8) & 0xF0, 'reserved'))}), error register 0x{reg:02X}"


class SdoClient:
    """SDO upload over a bus shared with the connector's receive loop: answers arrive through deliver()."""

    def __init__(self, bus, guard, timeout_s: float = 1.0):
        self.bus, self.guard, self.timeout = bus, guard, timeout_s
        self.waiting: dict[int, asyncio.Queue] = {}
        self.locks: dict[int, asyncio.Lock] = {}
        self.stats = {"uploads": 0, "aborts": 0, "timeouts": 0}

    def deliver(self, f: CanFrame) -> bool:
        """Called by the receive loop for every frame; True if it was an SDO answer we wait for."""
        if f.extended or (f.can_id & 0x780) != SDO_TX:
            return False
        q = self.waiting.get(f.can_id & 0x7F)
        if q is None:
            return False
        q.put_nowait(f.data)
        return True

    async def _exchange(self, node: int, req: bytes) -> bytes:
        q = self.waiting[node]
        while not q.empty():
            q.get_nowait()
        await self.bus.send(CanFrame(SDO_RX + node, req.ljust(8, b"\x00"), False))
        try:
            return await asyncio.wait_for(q.get(), self.timeout)
        except asyncio.TimeoutError:
            self.stats["timeouts"] += 1
            raise ConnectorError("TIMEOUT", f"node {node}: no SDO answer within {int(self.timeout * 1000)} ms") from None

    async def upload(self, node: int, index: int, sub: int) -> bytes:
        """Read one object-dictionary entry. Raises ConnectorError POINT_NOT_FOUND / OP_FORBIDDEN / PROTOCOL_ERROR / TIMEOUT."""
        lock = self.locks.setdefault(node, asyncio.Lock())
        async with lock:
            self.waiting[node] = asyncio.Queue()
            try:
                self.guard.check("SDO_UPLOAD")
                ans = await self._exchange(node, struct.pack("<BHB", 0x40, index, sub))
                self._check_abort(ans, node, index, sub)
                if ans[0] >> 5 != 2 or (ans[1] | ans[2] << 8) != index or ans[3] != sub:
                    raise ConnectorError("PROTOCOL_ERROR", f"node {node}: unexpected SDO answer {ans.hex()}")
                self.stats["uploads"] += 1
                if ans[0] & 0x02:                                         # expedited
                    n = 4 - ((ans[0] >> 2) & 3) if ans[0] & 0x01 else 4
                    return bytes(ans[4:4 + n])
                size = struct.unpack("<I", ans[4:8])[0] if ans[0] & 0x01 else None
                out, toggle = b"", 0
                for _ in range(1024):                                     # segmented upload, at most 7 KiB
                    self.guard.check("SDO_UPLOAD")
                    seg = await self._exchange(node, bytes([0x60 | toggle << 4]))
                    self._check_abort(seg, node, index, sub)
                    if seg[0] >> 5 != 0 or (seg[0] >> 4) & 1 != toggle:
                        raise ConnectorError("PROTOCOL_ERROR", f"node {node}: SDO segment out of order")
                    out += seg[1:8 - ((seg[0] >> 1) & 7)]
                    if seg[0] & 1:
                        return out[:size] if size is not None else out
                    toggle ^= 1
                raise ConnectorError("PROTOCOL_ERROR", f"node {node}: SDO upload too long")
            finally:
                self.waiting.pop(node, None)

    def _check_abort(self, ans: bytes, node: int, index: int, sub: int) -> None:
        if ans[0] == 0x80:
            self.stats["aborts"] += 1
            code = struct.unpack("<I", ans[4:8])[0]
            text = ABORTS.get(code, "abort")
            what = f"node {node} 0x{index:04X}:{sub}: SDO abort 0x{code:08X} {text}"
            if code in (0x06020000, 0x06090011):
                raise ConnectorError("POINT_NOT_FOUND", what)
            if code in (0x06010000, 0x06010001):
                raise ConnectorError("OP_FORBIDDEN", what)
            raise ConnectorError("PROTOCOL_ERROR", what)
