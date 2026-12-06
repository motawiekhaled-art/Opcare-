"""CAN bus access for the CAN (J1939, DBC, CANopen) and NMEA 2000 connectors: Opcare's own code, standard library
(plus pyserial, BSD, for serial adapters).

Interfaces ("adapter"):
    socketcan  a Linux CAN interface on the edge node (can0, or vcan0 in tests): raw CAN socket, standard library;
    slcan      a Lawicel / SLCAN ASCII adapter (CANable, CANUSB, many USB-CAN sticks) on a serial port or a TCP port;
    canet      a CAN-to-Ethernet gateway with 13-byte binary frames over TCP or UDP (USR-CANET200, ZLG CANET,
               Waveshare and similar);
    ydraw      Yacht Devices RAW over TCP or UDP (YDWG-02, YDEN-02 NMEA 2000 gateways): one text line per frame.

    bus = await open_bus({"adapter": "canet", "host": "10.1.1.9", "port": 4001, "bitrate": 250000}, listen_only=True)
    frame = await bus.recv()        # CanFrame(can_id, data, extended, ts)
    await bus.send(frame)           # only when the caller's guard allows it (spec 12 rule 7)

listen_only opens SLCAN adapters with "L" (the controller never acknowledges or transmits) and refuses send() on
every adapter: connectors that need no request on the bus open it this way.

Also here: the 29-bit identifier of SAE J1939 / NMEA 2000 (priority, PGN, source, destination), J1939 transport
protocol reassembly (BAM, broadcast only: CMDT needs answers on the bus) and NMEA 2000 fast-packet reassembly.
"""
from __future__ import annotations

import asyncio
import dataclasses
import socket
import struct
import time

from .core import ConnectorError

CAN_EFF_FLAG, CAN_RTR_FLAG, CAN_ERR_FLAG = 0x80000000, 0x40000000, 0x20000000
CAN_EFF_MASK, CAN_SFF_MASK = 0x1FFFFFFF, 0x7FF
SLCAN_BITRATES = {10000: "S0", 20000: "S1", 50000: "S2", 100000: "S3", 125000: "S4", 250000: "S5", 500000: "S6",
                  800000: "S7", 1000000: "S8"}


@dataclasses.dataclass
class CanFrame:
    can_id: int
    data: bytes
    extended: bool = True
    ts: float = 0.0                    # reception time (epoch seconds)
    rtr: bool = False

    def __str__(self) -> str:
        return f"{self.can_id:08X}" if self.extended else f"{self.can_id:03X}" + " " + self.data.hex(" ").upper()


# ------------------------------------------------------------------------------------------------- J1939 / NMEA 2000 ids
def j1939_split(can_id: int) -> tuple[int, int, int, int]:
    """29-bit identifier -> (priority, PGN, source address, destination address; 255 = global)."""
    prio = (can_id >> 26) & 7
    dp = (can_id >> 24) & 3                                  # EDP and DP
    pf = (can_id >> 16) & 0xFF
    ps = (can_id >> 8) & 0xFF
    sa = can_id & 0xFF
    if pf < 240:                                             # PDU1: PS is the destination
        return prio, (dp << 16) | (pf << 8), sa, ps
    return prio, (dp << 16) | (pf << 8) | ps, sa, 255         # PDU2: PS is the group extension


def j1939_id(pgn: int, source: int, priority: int = 6, dest: int = 255) -> int:
    pf = (pgn >> 8) & 0xFF
    ps = dest if pf < 240 else pgn & 0xFF
    return (priority & 7) << 26 | ((pgn >> 16) & 3) << 24 | pf << 16 | ps << 8 | (source & 0xFF)


class TransportAssembler:
    """J1939-21 transport protocol, broadcast (TP.CM BAM 0xEC00 + TP.DT 0xEB00): PGNs longer than 8 bytes such as
    DM1 with several faults or component identification. Returns (pgn, source, data) when a message is complete."""

    TP_CM, TP_DT = 0xEC00, 0xEB00

    def __init__(self, timeout_s: float = 0.75):
        self.timeout = timeout_s
        self.open: dict[int, dict] = {}

    def feed(self, pgn: int, source: int, data: bytes, now: float) -> tuple[int, int, bytes] | None:
        if pgn == self.TP_CM and len(data) >= 8 and data[0] == 0x20:                     # BAM announce
            size, packets = data[1] | data[2] << 8, data[3]
            self.open[source] = {"pgn": data[5] | data[6] << 8 | data[7] << 16, "size": size, "n": packets, "parts": {}, "t": now}
            return None
        if pgn == self.TP_DT and source in self.open and len(data) >= 2:
            m = self.open[source]
            if now - m["t"] > self.timeout:
                del self.open[source]
                return None
            m["parts"][data[0]] = data[1:8]
            m["t"] = now
            if len(m["parts"]) == m["n"]:
                del self.open[source]
                payload = b"".join(m["parts"].get(i, b"\xff" * 7) for i in range(1, m["n"] + 1))[:m["size"]]
                return m["pgn"], source, payload
        return None


