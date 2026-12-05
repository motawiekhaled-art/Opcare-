"""HART protocol, Opcare's own code: frames (HART 5, 6 and 7), the universal and common-practice read commands,
HART-IP sessions (TCP and UDP, HCF_SPEC-085) and a HART FSK modem on a serial line.

    link = await HartIp.open(host, 5094, guard, protocol="udp")      # or SerialHart(stream, guard)
    dev = await identify(link, polling_address=0)                     # command 0 -> unique (long) address
    pv = parse_cmd3(await link.command(dev.address, 3))

Sub-devices behind a HART-IP gateway or multiplexer are addressed by their unique (long) address through the
gateway's session, or wrapped in command 77 (card, channel) for I/O systems that need it.

Read-only (spec 12 and 15.32): only the commands in READ_COMMANDS go out; command 77 is checked for the command it
carries. Nothing that writes, resets, trims, ranges or fixes the loop current.
"""
from __future__ import annotations

import asyncio
import math
import struct
import time
from dataclasses import dataclass, field

from opcare_connector_sdk import ConnectorError

# --------------------------------------------------------------------------------------------- read-only commands
READ_COMMANDS = {
    0: "Read Unique Identifier", 1: "Read Primary Variable", 2: "Read Loop Current And Percent Of Range",
    3: "Read Dynamic Variables And Loop Current", 7: "Read Loop Configuration", 8: "Read Dynamic Variable Classifications",
    9: "Read Device Variables With Status", 11: "Read Unique Identifier Associated With Tag", 12: "Read Message",
    13: "Read Tag, Descriptor, Date", 14: "Read Primary Variable Transducer Information", 15: "Read Device Information",
    16: "Read Final Assembly Number", 20: "Read Long Tag", 21: "Read Unique Identifier Associated With Long Tag",
    48: "Read Additional Device Status", 74: "Read I/O System Capabilities", 84: "Read Sub-Device Identity Summary",
    77: "Send Command to Sub-Device"}
GUARD_OPS = frozenset({"SESSION_INITIATE", "SESSION_CLOSE", "KEEP_ALIVE"} | {f"CMD_{c}" for c in READ_COMMANDS})

# HART Common Table 2 (engineering units), the codes field devices use in practice
UNITS = {
    1: "inH2O", 2: "inHg", 3: "ftH2O", 4: "mmH2O", 5: "mmHg", 6: "psi", 7: "bar", 8: "mbar", 9: "g/cm²", 10: "kg/cm²",
    11: "Pa", 12: "kPa", 13: "torr", 14: "atm", 15: "ft³/min", 16: "gal/min", 17: "L/min", 18: "impgal/min", 19: "m³/h",
    20: "ft/s", 21: "m/s", 22: "gal/s", 23: "Mgal/d", 24: "L/s", 25: "ML/d", 26: "ft³/s", 27: "ft³/d", 28: "m³/s",
    29: "m³/d", 30: "impgal/h", 31: "impgal/d", 32: "°C", 33: "°F", 34: "°R", 35: "K", 36: "mV", 37: "Ω", 38: "Hz",
    39: "mA", 40: "gal", 41: "L", 42: "impgal", 43: "m³", 44: "ft", 45: "m", 46: "bbl", 47: "in", 48: "cm", 49: "mm",
    50: "min", 51: "s", 52: "h", 53: "d", 54: "cSt", 55: "cP", 56: "µmho", 57: "%", 58: "V", 59: "pH", 60: "g",
    61: "kg", 62: "t", 63: "lb", 64: "ton", 65: "long ton", 66: "mS/cm", 67: "µS/cm", 68: "N", 69: "N·m", 70: "g/s",
    71: "g/min", 72: "g/h", 73: "kg/s", 74: "kg/min", 75: "kg/h", 76: "kg/d", 77: "t/min", 78: "t/h", 79: "t/d",
    80: "lb/s", 81: "lb/min", 82: "lb/h", 83: "lb/d", 90: "SGU", 91: "g/cm³", 92: "kg/m³", 93: "lb/gal", 94: "lb/ft³",
    95: "g/mL", 96: "kg/L", 97: "g/L", 104: "°API", 111: "yd³", 112: "ft³", 113: "in³", 117: "°/s", 118: "rev/s",
    119: "rpm", 120: "m/h", 121: "Nm³/h", 122: "NL/h", 123: "scfm", 127: "kW", 128: "kWh", 129: "hp", 130: "ft³/h",
    131: "m³/min", 132: "bbl/s", 133: "bbl/min", 134: "bbl/h", 135: "bbl/d", 136: "gal/h", 138: "L/h", 139: "ppm",
    143: "°", 144: "rad", 161: "%LEL", 166: "Nm³", 169: "ppb", 235: "gal/d", 237: "MPa", 238: "inH2O@4°C",
    239: "mmH2O@4°C", 250: "", 251: "", 252: "", 253: ""}

