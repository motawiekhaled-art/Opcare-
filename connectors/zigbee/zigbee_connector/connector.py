"""Zigbee connector (spec OSS-DAQ-CON-001 section 15.60), built on opcare_connector_sdk, Opcare's own MQTT client and the
SDK's HTTP and WebSocket code: no paho, zigpy, zigbee-herdsman or deCONZ library.

Zigbee sensors, plugs, meters, valves and lights reach a site through a coordinator run by Zigbee2MQTT or deCONZ
(Phoscon). The connector reads them there:

- `zigbee2mqtt`: the bridge's MQTT topics — `bridge/devices` (each device's model, power source, interview state and
  its "exposes", which name and type every value), `bridge/info`, `bridge/state`, the device state messages
  (`<base>/<friendly name>`) and availability (`<base>/<friendly name>/availability`).
- `deconz`: the REST API (`/api/<key>/sensors`, `/lights`, `/config`, GET only) polled every `poll_s`, and the
  gateway's WebSocket event stream for changes between polls. A physical device is the set of resources whose
  uniqueid starts with its MAC; their states are merged (deCONZ hundredths of °C / % are scaled to units).

Per device: values by property (dot path for composite values such as color.x), online, last seen, link quality,
battery, messages, interview / supported, model, vendor, power source. Per network: bridge online, devices, devices
offline, permit join, channel, PAN id, version — and an event when someone opens the network for joining.

Read-only (spec 12 rule 22): MQTT CONNECT, SUBSCRIBE, PINGREQ and acknowledgements only — never PUBLISH, so never
`/set`, `/get` or `bridge/request/*` (no switching, no permit join, no removal). deCONZ: HTTP GET and the event
WebSocket only; nothing is sent on the WebSocket.
"""
from __future__ import annotations

import asyncio
import json
import random
import time
from datetime import datetime, timezone

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk import http as H
from opcare_connector_sdk import websocket as W

from . import packets as P
from .client import MqttClient, tls_context

DEVICE_METRICS = ["online", "last_seen_s", "messages", "linkquality", "battery", "interview_ok", "supported", "model", "vendor", "power_source"]
NETWORK_METRICS = ["bridge_online", "devices", "devices_offline", "permit_join", "channel", "pan_id", "version"]
STRING_METRICS = {"model", "vendor", "power_source", "version"}
BOOL_METRICS = {"online", "interview_ok", "supported", "bridge_online", "permit_join"}
SPECIFIC = {"light", "switch", "lock", "climate", "fan", "cover"}
DECONZ_SCALE = {"temperature": 0.01, "humidity": 0.01, "measured_value": 1}


def convert(value, data_type: str):
    if value is None:
        raise TypeError("no value")
    if data_type == "string":
        return str(value).lower() if isinstance(value, bool) else json.dumps(value) if isinstance(value, (dict, list)) else str(value)
    if data_type == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)) and value in (0, 1):
            return bool(value)
        if isinstance(value, str) and value.upper() in ("ON", "OFF", "TRUE", "FALSE", "OPEN", "CLOSED", "LOCK", "UNLOCK"):
            return value.upper() in ("ON", "TRUE", "OPEN", "LOCK")
        raise TypeError("not on/off")
    if isinstance(value, bool):
        return int(value) if data_type == "int" else float(value)
    if isinstance(value, (str, dict, list)):
        raise TypeError("not a number")
    return int(round(value)) if data_type == "int" else float(value)


def get_path(doc, path: str):
    cur = doc
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def exposes_index(exposes: list, prefix: str = "") -> dict[str, dict]:
    """Property path -> expose (type, unit, value_on / value_off, access, values) from a Zigbee2MQTT definition."""
    out: dict[str, dict] = {}
    for e in exposes or []:
        t = e.get("type")
        if t in SPECIFIC:                                       # features are top-level properties of the state
            out.update(exposes_index(e.get("features") or [], prefix))
        elif t in ("composite", "list") and e.get("features") and e.get("property"):
            out.update(exposes_index(e.get("features") or [], f"{prefix}{e['property']}."))
        elif e.get("property"):
            out[prefix + e["property"]] = e
    return out


def expose_type(e: dict | None) -> str:
    t = (e or {}).get("type")
    return {"binary": "bool", "numeric": "float", "enum": "string", "text": "string"}.get(t, "float")


