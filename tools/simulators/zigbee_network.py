"""Simulated Zigbee networks for tests and the demo:

- `Z2mBridge`: what Zigbee2MQTT publishes into tools/simulators/mqtt_broker.py — `bridge/state`, `bridge/info`,
  `bridge/devices` (retained, with each model's exposes as Zigbee2MQTT defines them), device state messages and
  availability — for an Aqara temperature / humidity / pressure sensor, an Aqara door contact, a Tuya metering plug
  and a colour bulb.
- `DeconzGateway`: a deCONZ / Phoscon gateway — REST API (`/api/<key>/config|sensors|lights`) and its event
  WebSocket — with the same devices as deCONZ resources (temperature in hundredths of °C, as deCONZ gives it).

Both record anything a client sends that is not a read (the broker records PUBLISH, the gateway any non-GET or
WebSocket message) so tests can show the connector never writes.

Run on its own:  python tools/simulators/zigbee_network.py --mqtt-port 1883 --deconz-port 8090
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import pathlib
import sys
import time
from datetime import datetime, timezone

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "connectors" / "sdk-python"))
sys.path.insert(0, str(HERE))

from opcare_connector_sdk import websocket as W  # noqa: E402


def iso(t: float | None = None) -> str:
    return datetime.fromtimestamp(t or time.time(), timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def num(name, unit=None, label=None, access=1):
    e = {"type": "numeric", "name": name, "property": name, "access": access, "label": label or name.replace("_", " ").capitalize()}
    if unit:
        e["unit"] = unit
    return e


LQI = num("linkquality", "lqi", "Linkquality")
DEVICES = [
    {"ieee_address": "0x00158d0001a2b3c4", "friendly_name": "cold-room/climate", "model": "WSDCGQ11LM", "vendor": "Aqara",
     "description": "Temperature, humidity and pressure sensor", "power_source": "Battery", "model_id": "lumi.weather",
     "exposes": [num("battery", "%"), num("voltage", "mV"), num("temperature", "°C"), num("humidity", "%"), num("pressure", "hPa"), LQI]},
    {"ieee_address": "0x00158d0001d4e5f6", "friendly_name": "cold-room/door", "model": "MCCGQ11LM", "vendor": "Aqara",
     "description": "Door and window contact sensor", "power_source": "Battery", "model_id": "lumi.sensor_magnet.aq2",
     "exposes": [num("battery", "%"), {"type": "binary", "name": "contact", "property": "contact", "access": 1, "value_on": False,
                                       "value_off": True, "label": "Contact"}, num("voltage", "mV"), LQI]},
    {"ieee_address": "0xa4c138aabbccdd01", "friendly_name": "compressor-plug", "model": "TS011F_plug_1", "vendor": "Tuya",
     "description": "Smart plug (with power monitoring)", "power_source": "Mains (single phase)", "model_id": "TS011F",
     "exposes": [{"type": "switch", "features": [{"type": "binary", "name": "state", "property": "state", "access": 7, "value_on": "ON",
                                                  "value_off": "OFF", "value_toggle": "TOGGLE", "label": "State"}]},
                 num("power", "W"), num("current", "A"), num("voltage", "V"), num("energy", "kWh"), LQI]},
    {"ieee_address": "0x0017880104e45501", "friendly_name": "aisle-light", "model": "9290022166", "vendor": "Philips",
     "description": "Hue white and color ambiance E26/E27", "power_source": "Mains (single phase)", "model_id": "LCA001",
     "exposes": [{"type": "light", "features": [{"type": "binary", "name": "state", "property": "state", "access": 7, "value_on": "ON", "value_off": "OFF"},
                                                {"type": "numeric", "name": "brightness", "property": "brightness", "access": 7, "value_min": 0, "value_max": 254},
                                                {"type": "composite", "name": "color_xy", "property": "color", "access": 7,
                                                 "features": [{"type": "numeric", "name": "x", "property": "x", "access": 7},
                                                              {"type": "numeric", "name": "y", "property": "y", "access": 7}]}]}, LQI]},
]
MACS = {d["ieee_address"]: ":".join(d["ieee_address"][2:][i:i + 2] for i in range(0, 16, 2)) for d in DEVICES}


def readings(t: float | None = None) -> dict[str, dict]:
    t = time.monotonic() if t is None else t
    return {
        "cold-room/climate": {"temperature": round(3.5 + 0.8 * math.sin(t / 50), 2), "humidity": round(82 + 3 * math.sin(t / 70), 2),
                              "pressure": 1012.4, "battery": 91, "voltage": 3005, "linkquality": 116},
        "cold-room/door": {"contact": True, "battery": 100, "voltage": 3065, "linkquality": 87},
        "compressor-plug": {"state": "ON", "power": round(745 + 30 * math.sin(t / 15), 1), "current": 3.4, "voltage": 229.6, "energy": 1532.17,
                            "linkquality": 160},
        "aisle-light": {"state": "ON", "brightness": 200, "color": {"x": 0.4573, "y": 0.41}, "linkquality": 140},
    }


class Z2mBridge:
    def __init__(self, broker, base: str = "zigbee2mqtt", last_seen: bool = True):
        self.b, self.base, self.last_seen = broker, base, last_seen
        self.permit_join = False

    def bridge_devices(self) -> list:
        out = [{"ieee_address": "0x00124b0024c00001", "type": "Coordinator", "network_address": 0, "supported": True, "friendly_name": "Coordinator",
                "definition": None, "interview_completed": True, "interviewing": False}]
        for d in DEVICES:
            out.append({"ieee_address": d["ieee_address"], "type": "EndDevice" if d["power_source"] == "Battery" else "Router",
                        "network_address": int(d["ieee_address"][-4:], 16), "supported": True, "friendly_name": d["friendly_name"], "disabled": False,
                        "definition": {"model": d["model"], "vendor": d["vendor"], "description": d["description"], "exposes": d["exposes"], "options": []},
                        "power_source": d["power_source"], "model_id": d["model_id"], "interview_completed": True, "interviewing": False,
                        "manufacturer": d["vendor"]})
        return out

    def info(self) -> dict:
        return {"version": "2.1.3", "commit": "0000000", "coordinator": {"type": "EmberZNet", "ieee_address": "0x00124b0024c00001", "meta": {}},
                "network": {"channel": 15, "pan_id": 6754, "extended_pan_id": "0xdddddddddddddddd"}, "log_level": "info",
                "permit_join": self.permit_join, "permit_join_end": int(time.time() * 1000) + 254000 if self.permit_join else None,
                "config": {"advanced": {"last_seen": "ISO_8601" if self.last_seen else "disable"}}}

    def announce(self) -> None:
        self.b.publish(f"{self.base}/bridge/state", json.dumps({"state": "online"}), retain=True)
        self.b.publish(f"{self.base}/bridge/info", json.dumps(self.info()), retain=True)
        self.b.publish(f"{self.base}/bridge/devices", json.dumps(self.bridge_devices()), retain=True)
        for d in DEVICES:
            self.b.publish(f"{self.base}/{d['friendly_name']}/availability", json.dumps({"state": "online"}), retain=True)

    def report(self, only: str | None = None, **override) -> dict:
        r = readings()
        for name, st in r.items():
            if only and name != only:
                continue
            st.update(override if only else {})
            if self.last_seen:
                st["last_seen"] = iso()
            self.b.publish(f"{self.base}/{name}", json.dumps(st))
        return r

    def availability(self, name: str, online: bool) -> None:
        self.b.publish(f"{self.base}/{name}/availability", json.dumps({"state": "online" if online else "offline"}), retain=True)

    def open_network(self) -> None:
        self.permit_join = True
        self.b.publish(f"{self.base}/bridge/info", json.dumps(self.info()), retain=True)

    def bridge_offline(self) -> None:
        self.b.publish(f"{self.base}/bridge/state", json.dumps({"state": "offline"}), retain=True)


class DeconzGateway:
    """deCONZ REST API + event WebSocket. Resource ids are deCONZ's numbering; uniqueid = MAC-endpoint-cluster."""

    def __init__(self, api_key: str = "0A1B2C3D4E"):
        self.key = api_key
        self.server = self.ws_server = None
        self.port = self.ws_port = 0
        self.clients: list = []
        self.writes: list[str] = []
        self.requests: list[str] = []
        self.reachable = {ieee: True for ieee in MACS}
        self.permit = 0

    def _sensor(self, rid, name, typ, ieee, ep_cluster, state, battery=None):
        cfg = {"on": True, "reachable": self.reachable[ieee]}
        if battery is not None:
            cfg["battery"] = battery
        return rid, {"name": name, "type": typ, "uniqueid": f"{MACS[ieee]}-{ep_cluster}", "modelid": next(d["model_id"] for d in DEVICES if d["ieee_address"] == ieee),
                     "manufacturername": "LUMI" if ieee.startswith("0x00158d") else "_TZ3000_gjnozsaz", "state": {**state, "lastupdated": iso()[:-1]},
                     "config": cfg, "lastseen": iso()[:16] + "Z", "swversion": "20191205", "ep": int(ep_cluster.split("-")[0], 16)}

    def sensors(self) -> dict:
        r = readings()
        c, door, plug = r["cold-room/climate"], r["cold-room/door"], r["compressor-plug"]
        aq, dr, pl = DEVICES[0]["ieee_address"], DEVICES[1]["ieee_address"], DEVICES[2]["ieee_address"]
        return dict([
            self._sensor("2", "Cold room temperature", "ZHATemperature", aq, "01-0402", {"temperature": round(c["temperature"] * 100)}, 91),
            self._sensor("3", "Cold room humidity", "ZHAHumidity", aq, "01-0405", {"humidity": round(c["humidity"] * 100)}, 91),
            self._sensor("4", "Cold room pressure", "ZHAPressure", aq, "01-0403", {"pressure": round(c["pressure"])}, 91),
            self._sensor("5", "Cold room door", "ZHAOpenClose", dr, "01-0006", {"open": not door["contact"]}, 100),
            self._sensor("6", "Compressor power", "ZHAPower", pl, "01-0b04", {"power": round(plug["power"]), "current": 3400, "voltage": 230}),
            self._sensor("7", "Compressor energy", "ZHAConsumption", pl, "01-0702", {"consumption": 1532170, "power": round(plug["power"])}),
            ("1", {"name": "Daylight", "type": "Daylight", "uniqueid": "00:21:2e:ff:ff:00:aa:bb-01", "state": {"daylight": True}, "config": {"on": True}}),
        ])

    def lights(self) -> dict:
        pl, li = DEVICES[2]["ieee_address"], DEVICES[3]["ieee_address"]
        return {"1": {"name": "Compressor plug", "type": "On/Off plug-in unit", "uniqueid": f"{MACS[pl]}-01", "modelid": "TS011F",
                      "manufacturername": "_TZ3000_gjnozsaz", "state": {"on": True, "reachable": self.reachable[pl]}, "lastseen": iso()[:16] + "Z"},
                "2": {"name": "Aisle light", "type": "Extended color light", "uniqueid": f"{MACS[li]}-0b", "modelid": "LCA001",
                      "manufacturername": "Signify Netherlands B.V.", "state": {"on": True, "bri": 200, "xy": [0.4573, 0.41], "colormode": "xy",
                                                                                 "reachable": self.reachable[li]}, "lastseen": iso()[:16] + "Z"}}

    def config(self) -> dict:
        return {"name": "Phoscon-GW", "bridgeid": "00212EFFFF00AABB", "swversion": "2.28.1", "apiversion": "1.16.0", "zigbeechannel": 15,
                "panid": 6754, "websocketport": self.ws_port, "permitjoin": self.permit, "websocketnotifyall": True}

    async def _http(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 10)
            line, *hl = head.decode("latin-1").split("\r\n")
            method, path = line.split()[:2]
            hdrs = {k.strip().lower(): v.strip() for k, _, v in (h.partition(":") for h in hl if ":" in h)}
            if int(hdrs.get("content-length") or 0):
                await r.readexactly(int(hdrs["content-length"]))
            self.requests.append(f"{method} {path}")
            parts = path.strip("/").split("/")
            if method != "GET":
                self.writes.append(f"{method} {path}")
                status, doc = 405, [{"error": {"type": 3, "address": path, "description": "method not available"}}]
            elif len(parts) < 2 or parts[0] != "api":
                status, doc = 404, {}
            elif parts[1] != self.key:
                status, doc = 403, [{"error": {"type": 1, "address": "/" + "/".join(parts[2:]), "description": "unauthorized user"}}]
            else:
                what = parts[2] if len(parts) > 2 else ""
                doc = {"config": self.config, "sensors": self.sensors, "lights": self.lights}.get(what, lambda: None)()
                status = 200 if doc is not None else 404
            body = json.dumps(doc).encode()
            w.write(f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
            await w.drain()
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, ValueError, ConnectionError):
            pass
        finally:
            w.close()

    async def _ws(self, r, w) -> None:
        ws, _ = await W.accept(r, w)
        if ws is None:
            return
        self.clients.append(ws)
        try:
            while True:
                self.writes.append(f"WS {await ws.recv()!r}")
        except (W.Closed, ConnectionError):
            pass
        finally:
            if ws in self.clients:
                self.clients.remove(ws)

    async def event(self, r: str, rid: str, state: dict | None = None, config: dict | None = None) -> None:
        src = (self.sensors() if r == "sensors" else self.lights())[rid]
        ev = {"t": "event", "e": "changed", "r": r, "id": rid, "uniqueid": src["uniqueid"]}
        if state is not None:
            ev["state"] = {**state, "lastupdated": iso()[:-1]}
        if config is not None:
            ev["config"] = config
        for ws in list(self.clients):
            try:
                await ws.send(json.dumps(ev))
            except (W.Closed, ConnectionError):
                pass

    async def start(self, host: str = "127.0.0.1", port: int = 0) -> "DeconzGateway":
        self.ws_server = await asyncio.start_server(self._ws, host, 0)
        self.ws_port = self.ws_server.sockets[0].getsockname()[1]
        self.server = await asyncio.start_server(self._http, host, port)
        self.port = self.server.sockets[0].getsockname()[1]
        self.url = f"http://{host}:{self.port}"
        return self

    def stop(self) -> None:
        for s in (self.server, self.ws_server):
            if s:
                s.close()
        for ws in list(self.clients):
            ws.w.close()


async def _main(mqtt_port: int, deconz_port: int) -> None:
    from mqtt_broker import MqttBroker
    broker = MqttBroker()
    port = await broker.start("0.0.0.0", mqtt_port)
    z = Z2mBridge(broker)
    z.announce()
    gw = await DeconzGateway().start("0.0.0.0", deconz_port)
    print(f"Zigbee2MQTT on mqtt://127.0.0.1:{port} (base zigbee2mqtt); deCONZ on {gw.url} key {gw.key}, WebSocket {gw.ws_port}")
    while True:
        z.report()
        await gw.event("sensors", "2", {"temperature": round(readings()["cold-room/climate"]["temperature"] * 100)})
        await asyncio.sleep(5)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--mqtt-port", type=int, default=1883)
    ap.add_argument("--deconz-port", type=int, default=8090)
    a = ap.parse_args()
    asyncio.run(_main(a.mqtt_port, a.deconz_port))
