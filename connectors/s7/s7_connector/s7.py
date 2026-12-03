"""Siemens S7 communication (S7comm over ISO-on-TCP: RFC 1006 TPKT + ISO 8073 COTP class 0), Opcare code.

Read-only by construction: the only S7 functions built are Setup Communication (0xF0), Read Var (0x04) and the
user-data reads Read SZL (CPU functions) and List Blocks of Type (block functions). There is no builder for Write Var
(0x05), PLC control (start / stop / copy RAM to ROM), block upload / download / delete, clock setting or any
other function.

Works with S7-300 / S7-400 / ET 200 CPUs, S7-1200 / S7-1500 (PUT/GET access allowed, absolute addressing: blocks
without "optimized block access"), WinAC / S7-PLCSIM Advanced, LOGO! 0BA7 and later and S7-200 / S7-200 SMART
(through their TSAPs).
"""
from __future__ import annotations

import asyncio
import re
import struct
import time
from dataclasses import dataclass

from opcare_connector_sdk import ConnectorError
from opcare_connector_sdk.areas import AreaError, Range

PORT = 102
ROSCTR_JOB, ROSCTR_ACK, ROSCTR_ACK_DATA, ROSCTR_USERDATA = 1, 2, 3, 7
FUNC_SETUP, FUNC_READ = 0xF0, 0x04
AREAS = {"I": 0x81, "Q": 0x82, "M": 0x83, "DB": 0x84, "C": 0x1C, "T": 0x1D}
CONN_TYPES = {"pg": 0x01, "op": 0x02, "basic": 0x03}
RETURN_CODES = {0x01: ("HARDWARE", "hardware fault"), 0x03: ("ACCESS_DENIED", "access to the object not allowed"),
                0x05: ("OUT_OF_RANGE", "address out of range"), 0x06: ("NOT_SUPPORTED", "data type not supported"),
                0x07: ("TYPE_MISMATCH", "data type inconsistent"), 0x0A: ("NOT_FOUND", "object does not exist")}
HEADER_ERRORS = {(0x81, 0x04): "function not allowed in this context (S7-1200 / S7-1500: allow PUT/GET communication in the CPU's Protection & Security settings)",
                 (0x85, 0x00): "PDU too long for the CPU", (0x87, 0x04): "the CPU refused the request", (0x84, 0x04): "request not supported",
                 (0x83, 0x04): "configuration or access error (protection level)", (0xD6, 0x02): "PUT/GET access is not permitted"}
# type name -> (bytes, struct format or decoder name)
TYPES = {"BOOL": (1, "bit"), "BYTE": (1, ">B"), "USINT": (1, ">B"), "SINT": (1, ">b"), "CHAR": (1, "char"),
         "WORD": (2, ">H"), "UINT": (2, ">H"), "INT": (2, ">h"), "S5TIME": (2, "s5time"), "DATE": (2, "date"),
         "DWORD": (4, ">I"), "UDINT": (4, ">I"), "DINT": (4, ">i"), "REAL": (4, ">f"), "TIME": (4, ">i"), "TOD": (4, ">I"),
         "LWORD": (8, ">Q"), "ULINT": (8, ">Q"), "LINT": (8, ">q"), "LREAL": (8, ">d"), "STRING": (0, "string")}
CPU_MODES = {8: "RUN", 9: "RUN-R", 0x0A: "HOLD", 0x0D: "DEFECT", 6: "STARTUP", 7: "STARTUP", 0x0B: "STARTUP"}

ADDR_RE = re.compile(r"^\s*(?:(DB)(\d{1,5})\.DB([XBWD])(\d{1,5})(?:\.([0-7]))?"
                     r"|([IEQAM])([BWD]?)(\d{1,5})(?:\.([0-7]))?"
                     r"|([TCZ])(\d{1,5}))\s*$", re.I)


@dataclass(frozen=True)
class S7Address:
    area: str          # I Q M DB T C
    db: int            # DB number (0 otherwise)
    byte: int          # byte offset (element number for T and C)
    bit: int | None    # bit 0-7 for X addresses
    size: str          # X B W D (T / C: W)


