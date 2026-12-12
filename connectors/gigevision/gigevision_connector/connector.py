"""GigE Vision camera connector (spec OSS-DAQ-CON-001 section 15.56), built on opcare_connector_sdk and Opcare's own
GVCP, GenICam and GVSP code: no Aravis, eBUS, Spinnaker, Vimba or pylon library.

Machine vision cameras on production lines are controlled by the vision application (inspection, measurement, robot
guidance). This connector watches them beside it, without disturbing it: it reads the camera's identity, state and
GenICam features (temperature, status flags, frame counter, exposure, gain, line status …) with monitor access, and
measures the multicast image stream the application set up (frame rate, incomplete frames, lost packets, bandwidth,
image size, pixel format).

Read-only (spec 12 rule 18): DISCOVERY, READREG and READMEM; it never takes control privilege, never writes a register
or memory and never asks for a resend.
"""
from __future__ import annotations

import asyncio
import hashlib
import pathlib
import random
import time

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso

from . import gvsp
from .genicam import GenicamError, NodeMap, Reader
from .gvcp import PORT, GvcpClient, GvcpError, broadcast_discovery

INFO = ["online", "manufacturer", "model", "device_version", "serial", "user_name", "mac", "ip", "spec_version", "control",
        "controller_ip", "heartbeat_timeout_ms", "stream_destination", "stream_packet_size", "xml_url"]
STREAM = ["streaming", "fps", "frames", "frames_incomplete", "frames_skipped", "packets_lost", "bandwidth_mbps", "width", "height",
          "pixel_format", "payload_type"]
INFO_TYPE = {"online": "bool", "heartbeat_timeout_ms": "int", "stream_packet_size": "int"}
STREAM_TYPE = {"streaming": "bool", "fps": "float", "bandwidth_mbps": "float", "pixel_format": "string", "payload_type": "string"}


def convert(value, data_type: str):
    if isinstance(value, dict):                                     # an enumeration
        value = value["entry"] if data_type == "string" and value["entry"] else value["value"]
    if value is None:
        raise TypeError("no value")
    if data_type == "string":
        return str(value).lower() if isinstance(value, bool) else str(value)
    if data_type == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, int):
            return value != 0
        raise TypeError("not on/off")
    if isinstance(value, str):
        raise TypeError("not a number")
    return int(round(value)) if data_type == "int" else float(value)


def default_type(v) -> str:
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, dict) or isinstance(v, str):
        return "string"
    if isinstance(v, float):
        return "float"
    return "int"


class Camera:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.id = cfg["id"]
        self.cli: GvcpClient | None = None
        self.nodemap: NodeMap | None = None
        self.reader: Reader | None = None
        self.info: dict = {}
        self.xml_url = ""
        self.state = "connecting"
        self.task: asyncio.Task | None = None
        self.stream_tr = None
        self.monitor: gvsp.StreamMonitor | None = None
        self.was_streaming = False
        self.last_values: dict = {}
        self.last_at = 0.0