class FastPacketAssembler:
    """NMEA 2000 fast packets (up to 223 bytes in up to 32 frames): frame 0 = sequence<<5 | 0, total length,
    6 data bytes; frame n = sequence<<5 | n, 7 data bytes. Keyed by (PGN, source)."""

    def __init__(self, timeout_s: float = 0.75):
        self.timeout = timeout_s
        self.open: dict[tuple[int, int], dict] = {}
        self.dropped = 0

    def feed(self, pgn: int, source: int, data: bytes, now: float) -> bytes | None:
        if not data:
            return None
        seq, idx = data[0] >> 5, data[0] & 0x1F
        key = (pgn, source)
        if idx == 0:
            if len(data) < 2:
                return None
            total = data[1]
            m = {"seq": seq, "total": total, "parts": {0: data[2:8]}, "t": now}
            if total <= 6:
                return data[2:2 + total]
            if key in self.open:
                self.dropped += 1
            self.open[key] = m
            return None
        m = self.open.get(key)
        if m is None or m["seq"] != seq or now - m["t"] > self.timeout:
            return None
        m["parts"][idx] = data[1:8]
        m["t"] = now
        got = 6 + 7 * (len(m["parts"]) - 1)
        if got >= m["total"]:
            del self.open[key]
            need = 1 + (m["total"] - 6 + 6) // 7
            if any(i not in m["parts"] for i in range(need)):
                self.dropped += 1
                return None
            return b"".join(m["parts"][i] for i in range(need))[:m["total"]]
        return None


def fast_packet_frames(data: bytes, seq: int = 0) -> list[bytes]:
    """Split one NMEA 2000 message into fast-packet frames (used by the simulators)."""
    out = [bytes([(seq & 7) << 5, len(data)]) + data[:6]]
    rest, i = data[6:], 1
    while rest:
        out.append(bytes([(seq & 7) << 5 | i]) + rest[:7])
        rest, i = rest[7:], i + 1
    return [f.ljust(8, b"\xff") for f in out]


# ------------------------------------------------------------------------------------------------- frame codecs
def slcan_encode(f: CanFrame) -> bytes:
    if f.extended:
        return f"{'R' if f.rtr else 'T'}{f.can_id:08X}{len(f.data)}{f.data.hex().upper()}\r".encode()
    return f"{'r' if f.rtr else 't'}{f.can_id:03X}{len(f.data)}{f.data.hex().upper()}\r".encode()


def slcan_decode(line: bytes, now: float) -> CanFrame | None:
    s = line.strip().decode("ascii", "replace")
    if not s or s[0] not in "tTrR":
        return None
    ext = s[0] in "TR"
    n = 8 if ext else 3
    try:
        can_id, dlc = int(s[1:1 + n], 16), int(s[1 + n], 16)
        data = bytes.fromhex(s[2 + n:2 + n + 2 * dlc]) if s[0] in "tT" else b""
    except (ValueError, IndexError):
        return None
    return CanFrame(can_id, data, ext, now, s[0] in "rR")


def canet_encode(f: CanFrame) -> bytes:
    info = (0x80 if f.extended else 0) | (0x40 if f.rtr else 0) | (len(f.data) & 0x0F)
    return bytes([info]) + struct.pack(">I", f.can_id) + f.data.ljust(8, b"\x00")


def canet_decode(b: bytes, now: float) -> CanFrame:
    info = b[0]
    dlc = min(info & 0x0F, 8)
    return CanFrame(struct.unpack(">I", b[1:5])[0] & CAN_EFF_MASK, bytes(b[5:5 + dlc]), bool(info & 0x80), now, bool(info & 0x40))


def ydraw_encode(f: CanFrame) -> bytes:
    """What a client sends to a YDWG to transmit a frame: identifier and data, CR LF."""
    return f"{f.can_id:08X} {f.data.hex(' ').upper()}\r\n".encode()


