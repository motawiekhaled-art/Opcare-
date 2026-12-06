"""A simulated CAN bus for the CAN connector's tests and the demo: one virtual bus reached through the gateways the
connector supports, with nodes on it.

Gateways (TCP servers on 127.0.0.1):
    canet   13-byte binary frames (USR-CANET200 style), also over UDP when started with udp_to=(host, port)
    slcan   Lawicel ASCII (C / Sn / O / L commands; frames t / T); in listen-only mode ("L") transmissions are refused
    ydraw   Yacht Devices RAW text lines (shared with the NMEA 2000 simulator)

Nodes:
    genset ECU, J1939 source address 0: EEC1, EEC2, ET1, EFL/P1, LFE, VEP1, IC1, AMB, GAAC, GTACP broadcast; HOURS and
        LFC only on request (PGN 59904); DM1 with two active faults sent with the transport protocol (BAM)
    dash ECU, source address 23: DD (fuel level)
    CANopen I/O node 5: boot-up, heartbeat (operational), TPDO1 (two analog inputs, digital inputs), TPDO2 (counter,
        REAL32 temperature), an SDO server with identity, mapping and application objects (expedited and segmented
        upload); every SDO download, NMT command or RPDO it receives is refused and recorded
    body controller, 11-bit id 0x3E8, signals of DBC_TEXT (Intel and Motorola byte order, signed), and a multiplexed
        29-bit message 0x18FF50E5

Everything a client sends is recorded: `received` (all), `refused` (anything but a J1939 request / address claim or an
SDO upload request), so tests can check that the connector stayed read-only.

    python vehicle_bus.py      # canet on 4001, slcan on 4002, ydraw on 4003
"""
from __future__ import annotations

import asyncio
import math
import struct
import sys
import os
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../../connectors/sdk-python"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../../connectors/can"))
from opcare_connector_sdk import canbus as CB  # noqa: E402
from can_connector import dbc as DBC  # noqa: E402
from can_connector import j1939 as J  # noqa: E402

GENSET_SA, DASH_SA, NODE = 0, 23, 5
DBC_TEXT = '''VERSION ""

NS_ :

BS_:

BU_: BCM GW

BO_ 1000 BodyStatus: 8 BCM
 SG_ BatterySoc : 0|8@1+ (0.5,0) [0|100] "%" GW
 SG_ VehicleSpeed : 15|16@0+ (0.01,0) [0|300] "km/h" GW
 SG_ CabinTemp : 24|8@1- (1,0) [-40|80] "degC" GW
 SG_ DoorOpen : 32|1@1+ (1,0) [0|1] "" GW
 SG_ Odometer : 47|24@0+ (0.1,0) [0|1677721] "km" GW

BO_ 2566869221 HydraulicPack: 8 BCM
 SG_ Page M : 0|8@1+ (1,0) [0|2] "" GW
 SG_ PumpPressure m1 : 8|16@1+ (0.1,0) [0|400] "bar" GW
 SG_ OilTemp m1 : 24|8@1- (1,0) [-40|150] "degC" GW
 SG_ ValveCurrent m2 : 8|16@1+ (1,0) [0|2000] "mA" GW

CM_ SG_ 1000 BatterySoc "State of charge of the traction battery";
CM_ SG_ 1000 VehicleSpeed "Vehicle speed from the body controller";
VAL_ 1000 DoorOpen 0 "Closed" 1 "Open" ;
'''
OD = {(0x1000, 0): ("u32", 0x000F0191), (0x1001, 0): ("u8", 0), (0x1008, 0): ("string", "Opcare IO-8 simulated node"),
      (0x1009, 0): ("string", "HW 2.1"), (0x100A, 0): ("string", "FW 4.3.7"), (0x1017, 0): ("u16", 1000),
      (0x1018, 0): ("u8", 4), (0x1018, 1): ("u32", 0x000004F1), (0x1018, 2): ("u32", 0x00010008), (0x1018, 3): ("u32", 0x00020001),
      (0x1018, 4): ("u32", 26120531),
      (0x1A00, 0): ("u8", 3), (0x1A00, 1): ("u32", 0x64010110), (0x1A00, 2): ("u32", 0x64010210), (0x1A00, 3): ("u32", 0x60000110),
      (0x1A01, 0): ("u8", 2), (0x1A01, 1): ("u32", 0x20010020), (0x1A01, 2): ("u32", 0x20020020),
      (0x2003, 0): ("string", "Pump room west, cabinet 2")}
