"""Simulated HART field devices for tests and the demo:

- a HART-IP multiplexer / I/O system ("OPCHMUX") on TCP and UDP with three instruments behind it (card 1 channels
  0-2): a pressure transmitter, a temperature transmitter and a Coriolis flowmeter; reachable by their unique
  address through the session, or with command 77 by card and channel;
- a HART-IP gas detector reached directly;
- a serial HART loop (a TCP socket standing in for the FSK modem line, 'socket://' for pyserial) with two
  multidropped devices at polling addresses 1 and 2 and, optionally, the echo of the master's own frame.

Only the read commands are implemented; every other command answers 'command not implemented' (64) and is recorded
in `refused`, so tests can check that the connector never sent one.
"""
from __future__ import annotations

import asyncio
import math
import struct
import sys
import time

sys.path.insert(0, __import__("os").path.join(__import__("os").path.dirname(__file__), "../../connectors/hart"))
from hart_connector.hart import build_frame, checksum, pack_ascii, parse_frame  # noqa: E402

MFR = 0x6094          # expanded manufacturer id used by the simulated devices (HART 7)


def f32(v) -> bytes:
    return struct.pack(">f", float("nan") if v is None else v)


class Device:
    def __init__(self, name: str, device_type: int, device_id: int, polling: int, tag: str, long_tag: str,
                 variables: dict, current_of: str = "pv", lrv: float = 0.0, urv: float = 100.0, universal_rev: int = 7):
        self.name, self.device_type, self.device_id, self.polling = name, device_type, device_id, polling
        self.tag, self.long_tag, self.universal_rev = tag, long_tag, universal_rev
        self.variables = variables           # code -> (unit, classification, fn(t))
        self.current_of, self.lrv, self.urv = current_of, lrv, urv
        self.status = 0x00
        self.config_counter = 3
        self.malfunction = False
        self.t0 = time.time()
        self.commands: list[int] = []
        self.refused: list[int] = []
        self.io = None

    @property
    def unique(self) -> bytes:
        return bytes([(self.device_type >> 8) & 0x3F, self.device_type & 0xFF]) + self.device_id.to_bytes(3, "big")

    def value(self, code: int):
        unit, cls, fn = self.variables[code]
        return fn(time.time() - self.t0), unit, cls

    def dynamic(self):
        return [self.value(c) for c in sorted(self.variables)[:4]]

    def current(self) -> float:
        pv = self.dynamic()[0][0]
        return round(4 + 16 * (pv - self.lrv) / (self.urv - self.lrv), 3)

    def field_status(self) -> int:
        st = self.status
        if self.malfunction:
            st |= 0x80
        pv = self.dynamic()[0][0]
        if pv > self.urv or pv < self.lrv:
            st |= 0x01 | 0x04
        return st

    def handle(self, command: int, data: bytes) -> tuple[int, bytes]:
        """-> (response code, data)"""
        self.commands.append(command)
        t = time.time() - self.t0
        if command in (0, 11, 21):
            if command == 11 and data[:6] != pack_ascii(self.tag, 6):
                return -1, b""                 # not addressed: no answer
            d = (bytes([254]) + self.device_type.to_bytes(2, "big") + bytes([5, self.universal_rev, 2, 7, (3 << 3) | 0,
                 0x04 if self.io else 0]) + self.device_id.to_bytes(3, "big") + bytes([5, len(self.variables)])
                 + self.config_counter.to_bytes(2, "big") + bytes([0]) + MFR.to_bytes(2, "big") + MFR.to_bytes(2, "big") + bytes([1]))
            return 0, d
        if command == 1:
            v, unit, _ = self.dynamic()[0]
            return 0, bytes([unit]) + f32(v)
        if command == 2:
            v = self.dynamic()[0][0]
            return 0, f32(self.current()) + f32(round(100 * (v - self.lrv) / (self.urv - self.lrv), 3))
        if command == 3:
            d = f32(self.current())
            for v, unit, _ in self.dynamic():
                d += bytes([unit]) + f32(v)
            return 0, d
        if command == 9:
            codes = list(data[:8]) or [0]
            d = bytes([0])
            for c in codes:
                if c in self.variables:
                    v, unit, cls = self.value(c)
                    d += bytes([c, cls, unit]) + f32(v) + bytes([0x00 if self.malfunction else 0xC0])
                elif c == 246:                                  # loop current as a device variable
                    d += bytes([c, 84, 39]) + f32(self.current()) + bytes([0xC0])
                else:
                    return 2, b""                                   # invalid selection
            return 0, d + struct.pack(">I", int(t * 32000) & 0xFFFFFFFF)
        if command == 13:
            return 0, pack_ascii(self.tag, 6) + pack_ascii(self.name[:16], 12) + bytes([5, 12, 125])
        if command == 20:
            return 0, self.long_tag.encode("latin-1").ljust(32, b"\x00")
        if command == 48:
            return 0, bytes([0x00] * 6) + bytes([0, 0, 0])
        if command == 12:
            return 0, pack_ascii("SIMULATED BY OPCARE", 24)
        if command == 15:
            return 0, bytes([0, 0, 32]) + f32(self.urv) + f32(self.lrv) + f32(0.4) + bytes([251, 0, 250, 0])
        self.refused.append(command)
        return 64, b""