def ydraw_decode(line: bytes, now: float) -> CanFrame | None:
    """'17:33:21.107 R 19F51323 01 02 03 04 05 06 07 08' (R = received from the bus, T = sent by the gateway)."""
    parts = line.decode("ascii", "replace").split()
    if len(parts) < 3 or parts[1] not in ("R", "T"):
        return None
    try:
        can_id = int(parts[2], 16)
        data = bytes(int(x, 16) for x in parts[3:11])
    except ValueError:
        return None
    return CanFrame(can_id, data, True, now)


# ------------------------------------------------------------------------------------------------- buses
class Bus:
    adapter = "?"

    def __init__(self, key: str, listen_only: bool):
        self.key, self.listen_only = key, listen_only
        self.stats = {"frames": 0, "bad": 0, "sent": 0}

    def _check_send(self) -> None:
        if self.listen_only:
            raise ConnectorError("OP_FORBIDDEN", "the bus was opened listen-only")

    async def recv(self) -> CanFrame:
        raise NotImplementedError

    async def send(self, f: CanFrame) -> None:
        raise NotImplementedError

    async def close(self) -> None:
        pass


class SocketCanBus(Bus):
    adapter = "socketcan"
    FMT = "=IB3x8s"

    def __init__(self, iface: str, listen_only: bool):
        super().__init__(iface, listen_only)
        if not hasattr(socket, "AF_CAN"):
            raise ConnectorError("OP_UNSUPPORTED", "SocketCAN needs Linux (use a CAN-to-Ethernet gateway on this computer)")
        try:
            self.sock = socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW)
            self.sock.bind((iface,))
        except OSError as exc:
            raise ConnectorError("CONN_REFUSED", f"CAN interface {iface}: {exc.strerror or exc}") from None
        self.sock.setblocking(False)

    async def recv(self) -> CanFrame:
        loop = asyncio.get_running_loop()
        while True:
            try:
                raw = await loop.sock_recv(self.sock, 16)
            except OSError as exc:
                raise ConnectorError("CONN_CLOSED", f"{self.key}: {exc.strerror or exc}") from None
            if len(raw) < 16:
                continue
            can_id, dlc, data = struct.unpack(self.FMT, raw)
            if can_id & CAN_ERR_FLAG:
                self.stats["bad"] += 1
                continue
            self.stats["frames"] += 1
            ext = bool(can_id & CAN_EFF_FLAG)
            return CanFrame(can_id & (CAN_EFF_MASK if ext else CAN_SFF_MASK), data[:min(dlc, 8)], ext, time.time(), bool(can_id & CAN_RTR_FLAG))

    async def send(self, f: CanFrame) -> None:
        self._check_send()
        can_id = f.can_id | (CAN_EFF_FLAG if f.extended else 0) | (CAN_RTR_FLAG if f.rtr else 0)
        try:
            await asyncio.get_running_loop().sock_sendall(self.sock, struct.pack(self.FMT, can_id, len(f.data), f.data.ljust(8, b"\x00")))
        except OSError as exc:
            raise ConnectorError("CONN_CLOSED", f"{self.key}: {exc.strerror or exc}") from None
        self.stats["sent"] += 1

    async def close(self) -> None:
        self.sock.close()


class StreamBus(Bus):
    """Line- or record-framed adapters on a byte stream (serial port or TCP)."""

    def __init__(self, stream, key: str, listen_only: bool, kind: str):
        super().__init__(key, listen_only)
        self.stream, self.kind, self.buf = stream, kind, b""
        self.adapter = kind
        self.queue: list[CanFrame] = []

    async def recv(self) -> CanFrame:
        while not self.queue:
            data = await self.stream.read(4096)
            if not data:
                raise ConnectorError("CONN_CLOSED", f"{self.key}: connection closed")
            self.buf += data
            now = time.time()
            if self.kind == "canet":
                while len(self.buf) >= 13:
                    self.queue.append(canet_decode(self.buf[:13], now))
                    self.buf = self.buf[13:]
            else:
                sep = b"\r" if self.kind == "slcan" else b"\n"
                *lines, self.buf = self.buf.replace(b"\r\n", b"\n").split(sep) if self.kind == "ydraw" else self.buf.split(sep)
                for ln in lines:
                    f = (slcan_decode if self.kind == "slcan" else ydraw_decode)(ln, now)
                    if f is None:
                        if ln.strip() and ln.strip() not in (b"\x07", b"z", b"Z"):
                            self.stats["bad"] += 1
                        continue
                    self.queue.append(f)
        self.stats["frames"] += 1
        return self.queue.pop(0)

    async def send(self, f: CanFrame) -> None:
        self._check_send()
        enc = {"slcan": slcan_encode, "canet": canet_encode, "ydraw": ydraw_encode}[self.kind]
        await self.stream.write(enc(f))
        self.stats["sent"] += 1

    async def close(self) -> None:
        if self.kind == "slcan":
            try:
                await self.stream.write(b"C\r")
            except ConnectorError:
                pass
        await self.stream.close()


