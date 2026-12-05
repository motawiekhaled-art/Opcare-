"""Wireless M-Bus meters and receivers for tests and the demo.

Meters (telegrams built from the clock, EN 13757-3/-4, OMS 4):
    water   12345678  Opcare "OPC", short TPL (CI 0x7A), AES mode 5, key WATER_KEY
    heat    23456789  long TPL (CI 0x72), not encrypted
    elec    34567890  AFL + long TPL, AES mode 7 (OMS 4 key derivation), key ELEC_KEY
    other   99999999  a neighbour's meter, encrypted with a key nobody configured

Receivers on TCP (as a USB stick shared with ser2net, or a gateway):
    imst    IMST iM871A HCI frames (A5 ...), answers SET_CONFIG (link mode)
    amber   Amber AMB8465 frames (FF 03 ...), answers SET_MODE
    raw     one hex telegram per line, with format A CRCs (as rtl-wmbus or a gateway forwards them)

    sim = WmbusAir(); await sim.start()      # sim.ports["imst"], sim.ports["amber"], sim.ports["raw"]; sim.send_all()
"""
from __future__ import annotations

import asyncio
import math
import os
import struct
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "connectors", "sdk-python"))

from opcare_connector_sdk import mbus as M  # noqa: E402

WATER_KEY = bytes.fromhex("51728910E66D83F851728910E66D83F8")
ELEC_KEY = bytes.fromhex("000102030405060708090A0B0C0D0E0F")
OTHER_KEY = bytes.fromhex("FFEEDDCCBBAA99887766554433221100")


def date_f(d: datetime) -> bytes:
    y = d.year % 100
    return bytes([d.minute & 0x3F, d.hour & 0x1F, (d.day & 0x1F) | ((y & 0x07) << 5), (d.month & 0x0F) | ((y & 0x78) << 1)])


def date_g(d: datetime) -> bytes:
    y = d.year % 100
    return bytes([(d.day & 0x1F) | ((y & 0x07) << 5), (d.month & 0x0F) | ((y & 0x78) << 1)])


def i32(v: int) -> bytes:
    return struct.pack("<i", int(v))


def i16(v: int) -> bytes:
    return struct.pack("<h", int(v))


