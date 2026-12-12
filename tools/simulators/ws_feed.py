"""Simulated WebSocket JSON feed for the WebSocket connector's tests and the demo (Opcare's WebSocket code in the server
role): a plant data platform that pushes telemetry once a client has subscribed.

    ws://host:port/v1/stream     Authorization: Bearer <token> (or ?apikey=<token>)
    → {"action": "subscribe", "channels": ["plant", "weather"], "auth": "<token>"}   (the auth field may replace the header)

then, every period:
    {"type": "telemetry", "site": "plant-1", "ts": "...Z", "values": {"flow": 412.5, "pressure": 6.21, "pump_running": true}}
    {"type": "weather", "station": "roof", "time": 1765000000, "data": {"temp_c": 24.1, "wind_ms": 3.2}}
    {"type": "batch", "items": [{"tag": "TT-101", "v": 72.4}, {"tag": "FT-102", "v": 18.9}]}
and now and then a text line that is not JSON, and {"type": "heartbeat"}.

Everything a client sends is recorded in `received` (the connector may only ever send its subscribe messages).
"""
from __future__ import annotations

import asyncio
import json
import math
import pathlib
import sys
import time
import urllib.parse
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "connectors" / "sdk-python"))

from opcare_connector_sdk import websocket as W  # noqa: E402


class WsFeed:
    def __init__(self, token: str = "feed-token", period_s: float = 0.5, path: str = "/v1/stream"):
        self.token, self.period, self.path = token, period_s, path
        self.received: list[str] = []
        self.clients: list = []
        self.refused = 0
        self.server = None
        self.port = 0
        self.tick = 0

    async def start(self, host: str = "127.0.0.1", port: int = 0) -> "WsFeed":
        self.server = await asyncio.start_server(self._conn, host, port)
        self.port = self.server.sockets[0].getsockname()[1]
        self.url = f"ws://{host}:{self.port}{self.path}"
        return self

    def stop(self) -> None:
        if self.server:
            self.server.close()
        for ws in list(self.clients):
            ws.w.close()

    def drop_all(self) -> None:
        for ws in list(self.clients):
            ws.w.close()

    def _check(self, hdrs: dict):
        u = urllib.parse.urlsplit(hdrs[":path"])
        if u.path != self.path:
            return 404
        q = dict(urllib.parse.parse_qsl(u.query))
        if hdrs.get("authorization") == f"Bearer {self.token}" or q.get("apikey") == self.token or hdrs.get("x-api-key") == self.token:
            return None
        return None if "authorization" not in hdrs and "apikey" not in q else 401          # no credentials: may still auth in the subscribe message

    async def _conn(self, r, w) -> None:
        ws, hdrs = await W.accept(r, w, ("json.v1",), check=self._check)
        if ws is None:
            self.refused += 1
            return
        header_ok = hdrs.get("authorization") == f"Bearer {self.token}" or "apikey=" in hdrs.get(":path", "") or hdrs.get("x-api-key") == self.token
        self.clients.append(ws)
        try:
            msg = await asyncio.wait_for(ws.recv(), 5)
            self.received.append(msg)
            sub = json.loads(msg)
            if sub.get("action") != "subscribe" or not (header_ok or sub.get("auth") == self.token):
                await ws.send(json.dumps({"type": "error", "message": "subscribe first (with auth)"}))
                await ws.close(4001, "unauthorized")
                return
            channels = set(sub.get("channels") or [])
            await ws.send(json.dumps({"type": "subscribed", "channels": sorted(channels)}))
            reader = asyncio.create_task(self._reader(ws))
            try:
                while True:
                    self.tick += 1
                    for m in self.messages(channels):
                        await ws.send(m)
                    await asyncio.sleep(self.period)
            finally:
                reader.cancel()
        except (W.Closed, asyncio.TimeoutError, ValueError, ConnectionError):
            pass
        finally:
            if ws in self.clients:
                self.clients.remove(ws)

    async def _reader(self, ws) -> None:
        try:
            while True:
                self.received.append(await ws.recv())
        except W.Closed:
            pass

    def messages(self, channels: set) -> list[str]:
        t = time.time()
        now = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        out = []
        if "plant" in channels:
            out.append(json.dumps({"type": "telemetry", "site": "plant-1", "ts": now,
                                   "values": {"flow": round(410 + 5 * math.sin(t / 20), 2), "pressure": round(6.2 + 0.05 * math.sin(t / 7), 3),
                                              "pump_running": True, "mode": "auto"}}))
            out.append(json.dumps({"type": "batch", "items": [{"tag": "TT-101", "v": round(72 + math.sin(t / 30), 2)},
                                                             {"tag": "FT-102", "v": round(18.9 + 0.2 * math.sin(t / 9), 2)}]}))
        if "weather" in channels:
            out.append(json.dumps({"type": "weather", "station": "roof", "time": int(t), "data": {"temp_c": round(24 + math.sin(t / 600), 1), "wind_ms": 3.2}}))
        if self.tick % 5 == 0:
            out.append("# keep-alive (not JSON)")
            out.append(json.dumps({"type": "heartbeat"}))
        return out


if __name__ == "__main__":
    async def _main():
        f = await WsFeed().start("0.0.0.0", 8765)
        print(f"feed at {f.url} (token feed-token)")
        await asyncio.Event().wait()
    asyncio.run(_main())