class UdpBus(Bus):
    """canet or ydraw gateways that send datagrams to the edge node (and take datagrams to transmit)."""

    def __init__(self, host: str, port: int, local_port: int, kind: str, listen_only: bool):
        super().__init__(f"udp://{host}:{port}", listen_only)
        self.host, self.port, self.local_port, self.kind = host, port, local_port, kind
        self.adapter = kind
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=10000)
        self.transport = None

    async def start(self) -> "UdpBus":
        bus = self

        class Proto(asyncio.DatagramProtocol):
            def datagram_received(self, data, addr):
                if addr[0] != bus.host:                             # spec 2 rule 4: the configured gateway only
                    bus.stats["bad"] += 1
                    return
                now = time.time()
                if bus.kind == "canet":
                    for i in range(0, len(data) - 12, 13):
                        bus._put(canet_decode(data[i:i + 13], now))
                else:
                    for ln in data.replace(b"\r", b"").split(b"\n"):
                        f = ydraw_decode(ln, now)
                        if f:
                            bus._put(f)
        try:
            self.transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(Proto, local_addr=("0.0.0.0", self.local_port))
        except OSError as exc:
            raise ConnectorError("CONN_REFUSED", f"cannot listen on UDP {self.local_port}: {exc.strerror or exc}") from None
        return self

    def _put(self, f: CanFrame) -> None:
        try:
            self.queue.put_nowait(f)
        except asyncio.QueueFull:
            self.stats["bad"] += 1

    async def recv(self) -> CanFrame:
        f = await self.queue.get()
        self.stats["frames"] += 1
        return f

    async def send(self, f: CanFrame) -> None:
        self._check_send()
        self.transport.sendto(canet_encode(f) if self.kind == "canet" else ydraw_encode(f), (self.host, self.port))
        self.stats["sent"] += 1

    async def close(self) -> None:
        if self.transport:
            self.transport.close()


async def open_bus(cfg: dict, listen_only: bool = True, timeout_s: float = 10.0) -> Bus:
    """cfg: {"adapter": socketcan|slcan|canet|ydraw, "interface" (socketcan), "transport": tcp|serial|udp, "host",
    "port", "local_port" (udp), "serial": {...} (slcan), "bitrate" (slcan; 250000 for J1939 and NMEA 2000)}."""
    adapter = cfg.get("adapter", "socketcan")
    if adapter == "socketcan":
        return SocketCanBus(cfg.get("interface", "can0"), listen_only)
    if adapter not in ("slcan", "canet", "ydraw"):
        raise ConnectorError("CFG_INVALID", f"unknown CAN adapter '{adapter}'")
    if cfg.get("transport") == "udp":
        if adapter == "slcan":
            raise ConnectorError("CFG_INVALID", "SLCAN adapters use a serial port or TCP")
        return await UdpBus(cfg["host"], cfg.get("port", 1457), cfg.get("local_port", cfg.get("port", 1457)), adapter, listen_only).start()
    from .lines import open_stream
    stream = await open_stream({"transport": cfg.get("transport", "tcp"), **({"serial": {"baud": 115200, **cfg["serial"]}} if cfg.get("transport") == "serial"
                                else {"host": cfg["host"], "port": cfg["port"]})}, timeout_s)
    key = cfg["serial"]["device"] if cfg.get("transport") == "serial" else f"{cfg['host']}:{cfg['port']}"
    bus = StreamBus(stream, key, listen_only, adapter)
    if adapter == "slcan":                                   # close, set the bit rate, open (listen-only: "L")
        await stream.write(b"C\r" + SLCAN_BITRATES.get(int(cfg.get("bitrate", 250000)), "S5").encode() + b"\r" + (b"L\r" if listen_only else b"O\r"))
    return bus
