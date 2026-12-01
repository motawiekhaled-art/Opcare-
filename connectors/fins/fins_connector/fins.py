"""Omron FINS (Factory Interface Network Service) over UDP or TCP, Opcare code.

Read-only by construction: the only FINS commands built are Memory Area Read (0101), Controller Data Read (0501) and
Controller Status Read (0601), plus the FINS/TCP node address request. There is no builder for Memory Area Write /
Fill / Transfer (0102–0105), Run / Stop (0401 / 0402), clock, file, forced set / reset or any other command.

Works with CS1, CJ1, CJ2, CP1 / CP2, NJ / NX (with FINS enabled) and CV CPUs through their built-in Ethernet ports
or Ethernet units; word areas use the CS / CJ memory area codes.
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
import struct
import time
from dataclasses import dataclass

from opcare_connector_sdk import ConnectorError
from opcare_connector_sdk.areas import AreaError, Range

PORT = 9600
MAX_WORDS = 990
# area -> word area code (CS / CJ / CP / NJ)
AREAS = {"CIO": 0xB0, "W": 0xB1, "H": 0xB2, "A": 0xB3, "D": 0x82, **{f"E{b:X}": 0xA0 + b for b in range(16)}}
AREA_NAMES = {"CIO": "core I/O", "W": "work area", "H": "holding area", "A": "auxiliary area", "D": "data memory (DM)"}
TYPES = {"BOOL": 1, "WORD": 1, "INT": 1, "UINT": 1, "BCD": 1, "DINT": 2, "UDINT": 2, "UDINT_BCD": 2, "REAL": 2, "LREAL": 4, "STRING": 0}
END_CODES = {0x0401: ("NOT_SUPPORTED", "command not supported by this CPU"), 0x1001: ("REFUSED", "command too long"),
             0x1002: ("REFUSED", "command too short"), 0x1003: ("OUT_OF_RANGE", "too many words"), 0x1101: ("NOT_SUPPORTED", "no such memory area in this CPU"),
             0x1103: ("OUT_OF_RANGE", "address beyond the area"), 0x1104: ("OUT_OF_RANGE", "address range exceeded"),
             0x2002: ("ACCESS_DENIED", "program area protected"), 0x2101: ("ACCESS_DENIED", "read-protected area")}
ROUTING = {0x0101: "the local node is not in the network", 0x0102: "token timeout", 0x0103: "retries failed", 0x0105: "node address setting error",
           0x0201: "the destination node is not in the network (check dest_node, the PLC's FINS node number)",
           0x0202: "no such unit", 0x0204: "destination busy", 0x0205: "response timeout", 0x0301: "communications controller error",
           0x0302: "CPU unit error", 0x0401: "command not supported"}
ADDR_RE = re.compile(r"^\s*(DM|D|CIO|WR|W|HR|H|AR|A|E([0-9A-F]{1,2})_)(\d{1,5})(?:\.(\d{1,2}))?\s*$", re.I)


@dataclass(frozen=True)
class FinsAddress:
    area: str
    word: int
    bit: int | None


def parse_address(text: str) -> FinsAddress:
    """'D100' / 'DM100', 'CIO10', 'CIO0.05', 'W5', 'H20.1', 'A262', 'E0_100' (EM bank 0, word 100)."""
    m = ADDR_RE.match(str(text or ""))
    if not m:
        raise AreaError("ADDR_INVALID", f"'{text}' is not a FINS address (e.g. D100, CIO10, CIO0.05, W5, H20.1, A262, E0_100)")
    pre = m.group(1).upper()
    area = {"DM": "D", "D": "D", "CIO": "CIO", "WR": "W", "W": "W", "HR": "H", "H": "H", "AR": "A", "A": "A"}.get(pre)
    if area is None:
        bank = int(m.group(2), 16)
        if bank > 0x0F:
            raise AreaError("ADDR_INVALID", f"'{text}': EM banks are 0 to F")
        area = f"E{bank:X}"
    bit = int(m.group(4)) if m.group(4) is not None else None
    if bit is not None and bit > 15:
        raise AreaError("ADDR_INVALID", f"'{text}': bits are 00 to 15")
    word = int(m.group(3))
    if word > 32767:
        raise AreaError("ADDR_INVALID", f"'{text}': word address too large")
    return FinsAddress(area, word, bit)


def words_for(a: FinsAddress, t: str, length: int | None) -> int:
    if t not in TYPES:
        raise AreaError("ADDR_INVALID", f"FINS type {t} is not supported")
    if (t == "BOOL") != (a.bit is not None):
        raise AreaError("ADDR_INVALID", "BOOL needs a bit address (CIO0.05, D100.3), and a bit address is BOOL")
    return (((length or 32) + 1) // 2) if t == "STRING" else TYPES[t]


def _bcd(w: int) -> int:
    if any(((w >> s) & 0xF) > 9 for s in range(0, 16, 4)):
        raise AreaError("TYPE_MISMATCH", "not a BCD value")
    return sum(((w >> (4 * k)) & 0xF) * 10 ** k for k in range(4))


def decode(t: str, raw: bytes, bit: int | None):
    """Words are big-endian; 32 and 64-bit values have their lowest word first (CX-Programmer / Sysmac Studio)."""
    words = [struct.unpack_from(">H", raw, k)[0] for k in range(0, len(raw) - 1, 2)]
    if t == "BOOL":
        return bool(words[0] >> bit & 1)
    if t == "STRING":
        return raw.split(b"\x00", 1)[0].decode("ascii", "replace").rstrip()
    if t == "BCD":
        return _bcd(words[0])
    if t == "UDINT_BCD":
        return _bcd(words[0]) + 10000 * _bcd(words[1])
    if t in ("WORD", "UINT"):
        return words[0]
    if t == "INT":
        return words[0] - 0x10000 if words[0] & 0x8000 else words[0]
    swapped = b"".join(struct.pack(">H", w) for w in reversed(words[:TYPES[t]]))
    return struct.unpack({"DINT": ">i", "UDINT": ">I", "REAL": ">f", "LREAL": ">d"}[t], swapped)[0]


# ---------------------------------------------------------------- frames
def header(dna: int, da1: int, da2: int, sna: int, sa1: int, sa2: int, sid: int) -> bytes:
    return bytes([0x80, 0x00, 0x02, dna, da1, da2, sna, sa1, sa2, sid])


def memory_area_read(area_code: int, word: int, count: int) -> bytes:
    return bytes([0x01, 0x01, area_code]) + struct.pack(">HBH", word, 0, count)


def tcp_frame(command: int, payload: bytes) -> bytes:
    return b"FINS" + struct.pack(">III", 8 + len(payload), command, 0) + payload


def parse_response(data: bytes) -> tuple[int, int, int, bytes]:
    """FINS response -> (sid, command (MRC SRC), end code (relay / CPU error bits masked), data)."""
    if len(data) < 14 or not data[0] & 0x40:
        raise ConnectorError("PROTOCOL_ERROR", "not a FINS response")
    cmd = struct.unpack_from(">H", data, 10)[0]
    end = ((data[12] & 0x7F) << 8) | (data[13] & 0x3F)
    return data[9], cmd, end, data[14:]


def end_error(code: int) -> AreaError:
    flag, text = END_CODES.get(code, ("REFUSED", "the CPU refused the request"))
    return AreaError(flag, f"{text} (end code {code:04X})")


class FinsClient:
    """FINS/UDP (one socket, replies matched by service ID) or FINS/TCP (node address handshake first)."""

    def __init__(self, guard, host: str, port: int = PORT, transport: str = "udp", dest_net: int = 0, dest_node: int | None = None,
                 dest_unit: int = 0, src_net: int = 0, src_node: int | None = None, timeout_s: float = 2.0):
        self.guard, self.host, self.port, self.transport, self.timeout_s = guard, host, port, transport, timeout_s
        self.dest_node_conf = dest_node
        if dest_node is None:
            try:
                dest_node = int(ipaddress.IPv4Address(host).packed[3])         # automatic IP address conversion: node = last octet
            except ValueError:
                dest_node = 0
        self.dest = (dest_net, dest_node, dest_unit)
        self.src_net, self.src_node_conf = src_net, src_node
        self.src_node = src_node or 0
        self.reader = self.writer = self.udp = None
        self.waiters: dict[int, asyncio.Future] = {}
        self.sid = 0
        self.lock = asyncio.Lock()
        self.last_ms: float | None = None
        self.stats = {"requests": 0, "words": 0, "errors": 0}

    @property
    def is_open(self) -> bool:
        return self.writer is not None or self.udp is not None

    async def open(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            if self.transport == "tcp":
                self.reader, self.writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), self.timeout_s)
                self.guard.check("NODE_ADDRESS")
                self.writer.write(tcp_frame(0, struct.pack(">I", self.src_node_conf or 0)))
                cmd, err, body = await self._tcp_read()
                if cmd != 1 or err or len(body) < 8:
                    raise ConnectorError("CONN_REFUSED", f"{self.host}: FINS/TCP node address request refused (error {err:#x})")
                self.src_node, server_node = struct.unpack_from(">II", body)
                if self.dest_node_conf is None:                          # not configured: the node the PLC reports
                    self.dest = (self.dest[0], server_node, self.dest[2])
            else:
                client = self

                class P(asyncio.DatagramProtocol):
                    def datagram_received(self, data, addr):
                        try:
                            sid = parse_response(data)[0]
                        except ConnectorError:
                            return
                        f = client.waiters.get(sid)
                        if f and not f.done():
                            f.set_result(data)
                self.udp, _ = await loop.create_datagram_endpoint(P, remote_addr=(self.host, self.port))
                if not self.src_node_conf:                                   # automatic: the last octet of our own address
                    local = self.udp.get_extra_info("sockname")[0]
                    try:
                        self.src_node = int(ipaddress.IPv4Address(local).packed[3]) or 1
                    except ValueError:
                        self.src_node = 1
        except (OSError, asyncio.TimeoutError) as exc:
            await self.close()
            raise ConnectorError("CONN_TIMEOUT" if isinstance(exc, asyncio.TimeoutError) else "CONN_REFUSED",
                                 f"{self.host}:{self.port}: {exc or 'no answer'}") from None
        except ConnectorError:
            await self.close()
            raise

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

    async def _tcp_read(self) -> tuple[int, int, bytes]:
        head = await asyncio.wait_for(self.reader.readexactly(16), self.timeout_s)
        if head[:4] != b"FINS":
            raise ConnectorError("PROTOCOL_ERROR", "not a FINS/TCP frame")
        ln, cmd, err = struct.unpack_from(">III", head, 4)
        return cmd, err, await asyncio.wait_for(self.reader.readexactly(ln - 8), self.timeout_s)

    async def command(self, guard_name: str, body: bytes) -> tuple[int, bytes]:
        self.guard.check(guard_name)
        if not self.is_open:
            await self.open()
        async with self.lock:
            self.sid = (self.sid + 1) & 0xFF
            frame = header(*self.dest[:2], self.dest[2], self.src_net, self.src_node, 0, self.sid) + body
            t0 = time.monotonic()
            try:
                if self.udp:
                    fut = asyncio.get_running_loop().create_future()
                    self.waiters[self.sid] = fut
                    try:
                        self.udp.sendto(frame)
                        data = await asyncio.wait_for(fut, self.timeout_s)
                    finally:
                        self.waiters.pop(self.sid, None)
                else:
                    self.writer.write(tcp_frame(2, frame))
                    while True:
                        cmd, err, data = await self._tcp_read()
                        if err:
                            raise ConnectorError("CONN_CLOSED", f"{self.host}: FINS/TCP error {err:#x}")
                        if cmd == 2 and len(data) >= 10 and data[9] == self.sid:
                            break
            except asyncio.TimeoutError:
                await self.close()
                raise ConnectorError("CONN_TIMEOUT", f"{self.host}: no FINS answer within {self.timeout_s:g} s (check the node numbers "
                                                     f"{self.dest[1]} / {self.src_node} and the PLC's FINS settings)") from None
            except (OSError, asyncio.IncompleteReadError):
                await self.close()
                raise ConnectorError("CONN_CLOSED", f"{self.host}: connection closed") from None
            self.stats["requests"] += 1
            self.last_ms = round((time.monotonic() - t0) * 1000, 1)
        _sid, _cmd, end, payload = parse_response(data)
        if end in ROUTING and end != 0x0401:
            raise ConnectorError("CONN_REFUSED", f"{self.host}: {ROUTING[end]} (end code {end:04X})")
        return end, payload

    def max_units(self, area) -> int:
        return MAX_WORDS

    async def read(self, ranges: list[Range]) -> list:
        out = []
        for rng in ranges:
            end, data = await self.command("MEMORY_AREA_READ", memory_area_read(AREAS[rng.area], rng.start, rng.count))
            if end:
                self.stats["errors"] += 1
                out.append(end_error(end))
            else:
                self.stats["words"] += rng.count
                out.append(data)
        return out

    async def run_mode(self) -> str:
        end, data = await self.command("CONTROLLER_STATUS_READ", b"\x06\x01")
        if end or len(data) < 2:
            raise end_error(end or 0x1002)
        mode = {0: "PROGRAM", 2: "MONITOR", 4: "RUN"}.get(data[1], f"mode {data[1]:#x}")
        return mode if data[0] & 0x01 or mode == "PROGRAM" else f"{mode} (stopped)"

    async def identity(self) -> dict:
        end, data = await self.command("CONTROLLER_DATA_READ", b"\x05\x01")
        info = {"transport": f"FINS/{self.transport.upper()}", "nodes": f"{self.src_net}.{self.src_node} → {self.dest[0]}.{self.dest[1]}.{self.dest[2]}"}
        if end == 0 and len(data) >= 40:
            info.update(model=data[:20].split(b"\x00")[0].decode("ascii", "replace").strip(),
                        version=data[20:40].split(b"\x00")[0].decode("ascii", "replace").strip())
        else:
            info["model"] = f"not reported ({end_error(end)})"
        try:
            info["run_mode"] = await self.run_mode()
        except AreaError:
            pass
        return info