class IoSystem(Device):
    """A HART multiplexer / I/O system: answers itself and routes to sub-devices (by unique address or command 77)."""

    def __init__(self, *a, subs: list[tuple[int, int, Device]], **k):
        super().__init__(*a, **k)
        self.io = True
        self.subs = subs                                 # (card, channel, device)
        for _, _, d in subs:
            d.io = None

    def handle(self, command: int, data: bytes) -> tuple[int, bytes]:
        if command == 74:
            self.commands.append(74)
            return 0, bytes([4, 16, 1]) + len(self.subs).to_bytes(2, "big") + bytes([2, 1, 3])
        if command == 84:
            self.commands.append(84)
            i = int.from_bytes(data[:2], "big") if len(data) >= 2 else 0
            if i == 0:                                       # index 0 is the I/O system itself
                return 0, (bytes([0, 0, 0, 0]) + MFR.to_bytes(2, "big") + self.device_type.to_bytes(2, "big") + self.device_id.to_bytes(3, "big")
                           + bytes([7]) + self.long_tag.encode("latin-1").ljust(32, b"\x00") + bytes([2, 1]) + MFR.to_bytes(2, "big"))
            if i > len(self.subs):
                return 65, b""
            card, ch, d = self.subs[i - 1]
            return 0, (i.to_bytes(2, "big") + bytes([card, ch]) + MFR.to_bytes(2, "big") + d.device_type.to_bytes(2, "big")
                       + d.device_id.to_bytes(3, "big") + bytes([d.universal_rev]) + d.long_tag.encode("latin-1").ljust(32, b"\x00")
                       + bytes([2, 1]) + MFR.to_bytes(2, "big"))
        if command == 77:
            self.commands.append(77)
            card, ch, _pre, delim = data[0], data[1], data[2], data[3]
            alen = 5 if delim & 0x80 else 1
            addr = data[4:4 + alen]
            icmd, n = data[4 + alen], data[5 + alen]
            idata = data[6 + alen:6 + alen + n]
            sub = next((d for c, k, d in self.subs if c == card and k == ch), None)
            if sub is None:
                return 67, b""
            if alen == 5 and addr[1:] != sub.unique[1:] or alen == 5 and (addr[0] & 0x3F) != sub.unique[0]:
                return 66, b""
            code, rdata = sub.handle(icmd, idata)
            if code < 0:
                return 66, b""
            inner = bytes([code, sub.field_status()]) + rdata
            return 0, bytes([card, ch, 0x86]) + bytes([sub.unique[0]]) + sub.unique[1:] + bytes([icmd, len(inner)]) + inner
        return super().handle(command, data)

    def route(self, address: bytes) -> Device | None:
        for _, _, d in self.subs:
            if len(address) == 5 and (address[0] & 0x3F) == d.unique[0] and address[1:] == d.unique[1:]:
                return d
        return None


