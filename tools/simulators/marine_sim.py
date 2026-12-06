"""Simulated marine data for the NMEA 2000 and AIS connectors' tests and the demo.

NmeaNetwork: an NMEA 2000 network of a supply vessel near Port Said, reached through
    ydraw      a Yacht Devices YDWG-02 RAW server (TCP; and UDP datagrams to a given address)
    actisense  an Actisense NGT-1 over TCP (BST binary: messages already reassembled; command 0xA1 sets "receive all")
Devices (source address: device): 3 GNSS receiver (129025, 129026, 129029 fast packet, 126992), 10 twin-engine
gateway (127488 and 127489 for engines 0 and 1), 21 tank sensor (127505: fuel 0 and 1, fresh water 0), 30 battery
monitor (127508: house 0, start 1), 40 multisensor (128267 depth, 128259 speed, 130306 wind, 130310 environment,
130312 engine room temperature, 127250 heading). Every device answers an ISO request (59904) for its address claim
(60928) and product information (126996).
Everything a client sends is recorded: `received`; `refused` gets anything but an ISO request, an address claim or
the Actisense "receive all" command.

AisFeed: !AIVDM sentences of six vessels and stations around the port (class A with static data, class B with
static data, a base station, an aid to navigation), over TCP (server) and UDP (to a given address).

    python marine_sim.py
"""
from __future__ import annotations

import asyncio
import datetime as dt
import math
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../../connectors/sdk-python"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../../connectors/nmea2000"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../../connectors/ais"))
from opcare_connector_sdk import canbus as CB  # noqa: E402
from nmea2000_connector import pgns as P  # noqa: E402
from nmea2000_connector.link import FAST, BstParser, Message, bst_n2k  # noqa: E402
from ais_connector import ais as A  # noqa: E402

BASE = (31.2654, 32.3015)                      # Port Said, Egypt
DEVICES = {3: ("Opcare GNSS-20 (sim)", 145), 10: ("Opcare twin engine gateway (sim)", 140), 21: ("Opcare tank sensor (sim)", 150),
           30: ("Opcare battery monitor (sim)", 170), 40: ("Opcare multisensor (sim)", 130)}
CLASS_OF = {3: 60, 10: 50, 21: 80, 30: 35, 40: 85}


def vessel(t: float) -> dict:
    """The supply vessel at epoch t: steaming slowly in a large circle off the port."""
    a = (t / 900) % (2 * math.pi)
    lat, lon = BASE[0] + 0.02 * math.sin(a), BASE[1] + 0.025 * math.cos(a)
    cog = (math.degrees(math.atan2(math.cos(a) * 0.02, -math.sin(a) * 0.025 * math.cos(math.radians(BASE[0])))) + 360) % 360
    return {"lat": lat, "lon": lon, "cog": cog, "sog": 8.4 + 0.3 * math.sin(t / 50), "heading": (cog + 2) % 360,
            "rpm": [1650 + 20 * math.sin(t / 30), 1640 + 20 * math.sin(t / 31)], "depth": 18.5 + 2 * math.sin(t / 120),
            "wind": 14.2 + 3 * math.sin(t / 40), "wind_angle": (35 + 10 * math.sin(t / 60)) % 360, "water_t": 21.4, "air_t": 24.8 + math.sin(t / 600)}


