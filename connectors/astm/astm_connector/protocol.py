"""ASTM E1381 low-level link (CLSI LIS1-A) as receiver, and ASTM E1394 / CLSI LIS2-A2 records (Opcare code).

Receiver state machine: the analyzer bids with ENQ; we answer ACK; each frame
    STX FN text (ETB | ETX) C1 C2 CR LF
is checked (frame number 1..7,0 in sequence; checksum = sum of the bytes from FN through ETB/ETX, modulo 256,
two upper-case hex digits) and answered ACK, or NAK to have it sent again; EOT ends the transmission. ETB frames
continue a record that is longer than one frame. The receiver never bids (never sends ENQ) and never sends data.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

ENQ, ACK, NAK, EOT, STX, ETX, ETB, CR, LF = b"\x05", b"\x06", b"\x15", b"\x04", b"\x02", b"\x03", b"\x17", b"\r", b"\n"
FRAME_TIMEOUT_S = 30.0                       # E1381 8.5.1: receiver waits at most 30 s for the next frame


class AstmError(ValueError):
    pass


def checksum(body: bytes) -> bytes:
    """body = FN + text + ETB/ETX."""
    return f"{sum(body) % 256:02X}".encode()


def frame(fn: int, text: bytes, last: bool) -> bytes:
    body = str(fn % 8).encode() + text + (ETX if last else ETB)
    return STX + body + checksum(body) + CR + LF


class Link:
    """One receiver session over a byte stream. on_message(text) gets each complete transmission (records
    joined with CR). send(bytes) writes the ACK / NAK replies (passed through the read-only guard)."""

    def __init__(self, read, send, on_message, stats: dict, max_bytes: int = 4 * 1024 * 1024):
        self.read, self.send, self.on_message, self.stats, self.max_bytes = read, send, on_message, stats, max_bytes

    async def run(self) -> None:
        while True:
            b = await self.read(1)
            if not b:
                return
            if b == ENQ:
                await self.send(ACK)
                await self._transmission()
            elif b == EOT:
                continue                                     # stray EOT in idle: ignore
            # anything else in idle (noise, a NAK from a confused sender): ignored, as E1381 8.2 asks

    async def _transmission(self) -> None:
        expect, records, partial = 1, [], b""
        while True:
            try:
                b = await asyncio.wait_for(self.read(1), FRAME_TIMEOUT_S)
            except asyncio.TimeoutError:
                self.stats["timeouts"] = self.stats.get("timeouts", 0) + 1
                return                                       # back to idle; what arrived is discarded
            if not b:
                return
            if b == EOT:
                if partial:
                    records.append(partial)
                if records:
                    self.on_message(b"\r".join(r.rstrip(b"\r") for r in records))
                return
            if b == ENQ:                                     # a new bid without EOT: start again
                await self.send(ACK)
                expect, records, partial = 1, [], b""
                continue
            if b != STX:
                continue
            body = bytearray()
            while True:
                try:
                    c = await asyncio.wait_for(self.read(1), FRAME_TIMEOUT_S)
                except asyncio.TimeoutError:
                    return
                if not c:
                    return
                body += c
                if c in (ETX, ETB) or len(body) > 64 * 1024:
                    break
            try:
                tail = await asyncio.wait_for(self._read_exact(4), FRAME_TIMEOUT_S)       # C1 C2 CR LF
            except asyncio.TimeoutError:
                return
            ok = len(tail) == 4 and tail[:2].upper() == checksum(bytes(body)) and body[:1].isdigit()
            fn = int(body[:1]) if body[:1].isdigit() else -1
            if ok and fn == (expect - 1) % 8 and expect != 1:      # the previous frame again (our ACK was lost)
                await self.send(ACK)
                self.stats["repeated_frames"] = self.stats.get("repeated_frames", 0) + 1
                continue
            if not ok or fn != expect % 8:
                self.stats["nak"] = self.stats.get("nak", 0) + 1
                await self.send(NAK)
                continue
            await self.send(ACK)
            self.stats["frames"] = self.stats.get("frames", 0) + 1
            expect += 1
            text = bytes(body[1:-1])
            partial += text
            if len(partial) > self.max_bytes:
                raise AstmError("record larger than the limit")
            if body[-1:] == ETX:                              # end of a frame: complete records end with CR
                records.append(partial)
                partial = b""

    async def _read_exact(self, n: int) -> bytes:
        out = b""
        while len(out) < n:
            c = await self.read(n - len(out))
            if not c:
                break
            out += c
        return out


# ===================================================================== E1394 / LIS2-A2 records
@dataclass
class Delims:
    field: str = "|"
    repeat: str = "\\"
    component: str = "^"
    escape: str = "&"


@dataclass
class Record:
    type: str
    fields: list[str]
    d: Delims

    def raw(self, n: int) -> str:
        """Field n as numbered by the standard (n = 1 is the record type)."""
        return self.fields[n - 1] if n - 1 < len(self.fields) else ""

    def comp(self, n: int, c: int = 1, rep: int = 0) -> str:
        reps = self.raw(n).split(self.d.repeat) if self.type != "H" or n > 2 else [self.raw(n)]
        if rep >= len(reps):
            return ""
        parts = reps[rep].split(self.d.component)
        return unescape(parts[c - 1], self.d).strip() if c - 1 < len(parts) else ""

    def components(self, n: int) -> list[str]:
        return [unescape(x, self.d).strip() for x in self.raw(n).split(self.d.repeat)[0].split(self.d.component)]


def unescape(s: str, d: Delims) -> str:
    if d.escape not in s:
        return s
    e = re.escape(d.escape)
    table = {"F": d.field, "S": d.component, "R": d.repeat, "E": d.escape}
    return re.sub(e + r"([FSRE])" + e, lambda m: table[m.group(1)], s)


@dataclass
class Message:
    records: list[Record]
    d: Delims
    extra: dict = field(default_factory=dict)

    def header(self) -> Record | None:
        return next((r for r in self.records if r.type == "H"), None)


def parse(text: str) -> Message:
    lines = [ln for ln in re.split(r"\r\n|\r|\n", text) if ln.strip()]
    if not lines:
        raise AstmError("empty message")
    first = lines[0].lstrip()
    # frame-free streams can carry a frame number before the record type ("1H|\^&")
    if len(first) > 1 and first[0].isdigit() and first[1] == "H":
        lines = [ln[1:] if ln[:1].isdigit() else ln for ln in lines]
        first = lines[0]
    if not first.startswith("H") or len(first) < 5:
        raise AstmError("a message must start with a header (H) record")
    d = Delims(first[1], first[2], first[3], first[4])
    recs = []
    for ln in lines:
        ln = ln.lstrip()
        if ln[:1].isdigit() and len(ln) > 1 and ln[1].isalpha():
            ln = ln[1:]
        t = ln[:1].upper()
        if not t.isalpha():
            continue
        if t == "H":
            parts = ln.split(d.field)
            fields = ["H", ln[2:5]] + parts[2:]               # H-2 is the delimiter definition itself
        else:
            fields = ln.split(d.field)
        recs.append(Record(t, fields, d))
    return Message(recs, d)


_TS = re.compile(r"^(\d{4})(\d{2})(\d{2})(\d{2})?(\d{2})?(\d{2})?$")


def parse_ts(value: str, tz=timezone.utc) -> str | None:
    m = _TS.match((value or "").strip())
    if not m:
        return None
    y, mo, d, hh, mi, ss = m.groups()
    try:
        dt = datetime(int(y), int(mo), int(d), int(hh or 0), int(mi or 0), int(ss or 0), tzinfo=tz)
    except ValueError:
        return None
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
