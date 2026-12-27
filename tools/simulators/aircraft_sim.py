"""Aircraft around Cairo International for the surveillance connector tests and the demo (Opcare DAQ): a handful of
flights climbing out, descending in and holding, one squawking 7700 — sent as an ADS-B receiver would (Mode S
extended squitters over Beast binary, AVR and SBS-1 BaseStation TCP feeds) and as an air traffic surveillance
system would (ASTERIX CAT021, CAT048 and CAT062 over UDP).

The Mode S messages are encoded here from ICAO Annex 10 / DO-260B (CPR, Gillham-free 25 ft altitude, velocity,
identification, emergency status); CI checks them with pyModeS and the ASTERIX blocks with the CroatiaControl
decoder (both test-only).

    python tools/simulators/aircraft_sim.py --beast 30005 --avr 30002 --sbs 30003 --asterix 127.0.0.1:8600
"""
from __future__ import annotations

import argparse
import asyncio
import math
import pathlib
import socket
import sys
import time
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("connectors/surveillance", "connectors/sdk-python"):
    sys.path.insert(0, str(ROOT / p))
from surveillance_connector import asterix as AX  # noqa: E402
from surveillance_connector import modes as MS  # noqa: E402

AIRPORT = (30.1219, 31.4056)          # HECA
RADAR = (30.1100, 31.3900, 25, 10)    # lat, lon, SAC, SIC
# icao, callsign, kind, start bearing from the airport (deg), distance (km), altitude (ft), speed (kt), climb (ft/min), squawk
FLEET = [("010203", "MSR777", "departure", 120, 12, 6000, 280, 2200, "2101"),
         ("4CA2B1", "RYR4KA", "arrival", 300, 70, 14000, 320, -1600, "4401"),
         ("06A1C7", "QTR1302", "arrival", 70, 45, 9000, 260, -1200, "3320"),
         ("896143", "UAE923", "cruise", 210, 90, 37000, 470, 0, "6602"),
         ("01020A", "MSR92", "hold", 20, 30, 8000, 230, 0, "7700")]
CHARS = MS.CHARS


def destination(start: tuple[float, float], bearing_deg: float, km: float) -> tuple[float, float]:
    d, b = km / 6371.0088, math.radians(bearing_deg)
    la1, lo1 = map(math.radians, start)
    la2 = math.asin(math.sin(la1) * math.cos(d) + math.cos(la1) * math.sin(d) * math.cos(b))
    lo2 = lo1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(la1), math.cos(d) - math.sin(la1) * math.sin(la2))
    return math.degrees(la2), math.degrees(lo2)