# Manufacturer identification codes (HART Common Table 8), a few for display; others show as their number
MANUFACTURERS = {0x11: "Endress+Hauser", 0x13: "Fisher Controls", 0x1A: "ABB", 0x26: "Rosemount", 0x2A: "Siemens",
                 0x37: "Yokogawa", 0x3E: "KROHNE", 0x4E: "Honeywell", 0x60: "VEGA", 0x6008: "Emerson",
                 0x6094: "Opcare (simulated)"}

FIELD_STATUS = {0x80: "device malfunction", 0x40: "configuration changed", 0x20: "cold start", 0x10: "more status available",
                0x08: "loop current fixed", 0x04: "loop current saturated", 0x02: "non-primary variable out of limits",
                0x01: "primary variable out of limits"}
RESPONSE_CODES = {1: "undefined", 2: "invalid selection", 3: "passed parameter too large", 4: "passed parameter too small",
                  5: "too few data bytes", 6: "device-specific command error", 7: "in write-protect mode",
                  9: "lower range value too high", 16: "access restricted", 32: "busy", 33: "delayed response initiated",
                  34: "delayed response running", 35: "delayed response dead", 36: "delayed response conflict",
                  64: "command not implemented", 65: "invalid sub-device index", 66: "sub-device not found",
                  67: "I/O card or channel not found"}
WARNING_CODES = {0, 8, 14, 24, 25, 26, 27, 28, 30, 31}   # success, possibly with a warning (data still valid)


class HartError(ConnectorError):
    pass


# --------------------------------------------------------------------------------------------- frames
def checksum(b: bytes) -> int:
    x = 0
    for c in b:
        x ^= c
    return x


def short_address(polling: int, primary: bool = True) -> bytes:
    return bytes([(0x80 if primary else 0) | (polling & 0x3F)])


def long_address(unique: bytes, primary: bool = True) -> bytes:
    """unique: 5 bytes (manufacturer/expanded device type 6+8 bits, device id 24 bits) as read with command 0."""
    return bytes([(0x80 if primary else 0) | (unique[0] & 0x3F)]) + unique[1:5]


def build_frame(address: bytes, command: int, data: bytes = b"", ack: bool = False) -> bytes:
    """Master-to-slave STX (or slave-to-master ACK) without preambles."""
    delim = (0x80 if len(address) == 5 else 0) | (6 if ack else 2)
    body = bytes([delim]) + address + bytes([command, len(data)]) + data
    return body + bytes([checksum(body)])


@dataclass
class Frame:
    delimiter: int
    address: bytes
    command: int
    data: bytes

    @property
    def is_long(self) -> bool:
        return bool(self.delimiter & 0x80)

    @property
    def kind(self) -> int:
        return self.delimiter & 7                            # 1 burst, 2 STX, 6 ACK


def parse_frame(b: bytes) -> tuple[Frame | None, int]:
    """Parse one frame at the start of b (after any preambles). -> (frame, bytes used) or (None, 0) if incomplete.
    Raises HartError on a bad checksum or delimiter."""
    i = 0
    while i < len(b) and b[i] == 0xFF:
        i += 1
    if i >= len(b):
        return None, 0
    d = b[i]
    if d & 7 not in (1, 2, 6):
        raise HartError("PROTOCOL_ERROR", f"bad HART delimiter 0x{d:02X}")
    alen = 5 if d & 0x80 else 1
    exp = (d >> 5) & 3
    head = 1 + alen + exp + 2
    if len(b) - i < head:
        return None, 0
    n = b[i + head - 1]
    if len(b) - i < head + n + 1:
        return None, 0
    frame = b[i:i + head + n + 1]
    if checksum(frame[:-1]) != frame[-1]:
        raise HartError("PROTOCOL_ERROR", "HART checksum error")
    return Frame(d, frame[1:1 + alen], frame[1 + alen + exp], frame[head:head + n]), i + head + n + 1


