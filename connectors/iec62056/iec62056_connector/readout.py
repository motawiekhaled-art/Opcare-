"""IEC 62056-21 (formerly IEC 61107) data readout, modes A and C, over an optical probe, a serial line or a
transparent TCP gateway. Opcare code.

Sign-on "/?[address]!", identification "/XXXZ<ident>", acknowledgement with option select "0" (data readout: the
programming option "1" is never sent), the data block between STX and ETX with its block check character, and the
data lines "C.D.E(value*unit)(value)...".
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field

from opcare_connector_sdk import ConnectorError

SOH, STX, ETX, ACK, NAK = 0x01, 0x02, 0x03, 0x06, 0x15
BAUD = {"0": 300, "1": 600, "2": 1200, "3": 2400, "4": 4800, "5": 9600, "6": 19200}
BAUD_CHAR = {v: k for k, v in BAUD.items()}
_LINE = re.compile(r"^([^()\s]+)((?:\([^()]*\))+)$")
_ADDR = re.compile(r"^[0-9A-Za-z ]{0,32}$")


def bcc(data: bytes) -> int:
    """XOR of every byte after STX, up to and including ETX."""
    x = 0
    for b in data:
        x ^= b
    return x


@dataclass
class Identification:
    manufacturer: str
    baud_char: str
    ident: str
    mode: str

    @property
    def max_baud(self) -> int:
        return BAUD.get(self.baud_char, 300)


@dataclass
class Readout:
    identification: Identification
    lines: list[tuple[str, list[tuple[str, str | None]]]] = field(default_factory=list)   # (code, [(value, unit)])

    def find(self, code: str):
        want = norm(code)
        for c, groups in self.lines:
            if norm(c) == want:
                return groups
        for c, groups in self.lines:                          # "1.8.0" also finds "1-0:1.8.0" and the reverse
            if short(c) == short(want):
                return groups
        return None


def norm(code: str) -> str:
    return code.strip().upper()


def short(code: str) -> str:
    """'1-0:1.8.0*255' -> '1.8.0' (group C.D.E without medium, channel and billing period 255)."""
    c = norm(code)
    c = c.split(":", 1)[1] if ":" in c else c
    return re.sub(r"\*255$", "", c)


def parse_identification(line: bytes) -> Identification:
    text = line.decode("ascii", "replace").strip()
    if not text.startswith("/") or len(text) < 5:
        raise ConnectorError("PROTOCOL_ERROR", f"not an IEC 62056-21 identification: {text[:40]!r}")
    z = text[4]
    mode = "C" if z in BAUD else "B" if z in "ABCDEFGHI" else "A"
    ident = text[5:]
    if ident.startswith("\\") and len(ident) >= 2:            # enhanced identification "\W" etc.
        ident = ident[2:]
    return Identification(text[1:4], z, ident, mode)


def parse_data(block: str) -> list[tuple[str, list[tuple[str, str | None]]]]:
    out = []
    pending = ""
    for raw in block.replace("\r", "").split("\n"):
        line = (pending + raw.strip()) if pending else raw.strip()
        if not line or line == "!":
            pending = ""
            continue
        if line.count("(") > line.count(")"):                  # a value continued on the next line
            pending = line
            continue
        pending = ""
        m = _LINE.match(line)
        if not m:
            continue
        groups = []
        for g in re.findall(r"\(([^()]*)\)", m.group(2)):
            value, _, unit = g.partition("*")
            groups.append((value.strip(), unit.strip() or None))
        out.append((m.group(1), groups))
    return out


def number(text: str):
    """'012345.678' -> 12345.678, '0003' -> 3; None when not a number."""
    t = text.strip()
    if re.fullmatch(r"[-+]?\d+", t):
        return int(t)
    if re.fullmatch(r"[-+]?\d*[.,]\d+", t):
        return float(t.replace(",", "."))
    return None


class Session:
    def __init__(self, stream, guard, *, address: str = "", mode: str = "C", max_baud: int = 19200, switch_baud: bool = True,
                 timeout_s: float = 10.0, readout_timeout_s: float = 120.0):
        if not _ADDR.match(address):
            raise ConnectorError("CFG_INVALID", "a device address has up to 32 letters, digits or spaces")
        self.stream, self.guard = stream, guard
        self.address, self.mode, self.max_baud, self.switch_baud = address, mode, max_baud, switch_baud
        self.timeout_s, self.readout_timeout_s = timeout_s, readout_timeout_s
        self.buf = b""
        self.stats = {"bytes": 0}

    async def _read_until(self, pred, timeout: float, what: str) -> bytes:
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while True:
            k = pred(self.buf)
            if k is not None:
                out, self.buf = self.buf[:k], self.buf[k:]
                return out
            left = end - loop.time()
            if left <= 0:
                raise ConnectorError("TIMEOUT", f"no {what} from the meter")
            try:
                data = await asyncio.wait_for(self.stream.read(4096), left)
            except asyncio.TimeoutError:
                raise ConnectorError("TIMEOUT", f"no {what} from the meter") from None
            if not data:
                raise ConnectorError("CONN_CLOSED", "the line closed")
            self.stats["bytes"] += len(data)
            self.buf += bytes(b & 0x7F for b in data)        # 7-bit characters (7E1 lines read as 8N1 keep the parity bit)

    async def read(self) -> Readout:
        await self.stream.drain_input()
        self.guard.check("SIGN_ON")
        await self.stream.write(f"/?{self.address}!\r\n".encode())
        line = await self._read_until(lambda b: (b.index(b"\n") + 1) if b"\n" in b and b"/" in b[:b.index(b"\n")] else None,
                                      self.timeout_s, "identification (check the optical probe, the address and 300 baud 7E1)")
        line = line[line.index(b"/"):]
        ident = parse_identification(line)
        if self.mode == "C" and ident.mode == "C":
            baud = min(ident.max_baud, self.max_baud)
            self.guard.check("READOUT")
            await self.stream.write(bytes([ACK]) + f"0{BAUD_CHAR[baud]}0\r\n".encode())     # option 0: data readout
            if self.switch_baud and baud != 300:
                await asyncio.sleep(0.25)
                self.stream.set_baud(baud)
        start = await self._read_until(lambda b: b.index(bytes([STX])) + 1 if bytes([STX]) in b else None,
                                       self.timeout_s, "data block")
        del start
        body = await self._read_until(lambda b: b.index(bytes([ETX])) + 2 if bytes([ETX]) in b and len(b) > b.index(bytes([ETX])) + 1 else None,
                                      self.readout_timeout_s, "end of the data block")
        data, check = body[:-1], body[-1]
        if bcc(data) != check:
            raise ConnectorError("PROTOCOL_ERROR", "block check character mismatch: noise on the line?")
        return Readout(ident, parse_data(data[:-1].decode("ascii", "replace")))