def parse_address(text: str) -> S7Address:
    """'DB1.DBD4', 'DB10.DBX2.3', 'MW20', 'M0.1', 'IB3', 'I0.0', 'QD8', 'T5', 'C3' (German E / A / Z accepted)."""
    m = ADDR_RE.match(str(text or ""))
    if not m:
        raise AreaError("ADDR_INVALID", f"'{text}' is not an S7 address (e.g. DB1.DBD0, DB1.DBX2.3, MW10, M0.1, IW64, Q4.0, T5, C2)")
    g = m.groups()
    if g[0]:
        size, bit = g[2].upper(), g[4]
        if (size == "X") != (bit is not None):
            raise AreaError("ADDR_INVALID", f"'{text}': DBX needs a bit (DB1.DBX0.3); DBB / DBW / DBD take none")
        db = int(g[1])
        if db < 1:
            raise AreaError("ADDR_INVALID", f"'{text}': data blocks are numbered from 1")
        return S7Address("DB", db, int(g[3]), int(bit) if bit is not None else None, size)
    if g[5]:
        area = {"E": "I", "A": "Q"}.get(g[5].upper(), g[5].upper())
        size, bit = (g[6] or "").upper(), g[8]
        if not size and bit is None:
            raise AreaError("ADDR_INVALID", f"'{text}': give a bit (M0.1) or a size (MB, MW, MD)")
        if size and bit is not None:
            raise AreaError("ADDR_INVALID", f"'{text}': a byte, word or double word address takes no bit")
        return S7Address(area, 0, int(g[7]), int(bit) if bit is not None else None, size or "X")
    return S7Address("C" if g[9].upper() in "CZ" else "T", 0, int(g[10]), None, "W")


def default_type(a: S7Address) -> str:
    return {"X": "BOOL", "B": "BYTE", "W": "INT", "D": "DINT"}[a.size] if a.area not in ("T", "C") else ("S5TIME" if a.area == "T" else "WORD")


def check_type(a: S7Address, t: str, length: int | None) -> int:
    """Bytes the value takes; AreaError when the type does not fit the address."""
    if t not in TYPES:
        raise AreaError("ADDR_INVALID", f"S7 type {t} is not supported")
    if a.area in ("T", "C"):
        if t not in (("S5TIME", "WORD", "INT") if a.area == "T" else ("WORD", "INT", "UINT")):
            raise AreaError("ADDR_INVALID", f"a {'timer' if a.area == 'T' else 'counter'} is read as {'S5TIME' if a.area == 'T' else 'WORD (BCD count)'}")
        return 1
    if (a.size == "X") != (t == "BOOL"):
        raise AreaError("ADDR_INVALID", "a bit address (…X0.0 / M0.0) is BOOL, and BOOL needs a bit address")
    n = TYPES[t][0] if t != "STRING" else 2 + (length or 254)
    if a.size == "W" and n != 2 or a.size == "D" and n != 4:
        raise AreaError("ADDR_INVALID", f"{t} is {n} byte(s): use {'DBB / MB' if a.area == 'DB' or a.area == 'M' else 'B'} with a start byte, "
                                        f"or {'W' if n == 2 else 'D' if n == 4 else 'B'}")
    return n


def bcd(v: int) -> int:
    return sum(((v >> (4 * k)) & 0xF) * 10 ** k for k in range(4))


def decode(t: str, raw: bytes, bit: int | None = None):
    kind = TYPES[t][1]
    if kind == "bit":
        return bool(raw[0] >> bit & 1)
    if kind == "char":
        return raw[:1].decode("latin-1")
    if kind == "string":
        cur = raw[1]
        if raw[0] and cur > raw[0]:
            raise AreaError("TYPE_MISMATCH", "not an S7 STRING (current length above the maximum)")
        return raw[2:2 + cur].decode("latin-1")
    if kind == "s5time":
        w = struct.unpack(">H", raw[:2])[0]
        return round(bcd(w & 0x0FFF) * (0.01, 0.1, 1.0, 10.0)[(w >> 12) & 3], 2)
    if kind == "date":
        return (struct.unpack(">H", raw[:2])[0])                    # days since 1990-01-01
    return struct.unpack(kind, raw[:TYPES[t][0]])[0]


# ---------------------------------------------------------------- frames
def tpkt(payload: bytes) -> bytes:
    return struct.pack(">BBH", 3, 0, 4 + len(payload)) + payload


def cotp_cr(local_tsap: int, remote_tsap: int) -> bytes:
    params = bytes([0xC1, 2]) + struct.pack(">H", local_tsap) + bytes([0xC2, 2]) + struct.pack(">H", remote_tsap) + bytes([0xC0, 1, 0x0A])
    return tpkt(bytes([6 + len(params), 0xE0, 0, 0, 0, 1, 0]) + params)


def cotp_dt(payload: bytes) -> bytes:
    return tpkt(bytes([2, 0xF0, 0x80]) + payload)