@dataclass
class Reply:
    command: int
    code: int
    status: int
    data: bytes

    @property
    def status_text(self) -> list[str]:
        return [t for bit, t in FIELD_STATUS.items() if self.status & bit]


def check_reply(command: int, data: bytes) -> Reply:
    if len(data) < 2:
        raise HartError("PROTOCOL_ERROR", f"command {command}: reply without status bytes")
    code, status = data[0], data[1]
    if code & 0x80:
        raise HartError("PROTOCOL_ERROR", f"command {command}: communication error 0x{code:02X} reported by the device")
    if code not in WARNING_CODES:
        name = RESPONSE_CODES.get(code, f"response code {code}")
        raise HartError("DEVICE_BUSY" if code in (32, 33, 34) else "OP_UNSUPPORTED" if code == 64 else "PROTOCOL_ERROR",
                        f"command {command}: {name}")
    return Reply(command, code, status, data[2:])


# --------------------------------------------------------------------------------------------- data types
def f32(b: bytes, i: int = 0) -> float | None:
    v = struct.unpack(">f", b[i:i + 4])[0]
    return None if math.isnan(v) else v


def unpack_ascii(b: bytes) -> str:
    """HART packed ASCII: 4 six-bit characters in 3 bytes."""
    out = []
    for i in range(0, len(b) - len(b) % 3, 3):
        n = int.from_bytes(b[i:i + 3], "big")
        for s in (18, 12, 6, 0):
            c = (n >> s) & 0x3F
            out.append(chr(c + 64 if c < 32 else c))
    return "".join(out).rstrip()


