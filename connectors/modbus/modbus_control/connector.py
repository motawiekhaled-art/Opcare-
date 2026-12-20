"""Modbus control: writes coils (FC5 one, FC15 several) and holding registers (FC6 one register, FC16 several) for
points listed in the control document; reads the point back after the write.

- Input registers and discrete inputs cannot be written: they are inputs by definition.
- A bit inside a holding register (encoding 'bit') is refused rather than read-modify-written, since another master
  could change the register between the read and the write.
- The value written is the engineering value turned back through the point's gain and offset; integers are rounded,
  and a value that does not fit the encoding is refused.
- Select-before-operate does not exist in Modbus: a point with mode 'sbo' is refused.
"""
from __future__ import annotations

import asyncio
import struct
import time

from opcare_connector_sdk import ConnectorError, Point, now_iso
from opcare_control import ControlGuard

from modbus_connector import ModbusConnector
from modbus_connector.decode import FMT, decode, width
from modbus_connector.protocol import DeviceTimeout, ModbusException, RtuLink, crc16, rtu_frame

RANGE = {"int16": (-32768, 32767), "uint16": (0, 65535), "int32": (-2**31, 2**31 - 1), "uint32": (0, 2**32 - 1),
         "int64": (-2**63, 2**63 - 1), "uint64": (0, 2**64 - 1)}
TYPE = "modbus"


def encode(address: dict, raw) -> list[int]:
    """Raw value -> registers in the point's word and byte order (the reverse of decode.to_bytes)."""
    enc = address["encoding"]
    if enc == "string":
        n = address.get("length", 1)
        b = str(raw).encode("latin-1")[: 2 * n].ljust(2 * n, b"\x00")
    else:
        if enc in RANGE:
            lo, hi = RANGE[enc]
            if not lo <= raw <= hi:
                raise ConnectorError("TYPE_MISMATCH", f"{raw} does not fit {enc}")
        b = struct.pack(FMT[enc], raw)
    bo, wo = address.get("byte_order", "big"), address.get("word_order", "big")
    regs = [(b[i] << 8 | b[i + 1]) if bo == "big" else (b[i + 1] << 8 | b[i]) for i in range(0, len(b), 2)]
    return list(reversed(regs)) if wo == "little" else regs


def write_pdu(table: str, start: int, data) -> tuple[int, bytes]:
    if table == "coil":
        if len(data) == 1:
            return 5, struct.pack(">BHH", 5, start, 0xFF00 if data[0] else 0)
        bits = bytearray((len(data) + 7) // 8)
        for i, v in enumerate(data):
            if v:
                bits[i // 8] |= 1 << (i % 8)
        return 15, struct.pack(">BHHB", 15, start, len(data), len(bits)) + bytes(bits)
    if table == "holding_register":
        if len(data) == 1:
            return 6, struct.pack(">BHH", 6, start, data[0])
        return 16, struct.pack(">BHHB", 16, start, len(data), 2 * len(data)) + struct.pack(f">{len(data)}H", *data)
    raise ConnectorError("OP_FORBIDDEN", f"a {table.replace('_', ' ')} cannot be written")


def check_echo(fc: int, req: bytes, resp: bytes) -> None:
    if resp and resp[0] == fc | 0x80:
        raise ModbusException(resp[1] if len(resp) > 1 else 0)
    if fc in (5, 6) and resp != req:
        raise ConnectorError("PROTOCOL_ERROR", f"FC{fc} answer is not the echo of the request")
    if fc in (15, 16) and resp != req[:5]:
        raise ConnectorError("PROTOCOL_ERROR", f"FC{fc} answer does not confirm the start and quantity")


class ModbusControlConnector(ModbusConnector):
    type = TYPE

    def _make_link(self, conn: dict, guard):
        cg = ControlGuard.for_protocol("modbus", on_block=guard.on_block)
        return super()._make_link(conn, cg)

    async def _send(self, unit: int, fc: int, pdu: bytes) -> bytes:
        link = self.link
        if not (link and link.connected):
            raise ConnectorError("CONN_CLOSED", "not connected to the device")
        link.guard.check(f"FC{fc}")                          # the lowest send layer checks every request (spec 12 rule 1)
        async with link.lock:
            try:
                if isinstance(link, RtuLink):
                    return await self._rtu_exchange(link, unit, pdu)
                return await link._exchange(unit, pdu, fc, 0, self.timeout_s)
            except (ConnectionError, asyncio.IncompleteReadError, OSError) as exc:
                await link.close()
                raise ConnectorError("CONN_CLOSED", f"link lost: {exc.__class__.__name__}") from exc
            finally:
                link.requests += 1

    async def _rtu_exchange(self, link: RtuLink, unit: int, pdu: bytes) -> bytes:
        link._discard_input()
        link.writer.write(rtu_frame(unit, pdu))
        await link.writer.drain()
        try:
            head = await asyncio.wait_for(link.reader.readexactly(2), self.timeout_s)
            rest = await asyncio.wait_for(link.reader.readexactly(3 if head[1] & 0x80 else 6), self.timeout_s)
        except asyncio.TimeoutError as exc:
            raise DeviceTimeout(f"unit {unit}: no response within {self.timeout_s * 1000:.0f} ms") from exc
        frame = head + rest
        if struct.unpack("<H", frame[-2:])[0] != crc16(frame[:-2]) or frame[0] != unit:
            raise DeviceTimeout(f"unit {unit}: bad answer")
        return frame[1:-2]

    async def write(self, point: Point, value, ctl: dict) -> dict:
        if ctl.get("mode") == "sbo":
            raise ConnectorError("OP_UNSUPPORTED", "Modbus has no select-before-operate; set the point's mode to direct")
        a = point.address
        units = {d["id"]: d["unit_id"] for d in self.config["connection"]["devices"]}
        unit, table, enc = units[point.device], a["table"], a["encoding"]
        if table in ("input_register", "discrete_input"):
            raise ConnectorError("OP_FORBIDDEN", f"{point.tag_id} is a {table.replace('_', ' ')}: inputs cannot be written")
        if table == "coil":
            data = [bool(value)]
        elif enc == "bit" or enc == "bool":
            raise ConnectorError("OP_UNSUPPORTED", f"{point.tag_id} is a bit inside a register: not written (another master could change the register)")
        elif enc == "string":
            data = encode(a, value)
        else:
            raw = (float(value) - point.offset) / (point.gain or 1.0)
            raw = int(round(raw)) if enc in RANGE else raw
            data = encode(a, raw)
        fc, pdu = write_pdu(table, a["address"], data)
        t0 = time.monotonic()
        try:
            check_echo(fc, pdu, await self._send(unit, fc, pdu))
        except ModbusException as exc:
            raise ConnectorError("PROTOCOL_ERROR", f"the device refused the write: {exc}") from exc
        except DeviceTimeout as exc:
            raise ConnectorError("TIMEOUT", str(exc)) from exc
        out = {"steps": [f"FC{fc}"], "latency_ms": round((time.monotonic() - t0) * 1000, 1), "readback": None}
        if ctl.get("readback", True):
            words = await self.link.read(unit, table, a["address"], width(a), self.timeout_s)
            v, _q, _f = point.convert(decode(a, words))
            out["readback"] = v
            out["steps"].append(f"FC{1 if table == 'coil' else 3}")
            out["read_at"] = now_iso()
        return out
