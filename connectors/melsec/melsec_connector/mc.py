"""Mitsubishi MELSEC communication protocol (MC protocol), 3E frame, binary code, over TCP or UDP — Opcare code.

Read-only by construction: the only commands built are Batch Read in word units (0x0401, subcommand 0x0000) and
Read CPU Model Name (0x0101). There is no builder for batch / random write (0x1401, 0x1402), remote RUN / STOP /
PAUSE / RESET (0x1001–0x1006), remote password unlock, memory or file commands.

Works with the built-in Ethernet ports and Ethernet modules of the Q, L, iQ-R and iQ-F (FX5) series in
Q-compatible device addressing (3-byte device numbers), the usual setting for "MC protocol" connections.
"""
from __future__ import annotations

import asyncio
import re
import struct
import time
from dataclasses import dataclass

from opcare_connector_sdk import ConnectorError
from opcare_connector_sdk.areas import AreaError, Range

CMD_BATCH_READ, CMD_CPU_MODEL = 0x0401, 0x0101
MAX_WORDS = 960
# device -> (binary code, number base, bit device)
DEVICES = {"SM": (0x91, 10, True), "SD": (0xA9, 10, False), "X": (0x9C, 16, True), "Y": (0x9D, 16, True), "M": (0x90, 10, True),
           "L": (0x92, 10, True), "F": (0x93, 10, True), "V": (0x94, 10, True), "B": (0xA0, 16, True), "D": (0xA8, 10, False),
           "W": (0xB4, 16, False), "TS": (0xC1, 10, True), "TC": (0xC0, 10, True), "TN": (0xC2, 10, False), "STS": (0xC7, 10, True),
           "STC": (0xC6, 10, True), "STN": (0xC8, 10, False), "CS": (0xC4, 10, True), "CC": (0xC3, 10, True), "CN": (0xC5, 10, False),
           "SB": (0xA1, 16, True), "SW": (0xB5, 16, False), "DX": (0xA2, 16, True), "DY": (0xA3, 16, True),
           "R": (0xAF, 10, False), "ZR": (0xB0, 16, False), "Z": (0xCC, 10, False)}
NAMES = {"SM": "special relays", "SD": "special registers", "X": "inputs", "Y": "outputs", "M": "internal relays", "L": "latch relays",
         "F": "annunciators", "V": "edge relays", "B": "link relays", "D": "data registers", "W": "link registers", "TS": "timer contacts",
         "TC": "timer coils", "TN": "timer current values", "STS": "retentive timer contacts", "STC": "retentive timer coils",
         "STN": "retentive timer current values", "CS": "counter contacts", "CC": "counter coils", "CN": "counter current values",
         "SB": "link special relays", "SW": "link special registers", "DX": "direct inputs", "DY": "direct outputs", "R": "file registers",
         "ZR": "file registers (serial)", "Z": "index registers"}
# type -> words
TYPES = {"BOOL": 1, "WORD": 1, "INT": 1, "UINT": 1, "BCD": 1, "DINT": 2, "UDINT": 2, "REAL": 2, "LREAL": 4, "STRING": 0}
END_CODES = {0xC050: ("NOT_SUPPORTED", "ASCII data received in binary mode"), 0xC051: ("OUT_OF_RANGE", "too many points"),
             0xC054: ("OUT_OF_RANGE", "too many points"), 0xC056: ("OUT_OF_RANGE", "read beyond the device range"),
             0xC058: ("REFUSED", "request length does not match"), 0xC059: ("NOT_SUPPORTED", "command or subcommand not supported"),
             0xC05B: ("NOT_SUPPORTED", "the CPU cannot access this device"), 0xC05C: ("REFUSED", "wrong request content"),
             0xC05F: ("NOT_SUPPORTED", "request not possible for this CPU"), 0xC061: ("REFUSED", "request data length wrong"),
             0x4030: ("NOT_FOUND", "device does not exist in this CPU"), 0x4031: ("OUT_OF_RANGE", "device number beyond the CPU's configured range"),
             0xC200: ("ACCESS_DENIED", "remote password locked"), 0xC201: ("ACCESS_DENIED", "remote password locked"),
             0xC204: ("ACCESS_DENIED", "remote password locked by another device")}
ADDR_RE = re.compile(r"^\s*(STS|STC|STN|SM|SD|SB|SW|TS|TC|TN|CS|CC|CN|DX|DY|ZR|X|Y|M|L|F|V|B|D|W|R|Z)([0-9A-F]{1,7})(?:\.([0-9A-F]))?\s*$", re.I)