class GigEVisionConnector(Connector):
    type = "gigevision"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.cameras: dict[str, Camera] = {}
        self.discovery_target = ("255.255.255.255", PORT)            # tests point this at a simulated camera
        self.stats = {"cycles": 0, "reads": 0, "errors": 0, "xml_loaded": 0, "xml_cached": 0, "access_denied": 0}

    # ---------------------------------------------------------------- configuration
    def device_of(self, address: dict) -> str:
        return address["camera"]

    def devices(self, config: dict) -> list[str]:
        return [c["id"] for c in config["connection"]["cameras"]]

    async def validate(self, config: dict) -> list[str]:
        errs = []
        cams = {c["id"]: c for c in config["connection"]["cameras"]}
        ports = {}
        for c in cams.values():
            st = c.get("stream")
            if st:
                key = st["port"]
                if key in ports and ports[key] != st["group"]:
                    errs.append(f"connection/cameras/{c['id']}: stream port {key} is already used for group {ports[key]}")
                ports[key] = st["group"]
        seen = {}
        for p in config["points"]:
            a = p["address"]
            if a["camera"] not in cams:
                errs.append(f"{p['tag_id']}: no camera '{a['camera']}' in the connection")
                continue
            if "stream" in a and not cams[a["camera"]].get("stream"):
                errs.append(f"{p['tag_id']}: stream metrics need the camera's 'stream' (multicast group and port)")
            if a.get("info") == "online" and p["data_type"] == "float":
                errs.append(f"{p['tag_id']}: 'online' cannot be 'float'")
            key = (a["camera"], a.get("feature"), a.get("info"), a.get("stream"), a.get("register"), p["data_type"])
            if key in seen:
                errs.append(f"{p['tag_id']}: the same value is already tag {seen[key]}")
            seen[key] = p["tag_id"]
        return errs

    def _acq(self, config: dict | None = None) -> dict:
        return (config or self.config).get("acquisition") or {}

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked GigE Vision request {request}", attrs={"request": request})

    def _guard(self) -> ReadOnlyGuard:
        return ReadOnlyGuard("gigevision", ALLOW["gigevision"], on_block=self._blocked)

    def _client(self, config: dict, cam: dict) -> GvcpClient:
        c = config["connection"]
        return GvcpClient(cam["host"], cam.get("port", PORT), self._guard(), timeout=c.get("timeout_ms", 1000) / 1000, retries=c.get("retries", 2))

    # ---------------------------------------------------------------- GenICam description (cached in /data)
    def _cache_path(self, info: dict, url: str) -> pathlib.Path:
        key = hashlib.sha256(f"{info.get('manufacturer')}|{info.get('model')}|{info.get('device_version')}|{url}".encode()).hexdigest()[:24]
        return self.state_file(f"genicam-{key}.xml")

    async def _load_xml(self, config: dict, cli: GvcpClient, info: dict) -> tuple[str, NodeMap]:
        from .gvcp import REG, cstr
        url = cstr(await cli.readmem(REG["first_url"], 512))
        path = self._cache_path(info, url) if config["connection"].get("xml_cache", True) else None
        if path and path.is_file():
            try:
                nm = NodeMap(path.read_bytes())
                self.stats["xml_cached"] += 1
                return url, nm
            except GenicamError:
                pass
        url, data = await cli.xml()
        nm = NodeMap(data)
        self.stats["xml_loaded"] += 1
        if path:
            try:
                path.write_bytes(data)
            except OSError:
                pass
        return url, nm

    async def _open(self, config: dict, cam_cfg: dict, need_xml: bool = True) -> tuple[GvcpClient, dict, str, NodeMap | None]:
        cli = await self._client(config, cam_cfg).open()
        try:
            info = await cli.bootstrap()
            url, nm = "", None
            if need_xml:
                url, nm = await self._load_xml(config, cli, info)
            return cli, info, url, nm
        except BaseException:
            cli.close()
            raise

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        for c in config["connection"]["cameras"]:
            cam = self.cameras[c["id"]] = Camera(c)
            cam.task = asyncio.create_task(self._run(cam))

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config.get("connection") != self.config.get("connection") or self._acq(config) != self._acq():
            return False
        self.config, self.table = config, table
        return True

    async def stop(self) -> None:
        tasks = [c.task for c in self.cameras.values() if c.task]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for c in self.cameras.values():
            if c.cli:
                c.cli.close()
            if c.stream_tr:
                c.stream_tr.close()
        self.cameras = {}

    def _points(self, camera: str) -> list:
        return [p for p in self.table.points.values() if p.address["camera"] == camera]

    def _set_state(self, cam: Camera, state: str, exc: ConnectorError | None = None) -> None:
        if state != cam.state:
            cam.state = state
            self.sink.device_state(cam.id, state, exc)

    async def _run(self, cam: Camera) -> None:
        st = cam.cfg.get("stream")
        if st:
            try:
                cam.stream_tr, cam.monitor = await gvsp.listen(st["group"], st["port"], None, st.get("interface", "0.0.0.0"), self._guard())
            except OSError as e:
                self.sink.event("config.rejected", "medium", f"Camera {cam.id}: cannot listen to the stream {st['group']}:{st['port']} ({e})",
                                device=cam.id)
        delay = 1.0
        while True:
            try:
                if cam.cli is None:
                    need_xml = any("feature" in p.address for p in self._points(cam.id))
                    cam.cli, cam.info, cam.xml_url, cam.nodemap = await self._open(self.config, cam.cfg, need_xml)
                    if cam.monitor:
                        cam.monitor.source_ip = cam.cli.target_ip
                    cam.reader = Reader(cam.nodemap, cam.cli.readmem) if cam.nodemap else None
                    self._set_state(cam, "connected")
                    self.sink.device_ok(cam.id)
                    delay = 1.0
                await self._cycle(cam)
                await asyncio.sleep(self._acq().get("default_scan_ms", 5000) / 1000)
            except (GvcpError, GenicamError) as e:
                exc = ConnectorError(getattr(e, "code", "PROTOCOL_ERROR"), f"camera {cam.id}: {e}")
                self._down(cam, exc)
                await asyncio.sleep(delay * random.uniform(0.8, 1.2))
                delay = min(delay * 2, 60.0)
            except ConnectorError as exc:
                self._down(cam, exc)
                await asyncio.sleep(delay * random.uniform(0.8, 1.2))
                delay = min(delay * 2, 60.0)

    def _down(self, cam: Camera, exc: ConnectorError) -> None:
        self.stats["errors"] += 1
        if cam.cli:
            cam.cli.close()
            cam.cli = None
        if exc.code == "DEVICE_BUSY":
            self.stats["access_denied"] += 1
        self._set_state(cam, "unreachable", exc)
        for p in self._points(cam.id):
            a = p.address
            if a.get("info") == "online":
                self.sink.value(p.tag_id, convert(exc.code == "DEVICE_BUSY", p.data_type), Q.GOOD)
            elif "stream" in a and cam.monitor:
                continue                                         # the stream is measured on its own
            else:
                self.sink.value(p.tag_id, None, Q.BAD if exc.code == "DEVICE_BUSY" else Q.BAD_COMM_FAILURE,
                                flags=["EXCLUSIVE_ACCESS"] if exc.code == "DEVICE_BUSY" else [])
        self._publish_stream(cam)

    async def _read_info(self, cam: Camera) -> dict:
        info = {**cam.info, **await cam.cli.bootstrap(strings=False)}
        prev = cam.info.get("control")
        if prev and prev != info["control"]:
            who = f" by {info['controller_ip']}" if info.get("controller_ip") else ""
            self.sink.event("gige.control", "info", f"Camera {cam.id}: control {prev} -> {info['control']}{who}", device=cam.id,
                            attrs={"from": prev, "to": info["control"], "controller_ip": info.get("controller_ip", "")})
        cam.info = info
        return info

    async def _cycle(self, cam: Camera) -> None:
        pts = self._points(cam.id)
        self.stats["cycles"] += 1
        await self._read_info(cam)                               # control state and stream destination, every cycle
        if cam.reader:
            cam.reader.clear()
        for p in pts:
            a = p.address
            if "stream" in a:
                continue
            try:
                v = await self._value(cam, a)
                self.stats["reads"] += 1
                cam.last_values[self._key(a)] = v
                self.sink.value(p.tag_id, convert(v, p.data_type), Q.GOOD)
            except TypeError:
                self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["TYPE_MISMATCH"])
            except (GenicamError, KeyError) as e:
                self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["NODE_NOT_FOUND" if "no feature" in str(e) else "GENICAM"])
            except GvcpError as e:
                if e.code in ("CONN_TIMEOUT", "CONN_REFUSED", "DEVICE_BUSY"):
                    raise
                self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["INVALID_ADDRESS" if e.code == "POINT_NOT_FOUND" else "READ_ERROR"])
        cam.last_at = time.monotonic()
        self._publish_stream(cam)

    @staticmethod
    def _key(a: dict) -> str:
        return a["feature"] if "feature" in a else f"info:{a['info']}" if "info" in a else f"register:{a.get('register')}"

    async def _value(self, cam: Camera, a: dict):
        if "feature" in a:
            if not cam.reader:
                raise GenicamError("no GenICam description")
            return await cam.reader.get(a["feature"])
        if "register" in a:
            return await cam.cli.readreg(a["register"])
        k = a["info"]
        if k == "online":
            return True
        if k == "xml_url":
            return cam.xml_url or "(not loaded)"
        return cam.info.get(k, "")

    def _publish_stream(self, cam: Camera) -> None:
        if not cam.monitor:
            return
        m = cam.monitor.measure(self._acq().get("stream_window_s", 5))
        cam.last_values["_stream"] = m
        if cam.was_streaming and not m["streaming"]:
            self.sink.event("gige.stream_down", "medium", f"Camera {cam.id}: the image stream stopped", device=cam.id,
                            attrs={"frames": m["frames"]})
        cam.was_streaming = m["streaming"]
        for p in self._points(cam.id):
            k = p.address.get("stream")
            if k is None:
                continue
            v = m.get(k)
            if k in ("width", "height", "pixel_format", "payload_type") and v is None:
                self.sink.value(p.tag_id, None, Q.UNCERTAIN, flags=["NO_STREAM"])
                continue
            try:
                self.sink.value(p.tag_id, convert(v, p.data_type), Q.GOOD)
            except TypeError:
                self.sink.value(p.tag_id, None, Q.UNCERTAIN, flags=["NO_STREAM"])

    # ---------------------------------------------------------------- admin operations
    async def test_connection(self, config: dict) -> dict:
        out = []
        for c in config["connection"]["cameras"]:
            t0 = time.monotonic()
            entry: dict = {"id": c["id"]}
            cli = None
            try:
                cli, info, url, nm = await self._open(config, c, True)
                found = None
                feats = [p["address"]["feature"] for p in config.get("points", []) if p["address"].get("camera") == c["id"] and "feature" in p["address"]]
                if feats:
                    r = Reader(nm, cli.readmem)
                    ok = 0
                    for f in feats:
                        try:
                            await r.get(f)
                            ok += 1
                        except (GenicamError, GvcpError):
                            pass
                    found = f"{ok} of {len(feats)}"
                ent = {k: info[k] for k in ("manufacturer", "model", "serial", "device_version", "user_name", "mac", "spec_version", "control",
                                            "stream_destination") if info.get(k)}
                ent.update(genicam=f"{nm.vendor} {nm.model} {nm.version} (schema {nm.schema})", features=sum(1 for n in nm.nodes.values() if n.kind != "Category"),
                           xml_url=url)
                if info.get("controller_ip"):
                    ent["controller_ip"] = info["controller_ip"]
                if found:
                    ent["features_found"] = found
                entry.update(ok=True, info=ent)
            except (GvcpError, GenicamError) as e:
                entry.update(ok=False, error={"code": getattr(e, "code", "PROTOCOL_ERROR"), "message": str(e)})
            except ConnectorError as e:
                entry.update(ok=False, error=e.as_dict())
            finally:
                if cli:
                    cli.close()
            entry["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
            out.append(entry)
        return {"devices": out}

    async def browse(self, args: dict) -> dict:
        cfg = args.get("config") or self.config
        path = str(args.get("path") or "")
        cams = {c["id"]: c for c in (cfg or {}).get("connection", {}).get("cameras", [])}
        if not path:
            items = [{"path": cid, "name": f"{c.get('name') or cid} ({c['host']})", "kind": "folder", "has_children": True,
                      "info": {"state": self.cameras[cid].state if cid in self.cameras else "not running"}} for cid, c in cams.items()]
            target = self.discovery_target
            if args.get("address"):
                h_, _, p_ = str(args["address"]).strip().partition(":")
                target = (h_, int(p_) if p_.isdigit() else PORT)
            known = {c["host"] for c in cams.values()}
            for f in await broadcast_discovery(self._guard(), min(float(args.get("listen_s", 2)), 10), target):
                if f["host"] in known:
                    continue
                items.append({"path": f"discovered/{f['host']}", "name": f"{f['manufacturer']} {f['model']} ({f['host']}, not configured)",
                              "kind": "object", "has_children": False,
                              "info": {k: f[k] for k in ("manufacturer", "model", "serial", "user_name", "mac", "device_version", "spec_version")},
                              "device_entry": {"id": (f["user_name"] or f["serial"] or f["host"]).lower().replace(" ", "-")[:40] or "camera",
                                               "host": f["host"], "name": f"{f['manufacturer']} {f['model']}"}})
            return {"items": items}
        cid, _, rest = path.partition("/")
        if cid not in cams:
            raise ConnectorError("ADDR_INVALID", f"no camera '{cid}'")
        run = self.cameras.get(cid)
        if run and run.cli and run.nodemap:
            cli, nm, info, own = run.cli, run.nodemap, run.info, False
        else:
            cli, info, _, nm = await self._open(cfg, cams[cid], True)
            own = True
        try:
            reader = Reader(nm, cli.readmem)
            if not rest:
                items = [{"path": f"{cid}/_info", "name": "Camera (bootstrap registers)", "kind": "folder", "has_children": True}]
                if cams[cid].get("stream"):
                    items.append({"path": f"{cid}/_stream", "name": "Image stream", "kind": "folder", "has_children": True})
                for n in nm.children("Root"):
                    items.append({"path": f"{cid}/{n.name}", "name": n.display, "kind": "folder", "has_children": True})
                return {"items": items}
            if rest == "_info":
                return {"items": [{"path": f"{cid}/_info/{k}", "name": k, "kind": "variable", "has_children": False,
                                   "address": {"camera": cid, "info": k}, "data_type": INFO_TYPE.get(k, "string"),
                                   "info": {"sample": str(True if k == "online" else info.get(k, "")).lower() if k == "online" else str(info.get(k, ""))}}
                                  for k in INFO]}
            if rest == "_stream":
                m = run.monitor.measure() if run and run.monitor else {}
                return {"items": [{"path": f"{cid}/_stream/{k}", "name": k, "kind": "variable", "has_children": False,
                                   "address": {"camera": cid, "stream": k}, "data_type": STREAM_TYPE.get(k, "int"),
                                   "info": {"sample": "" if m.get(k) is None else str(m[k]).lower() if isinstance(m[k], bool) else str(m[k])}}
                                  for k in STREAM]}
            items = []
            for n in nm.children(rest.split("/")[-1]):
                if n.kind == "Category":
                    items.append({"path": f"{cid}/{n.name}", "name": n.display, "kind": "folder", "has_children": True})
                    continue
                if n.kind == "Command" or n.access == "WO":
                    continue
                try:
                    v = await reader.value(n)
                    sample = v["entry"] or str(v["value"]) if isinstance(v, dict) else str(v).lower() if isinstance(v, bool) else str(v)
                    dt = default_type(v)
                except (GenicamError, GvcpError) as e:
                    sample, dt = f"(not readable: {e})", "string"
                items.append({"path": f"{cid}/{rest}/{n.name}", "name": n.display, "kind": "variable", "has_children": False,
                              "address": {"camera": cid, "feature": n.name}, "data_type": dt,
                              "info": {k: v for k, v in {"sample": sample, "type": n.kind, "unit": n.unit, "description": n.description[:200]}.items() if v}})
            return {"items": items}
        finally:
            if own:
                cli.close()

    async def read_now(self, args: dict) -> dict:
        wanted = []
        for t in args.get("tag_ids") or []:
            p = self.table.points.get(t) if self.table else None
            if p is None:
                raise ConnectorError("POINT_NOT_FOUND", f"no point {t}")
            wanted.append((t, p.address, p.data_type))
        for a in args.get("addresses") or []:
            wanted.append((None, a["address"], a.get("data_type") or "string"))
        out = []
        for tag, a, dt in wanted:
            cam = self.cameras.get(a["camera"])
            entry: dict = {"ts": now_iso()}
            try:
                if cam is None:
                    raise ConnectorError("POINT_NOT_FOUND", f"no camera {a['camera']}")
                if "stream" in a:
                    if not cam.monitor:
                        raise ConnectorError("ADDR_INVALID", "no stream configured")
                    entry.update(v=convert(cam.monitor.measure().get(a["stream"]), dt), q=Q.GOOD)
                elif a.get("info") == "online":
                    entry.update(v=convert(cam.cli is not None, dt), q=Q.GOOD)
                elif cam.cli is None:
                    entry.update(v=None, q=Q.BAD_COMM_FAILURE)
                else:
                    if cam.reader:
                        cam.reader.clear()
                    if "info" in a:
                        await self._read_info(cam)
                    entry.update(v=convert(await self._value(cam, a), dt), q=Q.GOOD)
            except TypeError:
                entry.update(v=None, q=Q.BAD_CONFIG_ERROR)
            except (GenicamError, GvcpError, ConnectorError):
                entry.update(v=None, q=Q.BAD_CONFIG_ERROR)
            entry.update({"t": tag} if tag else {"address": a})
            out.append(entry)
        return {"values": out}

    async def diagnostics(self) -> dict:
        cams = {}
        for cid, c in self.cameras.items():
            d = {"state": c.state, "control": c.info.get("control"), "xml_url": c.xml_url,
                 "features": len(c.nodemap.nodes) if c.nodemap else 0}
            if c.cli:
                d["gvcp"] = dict(c.cli.stats, multi_readreg=c.cli.multi)
            if c.monitor:
                d["stream"] = c.monitor.measure()
            cams[cid] = d
        return {**self.stats, "cameras": cams}