def reply_for(devices: list[Device], frame) -> bytes | None:
    """Find the addressed device (by polling address, unique address, or behind an I/O system) and build its ACK."""
    target = None
    for d in devices:
        if frame.is_long:
            if (frame.address[0] & 0x3F) == d.unique[0] and frame.address[1:] == d.unique[1:]:
                target = d
            elif isinstance(d, IoSystem):
                target = target or d.route(frame.address)
        elif (frame.address[0] & 0x3F) == d.polling:
            target = d
        if target:
            break
    if target is None:
        return None
    code, data = target.handle(frame.command, frame.data)
    if code < 0:
        return None
    body = bytes([code, target.field_status()]) + data
    addr = bytes([frame.address[0] & 0x80 | (target.unique[0] if frame.is_long else target.polling)]) + (frame.address[1:] if frame.is_long else b"")
    return build_frame(addr, frame.command, body, ack=True)


def default_devices():
    pt = Device("Wellhead pressure", 0xE1A0, 0x00A101, 0, "PT-101", "PT-101 Wellhead pressure",
                {0: (12, 64, lambda t: round(5400 + 120 * math.sin(t / 30), 2)),     # kPa
                 1: (32, 64, lambda t: round(38.5 + 0.5 * math.sin(t / 60), 2)),     # sensor temperature °C
                 2: (32, 64, lambda t: 31.0)}, lrv=0, urv=10000)
    tt = Device("Separator temperature", 0xE1A1, 0x00A102, 0, "TT-102", "TT-102 Separator temperature",
                {0: (32, 64, lambda t: round(64.2 + 1.5 * math.sin(t / 45), 2)), 1: (32, 64, lambda t: 29.4)}, lrv=0, urv=150)
    ft = Device("Export oil flow", 0xE1A2, 0x00A103, 0, "FT-103", "FT-103 Export oil Coriolis",
                {0: (75, 64, lambda t: round(41250 + 900 * math.sin(t / 50), 1)),    # kg/h
                 1: (92, 64, lambda t: round(842.1 + 0.4 * math.sin(t / 70), 2)),    # kg/m³
                 2: (32, 64, lambda t: round(48.3 + 0.2 * math.sin(t / 80), 2)),
                 3: (61, 64, lambda t: round(1.2e6 + t * 11.4, 1))}, lrv=0, urv=60000)   # totaliser kg
    mux = IoSystem("HART multiplexer", 0xE1AF, 0x00AF01, 0, "MUX-1", "MUX-1 Wellpad HART multiplexer",
                   {0: (57, 0, lambda t: 100.0)}, subs=[(1, 0, pt), (1, 1, tt), (1, 2, ft)])
    gas = Device("H2S detector", 0xE1B0, 0x00B001, 0, "AT-201", "AT-201 H2S gas detector",
                 {0: (139, 64, lambda t: round(max(0.0, 1.2 + 0.8 * math.sin(t / 25)), 2))}, lrv=0, urv=50)
    lt = Device("Tank level", 0xE1C0, 0x00C001, 1, "LT-301", "LT-301 Crude tank level",
                {0: (45, 64, lambda t: round(7.42 + 0.05 * math.sin(t / 90), 3)), 1: (43, 64, lambda t: round(2290 + 15 * math.sin(t / 90), 1))},
                lrv=0, urv=12, universal_rev=6)
    pt2 = Device("Pump discharge", 0xE1C1, 0x00C002, 2, "PT-302", "PT-302 Pump discharge pressure",
                 {0: (7, 64, lambda t: round(18.6 + 0.3 * math.sin(t / 20), 3))}, lrv=0, urv=40, universal_rev=5)
    return mux, gas, [lt, pt2]