def s7_job(ref: int, params: bytes, data: bytes = b"", rosctr: int = ROSCTR_JOB) -> bytes:
    return struct.pack(">BBHHHH", 0x32, rosctr, 0, ref, len(params), len(data)) + params + data


def setup_comm(ref: int, pdu: int = 960) -> bytes:
    return s7_job(ref, struct.pack(">BBHHH", FUNC_SETUP, 0, 1, 1, pdu))


def read_var(ref: int, items: list[tuple[int, int, int, int, int]]) -> bytes:
    """items: (area code, db, start byte (element for T / C), count, transport size)."""
    params = bytes([FUNC_READ, len(items)])
    for area, db, start, count, tsize in items:
        address = start if area in (0x1C, 0x1D) else start * 8
        params += bytes([0x12, 0x0A, 0x10, tsize]) + struct.pack(">HHB", count, db, area) + address.to_bytes(3, "big")
    return s7_job(ref, params)


def userdata(ref: int, group: int, sub: int, data: bytes, seq: int = 0, follow: bool = False) -> bytes:
    if follow:
        params = bytes([0, 1, 0x12, 8, 0x12, 0x40 | group, sub, seq, 0, 0, 0, 0])
        return s7_job(ref, params, bytes([0x0A, 0, 0, 0]), ROSCTR_USERDATA)
    params = bytes([0, 1, 0x12, 4, 0x11, 0x40 | group, sub, seq])
    return s7_job(ref, params, bytes([0xFF, 0x09]) + struct.pack(">H", len(data)) + data, ROSCTR_USERDATA)


@dataclass
class S7Pdu:
    rosctr: int
    ref: int
    params: bytes
    data: bytes
    error: tuple[int, int] = (0, 0)


def parse_pdu(p: bytes) -> S7Pdu:
    if len(p) < 10 or p[0] != 0x32:
        raise ConnectorError("PROTOCOL_ERROR", "not an S7 PDU")
    rosctr, ref, plen, dlen = p[1], struct.unpack_from(">H", p, 4)[0], *struct.unpack_from(">HH", p, 6)
    hl = 12 if rosctr in (ROSCTR_ACK, ROSCTR_ACK_DATA) else 10
    err = (p[10], p[11]) if hl == 12 else (0, 0)
    return S7Pdu(rosctr, ref, p[hl:hl + plen], p[hl + plen:hl + plen + dlen], err)


def parse_read_data(data: bytes, n: int) -> list:
    """Read Var reply data -> per item bytes, or AreaError."""
    out, i = [], 0
    for k in range(n):
        if i + 4 > len(data):
            raise ConnectorError("PROTOCOL_ERROR", "short Read Var reply")
        rc, tsize, ln = data[i], data[i + 1], struct.unpack_from(">H", data, i + 2)[0]
        i += 4
        if rc != 0xFF:
            flag, text = RETURN_CODES.get(rc, ("REFUSED", f"return code 0x{rc:02x}"))
            out.append(AreaError(flag, text))
            continue
        nbytes = (ln + 7) // 8 if tsize in (3, 4, 5) else ln
        out.append(data[i:i + nbytes])
        i += nbytes + (nbytes % 2 if k < n - 1 else 0)
    return out


def header_error_text(err: tuple[int, int]) -> str:
    return HEADER_ERRORS.get(err, f"S7 error class 0x{err[0]:02x} code 0x{err[1]:02x}")


# ---------------------------------------------------------------- SZL records
def parse_szl(data: bytes) -> tuple[int, int, list[bytes]]:
    """SZL reply data (after FF 09 len) -> (id, index, records)."""
    sid, idx, rlen, n = struct.unpack_from(">HHHH", data)
    body = data[8:]
    if rlen == 0 and n == 0 and len(body) >= 34:                 # some servers leave the header empty: 34-byte records
        rlen = 34
    if rlen == 0:
        return sid, idx, []
    count = n or len(body) // rlen
    return sid, idx, [body[k * rlen:(k + 1) * rlen] for k in range(count) if len(body) >= (k + 1) * rlen]


def text(b: bytes) -> str:
    return b.split(b"\x00", 1)[0].decode("latin-1", "replace").strip()