def to_epoch(v) -> float | None:
    if isinstance(v, (int, float)):
        return v / 1000 if v > 1e11 else float(v)
    if isinstance(v, str) and v and v.lower() != "none":
        try:
            d = datetime.fromisoformat(v.replace("Z", "+00:00"))
            return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
        except ValueError:
            return None
    return None



class _NullSink:
    """Sink for a short look at a source that is not running (browse before saving): values and events are dropped."""
    def value(self, *a, **k): pass
    def event(self, *a, **k): pass
    def device_state(self, *a, **k): pass
    def device_ok(self, *a, **k): pass

class Device:
    def __init__(self, cfg: dict):
        self.cfg, self.id = cfg, cfg["id"]
        self.friendly = cfg.get("friendly_name")
        self.ieee = (cfg.get("ieee_address") or "").lower()
        self.mac = (cfg.get("mac") or "").lower()
        self.state: dict = {}
        self.exposes: dict[str, dict] = {}
        self.info: dict = {}
        self.messages = 0
        self.available: bool | None = None
        self.last_seen: float | None = None                    # wall clock (epoch s)
        self.resources: set[str] = set()


class ZigbeeConnector(Connector):
    type = "zigbee"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.devs: dict[str, Device] = {}
        self.client: MqttClient | None = None
        self.tasks: list[asyncio.Task] = []
        self.state = "connecting"
        self.bridge: dict = {"bridge_online": None}
        self.known: dict[str, dict] = {}                        # every device the bridge reports: key -> summary
        self.by_name: dict[str, Device] = {}
        self.deconz_ws_ok = False
        self.stats = {"messages": 0, "state_messages": 0, "decode_errors": 0, "polls": 0, "ws_events": 0, "permit_join_events": 0}

    # ---------------------------------------------------------------- configuration
    def device_of(self, address: dict) -> str:
        return address["device"] if "device" in address else "network"

    def devices(self, config: dict) -> list[str]:
        ids = [d["id"] for d in config["connection"].get("devices", [])]
        return ids + (["network"] if any("network" in p["address"] for p in config.get("points", [])) else [])

    async def validate(self, config: dict) -> list[str]:
        errs = []
        c = config["connection"]
        src = c["source"]
        ids = {d["id"]: d for d in c.get("devices", [])}
        for d in ids.values():
            if src == "zigbee2mqtt" and not (d.get("friendly_name") or d.get("ieee_address")):
                errs.append(f"connection/devices/{d['id']}: friendly_name or ieee_address is needed with Zigbee2MQTT")
            if src == "deconz" and not d.get("mac"):
                errs.append(f"connection/devices/{d['id']}: mac (the start of the resources' uniqueid) is needed with deCONZ")
        if src == "zigbee2mqtt" and not c.get("broker_url"):
            errs.append("connection: broker_url is required for Zigbee2MQTT")
        if src == "deconz" and not (c.get("deconz") or {}).get("url"):
            errs.append("connection/deconz: url is required")
        seen = {}
        for p in config["points"]:
            a = p["address"]
            if "device" in a and a["device"] not in ids:
                errs.append(f"{p['tag_id']}: no device '{a['device']}' in the connection")
            m = a.get("metric")
            if m in STRING_METRICS and p["data_type"] != "string":
                errs.append(f"{p['tag_id']}: '{m}' is text: use data_type string")
            if src == "deconz" and m in ("interview_ok", "supported", "bridge_online"):
                errs.append(f"{p['tag_id']}: '{m}' comes from Zigbee2MQTT only")
            key = (a.get("device"), a.get("network"), m, a.get("property"), p["data_type"])
            if key in seen:
                errs.append(f"{p['tag_id']}: the same value is already tag {seen[key]}")
            seen[key] = p["tag_id"]
        return errs

    def _acq(self, config: dict | None = None) -> dict:
        return (config or self.config).get("acquisition") or {}

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked Zigbee request {request}", attrs={"request": request})

    def _guard(self) -> ReadOnlyGuard:
        return ReadOnlyGuard("zigbee", ALLOW["zigbee"], on_block=self._blocked)

    def _base(self, config: dict | None = None) -> str:
        return ((config or self.config)["connection"].get("zigbee2mqtt") or {}).get("base_topic", "zigbee2mqtt").rstrip("/")

    def _client(self, config: dict, on_message=None) -> MqttClient:
        c = config["connection"]
        tls = c.get("tls") or {}
        ctx = None
        if c["broker_url"].startswith("mqtts"):
            ctx = tls_context(self.secret(tls["ca_cert_ref"]) if tls.get("ca_cert_ref") else None, None, None, bool(tls.get("insecure_skip_verify")))
        return MqttClient(c["broker_url"], self._guard(), P.V311 if c.get("protocol_version", "3.1.1") == "3.1.1" else P.V5,
                          client_id=c.get("client_id"), username=c.get("username"),
                          password=self.secret(c["password_ref"]) if c.get("password_ref") else None,
                          keepalive=c.get("keepalive_s", 60), ssl_ctx=ctx, on_message=on_message)

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.devs = {d["id"]: Device(d) for d in config["connection"].get("devices", [])}
        self.by_name = {d.friendly: d for d in self.devs.values() if d.friendly}
        if config["connection"]["source"] == "zigbee2mqtt":
            self.tasks = [asyncio.create_task(self._run_mqtt())]
        else:
            self.tasks = [asyncio.create_task(self._run_deconz_poll()), asyncio.create_task(self._run_deconz_ws())]
        self.tasks.append(asyncio.create_task(self._ticker()))

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config.get("connection") != self.config.get("connection"):
            return False
        self.config, self.table = config, table
        for d in self.devs.values():
            self._publish(d)
        self._publish_network()
        return True

    async def stop(self) -> None:
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.client:
            await self.client.close()

    def _points(self, device: str) -> list:
        return [p for p in self.table.points.values() if self.device_of(p.address) == device]

    def _set_state(self, state: str, exc: ConnectorError | None = None) -> None:
        if state != self.state:
            self.state = state
            for d in self.devices(self.config):
                self.sink.device_state(d, state, exc)
            if state == "connected":
                for d in self.devices(self.config):
                    self.sink.device_ok(d)

    def _fail_points(self, exc: ConnectorError) -> None:
        auth = exc.code == "AUTH_FAILED"
        for p in self.table.points.values():
            if p.address.get("metric") in ("last_seen_s", "messages"):
                continue
            self.sink.value(p.tag_id, None, Q.BAD if auth else Q.BAD_COMM_FAILURE, flags=["AUTH"] if auth else [])

    # ---------------------------------------------------------------- Zigbee2MQTT
    async def _run_mqtt(self) -> None:
        delay = 2.0
        timeout = self._acq().get("request_timeout_ms", 10000) / 1000
        while True:
            try:
                self.client = self._client(self.config, self._on_message)
                await self.client.connect(timeout)
                codes = await self.client.subscribe([(f"{self._base()}/#", 0)], timeout)
                if any(x >= 0x80 for x in codes):
                    raise ConnectorError("AUTH_FAILED", "the broker refused the subscription")
                self._set_state("connected")
                delay = 2.0
                await self.client.closed.wait()
                raise self.client.close_reason or ConnectorError("CONN_CLOSED", "connection to the broker lost")
            except ConnectorError as exc:
                self._set_state("unreachable", exc)
                self._fail_points(exc)
            finally:
                if self.client:
                    await self.client.close()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60.0)

    def _on_message(self, topic: str, payload: bytes, retain: bool) -> None:
        self.stats["messages"] += 1
        base = self._base() + "/"
        if not topic.startswith(base):
            return
        rest = topic[len(base):]
        text = payload.decode("utf-8", "replace")
        try:
            doc = json.loads(text) if text.strip() else None
        except ValueError:
            doc = text.strip()                                     # legacy plain "online" / "offline"
        try:
            if rest.startswith("bridge/"):
                self._z2m_bridge(rest[7:], doc)
            elif rest.endswith("/availability"):
                name = rest[: -len("/availability")]
                st = doc.get("state") if isinstance(doc, dict) else doc
                self._availability(name, st == "online")
            elif rest.endswith(("/set", "/get")) or "/set/" in rest or "/get/" in rest:
                return                                             # someone else's commands: not device state
            elif isinstance(doc, dict):
                self._z2m_state(rest, doc)
        except (KeyError, TypeError, ValueError, AttributeError):
            self.stats["decode_errors"] += 1

    def _z2m_bridge(self, what: str, doc) -> None:
        if what == "state":
            st = doc.get("state") if isinstance(doc, dict) else doc
            self.bridge["bridge_online"] = st == "online"
        elif what == "info" and isinstance(doc, dict):
            was = self.bridge.get("permit_join")
            net = doc.get("network") or {}
            self.bridge.update(permit_join=bool(doc.get("permit_join")), channel=net.get("channel"), pan_id=net.get("pan_id"),
                               version=doc.get("version"), coordinator=(doc.get("coordinator") or {}).get("type"))
            if self.bridge["permit_join"] and was is False:
                self._permit_join_opened(doc.get("permit_join_end") or doc.get("permit_join_timeout"))
        elif what == "devices" and isinstance(doc, list):
            self.known = {}
            for d in doc:
                if d.get("type") == "Coordinator":
                    continue
                ieee, name = (d.get("ieee_address") or "").lower(), d.get("friendly_name")
                df = d.get("definition") or {}
                self.known[ieee] = {"ieee_address": ieee, "friendly_name": name, "model": df.get("model") or d.get("model_id"),
                                    "vendor": df.get("vendor") or d.get("manufacturer"), "description": df.get("description"),
                                    "power_source": d.get("power_source"), "type": d.get("type"),
                                    "interview_ok": bool(d.get("interview_completed")), "supported": bool(d.get("supported")),
                                    "exposes": exposes_index(df.get("exposes") or [])}
            self.by_name = {}
            for dev in self.devs.values():
                k = self.known.get(dev.ieee) if dev.ieee else next((v for v in self.known.values() if v["friendly_name"] == dev.friendly), None)
                if k:
                    dev.friendly, dev.ieee, dev.exposes = k["friendly_name"], k["ieee_address"], k["exposes"]
                    dev.info = {x: k[x] for x in ("model", "vendor", "power_source", "interview_ok", "supported", "description")}
                if dev.friendly:
                    self.by_name[dev.friendly] = dev
                self._publish(dev)
        elif what == "event" and isinstance(doc, dict) and doc.get("type") == "device_joined":
            data = doc.get("data") or {}
            self.sink.event("zigbee.device_joined", "medium", f"A Zigbee device joined: {data.get('friendly_name') or data.get('ieee_address')}",
                            device="network" if "network" in self.devices(self.config) else None,
                            attrs={k: v for k, v in data.items() if isinstance(v, (str, int, float))})
        self._publish_network()

    def _permit_join_opened(self, until) -> None:
        self.stats["permit_join_events"] += 1
        self.sink.event("zigbee.permit_join", "high", "The Zigbee network is open for new devices to join",
                        device="network" if "network" in self.devices(self.config) else None, attrs={"until": str(until)} if until else {})

    def _availability(self, name: str, online: bool) -> None:
        dev = self.by_name.get(name)
        if dev is None:
            return
        if dev.available is True and not online:
            self.sink.event("zigbee.device_offline", "medium", f"Zigbee device {dev.id} is offline", device=dev.id)
        elif dev.available is False and online:
            self.sink.event("zigbee.device_online", "info", f"Zigbee device {dev.id} is back online", device=dev.id)
        dev.available = online
        self._publish(dev)
        self._publish_network()

    def _z2m_state(self, name: str, doc: dict) -> None:
        self.stats["state_messages"] += 1
        dev = self.by_name.get(name)
        if dev is None:
            return
        dev.state.update(doc)
        dev.messages += 1
        dev.last_seen = to_epoch(doc.get("last_seen")) or time.time()
        if dev.available is None:
            dev.available = True                                   # availability off in Zigbee2MQTT: a message means alive
        self._publish(dev)

    # ---------------------------------------------------------------- deCONZ
    def _deconz_url(self, config: dict | None = None) -> tuple[str, dict]:
        d = (config or self.config)["connection"]["deconz"]
        key = self.secret(d["api_key_ref"]).strip()
        return d["url"].rstrip("/") + f"/api/{key}", d

    async def _get(self, url: str, d: dict, timeout: float):
        self._guard().check("GET")
        ctx = None
        if url.startswith("https"):
            tls = d.get("tls") or {}
            ctx = tls_context(self.secret(tls["ca_cert_ref"]) if tls.get("ca_cert_ref") else None, None, None, bool(tls.get("insecure_skip_verify")))
        r = await H.request("GET", url, {"Accept": "application/json"}, None, ctx, timeout)
        if r.status in (401, 403):
            raise ConnectorError("AUTH_FAILED", "deCONZ refused the API key (unauthorized user)")
        if r.status != 200:
            raise ConnectorError("PROTOCOL_ERROR", f"deCONZ answered HTTP {r.status}")
        doc = json.loads(r.text())
        if isinstance(doc, list) and doc and isinstance(doc[0], dict) and "error" in doc[0]:
            err = doc[0]["error"]
            raise ConnectorError("AUTH_FAILED" if err.get("type") == 1 else "PROTOCOL_ERROR", f"deCONZ: {err.get('description')}")
        return doc

    async def _deconz_snapshot(self, config: dict) -> dict:
        base, d = self._deconz_url(config)
        t = self._acq(config).get("request_timeout_ms", 10000) / 1000
        cfg = await self._get(f"{base}/config", d, t)
        sensors = await self._get(f"{base}/sensors", d, t)
        lights = await self._get(f"{base}/lights", d, t)
        return {"config": cfg, "sensors": sensors or {}, "lights": lights or {}}

    async def _run_deconz_poll(self) -> None:
        delay = 2.0
        while True:
            try:
                snap = await self._deconz_snapshot(self.config)
                self.stats["polls"] += 1
                self._deconz_apply(snap)
                self._set_state("connected")
                delay = (self.config["connection"]["deconz"].get("poll_s", 60))
            except ConnectorError as exc:
                self._set_state("unreachable", exc)
                self._fail_points(exc)
                delay = min(max(delay, 2.0) * 2, 60.0) if self.state != "connected" else 2.0
            except (ValueError, TypeError, AttributeError):
                self.stats["decode_errors"] += 1
                exc = ConnectorError("PROTOCOL_ERROR", "deCONZ answered something that is not its REST API JSON")
                self._set_state("unreachable", exc)
                self._fail_points(exc)
                delay = 30.0
            await asyncio.sleep(delay)

    def _deconz_apply(self, snap: dict) -> None:
        cfg = snap["config"]
        was = self.bridge.get("permit_join")
        self.bridge.update(bridge_online=True, channel=cfg.get("zigbeechannel"), pan_id=cfg.get("panid"), version=cfg.get("swversion"),
                           permit_join=bool(cfg.get("permitjoin")), websocketport=cfg.get("websocketport"))
        if self.bridge["permit_join"] and was is False:
            self._permit_join_opened(None)
        self.known = {}
        for kind in ("sensors", "lights"):
            for rid, r in snap[kind].items():
                uid = (r.get("uniqueid") or "").lower()
                mac = uid.split("-")[0]
                if not mac or r.get("type") in ("Daylight", "Configuration tool", "CLIPGenericStatus", "CLIPGenericFlag"):
                    continue
                k = self.known.setdefault(mac, {"mac": mac, "friendly_name": r.get("name"), "model": r.get("modelid"),
                                                "vendor": r.get("manufacturername"), "resources": []})
                k["resources"].append(f"{kind}/{rid}")
                self._deconz_resource(kind, rid, r)
        self._publish_network()

    def _deconz_resource(self, kind: str, rid: str, r: dict) -> None:
        uid = (r.get("uniqueid") or "").lower()
        dev = next((d for d in self.devs.values() if d.mac and uid.startswith(d.mac)), None)
        if dev is None:
            return
        dev.resources.add(f"{kind}/{rid}")
        st = r.get("state") or {}
        cf = r.get("config") or {}
        for k, v in st.items():
            if k in ("lastupdated", "reachable"):
                continue
            if isinstance(v, (int, float)) and not isinstance(v, bool) and k in DECONZ_SCALE and kind == "sensors":
                v = round(v * DECONZ_SCALE[k], 4)
            dev.state[k] = v
        if "battery" in cf and cf["battery"] is not None:
            dev.state["battery"] = cf["battery"]
        reach = cf.get("reachable", st.get("reachable"))
        if reach is not None:
            self._deconz_reach(dev, bool(reach))
        seen = to_epoch(r.get("lastseen")) or to_epoch(st.get("lastupdated"))
        if seen:
            dev.last_seen = max(dev.last_seen or 0, seen)
        dev.info.update({"model": r.get("modelid") or dev.info.get("model"), "vendor": r.get("manufacturername") or dev.info.get("vendor"),
                         "power_source": "Battery" if "battery" in cf else dev.info.get("power_source") or "Mains"})
        self._publish(dev)

    def _deconz_reach(self, dev: Device, online: bool) -> None:
        if dev.available is True and not online:
            self.sink.event("zigbee.device_offline", "medium", f"Zigbee device {dev.id} is offline", device=dev.id)
        elif dev.available is False and online:
            self.sink.event("zigbee.device_online", "info", f"Zigbee device {dev.id} is back online", device=dev.id)
        dev.available = online

    async def _run_deconz_ws(self) -> None:
        delay = 2.0
        while True:
            ws = None
            try:
                while not self.bridge.get("websocketport"):
                    await asyncio.sleep(0.5)
                d = self.config["connection"]["deconz"]
                host = d["url"].split("://", 1)[1].split("/")[0].rsplit(":", 1)[0]
                url = d.get("websocket_url") or f"{'wss' if d['url'].startswith('https') else 'ws'}://{host}:{self.bridge['websocketport']}"
                self._guard().check("WS_CONNECT")
                ws = await W.connect(url, timeout=10)
                self.deconz_ws_ok = True
                delay = 2.0
                while True:
                    msg = await ws.recv()
                    self._deconz_event(msg)
            except (ConnectorError, OSError):
                pass
            finally:
                self.deconz_ws_ok = False
                if ws:
                    await ws.close(1000)
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 60.0)

    def _deconz_event(self, msg) -> None:
        try:
            ev = json.loads(msg)
        except (ValueError, TypeError):
            self.stats["decode_errors"] += 1
            return
        if not isinstance(ev, dict) or ev.get("t") != "event" or ev.get("r") not in ("sensors", "lights"):
            return
        self.stats["ws_events"] += 1
        uid = (ev.get("uniqueid") or "").lower()
        dev = next((d for d in self.devs.values() if d.mac and uid.startswith(d.mac)), None)
        if dev is None:
            return
        r = {"uniqueid": uid, "state": ev.get("state") or {}, "config": ev.get("config") or {}}
        if ev.get("attr"):
            r["lastseen"] = ev["attr"].get("lastseen")
        dev.messages += 1
        if r["state"]:
            dev.last_seen = time.time()
        self._deconz_resource(ev["r"], str(ev.get("id")), r)

    # ---------------------------------------------------------------- values
    def _metric(self, dev: Device, k: str):
        if k == "online":
            return dev.available
        if k == "last_seen_s":
            return round(max(0.0, time.time() - dev.last_seen), 1) if dev.last_seen else None
        if k == "messages":
            return dev.messages
        if k in ("linkquality", "battery"):
            return dev.state.get(k)
        return dev.info.get(k)

    def _value(self, dev: Device, prop: str, data_type: str):
        v = get_path(dev.state, prop)
        e = dev.exposes.get(prop)
        if e and e.get("type") == "binary" and v is not None and data_type in ("bool", "int", "float"):
            if "value_on" in e and v == e["value_on"]:
                v = True
            elif "value_off" in e and v == e["value_off"]:
                v = False
        return v

    def _publish(self, dev: Device) -> None:
        if not self.table:
            return
        for p in self._points(dev.id):
            a = p.address
            v = self._metric(dev, a["metric"]) if "metric" in a else self._value(dev, a["property"], p.data_type)
            if v is None:
                if "property" in a and dev.messages and dev.exposes and a["property"] not in dev.exposes:
                    self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["NOT_EXPOSED"])
                continue
            try:
                q = Q.GOOD if dev.available is not False or "metric" in a else Q.UNCERTAIN
                self.sink.value(p.tag_id, convert(v, p.data_type), q, flags=[] if q == Q.GOOD else ["DEVICE_OFFLINE"])
            except TypeError:
                self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["TYPE_MISMATCH"])

    def _network(self, k: str):
        if k == "devices":
            return len(self.known)
        if k == "devices_offline":
            return sum(1 for d in self.devs.values() if d.available is False)
        return self.bridge.get(k)

    def _publish_network(self) -> None:
        if not self.table:
            return
        for p in self._points("network"):
            v = self._network(p.address["network"])
            if v is None:
                continue
            try:
                self.sink.value(p.tag_id, convert(v, p.data_type), Q.GOOD)
            except TypeError:
                self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["TYPE_MISMATCH"])

    async def _ticker(self) -> None:
        while True:
            await asyncio.sleep(self._acq().get("default_scan_ms", 10000) / 1000)
            limit = self._acq().get("offline_after_s")
            for dev in self.devs.values():
                if limit and dev.last_seen and dev.available and time.time() - dev.last_seen > limit:
                    self.sink.event("zigbee.device_offline", "medium", f"Zigbee device {dev.id} has not reported for {int(time.time() - dev.last_seen)} s",
                                    device=dev.id)
                    dev.available = False
                    self._publish(dev)
                for p in self._points(dev.id):
                    if p.address.get("metric") == "last_seen_s" and dev.last_seen:
                        self.sink.value(p.tag_id, convert(self._metric(dev, "last_seen_s"), p.data_type), Q.GOOD)
                    elif p.address.get("metric") == "online" and dev.available is None and self.state == "connected":
                        self.sink.value(p.tag_id, None, Q.UNCERTAIN, flags=["NOT_SEEN_YET"])

    # ---------------------------------------------------------------- admin operations
    async def test_connection(self, config: dict) -> dict:
        c = config["connection"]
        t0 = time.monotonic()
        entry: dict = {"id": c["source"]}
        try:
            if c["source"] == "deconz":
                snap = await self._deconz_snapshot(config)
                cfg = snap["config"]
                entry.update(ok=True, info={"name": cfg.get("name"), "version": cfg.get("swversion"), "channel": cfg.get("zigbeechannel"),
                                            "sensors": len(snap["sensors"]), "lights": len(snap["lights"]), "websocket_port": cfg.get("websocketport")})
            else:
                seen: dict[str, bytes] = {}
                cli = self._client(config, lambda t, p, r: seen.__setitem__(t, p))
                try:
                    info = await cli.connect(10)
                    base = self._base(config)
                    codes = await cli.subscribe([(f"{base}/bridge/#", 0)], 10)
                    if any(x >= 0x80 for x in codes):
                        raise ConnectorError("AUTH_FAILED", "the broker refused the subscription")
                    await asyncio.sleep(min(self._acq(config).get("listen_s", 2), 10))
                finally:
                    await cli.close()
                devs = json.loads(seen.get(f"{base}/bridge/devices", b"[]") or b"[]")
                st = seen.get(f"{base}/bridge/state", b"").decode("utf-8", "replace")
                if not seen:
                    raise ConnectorError("PROTOCOL_ERROR", f"nothing under {base}/bridge/: is Zigbee2MQTT running with base_topic '{base}'?")
                entry.update(ok=True, info={**info, "bridge_state": "online" if "online" in st else st or "unknown",
                                            "devices": sum(1 for d in devs if d.get("type") != "Coordinator")})
        except ConnectorError as exc:
            entry.update(ok=False, error=exc.as_dict())
        except ValueError:
            entry.update(ok=False, error={"code": "PROTOCOL_ERROR", "message": "the bridge's answer is not JSON"})
        entry["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return {"devices": [entry]}

    async def _view(self, cfg: dict) -> "ZigbeeConnector":
        """A short look at a source that is not running (browse before saving): Zigbee2MQTT's retained bridge topics and
        the states heard in `listen_s`, or one deCONZ REST snapshot."""
        v = ZigbeeConnector()
        v.secrets_dir, v.data_dir = getattr(self, "secrets_dir", None), getattr(self, "data_dir", None)
        v.config, v.sink, v.state = cfg, _NullSink(), "connected"
        v.table = PointTable(cfg, v.device_of)
        v.devs = {d["id"]: Device(d) for d in cfg["connection"].get("devices", [])}
        v.by_name = {d.friendly: d for d in v.devs.values() if d.friendly}
        if cfg["connection"]["source"] == "deconz":
            v._deconz_apply(await v._deconz_snapshot(cfg))
            return v
        msgs: list = []
        cli = v._client(cfg, lambda t, p, r: msgs.append((t, p, r)))
        try:
            await cli.connect(10)
            await cli.subscribe([(f"{v._base(cfg)}/#", 0)], 10)
            await asyncio.sleep(min(self._acq(cfg).get("listen_s", 2), 10))
        finally:
            await cli.close()
        for m in sorted(msgs, key=lambda m: not m[0].endswith("/bridge/devices")):   # the device list first
            v._on_message(*m)
        return v

    async def browse(self, args: dict) -> dict:
        cfg = args.get("config") or self.config
        if not cfg:
            raise ConnectorError("CFG_INVALID", "no configuration to browse")
        if self.config.get("connection") != cfg.get("connection"):
            return await (await self._view(cfg)).browse({**args, "config": cfg})
        path = str(args.get("path") or "")
        devs = {d["id"]: d for d in cfg["connection"].get("devices", [])}
        if not path:
            items = [{"path": did, "name": d.get("name") or d.get("friendly_name") or did, "kind": "folder", "has_children": True,
                      "info": {k: v for k, v in (self.devs[did].info if did in self.devs else {}).items() if isinstance(v, (str, bool))}}
                     for did, d in devs.items()]
            items.append({"path": "network", "name": "Network (coordinator)", "kind": "folder", "has_children": True})
            configured = {(d.get("ieee_address") or d.get("mac") or "").lower() for d in devs.values()} | {d.get("friendly_name") for d in devs.values()}
            for key, k in sorted(self.known.items()):
                if key in configured or k.get("friendly_name") in configured:
                    continue
                name = k.get("friendly_name") or key
                entry = {"id": "".join(ch if ch.isalnum() else "-" for ch in str(name).lower()).strip("-")[:40] or key}
                entry.update({"ieee_address": key} if key.startswith("0x") else {"mac": key})
                items.append({"path": f"available/{key}", "name": f"{name} ({k.get('vendor') or ''} {k.get('model') or ''}, not configured)".replace("( ", "("),
                              "kind": "object", "has_children": False, "device_entry": entry,
                              "info": {x: v for x, v in k.items() if isinstance(v, (str, bool)) and v != ""}})
            return {"items": items}
        if path == "network":
            return {"items": [{"path": f"network/{k}", "name": k, "kind": "variable", "has_children": False, "address": {"network": k},
                               "data_type": "bool" if k in BOOL_METRICS else "string" if k in STRING_METRICS else "int",
                               "info": {"sample": "" if self._network(k) is None else str(self._network(k))}} for k in NETWORK_METRICS]}
        if path not in devs:
            raise ConnectorError("ADDR_INVALID", f"no device '{path}'")
        dev = self.devs.get(path)
        items = []
        props = dict(dev.exposes) if dev else {}
        for k, v in (dev.state.items() if dev else []):
            if k not in props and k not in ("linkquality", "battery", "last_seen") and not isinstance(v, dict):
                props[k] = {}
        for k, e in sorted(props.items()):
            sample = self._value(dev, k, expose_type(e)) if dev else None
            dt = expose_type(e) if e else ("bool" if isinstance(sample, bool) else "string" if isinstance(sample, str) else "float")
            info = {"sample": "" if sample is None else str(sample).lower() if isinstance(sample, bool) else str(sample)}
            if e.get("unit"):
                info["unit"] = e["unit"]
            if e.get("access") is not None:
                info["access"] = "read" + (", settable" if e["access"] & 2 else "")
            items.append({"path": f"{path}/{k}", "name": e.get("label") or k, "kind": "variable", "has_children": False,
                          "address": {"device": path, "property": k}, "data_type": dt, "info": info})
        for k in DEVICE_METRICS:
            v = self._metric(dev, k) if dev else None
            items.append({"path": f"{path}/metric/{k}", "name": k, "kind": "variable", "has_children": False, "address": {"device": path, "metric": k},
                          "data_type": "bool" if k in BOOL_METRICS else "string" if k in STRING_METRICS else "float" if k == "last_seen_s" else "int",
                          "info": {"sample": "" if v is None else str(v).lower() if isinstance(v, bool) else str(v)}})
        return {"items": items}

    async def read_now(self, args: dict) -> dict:
        wanted = []
        for t in args.get("tag_ids") or []:
            p = self.table.points.get(t) if self.table else None
            if p is None:
                raise ConnectorError("POINT_NOT_FOUND", f"no point {t}")
            wanted.append((t, p.address, p.data_type))
        for a in args.get("addresses") or []:
            wanted.append((None, a["address"], a.get("data_type") or "float"))
        out = []
        for tag, a, dt in wanted:
            entry: dict = {"ts": now_iso()}
            try:
                if "network" in a:
                    v = self._network(a["network"])
                else:
                    dev = self.devs.get(a["device"])
                    v = None if dev is None else self._metric(dev, a["metric"]) if "metric" in a else self._value(dev, a["property"], dt)
                entry.update(v=convert(v, dt), q=Q.GOOD)
            except TypeError:
                entry.update(v=None, q=Q.UNCERTAIN, flags=["NOT_SEEN_YET"])
            entry.update({"t": tag} if tag else {"address": a})
            out.append(entry)
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, "state": self.state, "bridge": {k: v for k, v in self.bridge.items()}, "devices_known": len(self.known),
                "deconz_websocket": self.deconz_ws_ok,
                "devices": {d.id: {"friendly_name": d.friendly, "online": d.available, "messages": d.messages, "properties": len(d.state)}
                            for d in self.devs.values()},
                "mqtt_sent": sorted(set(self.client.sent)) if self.client else []}