class HartIpServer:
    """HART-IP (version 1) on TCP and UDP at the same port number, one per set of devices."""

    def __init__(self, devices: list[Device]):
        self.devices = devices
        self.sessions = 0
        self.messages: list[int] = []

    def answer(self, msg: bytes) -> bytes | None:
        if len(msg) < 8 or msg[1] != 0:
            return None
        ver, _, mid, _, seq, n = msg[0], msg[1], msg[2], msg[3], *struct.unpack(">HH", msg[4:8])
        body = msg[8:n]
        self.messages.append(mid)
        if mid == 0:
            self.sessions += 1
            out = body[:5]
            status = 0
        elif mid in (1, 2):
            out, status = b"", 0
        elif mid == 3:
            try:
                f, _ = parse_frame(body)
            except Exception:                                   # noqa: BLE001
                return bytes([ver, 3, mid, 5]) + struct.pack(">HH", seq, 8)
            out = reply_for(self.devices, f) if f else None
            if out is None:
                return None                                      # nobody answers: the client times out
            status = 0
        else:
            return bytes([ver, 15, mid, 0]) + struct.pack(">HH", seq, 8)
        return bytes([ver, 1, mid, status]) + struct.pack(">HH", seq, 8 + len(out)) + out

    async def start(self, port: int = 0, host: str = "127.0.0.1") -> "HartIpServer":
        self.tcp = await asyncio.start_server(self._tcp, host, port)
        self.port = self.tcp.sockets[0].getsockname()[1]
        loop = asyncio.get_running_loop()
        outer = self

        class Udp(asyncio.DatagramProtocol):
            def connection_made(self, tr):
                self.tr = tr

            def datagram_received(self, data, addr):
                r = outer.answer(data)
                if r:
                    self.tr.sendto(r, addr)
        self.udp, _ = await loop.create_datagram_endpoint(Udp, local_addr=(host, self.port))
        return self

    async def _tcp(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        buf = b""
        try:
            while True:
                data = await r.read(4096)
                if not data:
                    break
                buf += data
                while len(buf) >= 8:
                    n = struct.unpack(">H", buf[6:8])[0]
                    if len(buf) < n:
                        break
                    out = self.answer(buf[:n])
                    buf = buf[n:]
                    if out:
                        w.write(out)
                        await w.drain()
        except (ConnectionError, OSError):
            pass
        w.close()

    def stop(self) -> None:
        self.tcp.close()
        self.udp.close()


class SerialLoop:
    """A HART loop on a 'serial line' (TCP socket): preambles + frames in, preambles + ACK out; optional echo."""

    def __init__(self, devices: list[Device], echo: bool = True):
        self.devices, self.echo = devices, echo

    async def start(self, port: int = 0, host: str = "127.0.0.1") -> "SerialLoop":
        self.server = await asyncio.start_server(self._conn, host, port)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def _conn(self, r, w) -> None:
        buf = b""
        try:
            while True:
                data = await r.read(1024)
                if not data:
                    break
                buf += data
                while buf:
                    try:
                        f, used = parse_frame(buf)
                    except Exception:                             # noqa: BLE001
                        buf = buf[1:]
                        continue
                    if f is None:
                        break
                    raw = buf[:used]
                    buf = buf[used:]
                    if self.echo:
                        w.write(raw)
                    out = reply_for(self.devices, f)
                    await asyncio.sleep(0.02)
                    if out:
                        w.write(b"\xFF" * 5 + out)
                    await w.drain()
        except (ConnectionError, OSError):
            pass
        w.close()

    def stop(self) -> None:
        self.server.close()


async def main(port_ip: int = 5094, port_gas: int = 5095, port_serial: int = 15096):
    mux, gas, loop_devs = default_devices()
    a = await HartIpServer([mux]).start(port_ip, "0.0.0.0")
    b = await HartIpServer([gas]).start(port_gas, "0.0.0.0")
    c = await SerialLoop(loop_devs).start(port_serial, "0.0.0.0")
    print(f"HART-IP multiplexer on {a.port} (TCP and UDP), gas detector on {b.port}, serial loop on socket://127.0.0.1:{c.port}")
    await asyncio.Event().wait()


if __name__ == "__main__":
    _ = checksum
    asyncio.run(main())