class Meter:
    def __init__(self, kind: str, meter_id: str, manufacturer: str = "OPC", key: bytes | None = None, mode: int = 0):
        self.kind, self.id, self.manufacturer, self.key, self.mode = kind, meter_id, manufacturer, key, mode
        self.acc = 0x40
        self.counter = 1000
        self.t0 = time.time()

    def records(self, now: datetime) -> bytes:
        t = time.time() - self.t0
        h = now.timestamp() / 3600
        if self.kind == "water":                             # litres, L/h, date, battery
            vol = int(123456 + h * 18)
            return (b"\x04\x13" + i32(vol) + b"\x02\x3B" + i16(int(420 + 60 * math.sin(t / 30))) + b"\x04\x6D" + date_f(now)
                    + b"\x44\x13" + i32(vol - 5000) + b"\x42\x6C" + date_g(now.replace(day=1)) + b"\x02\xFD\x17" + i16(0)
                    + b"\x02\xFD\x74" + i16(2911))
        if self.kind == "heat":                              # kWh, m³ (litres), W, °C (0.01), K (0.01), fabrication number
            return (b"\x04\x06" + i32(int(48211 + h * 0.9)) + b"\x04\x13" + i32(int(987654 + h * 40)) + b"\x02\x2B" + i16(int(9000 + 800 * math.sin(t / 40)))
                    + b"\x02\x59" + i16(int(7020 + 50 * math.sin(t / 60))) + b"\x02\x5D" + i16(int(5110 + 40 * math.sin(t / 60)))
                    + b"\x02\x61" + i16(1910) + b"\x0C\x78" + bytes.fromhex("88776655") + b"\x84\x10\x06" + i32(int(30123 + h * 0.6)))
        if self.kind == "elec":                              # Wh, W, V (0.1), A (0.001)
            return (b"\x04\x03" + i32(int(1830000 + h * 2400)) + b"\x04\x2B" + i32(int(2400 + 300 * math.sin(t / 40)))
                    + b"\x02\xFD\x48" + i16(int(2300 + 20 * math.sin(t / 20))) + b"\x02\xFD\x59" + i16(int(10450 + 900 * math.sin(t / 30))))
        return b"\x04\x13" + i32(1000)

    def frame(self, now: datetime | None = None) -> bytes:
        """L C M A CI ... without CRCs."""
        now = now or datetime.now(timezone.utc)
        self.acc = (self.acc + 1) & 0xFF
        self.counter += 1
        man = struct.pack("<H", M.manufacturer_code(self.manufacturer))
        medium = {"water": 0x07, "heat": 0x04, "elec": 0x02}.get(self.kind, 0x07)
        addr = man + M.id_bcd(self.id) + bytes([0x01, medium])
        recs = self.records(now)
        if self.mode == 5:
            enc = M.encrypt_mode5(self.key, addr, self.acc, recs)
            cfg = (5 << 8) | ((len(enc) // 16) << 4)
            body = bytes([0x7A, self.acc, 0x00]) + struct.pack("<H", cfg) + enc
        elif self.mode == 7:
            enc = M.encrypt_mode7(self.key, self.counter, self.id, recs)
            cfg = (7 << 8) | ((len(enc) // 16) << 4)
            tpl = M.id_bcd(self.id) + man + bytes([0x01, medium, self.acc, 0x00]) + struct.pack("<H", cfg) + b"\x10"   # CFG extension: KDF 1
            body = M.afl_with_mac(self.key, self.counter, self.id, bytes([0x72]) + tpl + enc) + bytes([0x72]) + tpl + enc
        else:
            body = bytes([0x72]) + M.id_bcd(self.id) + man + bytes([0x01, medium, self.acc, 0x00, 0x00, 0x00]) + recs
        payload = bytes([0x44]) + addr + body
        return bytes([len(payload)]) + payload


def default_meters() -> list[Meter]:
    return [Meter("water", "12345678", key=WATER_KEY, mode=5), Meter("heat", "23456789"),
            Meter("elec", "34567890", key=ELEC_KEY, mode=7), Meter("water", "99999999", "KAM", key=OTHER_KEY, mode=5)]


def imst_frame(telegram: bytes, rssi: int = 0xB0) -> bytes:
    """iM871A RADIOLINK WMBUSMSG_IND: A5, 0x40|0x02 (RSSI present, radio link), 0x03, len, telegram without L, RSSI."""
    body = telegram[1:]
    return bytes([0xA5, 0x42, 0x03, len(body)]) + body + bytes([rssi])


def amber_frame(telegram: bytes, rssi: int = 0xB0) -> bytes:
    body = telegram[1:] + bytes([rssi])
    f = bytes([0xFF, 0x03, len(body)]) + body
    x = 0
    for b in f:
        x ^= b
    return f + bytes([x])


class WmbusAir:
    """The air between the meters and the receivers: every telegram reaches every connected receiver."""

    def __init__(self, meters: list[Meter] | None = None, host: str = "127.0.0.1", interval_s: float = 0.0):
        self.meters = meters or default_meters()
        self.host, self.interval_s = host, interval_s
        self.ports: dict[str, int] = {}
        self.clients: dict[str, set] = {"imst": set(), "amber": set(), "raw": set()}
        self.setup: list[str] = []                 # receiver commands received
        self.sent = 0
        self.servers = []
        self.task = None

    async def start(self) -> "WmbusAir":
        for kind in self.clients:
            s = await asyncio.start_server(lambda r, w, k=kind: self._conn(k, r, w), self.host, 0)
            self.servers.append(s)
            self.ports[kind] = s.sockets[0].getsockname()[1]
        if self.interval_s:
            self.task = asyncio.create_task(self._loop())
        return self

    def stop(self) -> None:
        if self.task:
            self.task.cancel()
        for s in self.servers:
            s.close()
        for cs in self.clients.values():
            for w in list(cs):
                w.close()

    async def _loop(self) -> None:
        while True:
            self.send_all()
            await asyncio.sleep(self.interval_s)

    def send_all(self) -> None:
        for m in self.meters:
            self.send(m.frame())

    def send(self, telegram: bytes) -> None:
        self.sent += 1
        for kind, ws in self.clients.items():
            data = imst_frame(telegram) if kind == "imst" else amber_frame(telegram) if kind == "amber" else \
                (M.add_format_a(telegram).hex().upper() + "\n").encode()
            for w in list(ws):
                try:
                    w.write(data)
                except (ConnectionError, OSError):
                    ws.discard(w)

    async def _conn(self, kind: str, reader, writer) -> None:
        self.clients[kind].add(writer)
        try:
            while True:
                data = await reader.read(256)
                if not data:
                    return
                if kind == "imst" and data[:3] == b"\xA5\x01\x03":            # DEVMGMT SET_CONFIG -> RSP status 0
                    self.setup.append(f"imst SET_CONFIG mode {data[6]}")
                    writer.write(b"\xA5\x01\x04\x01\x00")
                elif kind == "amber" and data[:2] == b"\xFF\x04":              # SET_MODE -> confirmation
                    self.setup.append(f"amber SET_MODE {data[3]}")
                    f = b"\xFF\x84\x01\x00"
                    writer.write(f + bytes([f[0] ^ f[1] ^ f[2] ^ f[3]]))
                else:
                    self.setup.append(f"{kind} {data[:8].hex()}")
                await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            self.clients[kind].discard(writer)
            writer.close()


async def _main() -> None:
    air = await WmbusAir(interval_s=float(os.environ.get("INTERVAL", 15))).start()
    print(f"wM-Bus receivers: {air.ports}; keys water {WATER_KEY.hex()}, electricity {ELEC_KEY.hex()}", flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(_main())
