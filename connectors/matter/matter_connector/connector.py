"""Matter / Thread connector (spec OSS-DAQ-CON-001 section 15.62), built on opcare_connector_sdk and the SDK's WebSocket
and HTTP code: no CHIP SDK, python-matter-server client or OpenThread library.

Matter devices (sensors, plugs, thermostats, locks, blinds, bridges) are commissioned into a fabric run by a Matter
controller. The connector reads them through the controller's WebSocket API — python-matter-server, as used by Home
Assistant and other integrations — and the health of the Thread mesh from an OpenThread Border Router's REST API:

- Matter Server: `start_listening` returns every node with its attribute cache ("endpoint/cluster/attribute"); then
  `attribute_updated`, `node_added`, `node_updated` and `node_removed` events keep it current. Values by named
  measurement (temperature, humidity, pressure, illuminance, occupancy, on/off, contact, CO2, PM2.5, active power,
  voltage, current, energy, battery, thermostat, cover position, lock state …, converted from Matter units) or by
  raw attribute path. Per node: online (available), vendor, product, software version, seconds since last update.
- OTBR REST (`GET /node`): Thread role, routers, partition, leader router, network name, extended PAN id.

Read-only (spec 12 rule 24): `start_listening`, `get_nodes` and `get_node` only — never `device_command`,
`write_attribute`, commissioning, credentials, ACL or node removal; HTTP GET to the border router.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import random
import time

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk import http as H
from opcare_connector_sdk import websocket as W

# measurement -> (cluster id, attribute id, conversion)
MEASUREMENTS = {
    "temperature": (1026, 0, lambda v: v / 100), "humidity": (1029, 0, lambda v: v / 100), "pressure": (1027, 0, lambda v: float(v)),
    "illuminance": (1024, 0, lambda v: round(10 ** ((v - 1) / 10000), 2) if v else 0.0), "flow": (1028, 0, lambda v: v / 10),
    "occupancy": (1030, 0, lambda v: bool(v & 1)), "on_off": (6, 0, bool), "contact": (69, 0, bool), "co2": (1037, 0, float),
    "pm25": (1066, 0, float), "pm10": (1069, 0, float), "tvoc": (1070, 0, float), "power": (144, 8, lambda v: v / 1000),
    "voltage": (144, 4, lambda v: v / 1000), "current": (144, 5, lambda v: v / 1000),
    "energy": (145, 1, lambda v: (v.get("energy", v.get("0")) if isinstance(v, dict) else v) / 1e6),
    "battery": (47, 12, lambda v: v / 2), "battery_voltage": (47, 11, lambda v: v / 1000),
    "thermostat_temperature": (513, 0, lambda v: v / 100), "heating_setpoint": (513, 18, lambda v: v / 100),
    "cooling_setpoint": (513, 17, lambda v: v / 100), "cover_position": (258, 14, lambda v: v / 100),
    "lock_state": (257, 0, lambda v: {0: "not_fully_locked", 1: "locked", 2: "unlocked", 3: "unlatched"}.get(v, str(v))),
    "air_quality": (91, 0, lambda v: {0: "unknown", 1: "good", 2: "fair", 3: "moderate", 4: "poor", 5: "very_poor", 6: "extremely_poor"}.get(v, str(v))),
    "level": (8, 0, float), "rssi": (54, 4, float),
}
NODE_METRICS = ["online", "vendor", "product", "software_version", "serial_number", "last_update_s", "updates", "is_bridge"]
SERVER_METRICS = ["online", "nodes", "nodes_offline", "sdk_version", "schema_version", "thread_credentials_set"]
THREAD_METRICS = ["online", "state", "routers", "partition_id", "leader_router_id", "network_name", "ext_pan_id", "rloc16"]
STRING = {"vendor", "product", "software_version", "serial_number", "sdk_version", "state", "network_name", "ext_pan_id", "lock_state", "air_quality"}
BASIC = {"vendor": 1, "product": 3, "software_version": 10, "serial_number": 15}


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
        raise TypeError("not on/off")
    if isinstance(value, bool):
        return int(value) if data_type == "int" else float(value)
    if isinstance(value, (str, dict, list)):
        raise TypeError("not a number")
    return int(round(value)) if data_type == "int" else float(value)



class _NullSink:
    """Sink for a short look at a source that is not running (browse before saving): values and events are dropped."""
    def value(self, *a, **k): pass
    def event(self, *a, **k): pass
    def device_state(self, *a, **k): pass
    def device_ok(self, *a, **k): pass

class Node:
    def __init__(self, data: dict):
        self.id = int(data["node_id"])
        self.attrs: dict[str, object] = dict(data.get("attributes") or {})
        self.available = bool(data.get("available"))
        self.is_bridge = bool(data.get("is_bridge"))
        self.updated = time.monotonic()
        self.updates = 0

    def basic(self, attr: int, endpoint: int | None = None):
        if endpoint not in (None, 0):                               # a bridged device: Bridged Device Basic Information (57)
            v = self.attrs.get(f"{endpoint}/57/{attr}")
            if v is not None:
                return v
        return self.attrs.get(f"0/40/{attr}")

    def endpoints_with(self, cluster: int, attr: int) -> list[int]:
        out = []
        for k in self.attrs:
            e, c, a = k.split("/")
            if int(c) == cluster and int(a) == attr:
                out.append(int(e))
        return sorted(out)


class MatterConnector(Connector):
    type = "matter"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.nodes: dict[int, Node] = {}
        self.server: dict = {}
        self.thread: dict = {}
        self.ws = None
        self.tasks: list[asyncio.Task] = []
        self.state = "connecting"
        self.ids = itertools.count(1)
        self.pending: dict[str, asyncio.Future] = {}
        self.stats = {"messages": 0, "attribute_updates": 0, "node_events": 0, "decode_errors": 0, "thread_polls": 0, "thread_errors": 0}

    # ---------------------------------------------------------------- configuration
    def device_of(self, address: dict) -> str:
        if "device" in address:
            return address["device"]
        return "thread" if "thread" in address else "server"

    def devices(self, config: dict) -> list[str]:
        ids = [d["id"] for d in config["connection"].get("devices", [])]
        pts = config.get("points", [])
        return ids + (["server"] if any("server" in p["address"] for p in pts) else []) + \
            (["thread"] if any("thread" in p["address"] for p in pts) else [])

    async def validate(self, config: dict) -> list[str]:
        errs = []
        c = config["connection"]
        ids = {d["id"]: d for d in c.get("devices", [])}
        nodes = [(d["node_id"], d.get("endpoint")) for d in ids.values()]
        if len(nodes) != len(set(nodes)):
            errs.append("connection/devices: a node_id is given twice (give each bridged device its endpoint)")
        seen = {}
        for p in config["points"]:
            a = p["address"]
            if "device" in a and a["device"] not in ids:
                errs.append(f"{p['tag_id']}: no device '{a['device']}' in the connection")
            if "thread" in a and not c.get("otbr"):
                errs.append(f"{p['tag_id']}: Thread values need connection.otbr (the border router's REST API)")
            k = a.get("metric") or a.get("server") or a.get("thread") or a.get("measurement")
            if k in STRING and p["data_type"] != "string":
                errs.append(f"{p['tag_id']}: '{k}' is text: use data_type string")
            key = json.dumps(a, sort_keys=True) + p["data_type"]
            if key in seen:
                errs.append(f"{p['tag_id']}: the same value is already tag {seen[key]}")
            seen[key] = p["tag_id"]
        return errs

    def _acq(self, config: dict | None = None) -> dict:
        return (config or self.config).get("acquisition") or {}

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked Matter request {request}", attrs={"request": request})

    def _guard(self) -> ReadOnlyGuard:
        return ReadOnlyGuard("matter", ALLOW["matter"], on_block=self._blocked)

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.tasks = [asyncio.create_task(self._run_server()), asyncio.create_task(self._ticker())]
        if config["connection"].get("otbr"):
            self.tasks.append(asyncio.create_task(self._run_thread()))

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config.get("connection") != self.config.get("connection"):
            return False
        self.config, self.table = config, table
        for n in self.nodes.values():
            self._publish_node(n)
        return True

    async def stop(self) -> None:
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.ws:
            await self.ws.close(1000)

    def _devs_for(self, node_id: int) -> list[dict]:
        return [d for d in self.config["connection"].get("devices", []) if int(d["node_id"]) == node_id]

    def _points(self, device: str) -> list:
        return [p for p in self.table.points.values() if self.device_of(p.address) == device]

    def _server_state(self, state: str, exc: ConnectorError | None = None) -> None:
        if state != self.state:
            self.state = state
            for d in self.devices(self.config):
                if d != "thread":
                    self.sink.device_state(d, state, exc)
            if state == "connected":
                for d in self.devices(self.config):
                    if d != "thread":
                        self.sink.device_ok(d)

    # ---------------------------------------------------------------- Matter Server
    async def _command(self, ws, command: str, args: dict | None = None, timeout: float = 30.0):
        self._guard().check(command)
        mid = str(next(self.ids))
        fut = asyncio.get_running_loop().create_future()
        self.pending[mid] = fut
        msg = {"message_id": mid, "command": command}
        if args:
            msg["args"] = args
        await ws.send(json.dumps(msg))
        try:
            return await asyncio.wait_for(fut, timeout)
        finally:
            self.pending.pop(mid, None)

    async def _open(self, config: dict):
        c = config["connection"]
        self._guard().check("WS_CONNECT")
        headers = {}
        if c.get("token_ref"):
            headers["Authorization"] = f"Bearer {self.secret(c['token_ref']).strip()}"
        ctx = None
        if c["url"].startswith("wss"):
            from .tlsutil import tls_context
            tls = c.get("tls") or {}
            ctx = tls_context(self.secret(tls["ca_cert_ref"]) if tls.get("ca_cert_ref") else None, bool(tls.get("insecure_skip_verify")))
        timeout = self._acq(config).get("request_timeout_ms", 10000) / 1000
        ws = await W.connect(c["url"], headers=headers, ssl_context=ctx, timeout=timeout)
        try:
            first = json.loads(await asyncio.wait_for(ws.recv(), timeout))
        except (asyncio.TimeoutError, ValueError, TypeError):
            await ws.close(1000)
            raise ConnectorError("PROTOCOL_ERROR", "no server info from the Matter Server (is this its /ws endpoint?)") from None
        if not isinstance(first, dict) or "sdk_version" not in first:
            await ws.close(1000)
            raise ConnectorError("PROTOCOL_ERROR", "the first message is not python-matter-server's server info")
        return ws, first

    async def _run_server(self) -> None:
        delay = 2.0
        while True:
            reader = None
            try:
                self.ws, info = await self._open(self.config)
                self.server = {"online": True, "sdk_version": info.get("sdk_version"), "schema_version": info.get("schema_version"),
                               "thread_credentials_set": info.get("thread_credentials_set")}
                reader = asyncio.create_task(self._reader(self.ws))
                nodes = await self._command(self.ws, "start_listening")
                self.nodes = {}
                for nd in nodes or []:
                    n = self.nodes[int(nd["node_id"])] = Node(nd)
                    self._publish_node(n)
                self._server_state("connected")
                self._publish_server()
                delay = 2.0
                await reader
                raise ConnectorError("CONN_CLOSED", "the Matter Server closed the connection")
            except (ConnectorError, OSError, asyncio.TimeoutError) as e:
                exc = e if isinstance(e, ConnectorError) else ConnectorError("CONN_TIMEOUT" if isinstance(e, asyncio.TimeoutError) else "CONN_CLOSED", str(e) or "timeout")
                self.server["online"] = False
                self._server_state("unreachable", exc)
                auth = exc.code == "AUTH_FAILED"
                for p in self.table.points.values():
                    if "thread" in p.address or p.address.get("metric") in ("last_update_s", "updates") or p.address.get("server") == "online":
                        continue
                    self.sink.value(p.tag_id, None, Q.BAD if auth else Q.BAD_COMM_FAILURE, flags=["AUTH"] if auth else [])
                self._publish_server()
            finally:
                if reader:
                    reader.cancel()
                for f in self.pending.values():
                    if not f.done():
                        f.set_exception(ConnectorError("CONN_CLOSED", "connection lost"))
                if self.ws:
                    await self.ws.close(1000)
                    self.ws = None
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 60.0)

    async def _reader(self, ws) -> None:
        try:
            while True:
                raw = await ws.recv()
                self.stats["messages"] += 1
                try:
                    msg = json.loads(raw)
                except (ValueError, TypeError):
                    self.stats["decode_errors"] += 1
                    continue
                if not isinstance(msg, dict):
                    continue
                if "message_id" in msg and msg["message_id"] in self.pending:
                    fut = self.pending[msg["message_id"]]
                    if not fut.done():
                        if "error_code" in msg:
                            fut.set_exception(ConnectorError("OP_UNSUPPORTED" if msg["error_code"] == 1 else "PROTOCOL_ERROR",
                                                             f"Matter Server error {msg['error_code']}: {msg.get('details')}"))
                        else:
                            fut.set_result(msg.get("result"))
                    continue
                if "event" in msg:
                    try:
                        self._event(msg["event"], msg.get("data"))
                    except (KeyError, TypeError, ValueError, IndexError):
                        self.stats["decode_errors"] += 1
        except W.Closed:
            return

    def _event(self, ev: str, data) -> None:
        if ev == "attribute_updated":
            node_id, path, value = data
            n = self.nodes.get(int(node_id))
            if n is None:
                return
            self.stats["attribute_updates"] += 1
            n.attrs[path] = value
            n.updated, n.updates = time.monotonic(), n.updates + 1
            self._publish_node(n, path)
        elif ev in ("node_added", "node_updated"):
            self.stats["node_events"] += 1
            old = self.nodes.get(int(data["node_id"]))
            n = Node(data)
            if old:
                n.updates = old.updates + 1
                if old.available and not n.available:
                    self._offline(n)
                elif not old.available and n.available:
                    for d in self._devs_for(n.id):
                        self.sink.event("matter.node_online", "info", f"Matter node {d['id']} is back online", device=d["id"])
            self.nodes[n.id] = n
            self._publish_node(n)
        elif ev == "node_removed":
            self.stats["node_events"] += 1
            n = self.nodes.pop(int(data), None)
            for d in self._devs_for(int(data)):
                self.sink.event("matter.node_removed", "high", f"Matter node {d['id']} was removed from the fabric", device=d["id"])
                for p in self._points(d["id"]):
                    self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["NODE_REMOVED"])
            del n
        elif ev == "server_shutdown":
            raise ConnectorError("CONN_CLOSED", "the Matter Server is shutting down")
        self._publish_server()

    def _offline(self, n: Node) -> None:
        for d in self._devs_for(n.id):
            self.sink.event("matter.node_offline", "medium", f"Matter node {d['id']} is unavailable", device=d["id"])

    # ---------------------------------------------------------------- values
    def _attr_value(self, n: Node, a: dict):
        if "path" in a:
            return n.attrs.get(a["path"])
        cl, at, fn = MEASUREMENTS[a["measurement"]]
        ep = a.get("endpoint")
        if ep is None:
            eps = n.endpoints_with(cl, at)
            if not eps:
                return None
            ep = eps[0]
        raw = n.attrs.get(f"{ep}/{cl}/{at}")
        if raw is None:
            return None
        return fn(raw)

    def _node_metric(self, n: Node, k: str, endpoint: int | None = None):
        if k == "online":
            return n.available
        if k == "last_update_s":
            return round(time.monotonic() - n.updated, 1)
        if k == "updates":
            return n.updates
        if k == "is_bridge":
            return n.is_bridge
        return n.basic(BASIC[k], endpoint)

    def _value_for(self, a: dict):
        d = next((x for x in self.config["connection"].get("devices", []) if x["id"] == a["device"]), None)
        n = self.nodes.get(int(d["node_id"])) if d else None
        if n is None:
            return None, False
        try:
            v = self._node_metric(n, a["metric"], d.get("endpoint")) if "metric" in a else self._attr_value(n, {**a, "endpoint": a.get("endpoint", d.get("endpoint"))} if "measurement" in a else a)
        except (TypeError, ValueError, AttributeError, ZeroDivisionError):
            return None, True
        return v, True

    def _publish_node(self, n: Node, path: str | None = None) -> None:
        if not self.table:
            return
        for d in self._devs_for(n.id):
            for p in self._points(d["id"]):
                a = p.address
                if path and "path" in a and a["path"] != path:
                    continue
                if path and "measurement" in a:
                    cl, at, _ = MEASUREMENTS[a["measurement"]]
                    if not path.endswith(f"/{cl}/{at}"):
                        continue
                v, _ = self._value_for(a)
                if v is None:
                    if "metric" not in a and not path:
                        self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["NO_SUCH_ATTRIBUTE"])
                    continue
                q = Q.GOOD if n.available or "metric" in a else Q.UNCERTAIN
                try:
                    self.sink.value(p.tag_id, convert(v, p.data_type), q, flags=[] if q == Q.GOOD else ["NODE_UNAVAILABLE"])
                except TypeError:
                    self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["TYPE_MISMATCH"])

    def _server_metric(self, k: str):
        if k == "nodes":
            return len(self.nodes) if self.server.get("online") else None
        if k == "nodes_offline":
            return sum(1 for n in self.nodes.values() if not n.available) if self.server.get("online") else None
        return self.server.get(k)

    def _publish_server(self) -> None:
        if not self.table:
            return
        for p in self._points("server"):
            v = self._server_metric(p.address["server"])
            if v is None:
                continue
            try:
                self.sink.value(p.tag_id, convert(v, p.data_type), Q.GOOD)
            except TypeError:
                self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["TYPE_MISMATCH"])

    async def _ticker(self) -> None:
        while True:
            await asyncio.sleep(self._acq().get("default_scan_ms", 10000) / 1000)
            for p in self.table.points.values():
                if p.address.get("metric") == "last_update_s":
                    v, _ = self._value_for(p.address)
                    if v is not None:
                        self.sink.value(p.tag_id, convert(v, p.data_type), Q.GOOD)

    # ---------------------------------------------------------------- Thread (OTBR REST)
    async def _otbr(self, config: dict) -> dict:
        o = config["connection"]["otbr"]
        self._guard().check("GET")
        r = await H.request("GET", o["url"].rstrip("/") + "/node", {"Accept": "application/json"}, None, None,
                            self._acq(config).get("request_timeout_ms", 10000) / 1000)
        if r.status != 200:
            raise ConnectorError("PROTOCOL_ERROR", f"the border router answered HTTP {r.status} for /node")
        doc = json.loads(r.text())
        if not isinstance(doc, dict):
            raise ConnectorError("PROTOCOL_ERROR", "the border router's /node answer is not an object")
        ld = doc.get("LeaderData") or {}
        return {"online": True, "state": doc.get("State") or doc.get("state"), "routers": doc.get("NumOfRouter"),
                "partition_id": ld.get("PartitionId"), "leader_router_id": ld.get("LeaderRouterId"), "network_name": doc.get("NetworkName"),
                "ext_pan_id": doc.get("ExtPanId"), "rloc16": doc.get("Rloc16")}

    async def _run_thread(self) -> None:
        was_ok = None
        while True:
            o = self.config["connection"]["otbr"]
            try:
                prev = self.thread.get("state")
                self.thread = await self._otbr(self.config)
                self.stats["thread_polls"] += 1
                if was_ok is not True:
                    self.sink.device_state("thread", "connected")
                    self.sink.device_ok("thread")
                if prev and self.thread["state"] != prev:
                    sev = "high" if self.thread["state"] in ("disabled", "detached") else "info"
                    self.sink.event("thread.role_changed", sev, f"Thread border router role {prev} -> {self.thread['state']}", device="thread",
                                    attrs={"from": prev, "to": self.thread["state"]})
                was_ok = True
                for p in self._points("thread"):
                    v = self.thread.get(p.address["thread"])
                    if v is None:
                        continue
                    try:
                        self.sink.value(p.tag_id, convert(v, p.data_type), Q.GOOD)
                    except TypeError:
                        self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["TYPE_MISMATCH"])
            except (ConnectorError, ValueError) as e:
                self.stats["thread_errors"] += 1
                exc = e if isinstance(e, ConnectorError) else ConnectorError("PROTOCOL_ERROR", "the border router's answer is not JSON")
                self.thread = {"online": False}
                self.sink.device_state("thread", "unreachable", exc)
                was_ok = False
                for p in self._points("thread"):
                    if p.address["thread"] == "online":
                        self.sink.value(p.tag_id, convert(False, p.data_type), Q.GOOD)
                    else:
                        self.sink.value(p.tag_id, None, Q.BAD_COMM_FAILURE)
            await asyncio.sleep(o.get("poll_s", 30))

    # ---------------------------------------------------------------- admin operations
    async def test_connection(self, config: dict) -> dict:
        out = []
        t0 = time.monotonic()
        entry: dict = {"id": "matter-server"}
        ws = None
        reader = None
        try:
            ws, info = await self._open(config)
            reader = asyncio.create_task(self._reader(ws))
            nodes = await self._command(ws, "get_nodes", timeout=15)
            entry.update(ok=True, info={"sdk_version": info.get("sdk_version"), "schema_version": info.get("schema_version"),
                                        "fabric_id": info.get("fabric_id"), "nodes": len(nodes or []),
                                        "nodes_available": sum(1 for n in nodes or [] if n.get("available"))})
        except ConnectorError as exc:
            entry.update(ok=False, error=exc.as_dict())
        except (OSError, asyncio.TimeoutError) as e:
            entry.update(ok=False, error={"code": "CONN_TIMEOUT" if isinstance(e, asyncio.TimeoutError) else "CONN_REFUSED", "message": str(e) or "timeout"})
        finally:
            if reader:
                reader.cancel()
            if ws:
                await ws.close(1000)
        entry["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
        out.append(entry)
        if config["connection"].get("otbr"):
            t1 = time.monotonic()
            e2: dict = {"id": "thread-border-router"}
            try:
                e2.update(ok=True, info={k: v for k, v in (await self._otbr(config)).items() if v is not None})
            except ConnectorError as exc:
                e2.update(ok=False, error=exc.as_dict())
            except ValueError:
                e2.update(ok=False, error={"code": "PROTOCOL_ERROR", "message": "the answer is not JSON"})
            e2["latency_ms"] = round((time.monotonic() - t1) * 1000, 1)
            out.append(e2)
        return {"devices": out}

    async def _view(self, cfg: dict) -> "MatterConnector":
        """A short look at a source that is not running (browse before saving): the Matter Server's node list and the
        border router's state."""
        v = MatterConnector()
        v.secrets_dir, v.data_dir = getattr(self, "secrets_dir", None), getattr(self, "data_dir", None)
        v.config, v.sink, v.state = cfg, _NullSink(), "connected"
        v.table = PointTable(cfg, v.device_of)
        ws, info = await v._open(cfg)
        reader = asyncio.create_task(v._reader(ws))
        try:
            nodes = await v._command(ws, "get_nodes", timeout=15)
        finally:
            reader.cancel()
            await ws.close(1000)
        v.nodes = {int(n["node_id"]): Node(n) for n in nodes or []}
        v.server = {"online": True, "sdk_version": info.get("sdk_version"), "schema_version": info.get("schema_version")}
        if cfg["connection"].get("otbr"):
            try:
                v.thread = await v._otbr(cfg)
            except (ConnectorError, ValueError):
                v.thread = {"online": False}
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
            items = [{"path": did, "name": d.get("name") or did, "kind": "folder", "has_children": True,
                      "info": {"node_id": d["node_id"], "available": bool(self.nodes.get(int(d["node_id"])) and self.nodes[int(d["node_id"])].available)}}
                     for did, d in devs.items()]
            items.append({"path": "server", "name": "Matter Server", "kind": "folder", "has_children": True})
            if cfg["connection"].get("otbr"):
                items.append({"path": "thread", "name": "Thread border router", "kind": "folder", "has_children": True})
            configured = {int(d["node_id"]) for d in devs.values()}
            for nid, n in sorted(self.nodes.items()):
                if nid in configured:
                    continue
                name = n.basic(5) or n.basic(3) or f"node {nid}"
                entry = {"id": "".join(ch if ch.isalnum() else "-" for ch in str(name).lower()).strip("-")[:40] or f"node-{nid}", "node_id": nid}
                items.append({"path": f"node/{nid}", "name": f"{name} (node {nid}, {n.basic(1) or ''} {n.basic(3) or ''}, not configured)".replace(" ,", ","),
                              "kind": "object", "has_children": False, "device_entry": entry, "info": {"available": n.available, "bridge": n.is_bridge}})
            return {"items": items}
        if path in ("server", "thread"):
            ms = SERVER_METRICS if path == "server" else THREAD_METRICS
            return {"items": [{"path": f"{path}/{k}", "name": k, "kind": "variable", "has_children": False, "address": {path: k},
                               "data_type": "bool" if k in ("online", "thread_credentials_set") else "string" if k in STRING else "int"} for k in ms]}
        if path not in devs:
            raise ConnectorError("ADDR_INVALID", f"no device '{path}'")
        n = self.nodes.get(int(devs[path]["node_id"]))
        items = []
        if n:
            for name, (cl, at, fn) in MEASUREMENTS.items():
                for ep in n.endpoints_with(cl, at):
                    try:
                        sample = fn(n.attrs[f"{ep}/{cl}/{at}"])
                    except (TypeError, ValueError, AttributeError, ZeroDivisionError):
                        sample = None
                    many = len(n.endpoints_with(cl, at)) > 1
                    addr = {"device": path, "measurement": name, **({"endpoint": ep} if many else {})}
                    items.append({"path": f"{path}/{name}/{ep}", "name": f"{name}{f' (endpoint {ep})' if many else ''}", "kind": "variable",
                                  "has_children": False, "address": addr,
                                  "data_type": "bool" if isinstance(sample, bool) else "string" if isinstance(sample, str) else "float",
                                  "info": {"sample": "" if sample is None else str(sample).lower() if isinstance(sample, bool) else str(sample),
                                           "attribute": f"{ep}/{cl}/{at}"}})
        for k in NODE_METRICS:
            v = self._node_metric(n, k, devs[path].get("endpoint")) if n else None
            items.append({"path": f"{path}/metric/{k}", "name": k, "kind": "variable", "has_children": False, "address": {"device": path, "metric": k},
                          "data_type": "bool" if k in ("online", "is_bridge") else "string" if k in STRING else "float" if k == "last_update_s" else "int",
                          "info": {"sample": "" if v is None else str(v)}})
        if n is None:
            items.insert(0, {"path": f"{path}/note", "name": f"Node {devs[path]['node_id']} is not on the Matter Server's fabric", "kind": "object",
                             "has_children": False})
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
                if "server" in a:
                    v = self._server_metric(a["server"])
                elif "thread" in a:
                    v = self.thread.get(a["thread"])
                else:
                    v, _ = self._value_for(a)
                entry.update(v=convert(v, dt), q=Q.GOOD)
            except TypeError:
                entry.update(v=None, q=Q.UNCERTAIN, flags=["NOT_SEEN_YET"])
            entry.update({"t": tag} if tag else {"address": a})
            out.append(entry)
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, "state": self.state, "server": self.server, "thread": self.thread,
                "nodes": {n.id: {"available": n.available, "attributes": len(n.attrs), "updates": n.updates} for n in self.nodes.values()}}