def identity_from(szl11: list[bytes], szl1c: list[bytes]) -> dict:
    info: dict = {}
    for r in szl11:
        idx = struct.unpack_from(">H", r)[0]
        if idx == 1 and "order_number" not in info:
            info["order_number"] = text(r[2:22])
        tail = r[22:]
        v = tail.find(b"V")
        if idx in (6, 7) and v >= 0 and len(tail) >= v + 4:
            info["firmware" if idx == 7 else "hardware"] = f"V{tail[v + 1]}.{tail[v + 2]}.{tail[v + 3]}"
    names = {1: "as_name", 2: "module_name", 3: "plant_id", 5: "serial_number", 7: "module_type"}
    positional = [1, 2, 3, 4, 5, 7, 8, 9, 10, 11]
    for k, r in enumerate(szl1c):
        idx = struct.unpack_from(">H", r)[0] or (positional[k] if k < len(positional) else 0)
        if idx in names and text(r[2:]):
            info[names[idx]] = text(r[2:])
    return info


# ---------------------------------------------------------------- client
class S7Client:
    """One TCP connection to one CPU; requests one at a time (the PDU reference matches replies)."""

    def __init__(self, guard, host: str, port: int = PORT, rack: int = 0, slot: int = 1, conn_type: str = "pg",
                 local_tsap: int | None = None, remote_tsap: int | None = None, timeout_s: float = 5.0, pdu: int = 960):
        self.guard, self.host, self.port, self.timeout_s, self.want_pdu = guard, host, port, timeout_s, pdu
        self.local_tsap = local_tsap if local_tsap is not None else 0x0100
        self.remote_tsap = remote_tsap if remote_tsap is not None else (CONN_TYPES[conn_type] << 8) | (rack * 0x20 + slot)
        self.reader = self.writer = None
        self.pdu = 240
        self.ref = 0
        self.lock = asyncio.Lock()
        self.last_ms: float | None = None
        self.stats = {"requests": 0, "items": 0, "bytes": 0, "errors": 0}

    @property
    def is_open(self) -> bool:
        return self.writer is not None

    async def open(self) -> None:
        try:
            self.reader, self.writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), self.timeout_s)
        except (OSError, asyncio.TimeoutError) as exc:
            raise ConnectorError("CONN_TIMEOUT" if isinstance(exc, asyncio.TimeoutError) else "CONN_REFUSED",
                                 f"{self.host}:{self.port}: {exc or 'no answer'}") from None
        try:
            self.guard.check("COTP_CONNECT")
            self.writer.write(cotp_cr(self.local_tsap, self.remote_tsap))
            tp = await self._tpkt()
            if len(tp) < 2 or tp[1] & 0xF0 != 0xD0:
                raise ConnectorError("CONN_REFUSED", f"{self.host}: the CPU refused the ISO connection (TSAP {self.remote_tsap:04X}: "
                                                     f"check rack and slot, or the connection type)")
            self.guard.check("SETUP_COMMUNICATION")
            r = await self._job(setup_comm(self._next(), self.want_pdu))
            if r.error != (0, 0) or len(r.params) < 8:
                raise ConnectorError("CONN_REFUSED", f"{self.host}: setup communication refused ({header_error_text(r.error)})")
            self.pdu = struct.unpack_from(">H", r.params, 6)[0]
        except Exception:
            await self.close()
            raise

    async def close(self) -> None:
        if self.writer:
            try:
                self.writer.close()
                await asyncio.wait_for(self.writer.wait_closed(), 2)
            except (OSError, asyncio.TimeoutError):
                pass
        self.reader = self.writer = None

    def _next(self) -> int:
        self.ref = self.ref % 0xFFFF + 1
        return self.ref

    async def _tpkt(self) -> bytes:
        try:
            head = await asyncio.wait_for(self.reader.readexactly(4), self.timeout_s)
            if head[0] != 3:
                raise ConnectorError("PROTOCOL_ERROR", "not a TPKT frame (is this an S7 CPU on port 102?)")
            return await asyncio.wait_for(self.reader.readexactly(struct.unpack_from(">H", head, 2)[0] - 4), self.timeout_s)
        except asyncio.TimeoutError:
            await self.close()
            raise ConnectorError("CONN_TIMEOUT", f"{self.host}: no answer within {self.timeout_s:g} s") from None
        except (OSError, asyncio.IncompleteReadError):
            await self.close()
            raise ConnectorError("CONN_CLOSED", f"{self.host}: connection closed") from None

    async def _job(self, pdu: bytes) -> S7Pdu:
        t0 = time.monotonic()
        self.writer.write(cotp_dt(pdu))
        ref = struct.unpack_from(">H", pdu, 4)[0]
        while True:
            tp = await self._tpkt()
            if len(tp) < 3 or tp[1] != 0xF0:
                continue                                          # not a data TPDU
            r = parse_pdu(tp[3:])
            if r.ref == ref:
                self.stats["requests"] += 1
                self.last_ms = round((time.monotonic() - t0) * 1000, 1)
                return r

    async def request(self, pdu: bytes) -> S7Pdu:
        if not self.is_open:
            await self.open()
        async with self.lock:
            return await self._job(pdu)

    # ---------------------------------------------------------------- Read Var
    def max_units(self, area) -> int:
        """Bytes (elements for T / C) one Read Var item can return within the negotiated PDU."""
        a = area[0] if isinstance(area, tuple) else area
        return max(1, (self.pdu - 18) // (2 if a in ("T", "C") else 1))

    async def read(self, ranges: list[Range]) -> list:
        """Ranges (area key, start, count) -> bytes or AreaError each; several ranges per Read Var when they fit."""
        self.guard.check("READ_VAR")
        out: list = [None] * len(ranges)
        batch: list[int] = []
        reply = 14

        async def flush():
            nonlocal batch, reply
            if not batch:
                return
            items = []
            for k in batch:
                area, db = ranges[k].area if isinstance(ranges[k].area, tuple) else (ranges[k].area, 0)
                code = AREAS[area]
                items.append((code, db, ranges[k].start, ranges[k].count, code if code in (0x1C, 0x1D) else 0x02))
            r = await self.request(read_var(self._next(), items))
            if r.error != (0, 0):
                err = AreaError("ACCESS_DENIED" if r.error[0] in (0x81, 0x83, 0xD6) else "REFUSED", header_error_text(r.error))
                for k in batch:
                    out[k] = err
            else:
                for k, res in zip(batch, parse_read_data(r.data, len(items))):
                    out[k] = res
                    if not isinstance(res, AreaError):
                        self.stats["bytes"] += len(res)
            self.stats["items"] += len(items)
            batch, reply = [], 14

        for k, rng in enumerate(ranges):
            area = rng.area[0] if isinstance(rng.area, tuple) else rng.area
            size = rng.count * (2 if area in ("T", "C") else 1)
            need = 4 + size + size % 2
            if batch and (len(batch) >= 20 or reply + need > self.pdu or 14 + 12 * (len(batch) + 1) > self.pdu):
                await flush()
            batch.append(k)
            reply += need
        await flush()
        return out

    # ---------------------------------------------------------------- user data
    async def _userdata(self, guard_name: str, group: int, sub: int, data: bytes) -> bytes:
        self.guard.check(guard_name)
        r = await self.request(userdata(self._next(), group, sub, data))
        out = b""
        for _ in range(64):
            if len(r.params) < 12 or len(r.data) < 4:
                raise AreaError("NOT_SUPPORTED", "the CPU gave no data")
            err = struct.unpack_from(">H", r.params, 10)[0]
            if err or r.data[0] != 0xFF:
                raise AreaError("NOT_SUPPORTED", f"refused (error 0x{err:04x}, return code 0x{r.data[0]:02x})")
            out += r.data[4:4 + struct.unpack_from(">H", r.data, 2)[0]]
            if r.params[9] == 0:                                  # last data unit
                return out
            r = await self.request(userdata(self._next(), group, sub, b"", seq=r.params[7], follow=True))
        return out

    async def read_szl(self, szl_id: int, index: int = 0) -> tuple[int, int, list[bytes]]:
        return parse_szl(await self._userdata("READ_SZL", 4, 0x01, struct.pack(">HH", szl_id, index)))

    async def list_dbs(self) -> list[int]:
        raw = await self._userdata("LIST_BLOCKS", 3, 0x02, b"\x30\x41")
        return sorted({struct.unpack_from(">H", raw, k)[0] for k in range(0, len(raw) - 3, 4)})

    async def cpu_state(self) -> str:
        _sid, _idx, recs = await self.read_szl(0x0424, 0)
        if not recs or len(recs[0]) < 4:
            raise AreaError("NOT_SUPPORTED", "no operating mode in SZL 0x0424")
        return CPU_MODES.get(recs[0][3] & 0x0F, "STOP")

    async def identity(self) -> dict:
        if not self.is_open:
            await self.open()
        info: dict = {"pdu_size": self.pdu, "tsap": f"{self.local_tsap:04X} → {self.remote_tsap:04X}"}
        for sid in (0x0011, 0x001C):
            try:
                _s, _i, recs = await self.read_szl(sid, 0)
                info.update(identity_from(recs if sid == 0x0011 else [], recs if sid == 0x001C else []))
            except AreaError:
                pass
        try:
            info["cpu_state"] = await self.cpu_state()
        except AreaError:
            pass
        return info