def pack_ascii(s: str, nbytes: int) -> bytes:
    s = s.upper()[:nbytes // 3 * 4].ljust(nbytes // 3 * 4)
    out = b""
    for i in range(0, len(s), 4):
        n = 0
        for ch in s[i:i + 4]:
            c = ord(ch) & 0x3F
            n = (n << 6) | c
        out += n.to_bytes(3, "big")
    return out


def unit_name(code: int) -> str:
    return UNITS.get(code, f"unit {code}")


@dataclass
class Identity:
    """Command 0 (Read Unique Identifier)."""
    unique: bytes                       # 5-byte unique (long) address, master bit clear
    manufacturer: int
    device_type: int
    device_id: int
    universal_rev: int
    device_rev: int
    software_rev: int
    hardware_rev: int
    preambles: int
    config_counter: int | None = None
    max_device_vars: int | None = None
    flags: int = 0
    polling_address: int | None = None
    tag: str = ""
    long_tag: str = ""
    descriptor: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def unique_hex(self) -> str:
        return self.unique.hex().upper()

    @property
    def manufacturer_name(self) -> str:
        return MANUFACTURERS.get(self.manufacturer, f"manufacturer 0x{self.manufacturer:02X}")

    @property
    def is_io_system(self) -> bool:
        return bool(self.flags & 0x04) or self.extra.get("io_system", False)


def parse_cmd0(d: bytes) -> Identity:
    if len(d) < 12 or d[0] != 254:
        raise HartError("PROTOCOL_ERROR", "command 0: unexpected identity reply")
    if d[4] >= 7 and len(d) >= 19:
        manufacturer = int.from_bytes(d[17:19], "big")
        device_type = int.from_bytes(d[1:3], "big")
    else:
        manufacturer, device_type = d[1], d[2]
    ident = Identity(unique=bytes([d[1] & 0x3F, d[2]]) + d[9:12], manufacturer=manufacturer, device_type=device_type,
                     device_id=int.from_bytes(d[9:12], "big"), universal_rev=d[4], device_rev=d[5], software_rev=d[6],
                     hardware_rev=d[7] >> 3, preambles=d[3], flags=d[8])
    if len(d) >= 16:
        ident.max_device_vars, ident.config_counter = d[13], int.from_bytes(d[14:16], "big")
    return ident


def parse_cmd3(d: bytes) -> dict:
    """Loop current and up to four dynamic variables (PV, SV, TV, QV) with their units."""
    out = {"current": (f32(d, 0), 39)}
    for i, name in enumerate(("pv", "sv", "tv", "qv")):
        o = 4 + 5 * i
        if len(d) >= o + 5:
            out[name] = (f32(d, o + 1), d[o])
    return out


def parse_cmd2(d: bytes) -> dict:
    return {"current": (f32(d, 0), 39), "percent_range": (f32(d, 4), 57)}


def parse_cmd9(d: bytes) -> dict[int, tuple[float | None, int, int, int]]:
    """{device variable code: (value, unit code, classification, status)} — after the extended device status byte."""
    out, i = {}, 1
    while len(d) >= i + 8:
        code, cls, unit, value, st = d[i], d[i + 1], d[i + 2], f32(d, i + 3), d[i + 7]
        out[code] = (value, unit, cls, st)
        i += 8
    return out


def parse_cmd13(d: bytes) -> dict:
    return {"tag": unpack_ascii(d[0:6]), "descriptor": unpack_ascii(d[6:18]),
            "date": f"{1900 + d[20]:04d}-{d[19]:02d}-{d[18]:02d}" if len(d) >= 21 and d[19] else None}


def latin1(b: bytes) -> str:
    return b.split(b"\x00", 1)[0].decode("latin-1").strip()


def parse_cmd84(d: bytes) -> dict:
    """Sub-device identity summary (index, card, channel, manufacturer, device type, device id, long tag)."""
    if len(d) < 13:
        raise HartError("PROTOCOL_ERROR", "command 84: short reply")
    mfr, dtype, did = int.from_bytes(d[4:6], "big"), int.from_bytes(d[6:8], "big"), int.from_bytes(d[8:11], "big")
    return {"index": int.from_bytes(d[0:2], "big"), "card": d[2], "channel": d[3], "manufacturer": mfr, "device_type": dtype,
            "device_id": did, "universal_rev": d[11], "long_tag": latin1(d[12:44]) if len(d) >= 44 else "",
            "unique": bytes([(dtype >> 8) & 0x3F, dtype & 0xFF]) + d[8:11]}


def variable_quality(status: int) -> int:
    """Command 9 device-variable status (bits 7-6 process data status, bits 5-4 limit status) -> Opcare quality."""
    pds, limit = status >> 6, (status >> 4) & 3
    if pds == 0:
        return 0                       # bad
    if pds == 1:
        return 80                      # poor accuracy: uncertain, sensor not accurate
    if pds == 2:
        return 216                     # fixed (manual): good, local override
    return 84 if limit in (1, 2, 3) else 192


def status_quality(status: int, var: str) -> int:
    """Field device status byte (second status byte of every reply) -> quality of a dynamic variable."""
    if status & 0x80:
        return 12                      # device malfunction
    if var == "current":
        return 216 if status & 0x08 else 84 if status & 0x04 else 192
    if var == "pv" and status & 0x01:
        return 84
    if var in ("sv", "tv", "qv") and status & 0x02:
        return 84
    return 192


# --------------------------------------------------------------------------------------------- links
class Link:
    """One path to field devices: a HART-IP session, or a HART modem on a serial line."""
    guard = None
    stats: dict

    async def exchange(self, address: bytes, command: int, data: bytes) -> Frame:
        raise NotImplementedError

    async def command(self, address: bytes, command: int, data: bytes = b"", retries: int = 2) -> Reply:
        self.guard.check(f"CMD_{command}")             # the allow-list holds the read commands only
        last = None
        for attempt in range(retries + 1):
            try:
                f = await self.exchange(address, command, data)
            except HartError as exc:
                last = exc
                if exc.code in ("CONN_CLOSED",):
                    raise
                continue
            if f.command != command:
                last = HartError("PROTOCOL_ERROR", f"reply to command {f.command} instead of {command}")
                continue
            try:
                return check_reply(command, f.data)
            except HartError as exc:
                if exc.code == "DEVICE_BUSY" and attempt < retries:
                    last = exc
                    await asyncio.sleep(0.2 * (attempt + 1))
                    continue
                raise
        raise last or HartError("TIMEOUT", f"command {command}: no reply")

    async def sub_command(self, gateway: bytes, card: int, channel: int, unique: bytes, command: int,
                          data: bytes = b"") -> Reply:
        """Command 77: send a (read) command to a sub-device on an I/O card and channel of an I/O system."""
        self.guard.check(f"CMD_{command}")             # the command carried inside 77 must be a read command too
        if command == 77:
            raise HartError("OP_FORBIDDEN", "command 77 cannot carry command 77")
        addr = long_address(unique)
        inner = bytes([card, channel, 5, 0x82]) + addr + bytes([command, len(data)]) + data
        r = await self.command(gateway, 77, inner)
        d = r.data
        if len(d) < 4:
            raise HartError("PROTOCOL_ERROR", "command 77: short reply")
        delim = d[2]
        alen = 5 if delim & 0x80 else 1
        o = 3 + alen
        if len(d) < o + 2:
            raise HartError("PROTOCOL_ERROR", "command 77: short reply")
        icmd, n = d[o], d[o + 1]
        if icmd != command:
            raise HartError("PROTOCOL_ERROR", f"command 77: reply to {icmd} instead of {command}")
        return check_reply(command, d[o + 2:o + 2 + n])

    async def close(self) -> None:
        pass


class HartIp(Link):
    """HART-IP client session (HCF_SPEC-085 version 1): TCP or UDP, port 5094."""

    def __init__(self, host: str, port: int, guard, protocol: str = "udp", timeout: float = 3.0,
                 inactivity_ms: int = 60000):
        self.host, self.port, self.guard, self.protocol, self.timeout = host, port, guard, protocol, timeout
        self.inactivity_ms = inactivity_ms
        self.seq = 0
        self.reader = self.writer = None
        self.transport = None
        self.pending: dict[int, asyncio.Future] = {}
        self.rx_task = None
        self.last_tx = 0.0
        self.ka_task = None
        self.lock = asyncio.Lock()
        self.stats = {"requests": 0, "timeouts": 0}
        self.closed = False

    @classmethod
    async def open(cls, host, port, guard, protocol="udp", timeout=3.0, inactivity_ms=60000) -> "HartIp":
        s = cls(host, port, guard, protocol, timeout, inactivity_ms)
        await s._connect()
        return s

    def _header(self, msg_type: int, msg_id: int, body: bytes, seq: int) -> bytes:
        return bytes([1, msg_type, msg_id, 0]) + struct.pack(">HH", seq, 8 + len(body)) + body

    async def _connect(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            if self.protocol == "tcp":
                self.reader, self.writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), self.timeout)
                self.rx_task = asyncio.create_task(self._tcp_rx())
            else:
                outer = self

                class Proto(asyncio.DatagramProtocol):
                    def datagram_received(self, data, addr):
                        if addr[0] == outer.peer[0] or outer.peer[0] in ("localhost",):
                            outer.peer = (outer.peer[0], addr[1])       # a server may answer from its session port
                            outer._dispatch(data)

                    def error_received(self, exc):
                        pass
                infos = await loop.getaddrinfo(self.host, self.port, type=2)
                self.peer = infos[0][4][:2]
                self.transport, _ = await loop.create_datagram_endpoint(Proto, local_addr=("0.0.0.0" if ":" not in self.peer[0] else "::", 0))
        except asyncio.TimeoutError:
            raise HartError("CONN_TIMEOUT", f"{self.host}:{self.port}: no answer") from None
        except OSError as exc:
            raise HartError("CONN_REFUSED", f"{self.host}:{self.port}: {exc.strerror or exc}") from None
        self.guard.check("SESSION_INITIATE")
        try:
            hdr, body = await self._request(0, bytes([1]) + struct.pack(">I", self.inactivity_ms))
        except HartError as exc:
            await self.close()
            if exc.code == "TIMEOUT":
                raise HartError("CONN_TIMEOUT", f"{self.host}:{self.port}: no answer to the HART-IP session initiate "
                                f"({self.protocol.upper()})") from None
            raise
        if hdr[3] not in (0, 8):
            await self.close()
            codes = {2: "invalid master type", 15: "all sessions in use", 16: "session already exists"}
            raise HartError("CONN_REFUSED", f"HART-IP session refused: {codes.get(hdr[3], f'status {hdr[3]}')}")
        self.ka_task = asyncio.create_task(self._keep_alive())

    async def _tcp_rx(self) -> None:
        buf = b""
        try:
            while True:
                data = await self.reader.read(4096)
                if not data:
                    break
                buf += data
                while len(buf) >= 8:
                    n = struct.unpack(">H", buf[6:8])[0]
                    if n < 8:
                        buf = b""
                        break
                    if len(buf) < n:
                        break
                    self._dispatch(buf[:n])
                    buf = buf[n:]
        except (ConnectionError, OSError):
            pass
        self.closed = True
        for f in self.pending.values():
            if not f.done():
                f.set_exception(HartError("CONN_CLOSED", f"{self.host}:{self.port}: the HART-IP server closed the connection"))

    def _dispatch(self, msg: bytes) -> None:
        if len(msg) < 8 or msg[0] not in (1, 2):
            return
        seq = struct.unpack(">H", msg[4:6])[0]
        f = self.pending.pop(seq, None)
        if f and not f.done() and msg[1] in (1, 3, 15):       # response, error, NAK
            f.set_result((msg[:8], msg[8:struct.unpack(">H", msg[6:8])[0]]))

    async def _send(self, raw: bytes) -> None:
        self.last_tx = time.monotonic()
        if self.protocol == "tcp":
            try:
                self.writer.write(raw)
                await self.writer.drain()
            except (ConnectionError, OSError) as exc:
                self.closed = True
                raise HartError("CONN_CLOSED", f"{self.host}:{self.port}: {exc}") from None
        else:
            self.transport.sendto(raw, self.peer)

    async def _request(self, msg_id: int, body: bytes) -> tuple[bytes, bytes]:
        if self.closed:
            raise HartError("CONN_CLOSED", f"{self.host}:{self.port}: the session is closed")
        self.seq = (self.seq + 1) & 0xFFFF
        seq = self.seq
        fut = asyncio.get_running_loop().create_future()
        self.pending[seq] = fut
        tries = 1 if self.protocol == "tcp" else 3
        try:
            for i in range(tries):
                await self._send(self._header(0, msg_id, body, seq))
                try:
                    hdr, rbody = await asyncio.wait_for(asyncio.shield(fut), self.timeout / tries if tries > 1 else self.timeout)
                    break
                except asyncio.TimeoutError:
                    if i == tries - 1:
                        self.stats["timeouts"] += 1
                        raise HartError("TIMEOUT", f"{self.host}:{self.port}: no HART-IP reply") from None
        finally:
            self.pending.pop(seq, None)
        if hdr[1] == 15:
            raise HartError("PROTOCOL_ERROR", "HART-IP request refused (NAK)")
        if hdr[1] == 3:
            raise HartError("PROTOCOL_ERROR", f"HART-IP error, status {hdr[3]}")
        return hdr, rbody

    async def exchange(self, address: bytes, command: int, data: bytes) -> Frame:
        async with self.lock:
            self.stats["requests"] += 1
            hdr, body = await self._request(3, build_frame(address, command, data))
        if hdr[3] not in (0, 8) and not body:
            raise HartError("PROTOCOL_ERROR", f"HART-IP status {hdr[3]}")
        f, _ = parse_frame(body)
        if f is None:
            raise HartError("PROTOCOL_ERROR", "HART-IP reply without a complete HART frame")
        if f.address[-4:] != address[-4:] and len(address) == 5:
            raise HartError("PROTOCOL_ERROR", "reply from another device address")
        return f

    async def _keep_alive(self) -> None:
        period = max(1.0, self.inactivity_ms / 1000 / 3)
        try:
            while not self.closed:
                await asyncio.sleep(period / 2)
                if time.monotonic() - self.last_tx >= period:
                    self.guard.check("KEEP_ALIVE")
                    async with self.lock:
                        try:
                            await self._request(2, b"")
                        except HartError:
                            pass
        except asyncio.CancelledError:
            pass

    async def close(self) -> None:
        if self.ka_task:
            self.ka_task.cancel()
        if not self.closed and (self.writer or self.transport):
            try:
                self.guard.check("SESSION_CLOSE")
                async with self.lock:
                    await asyncio.wait_for(self._request(1, b""), 1.0)
            except (HartError, asyncio.TimeoutError, ConnectorError):
                pass
        self.closed = True
        if self.writer:
            try:
                self.writer.close()
            except OSError:
                pass
        if self.rx_task:
            self.rx_task.cancel()
        if self.transport:
            self.transport.close()