class Flight:
    def __init__(self, icao, callsign, kind, brg, dist, alt, spd, climb, squawk, t0):
        self.icao, self.callsign, self.kind, self.squawk = icao, callsign, kind, squawk
        self.brg0, self.dist0, self.alt0, self.spd, self.climb, self.t0 = brg, dist, alt, spd, climb, t0

    def state(self, now: float) -> dict:
        t = now - self.t0
        km = self.spd * 1.852 * t / 3600
        if self.kind == "hold":                                   # a 10 km racetrack-like circle
            ang = (self.brg0 + t * 2) % 360
            lat, lon = destination(destination(AIRPORT, self.brg0, self.dist0), ang, 5)
            trk = (ang + 90) % 360
        elif self.kind == "departure":
            lat, lon = destination(AIRPORT, self.brg0, self.dist0 + km)
            trk = self.brg0
        elif self.kind == "arrival":
            lat, lon = destination(AIRPORT, self.brg0, max(5.0, self.dist0 - km))
            trk = (self.brg0 + 180) % 360
        else:
            lat, lon = destination(destination(AIRPORT, self.brg0, self.dist0), (self.brg0 + 90) % 360, km)
            trk = (self.brg0 + 90) % 360
        alt = int(max(1500, min(41000, self.alt0 + self.climb * t / 60)) // 25 * 25)
        return {"icao": self.icao, "callsign": self.callsign, "lat": round(lat, 6), "lon": round(lon, 6), "altitude": alt, "ground_speed": float(self.spd),
                "track": round(trk, 1), "vertical_rate": self.climb if 1500 < alt < 41000 else 0, "squawk": self.squawk,
                "emergency": "general" if self.squawk == "7700" else None}


# ------------------------------------------------------------------ Mode S encoding
def _msg(icao: str, me: int) -> bytes:
    body = bytes([0x8D]) + bytes.fromhex(icao) + me.to_bytes(7, "big") + b"\x00\x00\x00"
    return body[:-3] + MS.crc(body).to_bytes(3, "big")


def identification(icao: str, callsign: str, cat: int = 3) -> bytes:
    me = (4 << 51) | (cat << 48)
    for i, ch in enumerate((callsign + "        ")[:8]):
        me |= (CHARS.index(ch) if ch != " " else 32) << (42 - 6 * i)
    return _msg(icao, me)


def cpr_encode(lat: float, lon: float, odd: bool) -> tuple[int, int]:
    dlat = 360.0 / (59 if odd else 60)
    yz = math.floor(131072 * (lat % dlat) / dlat + 0.5)
    rlat = dlat * (yz / 131072 + math.floor(lat / dlat))
    nl = MS._nl(rlat)
    dlon = 360.0 / max(nl - (1 if odd else 0), 1)
    xz = math.floor(131072 * (lon % dlon) / dlon + 0.5)
    return yz % 131072, xz % 131072


def airborne_position(icao: str, lat: float, lon: float, alt: int, odd: bool, tc: int = 11) -> bytes:
    n = (alt + 1000) // 25
    alt12 = ((n & 0x7F0) << 1) | 0x10 | (n & 0xF)
    y, x = cpr_encode(lat, lon, odd)
    me = (tc << 51) | (alt12 << 36) | (int(odd) << 34) | (y << 17) | x
    return _msg(icao, me)


def velocity(icao: str, gs: float, trk: float, vr: int) -> bytes:
    vx, vy = gs * math.sin(math.radians(trk)), gs * math.cos(math.radians(trk))
    dew, vew = int(vx < 0), int(round(abs(vx))) + 1
    dns, vns = int(vy < 0), int(round(abs(vy))) + 1
    svr, vrv = int(vr < 0), abs(vr) // 64 + 1
    me = (19 << 51) | (1 << 48) | (dew << 42) | (vew << 32) | (dns << 31) | (vns << 21) | (1 << 20) | (svr << 19) | (vrv << 10)
    return _msg(icao, me)


def squawk_bits(sq: str) -> int:
    a, b, c, d = (int(x) for x in sq)
    bit = lambda v, k: (v >> k) & 1                               # noqa: E731
    return (bit(c, 0) << 12) | (bit(a, 0) << 11) | (bit(c, 1) << 10) | (bit(a, 1) << 9) | (bit(c, 2) << 8) | (bit(a, 2) << 7) | \
           (bit(b, 0) << 5) | (bit(d, 0) << 4) | (bit(b, 1) << 3) | (bit(d, 1) << 2) | (bit(b, 2) << 1) | bit(d, 2)


def status(icao: str, sq: str, emergency: int) -> bytes:
    return _msg(icao, (28 << 51) | (1 << 48) | (emergency << 45) | (squawk_bits(sq) << 32))


def messages(s: dict, odd: bool) -> list[bytes]:
    out = [identification(s["icao"], s["callsign"]), airborne_position(s["icao"], s["lat"], s["lon"], s["altitude"], False),
           airborne_position(s["icao"], s["lat"], s["lon"], s["altitude"], True), velocity(s["icao"], s["ground_speed"], s["track"], s["vertical_rate"])]
    if s["emergency"]:
        out.append(status(s["icao"], s["squawk"], 1))
    return out


def beast_frame(msg: bytes, t: float) -> bytes:
    ts = int((t % 86400) * 12e6).to_bytes(6, "big")
    raw = ts + bytes([200]) + msg
    return b"\x1a" + (b"3" if len(msg) == 14 else b"2") + raw.replace(b"\x1a", b"\x1a\x1a")


def sbs_lines(s: dict, now: float) -> list[str]:
    d = datetime.fromtimestamp(now, timezone.utc)
    ds, ts = d.strftime("%Y/%m/%d"), d.strftime("%H:%M:%S.%f")[:-3]
    em = "-1" if s["emergency"] else "0"

    def line(kind: int, **v) -> str:          # header (10 fields) + callsign, alt, gs, track, lat, lon, vr, squawk, alert, emergency, spi, ground
        cols = ["callsign", "altitude", "ground_speed", "track", "lat", "lon", "vertical_rate", "squawk", "alert", "emergency", "spi", "ground"]
        return ",".join(["MSG", str(kind), "1", "1", s["icao"], "1", ds, ts, ds, ts] + [str(v.get(c, "")) for c in cols])
    return [line(1, callsign=s["callsign"]),
            line(3, altitude=s["altitude"], lat=s["lat"], lon=s["lon"], alert=0, emergency=0, spi=0, ground=0),
            line(4, ground_speed=s["ground_speed"], track=s["track"], vertical_rate=s["vertical_rate"]),
            line(6, squawk=s["squawk"], alert=0, emergency=em, spi=0, ground=0)]

class Sky:
    """The fleet, and servers that stream it."""

    def __init__(self, t0: float | None = None):
        self.t0 = time.time() if t0 is None else t0
        self.flights = [Flight(*f, self.t0) for f in FLEET]
        self.servers = []
        self.clients: dict[str, list] = {"beast": [], "avr": [], "sbs": []}
        self.received: list[bytes] = []
        self.task = None
        self.udp = None
        self.asterix_to = None
        self.corrupt_every = 0

    def states(self, now: float | None = None) -> list[dict]:
        now = time.time() if now is None else now
        return [f.state(now) for f in self.flights]

    async def _serve(self, kind: str, r, w) -> None:
        self.clients[kind].append(w)
        try:
            while True:
                data = await r.read(1024)                     # a receiver ignores input; we record any for the tests
                if not data:
                    break
                self.received.append(data)
        except ConnectionError:
            pass
        finally:
            self.clients[kind].remove(w)

    async def start(self, beast: int | None = 0, avr: int | None = 0, sbs: int | None = 0, asterix: tuple[str, int] | None = None,
                    period_s: float = 0.5, host: str = "127.0.0.1") -> "Sky":
        self.ports = {}
        for kind, port in (("beast", beast), ("avr", avr), ("sbs", sbs)):
            if port is not None:
                srv = await asyncio.start_server(lambda r, w, k=kind: self._serve(k, r, w), host, port)
                self.servers.append(srv)
                self.ports[kind] = srv.sockets[0].getsockname()[1]
        if asterix:
            self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            if hasattr(socket, "SIO_UDP_CONNRESET"):        # Windows: don't turn an unreachable port into errors on this socket
                self.udp.ioctl(socket.SIO_UDP_CONNRESET, False)
            self.asterix_to = asterix
        self.period = period_s
        self.task = asyncio.create_task(self._loop())
        return self

    async def _loop(self) -> None:
        n = 0
        while True:
            now = time.time()
            n += 1
            sts = self.states(now)
            frames = [m for s in sts for m in messages(s, n % 2 == 1)]
            if self.corrupt_every and n % self.corrupt_every == 0:
                frames.append(bytes([frames[0][0]]) + bytes([frames[0][1] ^ 0x55]) + frames[0][2:])   # a bad CRC
            out = {"beast": b"".join(beast_frame(m, now) for m in frames),
                   "avr": "".join(f"*{m.hex().upper()};\n" for m in frames).encode(),
                   "sbs": ("\r\n".join(ln for s in sts for ln in sbs_lines(s, now)) + "\r\n").encode()}
            for kind, ws in self.clients.items():
                for w in list(ws):
                    try:
                        w.write(out[kind])
                    except ConnectionError:
                        pass
            if self.udp:
                try:
                    self.udp.sendto(asterix_datagram(sts, now), self.asterix_to)
                except OSError:                      # nobody listening yet (Windows reports the ICMP "port unreachable" here)
                    pass
            await asyncio.sleep(self.period)

    def stop(self) -> None:
        if self.task:
            self.task.cancel()
        for s in self.servers:
            s.close()
        for ws in self.clients.values():
            for w in ws:
                w.close()
        if self.udp:
            self.udp.close()


def polar(lat: float, lon: float) -> tuple[float, float]:
    la1, lo1, la2, lo2 = map(math.radians, (RADAR[0], RADAR[1], lat, lon))
    d = 2 * math.asin(math.sqrt(math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2))
    az = math.degrees(math.atan2(math.sin(lo2 - lo1) * math.cos(la2), math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(lo2 - lo1)))
    return d * 6371.0088 / 1.852, az % 360


def asterix_datagram(states: list[dict], now: float) -> bytes:
    tod = now % 86400
    c21 = [{**s, "sac": 25, "sic": 21, "tod": tod, "track_number": i + 1} for i, s in enumerate(states)]
    c48 = []
    for i, s in enumerate(states):
        rng, az = polar(s["lat"], s["lon"])
        c48.append({"sac": RADAR[2], "sic": RADAR[3], "tod": tod, "track_number": 100 + i, "range_nm": rng, "azimuth": az, "icao": s["icao"],
                    "callsign": s["callsign"], "altitude": s["altitude"], "squawk": s["squawk"], "ground_speed": s["ground_speed"], "track": s["track"]})
    c62 = [{**s, "sac": 25, "sic": 100, "tod": tod, "track_number": 4000 + i} for i, s in enumerate(states)]
    return AX.encode(21, c21) + AX.encode(48, c48) + AX.encode(62, c62)


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--beast", type=int, default=30005)
    ap.add_argument("--avr", type=int, default=30002)
    ap.add_argument("--sbs", type=int, default=30003)
    ap.add_argument("--asterix", default="127.0.0.1:8600", help="host:port to send ASTERIX datagrams to ('' = none)")
    args = ap.parse_args()
    to = (args.asterix.rsplit(":", 1)[0], int(args.asterix.rsplit(":", 1)[1])) if args.asterix else None
    sky = await Sky().start(args.beast, args.avr, args.sbs, to, host="0.0.0.0")
    print(f"Aircraft simulator: Beast {sky.ports.get('beast')}, AVR {sky.ports.get('avr')}, SBS {sky.ports.get('sbs')}, ASTERIX to {to}")
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