FMT = {"u8": "<B", "u16": "<H", "u32": "<I", "i16": "<h", "i32": "<i", "f32": "<f"}


class Bus:
    """The shared bus: nodes and gateway clients; every frame goes to everyone but its sender."""

    def __init__(self):
        self.clients: list = []
        self.nodes: list = []
        self.received: list[CB.CanFrame] = []
        self.refused: list[str] = []

    def broadcast(self, f: CB.CanFrame, origin=None) -> None:
        for c in self.clients:
            if c is not origin:
                c.deliver(f)
        for n in self.nodes:
            if n is not origin:
                n.on_frame(f)

    def from_client(self, f: CB.CanFrame, client) -> None:
        self.received.append(f)
        ok = False
        if f.extended:
            prio, pgn, sa, da = CB.j1939_split(f.can_id)
            ok = pgn in (J.REQUEST, J.ADDRESS_CLAIM)
        elif 0x600 < f.can_id <= 0x67F and f.data and f.data[0] in (0x40, 0x60, 0x70):
            ok = True
        if not ok:
            self.refused.append(str(f))
        self.broadcast(f, client)


class Client:
    def __init__(self, bus: Bus, kind: str, writer):
        self.bus, self.kind, self.writer = bus, kind, writer
        self.listen_only = False
        self.open = kind != "slcan"

    def deliver(self, f: CB.CanFrame) -> None:
        if not self.open:
            return
        enc = {"canet": CB.canet_encode, "slcan": CB.slcan_encode}.get(self.kind)
        if self.kind == "ydraw":
            t = time.strftime("%H:%M:%S", time.gmtime(f.ts or time.time())) + f".{int((f.ts or time.time()) % 1 * 1000):03d}"
            data = f"{t} R {f.can_id:08X} {f.data.hex(' ').upper()}\r\n".encode()
        else:
            data = enc(f)
        try:
            self.writer.write(data)
        except (ConnectionError, OSError, RuntimeError):
            pass


class Node:
    def __init__(self, bus: Bus):
        self.bus = bus
        bus.nodes.append(self)

    def send(self, f: CB.CanFrame) -> None:
        f.ts = time.time()
        self.bus.broadcast(f, self)

    def on_frame(self, f: CB.CanFrame) -> None:
        pass