class SerialHart(Link):
    """A HART FSK modem (1200 baud, 8 data bits, odd parity) on a serial line or a transparent gateway; primary master."""

    def __init__(self, stream, guard, preambles: int = 5, rts_control: bool = False, timeout: float = 1.5):
        self.stream, self.guard, self.preambles, self.rts, self.timeout = stream, guard, preambles, rts_control, timeout
        self.stats = {"requests": 0, "timeouts": 0}
        self.lock = asyncio.Lock()

    async def exchange(self, address: bytes, command: int, data: bytes) -> Frame:
        frame = build_frame(address, command, data)
        async with self.lock:
            self.stats["requests"] += 1
            await self.stream.drain_input()
            if self.rts:
                self.stream.set_rts(True)
            await self.stream.write(b"\xFF" * self.preambles + frame)
            if self.rts:
                await self.stream.flush()
                await asyncio.sleep(len(frame + b"\xFF" * self.preambles) * 11 / 1200)
                self.stream.set_rts(False)
            buf = b""
            loop = asyncio.get_running_loop()
            end = loop.time() + self.timeout
            while True:
                if buf:
                    # the master's own frame may echo back on two-wire modems: skip it
                    try:
                        f, used = parse_frame(buf)
                    except HartError:
                        buf = buf[1:]
                        continue
                    if f is not None:
                        if f.kind == 2:                       # our request (echo)
                            buf = buf[used:]
                            continue
                        return f
                left = end - loop.time()
                if left <= 0:
                    self.stats["timeouts"] += 1
                    raise HartError("TIMEOUT", f"command {command}: no reply from the field device")
                try:
                    chunk = await asyncio.wait_for(self.stream.read(256), left)
                except asyncio.TimeoutError:
                    continue
                if not chunk:
                    raise HartError("CONN_CLOSED", "the serial line closed")
                buf += chunk


