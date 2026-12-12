"""Simulated Matter fabric for tests and the demo:

- `MatterServer`: speaks python-matter-server's WebSocket API (`/ws`): server info on connect, `start_listening`,
  `get_nodes`, `get_node`, and `attribute_updated` / `node_updated` / `node_removed` events. Every other command is
  answered with an error and recorded in `.refused` (so tests can show the connector sends none).
- Nodes with python-matter-server's attribute cache layout ("endpoint/cluster/attribute"): an Eve Weather
  (temperature, humidity, pressure, battery), an Eve Energy plug (on/off, active power, cumulative energy), an Aqara
  door sensor (Boolean State) and a Zigbee-to-Matter bridge with two bridged temperature sensors.
- `Otbr`: an OpenThread Border Router REST API (`GET /node`).

Run on its own:  python tools/simulators/matter_fabric.py --port 5580 --otbr-port 8081
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import pathlib
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "connectors" / "sdk-python"))

from opcare_connector_sdk import websocket as W  # noqa: E402


def descriptor(ep: int, device_types: list[int], servers: list[int], parts: list[int] | None = None) -> dict:
    return {f"{ep}/29/0": [{"0": d, "1": 1} for d in device_types], f"{ep}/29/1": [29] + servers, f"{ep}/29/2": [], f"{ep}/29/3": parts or []}


def basic(vendor: str, vid: int, product: str, pid: int, sw: str, serial: str, label: str = "") -> dict:
    return {"0/40/0": 17, "0/40/1": vendor, "0/40/2": vid, "0/40/3": product, "0/40/4": pid, "0/40/5": label, "0/40/8": "1.0",
            "0/40/9": 1, "0/40/10": sw, "0/40/15": serial, "0/40/18": serial}


def node(node_id: int, attrs: dict, bridge: bool = False) -> dict:
    return {"node_id": node_id, "date_commissioned": "2026-11-02T09:14:00.000000", "last_interview": "2026-12-01T06:00:00.000000",
            "interview_version": 6, "available": True, "is_bridge": bridge, "attributes": attrs, "attribute_subscriptions": []}


def fabric() -> dict[int, dict]:
    weather = {**descriptor(0, [22], [40, 47, 53], [1]), **basic("Eve Systems", 4874, "Eve Weather", 87, "3.2.1", "EVW-0001", "Roof"),
               "0/47/0": 1, "0/47/11": 2990, "0/47/12": 168, "0/53/0": 11,
               **descriptor(1, [770, 775, 773], [1026, 1029, 1027]), "1/1026/0": 2150, "1/1026/1": -4000, "1/1026/2": 8500,
               "1/1029/0": 4520, "1/1027/0": 1012}
    plug = {**descriptor(0, [22], [40]), **basic("Eve Systems", 4874, "Eve Energy", 80, "3.5.0", "EVE-0002", "Compressor"),
            **descriptor(1, [266, 1296], [6, 144, 145]), "1/6/0": True, "1/144/0": 2, "1/144/4": 229600, "1/144/5": 3400,
            "1/144/8": 745000, "1/145/1": {"0": 1532170000, "1": 0}}
    door = {**descriptor(0, [22], [40, 47]), **basic("Aqara", 4447, "Door and Window Sensor P2", 8194, "1.0.1", "AQ-0003"),
            "0/47/12": 200, **descriptor(1, [21], [69]), "1/69/0": True}
    br = {**descriptor(0, [22], [40]), **basic("Signify", 4107, "Hue Bridge", 2, "1.66.1", "HUE-0004"),
          **descriptor(1, [14], [], [3, 4]),
          **descriptor(3, [770, 19], [1026, 57]), "3/57/1": "Philips", "3/57/3": "Hue motion sensor", "3/57/5": "Freezer 1", "3/57/10": "2.53",
          "3/57/17": True, "3/1026/0": -1820,
          **descriptor(4, [770, 19], [1026, 57]), "4/57/1": "Philips", "4/57/3": "Hue motion sensor", "4/57/5": "Freezer 2", "4/57/10": "2.53",
          "4/57/17": True, "4/1026/0": -1960}
    return {11: node(11, weather), 12: node(12, plug), 13: node(13, door), 14: node(14, br, bridge=True)}


class MatterServer:
    def __init__(self, token: str | None = None):
        self.nodes = fabric()
        self.token = token
        self.clients: list = []
        self.listening: list = []
        self.commands: list[str] = []
        self.refused: list[str] = []
        self.server = None
        self.port = 0

    def _check(self, hdrs: dict):
        if hdrs.get(":path", "").split("?")[0] != "/ws":
            return 404
        if self.token and hdrs.get("authorization") != f"Bearer {self.token}":
            return 401
        return None

    async def _conn(self, r, w) -> None:
        ws, _ = await W.accept(r, w, check=self._check)
        if ws is None:
            return
        self.clients.append(ws)
        try:
            await ws.send(json.dumps({"fabric_id": 1, "compressed_fabric_id": 3735928559, "schema_version": 11, "min_supported_schema_version": 9,
                                      "sdk_version": "2025.7.0", "wifi_credentials_set": False, "thread_credentials_set": True,
                                      "bluetooth_enabled": False}))
            while True:
                msg = json.loads(await ws.recv())
                cmd, mid = msg.get("command"), msg.get("message_id")
                self.commands.append(cmd)
                if cmd == "start_listening":
                    self.listening.append(ws)
                    await ws.send(json.dumps({"message_id": mid, "result": list(self.nodes.values())}))
                elif cmd == "get_nodes":
                    await ws.send(json.dumps({"message_id": mid, "result": list(self.nodes.values())}))
                elif cmd == "get_node":
                    n = self.nodes.get(int((msg.get("args") or {}).get("node_id", -1)))
                    await ws.send(json.dumps({"message_id": mid, "result": n} if n else {"message_id": mid, "error_code": 5, "details": "node not found"}))
                else:
                    self.refused.append(cmd)
                    await ws.send(json.dumps({"message_id": mid, "error_code": 1, "details": f"refused by the simulator: {cmd}"}))
        except (W.Closed, ConnectionError, ValueError):
            pass
        finally:
            for lst in (self.clients, self.listening):
                if ws in lst:
                    lst.remove(ws)

    async def _broadcast(self, msg: dict) -> None:
        for ws in list(self.listening):
            try:
                await ws.send(json.dumps(msg))
            except (W.Closed, ConnectionError):
                pass

    async def update(self, node_id: int, path: str, value) -> None:
        self.nodes[node_id]["attributes"][path] = value
        await self._broadcast({"event": "attribute_updated", "data": [node_id, path, value]})

    async def set_available(self, node_id: int, available: bool) -> None:
        self.nodes[node_id]["available"] = available
        await self._broadcast({"event": "node_updated", "data": self.nodes[node_id]})

    async def remove(self, node_id: int) -> None:
        self.nodes.pop(node_id, None)
        await self._broadcast({"event": "node_removed", "data": node_id})

    async def add(self, n: dict) -> None:
        self.nodes[n["node_id"]] = n
        await self._broadcast({"event": "node_added", "data": n})

    async def start(self, host: str = "127.0.0.1", port: int = 0) -> "MatterServer":
        self.server = await asyncio.start_server(self._conn, host, port)
        self.port = self.server.sockets[0].getsockname()[1]
        self.url = f"ws://{host}:{self.port}/ws"
        return self

    def stop(self) -> None:
        if self.server:
            self.server.close()
        for ws in list(self.clients):
            ws.w.close()


class Otbr:
    def __init__(self):
        self.state = "leader"
        self.requests: list[str] = []
        self.server = None

    def node(self) -> dict:
        return {"BaId": "1a2b3c4d5e6f7a8b", "BaState": "running", "State": self.state, "NumOfRouter": 3, "RlocAddress": "fd11:22::ff:fe00:5800",
                "ExtAddress": "8e5a7c3e9f6b1d20", "NetworkName": "Opcare-Plant", "Rloc16": 22528, "ExtPanId": "dead00beef00cafe",
                "LeaderData": {"PartitionId": 1985229328, "Weighting": 64, "DataVersion": 112, "StableDataVersion": 97, "LeaderRouterId": 22},
                "MeshLocalPrefix": "fd11:22::/64"}

    async def _http(self, r, w) -> None:
        try:
            head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 10)
            method, path = head.decode("latin-1").split("\r\n")[0].split()[:2]
            self.requests.append(f"{method} {path}")
            if method == "GET" and path == "/node":
                status, body = 200, json.dumps(self.node()).encode()
            elif method == "GET" and path == "/node/state":
                status, body = 200, json.dumps(self.state).encode()
            else:
                status, body = 405 if method != "GET" else 404, b"{}"
            w.write(f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
            await w.drain()
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, ValueError, ConnectionError):
            pass
        finally:
            w.close()

    async def start(self, host: str = "127.0.0.1", port: int = 0) -> "Otbr":
        self.server = await asyncio.start_server(self._http, host, port)
        self.port = self.server.sockets[0].getsockname()[1]
        self.url = f"http://{host}:{self.port}"
        return self

    def stop(self) -> None:
        if self.server:
            self.server.close()


async def _main(port: int, otbr_port: int) -> None:
    ms = await MatterServer().start("0.0.0.0", port)
    ot = await Otbr().start("0.0.0.0", otbr_port)
    print(f"Matter Server on ws://127.0.0.1:{ms.port}/ws, OTBR REST on http://127.0.0.1:{ot.port}")
    t0 = time.monotonic()
    while True:
        await asyncio.sleep(5)
        t = time.monotonic() - t0
        await ms.update(11, "1/1026/0", round(2150 + 120 * math.sin(t / 60)))
        await ms.update(12, "1/144/8", round(745000 + 30000 * math.sin(t / 15)))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=5580)
    ap.add_argument("--otbr-port", type=int, default=8081)
    a = ap.parse_args()
    asyncio.run(_main(a.port, a.otbr_port))