class GensetEcu(Node):
    def __init__(self, bus: Bus, dtcs=((100, 1, 3), (110, 0, 1))):
        super().__init__(bus)
        self.dtcs = list(dtcs)
        self.lamps = {"amber": 1}
        self.requests: list[int] = []
        self.hours, self.fuel = 12345.6, 98765.5
        self.t0 = time.time()

    def j(self, pgn: int, data: bytes, sa: int = GENSET_SA, prio: int = 6) -> None:
        if len(data) <= 8:
            self.send(CB.CanFrame(CB.j1939_id(pgn, sa, prio), data.ljust(8, b"\xff")))
            return
        n = (len(data) + 6) // 7                                       # transport protocol, broadcast (BAM)
        self.send(CB.CanFrame(CB.j1939_id(0xEC00, sa, 7), bytes([0x20, len(data) & 0xFF, len(data) >> 8, n, 0xFF]) + pgn.to_bytes(3, "little")))
        for i in range(n):
            self.send(CB.CanFrame(CB.j1939_id(0xEB00, sa, 7), bytes([i + 1]) + data[i * 7:i * 7 + 7].ljust(7, b"\xff")))

    def values(self, t: float) -> dict:
        e = t - self.t0
        return {"rpm": 1500 + 6 * math.sin(e / 3), "load": 62 + 8 * math.sin(e / 40), "coolant": 84 + 2 * math.sin(e / 60),
                "oil_p": 420 + 12 * math.sin(e / 20), "oil_t": 96.5 + math.sin(e / 50), "fuel_rate": 31.5 + 3 * math.sin(e / 40),
                "batt": 27.6 + 0.1 * math.sin(e / 30), "boost": 182 + 6 * math.sin(e / 25), "volt_ll": 400 + 2 * math.sin(e / 15),
                "freq": 50 + 0.05 * math.sin(e / 7), "amps": 410 + 30 * math.sin(e / 40), "kw": 255000 + 20000 * math.sin(e / 40)}

    def frames(self, tick: int) -> None:
        v = self.values(time.time())
        rpm = int(v["rpm"] / 0.125)
        self.j(61444, bytes([0xF1, 125 + 60, 125 + int(v["load"]), rpm & 0xFF, rpm >> 8, 0x00, 0xFF, 0xFF]), prio=3)
        if tick % 2 == 0:
            self.j(61443, bytes([0xFF, 0xFF, int(v["load"]), 0xFF, 0xFF, 0xFF, 0xFF, 0xFF]), prio=3)
            ot = int((v["oil_t"] + 273) / 0.03125)
            self.j(65263, bytes([0xFF, 0xFF, 220, int(v["oil_p"] / 4), 0xFF, 0xFF, 0xFF, 230]))
            gaac_v, gaac_f = int(v["volt_ll"]), int(v["freq"] * 128)
            self.j(65030, struct.pack("<HHHH", gaac_v, int(gaac_v / 1.732), gaac_f, int(v["amps"])))
            self.j(65029, struct.pack("<II", int(v["kw"]) + 2000000000, int(v["kw"] / 0.8) + 2000000000))
            self.j(65266, struct.pack("<HH", int(v["fuel_rate"] / 0.05), 0xFFFF) + b"\xff\xff\xff\xff")
            self.j(65270, bytes([0xFF, int(v["boost"] / 2), 40 + 52, 0xFF, 0xFF]) + struct.pack("<H", int((480 + 273) / 0.03125)) + b"\xff")
        if tick % 10 == 0:
            ot = int((v["oil_t"] + 273) / 0.03125)
            self.j(65262, bytes([int(v["coolant"]) + 40, 45 + 40, ot & 0xFF, ot >> 8, 0xFF, 0xFF, 0xFF, 0xFF]))
            self.j(65271, struct.pack("<BBHH", 0xFF, 0xFF, int(28.2 / 0.05), int(v["batt"] / 0.05)) + b"\xff\xff")
            self.j(65269, bytes([int(100.8 / 0.5), 0xFF, 0xFF]) + struct.pack("<H", int((31.5 + 273) / 0.03125)) + b"\xff\xff\xff")
            self.j(J.DM1, J.encode_dm1(self.lamps, self.dtcs))
            self.hours += 1 / 3600
            self.fuel += v["fuel_rate"] / 3600

    def on_frame(self, f: CB.CanFrame) -> None:
        if not f.extended:
            return
        prio, pgn, sa, da = CB.j1939_split(f.can_id)
        if pgn == J.REQUEST and da in (GENSET_SA, 255) and len(f.data) >= 3:
            want = int.from_bytes(f.data[:3], "little")
            self.requests.append(want)
            if want == 65253:
                self.j(65253, struct.pack("<II", int(self.hours / 0.05), int(4123456)))
            elif want == 65257:
                self.j(65257, struct.pack("<II", int(52.5 / 0.5), int(self.fuel / 0.5)))


class DashEcu(Node):
    def frames(self, tick: int) -> None:
        if tick % 10 == 3:
            level = 71.2 - (time.time() % 3600) / 3600 * 2
            self.send(CB.CanFrame(CB.j1939_id(65276, DASH_SA), bytes([0xFF, int(level / 0.4), 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF])))