class NmeaNetwork:
    def __init__(self, period_s: float = 0.25):
        self.period = period_s
        self.clients: list = []
        self.received: list[str] = []
        self.refused: list[str] = []
        self.requests: list[int] = []
        self.servers, self.ports, self.task, self.udp = [], {}, None, None
        self.seq = 0
        self.fuel = [78.0, 74.5]

    # ------------------------------------------------------------ sending
    def emit(self, pgn: int, src: int, data: bytes, prio: int = 2, dest: int = 255) -> None:
        m = Message(pgn, src, dest, prio, data, time.time())
        frames = []
        if pgn in FAST and len(data) > 8:
            self.seq = (self.seq + 1) % 8
            frames = CB.fast_packet_frames(data, self.seq)
        elif pgn in FAST:
            frames = CB.fast_packet_frames(data, self.seq)
        else:
            frames = [data.ljust(8, b"\xff")]
        can_id = CB.j1939_id(pgn, src, prio, dest)
        for c in list(self.clients):
            try:
                if c["kind"] == "actisense":
                    if c.get("receive_all"):
                        c["w"].write(bst_n2k(m))
                else:
                    t = time.strftime("%H:%M:%S", time.gmtime()) + f".{int(time.time() % 1 * 1000):03d}"
                    c["w"].write(b"".join(f"{t} R {can_id:08X} {fr.hex(' ').upper()}\r\n".encode() for fr in frames))
            except (ConnectionError, OSError, RuntimeError):
                pass

    def n2k(self, pgn: int, src: int, values: dict, prio: int = 2) -> None:
        self.emit(pgn, src, P.encode(pgn, values), prio)

    def claims(self) -> None:
        for src, (model, function) in DEVICES.items():
            name = (10000 + src) | (2046 << 21) | (function << 40) | (CLASS_OF[src] << 49) | (4 << 60) | (1 << 63)
            self.emit(P.ADDRESS_CLAIM, src, name.to_bytes(8, "little"), 6)

    def products(self) -> None:
        for src, (model, _) in DEVICES.items():
            self.n2k(P.PRODUCT_INFO, src, {"nmea2000_version": 2.1, "product_code": 9000 + src, "model_id": model, "software_version": "3.1.4",
                                           "model_version": "rev B", "serial_code": f"OPC-{src:03d}-2026", "certification_level": 1, "load_equivalency": 1}, 6)

    def frames(self, tick: int) -> None:
        t = time.time()
        v = vessel(t)
        self.n2k(129025, 3, {"latitude": v["lat"], "longitude": v["lon"]})
        self.n2k(129026, 3, {"sid": tick % 250, "cog_reference": "true", "cog": v["cog"], "sog": v["sog"]})
        self.n2k(127250, 40, {"heading": v["heading"], "reference": "true"})
        for e in (0, 1):
            self.n2k(127488, 10, {"instance": e, "speed": v["rpm"][e], "boost_pressure": 165 + 5 * e})
        if tick % 4 == 0:
            now = dt.datetime.now(dt.timezone.utc)
            self.n2k(129029, 3, {"date": (now.date() - dt.date(1970, 1, 1)).days, "time": now.hour * 3600 + now.minute * 60 + now.second,
                                 "latitude": v["lat"], "longitude": v["lon"], "altitude": 14.2, "gnss_type": 0, "method": "GNSS fix", "integrity": 0,
                                 "satellites": 12, "hdop": 0.7, "pdop": 1.3, "geoidal_separation": 17.3, "reference_stations": 0}, 3)
            for e in (0, 1):
                self.n2k(127489, 10, {"instance": e, "oil_pressure": 410 + 8 * e, "oil_temperature": 96.5, "temperature": 82.4 + e,
                                      "alternator_potential": 28.2, "fuel_rate": 61.5 + e, "total_hours": 8123.4 + e * 12 + t % 3600 / 3600,
                                      "coolant_pressure": 120, "fuel_pressure": 350, "discrete_status_1": 0, "discrete_status_2": 0, "load": 68, "torque": 61})
            self.n2k(128267, 40, {"depth": v["depth"], "offset": -0.8, "range": 20}, 3)
            self.n2k(128259, 40, {"speed_water": v["sog"] - 0.3, "speed_ground": v["sog"]})
            self.n2k(130306, 40, {"wind_speed": v["wind"], "wind_angle": v["wind_angle"], "reference": "apparent"})
            self.n2k(130310, 40, {"water_temperature": v["water_t"], "air_temperature": v["air_t"], "pressure": 101.3}, 5)
            self.n2k(130312, 40, {"instance": 0, "source": "engine room", "temperature": 38.5 + math.sin(t / 90)}, 5)
            self.n2k(127508, 30, {"instance": 0, "voltage": 26.4 + 0.1 * math.sin(t / 30), "current": -18.5, "temperature": 24.0}, 6)
            self.n2k(127508, 30, {"instance": 1, "voltage": 25.9, "current": 1.2, "temperature": 26.0}, 6)
        if tick % 8 == 0:
            self.fuel = [max(5, f - 0.002) for f in self.fuel]
            self.n2k(127505, 21, {"instance": 0, "fluid_type": "fuel", "level": self.fuel[0], "capacity": 24000}, 6)
            self.n2k(127505, 21, {"instance": 1, "fluid_type": "fuel", "level": self.fuel[1], "capacity": 24000}, 6)
            self.n2k(127505, 21, {"instance": 0, "fluid_type": "fresh water", "level": 63.0, "capacity": 12000}, 6)
            now = dt.datetime.now(dt.timezone.utc)
            self.n2k(126992, 3, {"source": 0, "date": (now.date() - dt.date(1970, 1, 1)).days, "time": now.hour * 3600 + now.minute * 60 + now.second}, 3)

    # ------------------------------------------------------------ receiving
    def from_client(self, desc: str, pgn: int, data: bytes) -> None:
        self.received.append(desc)
        if pgn == P.ISO_REQUEST and len(data) >= 3:
            want = int.from_bytes(data[:3], "little")
            self.requests.append(want)
            if want == P.ADDRESS_CLAIM:
                self.claims()
            elif want == P.PRODUCT_INFO:
                self.products()
            elif want not in (P.ADDRESS_CLAIM, P.PRODUCT_INFO):
                self.refused.append(desc)
        elif pgn != P.ADDRESS_CLAIM:
            self.refused.append(desc)

    async def _client(self, kind: str, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        c = {"kind": kind, "w": w, "receive_all": False}
        self.clients.append(c)
        buf, parser = b"", BstParser()
        try:
            while True:
                data = await r.read(4096)
                if not data:
                    break
                if kind == "actisense":
                    for cmd, p in parser.feed(data):
                        if cmd == 0xA1 and p == bytes([0x11, 0x02, 0x00]):
                            c["receive_all"] = True
                            self.received.append("actisense receive all")
                        elif cmd == 0x94 and len(p) >= 6:
                            self.from_client(f"actisense send {p.hex()}", p[1] | p[2] << 8 | p[3] << 16, p[6:6 + p[5]])
                        else:
                            self.received.append(f"actisense command {cmd:02X}")
                            self.refused.append(f"actisense command {cmd:02X} {p.hex()}")
                    continue
                buf += data
                *lines, buf = buf.replace(b"\r", b"").split(b"\n")
                for ln in lines:
                    parts = ln.decode().split()
                    if parts:
                        can_id = int(parts[0], 16)
                        _, pgn, _, _ = CB.j1939_split(can_id)
                        self.from_client(f"ydraw {ln.decode()}", pgn, bytes(int(x, 16) for x in parts[1:9]))
        except (ConnectionError, OSError, ValueError):
            pass
        finally:
            if c in self.clients:
                self.clients.remove(c)
            w.close()

    async def start(self, ydraw: int = 0, actisense: int = 0, host: str = "127.0.0.1", udp_to=None) -> "NmeaNetwork":
        for kind, port in (("ydraw", ydraw), ("actisense", actisense)):
            srv = await asyncio.start_server(lambda r, w, k=kind: self._client(k, r, w), host, port)
            self.servers.append(srv)
            self.ports[kind] = srv.sockets[0].getsockname()[1]
        if udp_to:
            transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(asyncio.DatagramProtocol, local_addr=(host, 0))
            self.udp = transport

            class W:
                def write(self, data):
                    transport.sendto(data, udp_to)
            self.clients.append({"kind": "ydraw", "w": W()})
        self.task = asyncio.create_task(self._tick())
        return self

    async def _tick(self) -> None:
        tick = 0
        self.claims()
        while True:
            self.frames(tick)
            tick += 1
            await asyncio.sleep(self.period)

    def stop(self) -> None:
        if self.task:
            self.task.cancel()
        for s in self.servers:
            s.close()
        if self.udp:
            self.udp.close()
        for c in list(self.clients):
            try:
                c["w"].close()
            except (AttributeError, OSError, RuntimeError):
                pass


# ---------------------------------------------------------------------------------------------------------- AIS
SHIPS = [  # mmsi, name, call sign, IMO, type, length (bow, stern), beam (port, starboard), draught, destination, class, speed kn, radius deg
    (622123456, "OPCARE PIONEER", "SUFG2", 9876543, 80, (150, 30), (15, 15), 9.8, "PORT SAID EAST", "A", 11.5, 0.035),
    (636091234, "NILE STAR", "D5AB7", 9412345, 70, (160, 40), (16, 16), 11.2, "EGPSE", "A", 13.2, 0.05),
    (622001122, "MARINER 7", "SUAB3", 9734561, 52, (25, 7), (5, 5), 3.4, "PORT SAID", "A", 7.1, 0.012),
    (538007788, "ATLAS SPIRIT", "V7XY9", 9654321, 80, (200, 50), (22, 22), 12.6, "SUEZ CANAL N", "A", 0.0, 0.0),
    (622999001, "SEA BREEZE", "SU1234", 0, 37, (8, 4), (2, 2), 1.2, "", "B", 6.1, 0.01),
]
BASE_STATION, ATON = (2622001, 31.2589, 32.3049), (992626012, 25, "PSE BUOY 12", 31.2710, 32.3200)


class AisFeed:
    def __init__(self, interval_s: float = 1.0):
        self.interval = interval_s
        self.writers: list = []
        self.server, self.task, self.udp, self.port = None, None, None, None
        self.udp_to = None
        self.received = b""
        self.seq = 0

    def ship(self, k: int, t: float) -> tuple:
        mmsi, name, cs, imo, typ, lon_, bm, dr, dest, cls, sp, rad = SHIPS[k]
        a = (t / (300 + 120 * k) + k) % (2 * math.pi)
        lat, lon = BASE[0] + 0.03 + rad * math.sin(a) + 0.01 * k, BASE[1] + rad * math.cos(a) - 0.01 * k
        cog = (math.degrees(a) + 90) % 360 if sp else 0.0
        return mmsi, lat, lon, sp, cog

    def sentences(self, t: float, full: bool) -> list[str]:
        out = []
        for k, s in enumerate(SHIPS):
            mmsi, lat, lon, sp, cog = self.ship(k, t)
            if s[9] == "A":
                out += A.sentences(A.encode_position(mmsi, lat, lon, sp, cog, int(cog) if sp else 511, 0 if sp else 5, 1), channel="AB"[k % 2])
                if full:
                    self.seq = (self.seq + 1) % 10
                    out += A.sentences(A.encode_static(mmsi, s[3], s[2], s[1], s[4], *s[5], *s[6], (12, 7, 14, 30), s[7], s[8]), seq=self.seq)
            else:
                out += A.sentences(A.encode_class_b(mmsi, lat, lon, sp, cog), channel="B")
                if full:
                    out += A.sentences(A.encode_static_b(mmsi, 0, name=s[1]))
                    out += A.sentences(A.encode_static_b(mmsi, 1, ship_type=s[4], callsign=s[2], dims=(*s[5], *s[6])))
        if full:
            out += A.sentences(A.encode_base_station(BASE_STATION[0], BASE_STATION[1], BASE_STATION[2], dt.datetime.now(dt.timezone.utc)))
            out += A.sentences(A.encode_aton(ATON[0], ATON[1], ATON[2], ATON[3], ATON[4]))
        return out

    async def _client(self, r, w) -> None:
        self.writers.append(w)
        try:
            while True:
                d = await r.read(1024)
                if not d:
                    break
                self.received += d
        except (ConnectionError, OSError):
            pass
        finally:
            if w in self.writers:
                self.writers.remove(w)

    async def start(self, port: int = 0, host: str = "127.0.0.1", udp_to=None) -> "AisFeed":
        self.server = await asyncio.start_server(self._client, host, port)
        self.port = self.server.sockets[0].getsockname()[1]
        if udp_to:
            self.udp, _ = await asyncio.get_running_loop().create_datagram_endpoint(asyncio.DatagramProtocol, local_addr=(host, 0))
            self.udp_to = udp_to
        self.task = asyncio.create_task(self._tick())
        return self

    async def _tick(self) -> None:
        n = 0
        while True:
            lines = self.sentences(time.time(), n % 5 == 0)
            data = "".join(s + "\r\n" for s in lines).encode()
            for w in list(self.writers):
                try:
                    w.write(data)
                except (ConnectionError, OSError, RuntimeError):
                    pass
            if self.udp:
                for s in lines:
                    self.udp.sendto((s + "\r\n").encode(), self.udp_to)
            n += 1
            await asyncio.sleep(self.interval)

    def stop(self) -> None:
        if self.task:
            self.task.cancel()
        if self.server:
            self.server.close()
        if self.udp:
            self.udp.close()
        for w in self.writers:
            w.close()


if __name__ == "__main__":
    async def main():
        net = await NmeaNetwork().start(1457, 50001)
        feed = await AisFeed().start(5631)
        print(f"NMEA 2000: YDWG RAW tcp/{net.ports['ydraw']}, Actisense tcp/{net.ports['actisense']}; AIS: tcp/{feed.port}")
        await asyncio.Event().wait()
    asyncio.run(main())
