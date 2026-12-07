"""Simulated Teltonika trackers for the Teltonika connector's tests and the demo: each tracker connects to the
connector's TCP port, sends its IMEI, waits for the 0x01 / 0x00 reply, then sends AVL packets (Codec 8 or 8E) and
waits for the record count. Records that are not acknowledged stay in the tracker's memory and are sent again with
the next packet, as real trackers do (so a connector outage only delays data).

    Tracker("356307042441013", codec=0x8E, route="ring-road").run(host, port)

Everything the server sends is recorded (`replies`), so tests can check it only ever sent the IMEI reply and record
counts.
"""
from __future__ import annotations

import asyncio
import math
import os
import struct
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../../connectors/teltonika"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../../connectors/sdk-python"))
from teltonika_connector import avl as T  # noqa: E402

ROUTES = {"ring-road": (30.0444, 31.2357, 0.06), "suez-road": (30.06, 31.55, 0.15), "depot": (29.97, 31.25, 0.0)}


class Tracker:
    def __init__(self, imei: str, codec: int = T.CODEC8, route: str = "ring-road", period_s: float = 1.0, per_packet: int = 2):
        self.imei, self.codec, self.route, self.period, self.per_packet = imei, codec, route, period_s, per_packet
        self.memory: list[T.Record] = []
        self.sent_records = 0
        self.acked = 0
        self.replies: list[bytes] = []
        self.refused = False
        self.events: list[int] = []                      # IO ids to raise as event records next
        self.odometer = 123456789
        self.task = None

    def record(self, t: float) -> T.Record:
        lat0, lon0, r = ROUTES[self.route]
        a = (t / 600) % (2 * math.pi)
        lat, lon = lat0 + r * math.sin(a), lon0 + r * math.cos(a)
        moving = r > 0
        speed = int(62 + 8 * math.sin(t / 30)) if moving else 0
        self.odometer += int(speed / 3.6 * self.period)
        io = {239: (1 if moving else 0, 1), 240: (1 if moving else 0, 1), 21: (4, 1), 69: (1, 1), 181: (12, 2), 182: (8, 2),
              66: (int(27800 + 200 * math.sin(t / 60)), 2), 67: (4012, 2), 16: (self.odometer, 4), 24: (speed, 2),
              89: (int(64 - (t % 7200) / 7200 * 3), 1), 85: (int(1450 + 50 * math.sin(t / 20)) if moving else 0, 2),
              110: (int(185 + 10 * math.sin(t / 40)), 2), 72: ((-35 if self.route == "depot" else 41) & 0xFFFF, 2)}
        if self.codec == T.CODEC8E:
            io[256] = b"OPCARE-VIN-0001"                                      # a variable-length element (VIN)
        ev = 0
        if self.events:
            ev = self.events.pop(0)
            io[ev] = (1, 1)
        angle = int((math.degrees(a) + 90) % 360)
        return T.Record(int(t * 1000), 1 if ev else 0, round(lon, 7), round(lat, 7), 74, angle, 11 if moving else 9, speed, ev, io)

    async def session(self, host: str, port: int) -> None:
        r, w = await asyncio.open_connection(host, port)
        try:
            w.write(T.encode_imei(self.imei))
            await w.drain()
            rep = await r.readexactly(1)
            self.replies.append(rep)
            if rep != b"\x01":
                self.refused = True
                return
            while True:
                self.memory.append(self.record(time.time()))
                if len(self.memory) >= self.per_packet:
                    batch = self.memory[:50]
                    w.write(T.encode_packet(batch, self.codec))
                    await w.drain()
                    ack = await asyncio.wait_for(r.readexactly(4), 10)
                    self.replies.append(ack)
                    n = struct.unpack(">I", ack)[0]
                    self.acked += n
                    self.sent_records += len(batch)
                    del self.memory[:n]
                await asyncio.sleep(self.period)
        finally:
            w.close()

    async def run(self, host: str, port: int) -> None:
        """Keep connecting (a tracker reconnects after any error), keeping unsent records in memory."""
        while True:
            try:
                await self.session(host, port)
                if self.refused:
                    await asyncio.sleep(5)
            except (ConnectionError, OSError, asyncio.TimeoutError, asyncio.IncompleteReadError):
                pass
            await asyncio.sleep(0.5)
            self.memory.append(self.record(time.time()))                    # still recording while offline

    def start(self, host: str, port: int) -> "Tracker":
        self.task = asyncio.create_task(self.run(host, port))
        return self

    def stop(self) -> None:
        if self.task:
            self.task.cancel()


if __name__ == "__main__":
    async def main():
        host, port = (sys.argv[1], int(sys.argv[2])) if len(sys.argv) > 2 else ("127.0.0.1", 5027)
        for imei, codec, route in (("356307042441013", T.CODEC8E, "ring-road"), ("356307042441021", T.CODEC8, "suez-road")):
            Tracker(imei, codec, route).start(host, port)
        await asyncio.Event().wait()
    asyncio.run(main())