class CanopenNode(Node):
    """CiA 301 slave, node 5: answers SDO upload; refuses (and records) everything that would change it."""

    def __init__(self, bus: Bus, node: int = NODE):
        super().__init__(bus)
        self.node = node
        self.counter = 0
        self.segments: dict | None = None
        self.uploads: list[tuple[int, int]] = []
        self.started = False

    def value(self, idx: int, sub: int):
        t = time.time()
        if (idx, sub) == (0x6401, 1):
            return "i16", int(1200 + 300 * math.sin(t / 20))
        if (idx, sub) == (0x6401, 2):
            return "i16", int(-150 + 40 * math.sin(t / 9))
        if (idx, sub) == (0x6000, 1):
            return "u8", 0b00100101
        if (idx, sub) == (0x2001, 0):
            return "u32", self.counter
        if (idx, sub) == (0x2002, 0):
            return "f32", 41.25 + math.sin(t / 30)
        return OD.get((idx, sub), (None, None))

    def frames(self, tick: int) -> None:
        if not self.started:
            self.started = True
            self.send(CB.CanFrame(0x700 + self.node, b"\x00", False))                       # boot-up
        if tick % 10 == 5:
            self.send(CB.CanFrame(0x700 + self.node, b"\x05", False))                       # heartbeat: operational
        if tick % 2 == 0:
            a1, a2, di = self.value(0x6401, 1)[1], self.value(0x6401, 2)[1], self.value(0x6000, 1)[1]
            self.send(CB.CanFrame(0x180 + self.node, struct.pack("<hhB", a1, a2, di) + b"\x00", False))
            self.counter += 1
            self.send(CB.CanFrame(0x280 + self.node, struct.pack("<If", self.counter, self.value(0x2002, 0)[1]), False))

    def emcy(self, code: int, reg: int = 0x01) -> None:
        self.send(CB.CanFrame(0x080 + self.node, struct.pack("<HB", code, reg) + b"\x00" * 5, False))

    def _abort(self, idx: int, sub: int, code: int) -> None:
        self.send(CB.CanFrame(0x580 + self.node, struct.pack("<BHBI", 0x80, idx, sub, code), False))

    def on_frame(self, f: CB.CanFrame) -> None:
        if f.extended:
            return
        if f.can_id == 0x000 or f.can_id == 0x200 + self.node or f.can_id == 0x300 + self.node:
            return                                                     # NMT / RPDO: recorded as refused by the bus
        if f.can_id != 0x600 + self.node or not f.data:
            return
        cs = f.data[0]
        if cs == 0x40:
            idx, sub = f.data[1] | f.data[2] << 8, f.data[3]
            kind, v = self.value(idx, sub)
            if kind is None:
                self._abort(idx, sub, 0x06020000 if (idx, 0) not in OD and idx not in (0x6401, 0x6000, 0x2001, 0x2002) else 0x06090011)
                return
            self.uploads.append((idx, sub))
            raw = v.encode("latin-1") if kind == "string" else struct.pack(FMT[kind], v)
            if len(raw) <= 4:
                self.send(CB.CanFrame(0x580 + self.node, bytes([0x43 | (4 - len(raw)) << 2, idx & 0xFF, idx >> 8, sub]) + raw.ljust(4, b"\x00"), False))
            else:
                self.segments = {"data": raw, "pos": 0, "toggle": 0}
                self.send(CB.CanFrame(0x580 + self.node, struct.pack("<BHBI", 0x41, idx, sub, len(raw)), False))
        elif cs in (0x60, 0x70) and self.segments:
            s = self.segments
            chunk = s["data"][s["pos"]:s["pos"] + 7]
            s["pos"] += len(chunk)
            last = s["pos"] >= len(s["data"])
            self.send(CB.CanFrame(0x580 + self.node, bytes([(cs & 0x10) | ((7 - len(chunk)) << 1) | (1 if last else 0)]) + chunk.ljust(7, b"\x00"), False))
            if last:
                self.segments = None
        else:
            self._abort(f.data[1] | f.data[2] << 8, f.data[3] if len(f.data) > 3 else 0, 0x06010002)   # attempt to write a read-only object