# --------------------------------------------------------------------------------------------- device helpers
async def identify(link: Link, polling_address: int | None = None, unique: bytes | None = None,
                   via: tuple | None = None, retries: int = 2) -> Identity:
    """Command 0 by polling address (short frame) or command 0/13/20 by unique address; via = (gateway unique
    address, card, channel) for a sub-device reached with command 77."""
    if via:
        gw, card, ch = via
        r = await link.sub_command(long_address(gw), card, ch, unique, 0)
    elif unique is not None:
        r = await link.command(long_address(unique), 0)
    else:
        r = await link.command(short_address(polling_address or 0), 0, retries=retries)
    ident = parse_cmd0(r.data)
    ident.polling_address = polling_address
    ident.extra["status"] = r.status
    return ident


async def read_tags(link: Link, ident: Identity, via: tuple | None = None) -> None:
    async def cmd(c):
        if via:
            gw, card, ch = via
            return await link.sub_command(long_address(gw), card, ch, ident.unique, c)
        return await link.command(long_address(ident.unique), c)
    try:
        t = parse_cmd13((await cmd(13)).data)
        ident.tag, ident.descriptor = t["tag"], t["descriptor"]
    except HartError:
        pass
    if ident.universal_rev >= 6:
        try:
            ident.long_tag = latin1((await cmd(20)).data[:32])
        except HartError:
            pass