@dataclass(frozen=True)
class McAddress:
    device: str
    number: int
    bit: int | None


def parse_address(text: str) -> McAddress:
    """'D100', 'D100.F' (bit of a word), 'M10', 'X1F', 'W1A0', 'ZR20000', 'TN5', 'CN3', 'SD203'."""
    m = ADDR_RE.match(str(text or "").upper())
    if not m:
        raise AreaError("ADDR_INVALID", f"'{text}' is not a MELSEC device (e.g. D100, D100.3, M10, X1F, W10, ZR0, TN5, CN3, SD203)")
    dev, num, bit = m.group(1).upper(), m.group(2), m.group(3)
    code, base, is_bit = DEVICES[dev]
    try:
        n = int(num, base)
    except ValueError:
        raise AreaError("ADDR_INVALID", f"'{text}': {dev} numbers are {'hexadecimal' if base == 16 else 'decimal'}") from None
    if bit is not None and is_bit:
        raise AreaError("ADDR_INVALID", f"'{text}': {dev} is a bit device; a '.bit' is only for word devices (D100.3)")
    if n > 0xFFFFFF:
        raise AreaError("ADDR_INVALID", f"'{text}': device number too large")
    return McAddress(dev, n, int(bit, 16) if bit is not None else None)


def words_for(a: McAddress, t: str, length: int | None) -> int:
    if t not in TYPES:
        raise AreaError("ADDR_INVALID", f"MELSEC type {t} is not supported")
    is_bit = DEVICES[a.device][2]
    if is_bit and t != "BOOL":
        raise AreaError("ADDR_INVALID", f"{a.device} is a bit device: use type BOOL (read words from D, W, R …)")
    if not is_bit and t == "BOOL" and a.bit is None:
        raise AreaError("ADDR_INVALID", f"BOOL on a word device needs a bit, e.g. {a.device}{a.number}.0")
    if a.bit is not None and t != "BOOL":
        raise AreaError("ADDR_INVALID", "an address with '.bit' is BOOL")
    return (((length or 32) + 1) // 2) if t == "STRING" else TYPES[t]


def decode(t: str, raw: bytes, bit: int | None):
    if t == "BOOL":
        return bool(raw[0]) if bit is None else bool(struct.unpack("<H", raw[:2])[0] >> bit & 1)
    if t == "STRING":
        return raw.split(b"\x00", 1)[0].decode("ascii", "replace").rstrip()
    if t == "BCD":
        w = struct.unpack("<H", raw[:2])[0]
        if any(((w >> s) & 0xF) > 9 for s in (0, 4, 8, 12)):
            raise AreaError("TYPE_MISMATCH", "not a BCD value")
        return sum(((w >> (4 * k)) & 0xF) * 10 ** k for k in range(4))
    fmt = {"WORD": "<H", "UINT": "<H", "INT": "<h", "DINT": "<i", "UDINT": "<I", "REAL": "<f", "LREAL": "<d"}[t]
    return struct.unpack(fmt, raw[:struct.calcsize(fmt)])[0]


# ---------------------------------------------------------------- frames
def frame(network: int, station: int, module_io: int, module_station: int, timer: int, command: int, sub: int, data: bytes = b"") -> bytes:
    body = struct.pack("<HHH", timer, command, sub) + data
    return struct.pack("<HBBHBH", 0x0050, network, station, module_io, module_station, len(body)) + body


def batch_read(head: int, code: int, words: int) -> bytes:
    return head.to_bytes(3, "little") + bytes([code]) + struct.pack("<H", words)


def parse_response(data: bytes) -> tuple[int, bytes]:
    """3E binary response -> (end code, data)."""
    if len(data) < 11 or data[:2] != b"\xd0\x00":
        raise ConnectorError("PROTOCOL_ERROR", "not an MC protocol 3E binary response (check the port is set to binary code, MC protocol)")
    ln = struct.unpack_from("<H", data, 7)[0]
    end = struct.unpack_from("<H", data, 9)[0]
    return end, data[11:9 + ln]


def end_error(code: int) -> AreaError:
    flag, text = END_CODES.get(code, ("REFUSED", "the CPU refused the request"))
    return AreaError(flag, f"{text} (end code 0x{code:04X})")


class McClient:
    """One TCP connection (or UDP socket) to one CPU or Ethernet module; one request at a time."""

    def __init__(self, guard, host: str, port: int, transport: str = "tcp", network: int = 0, station: int = 0xFF,
                 module_io: int = 0x03FF, module_station: int = 0, timer: int = 4, timeout_s: float = 3.0):
        self.guard, self.host, self.port, self.transport, self.timeout_s = guard, host, port, transport, timeout_s
        self.route = (network, station, module_io, module_station, timer)
        self.reader = self.writer = None
        self.udp = None
        self.queue: asyncio.Queue | None = None
        self.lock = asyncio.Lock()
        self.last_ms: float | None = None
        self.stats = {"requests": 0, "words": 0, "errors": 0}

    @property
    def is_open(self) -> bool:
        return self.writer is not None or self.udp is not None

    async def open(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            if self.transport == "udp":
                q = self.queue = asyncio.Queue()

                class P(asyncio.DatagramProtocol):
                    def datagram_received(self, data, addr):
                        q.put_nowait(data)
                self.udp, _ = await loop.create_datagram_endpoint(P, remote_addr=(self.host, self.port))
            else:
                self.reader, self.writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), self.timeout_s)
        except (OSError, asyncio.TimeoutError) as exc:
            raise ConnectorError("CONN_TIMEOUT" if isinstance(exc, asyncio.TimeoutError) else "CONN_REFUSED",
                                 f"{self.host}:{self.port}: {exc or 'no answer'} (is an MC protocol port open on the CPU / Ethernet module?)") from None

    async def close(self) -> None:
        if self.writer:
            try:
                self.writer.close()
                await asyncio.wait_for(self.writer.wait_closed(), 2)
            except (OSError, asyncio.TimeoutError):
                pass
        if self.udp:
            self.udp.close()
        self.reader = self.writer = self.udp = None

    async def _exchange(self, req: bytes) -> bytes:
        t0 = time.monotonic()
        try:
            if self.udp:
                while not self.queue.empty():
                    self.queue.get_nowait()
                self.udp.sendto(req)
                resp = await asyncio.wait_for(self.queue.get(), self.timeout_s)
            else:
                self.writer.write(req)
                head = await asyncio.wait_for(self.reader.readexactly(9), self.timeout_s)
                resp = head + await asyncio.wait_for(self.reader.readexactly(struct.unpack_from("<H", head, 7)[0]), self.timeout_s)
        except asyncio.TimeoutError:
            await self.close()
            raise ConnectorError("CONN_TIMEOUT", f"{self.host}: no answer within {self.timeout_s:g} s") from None
        except (OSError, asyncio.IncompleteReadError):
            await self.close()
            raise ConnectorError("CONN_CLOSED", f"{self.host}: connection closed") from None
        self.stats["requests"] += 1
        self.last_ms = round((time.monotonic() - t0) * 1000, 1)
        return resp

    async def command(self, guard_name: str, command: int, sub: int, data: bytes = b"") -> tuple[int, bytes]:
        self.guard.check(guard_name)
        if not self.is_open:
            await self.open()
        async with self.lock:
            return parse_response(await self._exchange(frame(*self.route[:4], self.route[4], command, sub, data)))

    def max_units(self, area) -> int:
        return MAX_WORDS * 16 if DEVICES[area][2] else MAX_WORDS

    async def read(self, ranges: list[Range]) -> list:
        """Ranges of one device each -> bytes (word devices: 2 per word; bit devices: 1 per point) or AreaError."""
        out = []
        for rng in ranges:
            code, _base, is_bit = DEVICES[rng.area]
            if is_bit:
                head = rng.start - rng.start % 16                 # word units of a bit device: 16 points per word
                words = (rng.start + rng.count - head + 15) // 16
            else:
                head, words = rng.start, rng.count
            end, data = await self.command("BATCH_READ", CMD_BATCH_READ, 0x0000, batch_read(head, code, words))
            if end:
                self.stats["errors"] += 1
                out.append(end_error(end))
                continue
            self.stats["words"] += words
            if is_bit:
                bits = bytes((data[k // 8] >> (k % 8)) & 1 for k in range(len(data) * 8))
                out.append(bits[rng.start - head:rng.start - head + rng.count])
            else:
                out.append(data)
        return out

    async def identity(self) -> dict:
        end, data = await self.command("READ_CPU_MODEL", CMD_CPU_MODEL, 0x0000)
        info = {"frame": f"3E binary over {self.transport.upper()}", "route": "network {0}, station {1}, module I/O 0x{2:04X}".format(*self.route)}
        if end == 0 and len(data) >= 18:
            info.update(model=data[:16].decode("ascii", "replace").strip(), model_code=f"{struct.unpack_from('<H', data, 16)[0]:04X}")
        else:
            info["model"] = f"not reported ({end_error(end)})"
        return info