class BodyController(Node):
    def frames(self, tick: int) -> None:
        t = time.time()
        d = bytearray(8)
        DBC.insert(d, int((78.5 + 2 * math.sin(t / 60)) / 0.5), 0, 8)
        DBC.insert(d, int((42.3 + 5 * math.sin(t / 20)) / 0.01), 15, 16, "big_endian")
        DBC.insert(d, -3 & 0xFF if int(t / 30) % 2 else 21, 24, 8)
        DBC.insert(d, int(t / 45) % 2, 32, 1)
        DBC.insert(d, 123456, 47, 24, "big_endian")
        self.send(CB.CanFrame(1000, bytes(d), False))
        if tick % 5 == 0:
            m = bytearray(8)
            page = 1 + (tick // 5) % 2
            DBC.insert(m, page, 0, 8)
            if page == 1:
                DBC.insert(m, int(185.5 / 0.1), 8, 16)
                DBC.insert(m, 63, 24, 8)
            else:
                DBC.insert(m, 640, 8, 16)
            self.send(CB.CanFrame(0x18FF50E5, bytes(m), True))


class VehicleBus:
    def __init__(self, period_s: float = 0.1, dtcs=((100, 1, 3), (110, 0, 1))):
        self.bus = Bus()
        self.genset = GensetEcu(self.bus, dtcs)
        self.dash = DashEcu(self.bus)
        self.node = CanopenNode(self.bus)
        self.body = BodyController(self.bus)
        self.period = period_s
        self.servers, self.ports, self.task, self.udp = [], {}, None, None

    async def start(self, canet: int = 0, slcan: int = 0, ydraw: int = 0, host: str = "127.0.0.1", udp_to=None, udp_port: int = 0) -> "VehicleBus":
        for kind, port in (("canet", canet), ("slcan", slcan), ("ydraw", ydraw)):
            srv = await asyncio.start_server(lambda r, w, k=kind: self._client(k, r, w), host, port)
            self.servers.append(srv)
            self.ports[kind] = srv.sockets[0].getsockname()[1]
        if udp_to:
            await self._udp(udp_to, udp_port, host)
        self.task = asyncio.create_task(self._tick())
        return self

    async def _udp(self, to, port: int, host: str) -> None:
        sim = self

        class UdpClient(asyncio.DatagramProtocol):
            def connection_made(self, transport):
                self.t = transport

            def datagram_received(self, data, addr):
                for i in range(0, len(data) - 12, 13):
                    sim.bus.from_client(CB.canet_decode(data[i:i + 13], time.time()), self.client)

        proto = UdpClient()
        transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(lambda: proto, local_addr=(host, port))
        self.ports["udp"] = transport.get_extra_info("sockname")[1]

        class W:
            def write(self, data):
                transport.sendto(data, to)
        proto.client = Client(self.bus, "canet", W())
        self.bus.clients.append(proto.client)
        self.udp = transport

    async def _client(self, kind: str, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        c = Client(self.bus, kind, w)
        self.bus.clients.append(c)
        buf = b""
        try:
            while True:
                data = await r.read(4096)
                if not data:
                    break
                buf += data
                now = time.time()
                if kind == "canet":
                    while len(buf) >= 13:
                        self.bus.from_client(CB.canet_decode(buf[:13], now), c)
                        buf = buf[13:]
                    continue
                sep = b"\r" if kind == "slcan" else b"\n"
                *lines, buf = buf.split(sep)
                for ln in lines:
                    ln = ln.strip()
                    if kind == "slcan":
                        if ln in (b"O", b"L"):
                            c.open, c.listen_only = True, ln == b"L"
                            w.write(b"\r")
                            continue
                        if ln == b"C":
                            c.open = False
                            w.write(b"\r")
                            continue
                        if ln[:1] == b"S":
                            w.write(b"\r")
                            continue
                        f = CB.slcan_decode(ln, now)
                        if f is None:
                            continue
                        if c.listen_only:
                            self.bus.refused.append("transmit in listen-only mode: " + str(f))
                            w.write(b"\x07")
                            continue
                        self.bus.from_client(f, c)
                    else:
                        parts = ln.decode().split()
                        if len(parts) >= 1:
                            self.bus.from_client(CB.CanFrame(int(parts[0], 16), bytes(int(x, 16) for x in parts[1:9]), True, now), c)
        except (ConnectionError, OSError, ValueError):
            pass
        finally:
            if c in self.bus.clients:
                self.bus.clients.remove(c)
            w.close()

    async def _tick(self) -> None:
        tick = 0
        while True:
            for n in self.bus.nodes:
                if hasattr(n, "frames"):
                    n.frames(tick)
            tick += 1
            await asyncio.sleep(self.period)

    def stop(self) -> None:
        if self.task:
            self.task.cancel()
        for s in self.servers:
            s.close()
        if self.udp:
            self.udp.close()
        for c in list(self.bus.clients):
            try:
                c.writer.close()
            except (AttributeError, OSError, RuntimeError):
                pass


if __name__ == "__main__":
    async def main():
        v = await VehicleBus().start(4001, 4002, 4003)
        print(f"CAN bus: canet tcp/{v.ports['canet']}, slcan tcp/{v.ports['slcan']}, ydraw tcp/{v.ports['ydraw']}")
        await asyncio.Event().wait()
    asyncio.run(main())
