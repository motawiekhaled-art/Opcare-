"""DICOM connector (spec OSS-DAQ-CON-001 section 15.57), built on opcare_connector_sdk and Opcare's own DICOM Upper
Layer, DIMSE and data set code: no pynetdicom, pydicom, DCMTK or fo-dicom.

Imaging departments run on PACS, modalities (CT, MR, X-ray, ultrasound …), RIS worklists and routers. The connector
watches them as an operations tool: whether each node answers (C-ECHO, round trip), how much work there is (C-FIND
counts: studies today per modality, worklist entries per scanner, minutes since the last study), and — as a storage
receiver that modalities or a router send a copy to — what arrives, per modality, station and sender.

Patient privacy (spec 14a): only counts and ages are published. Queries never match or return patient or person
identifiers, and the receiver reads object headers only to count them; nothing is stored.

Read-only (spec 12 rule 19): as SCU only A-ASSOCIATE, C-ECHO, C-FIND (and C-CANCEL), A-RELEASE / A-ABORT; never C-STORE,
C-MOVE, C-GET or N-services. As receiver it answers C-ECHO and acknowledges C-STORE.
"""
from __future__ import annotations

import asyncio
import json
import random
import ssl as sslmod
import time
from datetime import datetime, timedelta

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso

from . import dataset as D
from .receiver import StoreReceiver, Tally
from .ul import (PATIENT_ROOT_FIND, STUDY_ROOT_FIND, VERIFICATION, WORKLIST_FIND, DimseError, associate, c_echo, c_find, context_for)

MODELS = {"study": STUDY_ROOT_FIND, "patient": PATIENT_ROOT_FIND, "worklist": WORKLIST_FIND}
QUERY_TS = [D.EXPLICIT_LE, D.IMPLICIT_LE]
SPS_KEYS = {"Modality", "ScheduledStationAETitle", "ScheduledProcedureStepStartDate", "ScheduledProcedureStepStartTime",
            "ScheduledProcedureStepStatus", "ScheduledStationName", "ScheduledProcedureStepDescription"}
MATCH_KEYS = {"Modality", "ModalitiesInStudy", "StudyDate", "StudyTime", "SeriesDate", "StationName", "InstitutionName", "StudyDescription",
              "SeriesDescription", "BodyPartExamined"} | SPS_KEYS
RECEIVER_METRICS = ["images", "studies", "series", "images_today", "studies_today", "bytes", "images_per_min", "last_age_s",
                    "associations", "rejected"]
RECEIVER = "receiver"


def convert(value, data_type: str):
    if value is None:
        raise TypeError("no value")
    if data_type == "string":
        return str(value).lower() if isinstance(value, bool) else str(value)
    if data_type == "bool":
        if isinstance(value, bool):
            return value
        raise TypeError("not on/off")
    if isinstance(value, str):
        raise TypeError("not a number")
    return int(round(value)) if data_type == "int" else float(value)


class Node:
    def __init__(self, cfg: dict):
        self.cfg, self.id = cfg, cfg["id"]
        self.state = "connecting"
        self.task: asyncio.Task | None = None
        self.last: dict = {}
        self.last_at = 0.0
        self.peer: dict = {}
        self.accepted: list[str] = []


class DicomConnector(Connector):
    type = "dicom"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.nodes: dict[str, Node] = {}
        self.receiver: StoreReceiver | None = None
        self.tally: Tally | None = None
        self.recv_task: asyncio.Task | None = None
        self.rejects: dict[str, float] = {}
        self.stats = {"cycles": 0, "echoes": 0, "finds": 0, "matches": 0, "errors": 0}

    # ---------------------------------------------------------------- configuration
    def device_of(self, address: dict) -> str:
        return RECEIVER if "receiver" in address else address["node"]

    def devices(self, config: dict) -> list[str]:
        out = [n["id"] for n in config["connection"].get("nodes", [])]
        return out + ([RECEIVER] if config["connection"].get("receiver") else [])

    async def validate(self, config: dict) -> list[str]:
        errs = []
        c = config["connection"]
        nodes = {n["id"] for n in c.get("nodes", [])}
        if RECEIVER in nodes:
            errs.append("connection/nodes: 'receiver' is the storage receiver's device id; give the node another id")
        if not nodes and not c.get("receiver"):
            errs.append("connection: give nodes to query or a receiver")
        for p in config["points"]:
            a = p["address"]
            if "receiver" in a:
                if not c.get("receiver"):
                    errs.append(f"{p['tag_id']}: receiver metrics need connection.receiver")
            elif a.get("node") not in nodes:
                errs.append(f"{p['tag_id']}: no node '{a.get('node')}' in the connection")
            q = a.get("query")
            if q:
                bad = set(q.get("match", {})) - MATCH_KEYS
                if bad:
                    errs.append(f"{p['tag_id']}: cannot match on {', '.join(sorted(bad))} (spec 14a: no patient or person keys)")
                if q.get("model", "study") == "worklist" and q.get("level"):
                    errs.append(f"{p['tag_id']}: a worklist query has no level")
            if a.get("metric") == "online" and p["data_type"] == "float":
                errs.append(f"{p['tag_id']}: 'online' cannot be 'float'")
        return errs

    def _acq(self, config: dict | None = None) -> dict:
        return (config or self.config).get("acquisition") or {}

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked DICOM request {request}", attrs={"request": request})

    def _guard(self) -> ReadOnlyGuard:
        return ReadOnlyGuard("dicom", ALLOW["dicom"], on_block=self._blocked)

    def _tz(self, config: dict | None = None):
        name = (config or self.config)["connection"].get("time_zone", "UTC")
        try:
            from zoneinfo import ZoneInfo
            return ZoneInfo(name)
        except Exception:                                          # noqa: BLE001 - no tz database: UTC
            from datetime import timezone
            return timezone.utc

    def _today(self, config: dict | None = None) -> str:
        return datetime.now(self._tz(config)).strftime("%Y%m%d")

    def _ssl(self, cfg: dict) -> sslmod.SSLContext | None:
        tls = cfg.get("tls") or {}
        if not tls.get("enabled"):
            return None
        ctx = sslmod.create_default_context()
        if tls.get("ca_cert_ref"):
            ctx.load_verify_locations(cafile=str(self.secret_path(tls["ca_cert_ref"])))
        if tls.get("client_cert_ref"):
            ctx.load_cert_chain(str(self.secret_path(tls["client_cert_ref"])),
                                str(self.secret_path(tls["client_key_ref"])) if tls.get("client_key_ref") else None)
        if tls.get("insecure_skip_verify"):
            ctx.check_hostname, ctx.verify_mode = False, sslmod.CERT_NONE
        return ctx

    # ---------------------------------------------------------------- queries
    def _dates(self, v: str, config: dict | None = None) -> str:
        now = datetime.now(self._tz(config))
        f = "%Y%m%d"
        if v == "today":
            return now.strftime(f)
        if v == "yesterday":
            return (now - timedelta(days=1)).strftime(f)
        if v == "last_7_days":
            return f"{(now - timedelta(days=6)).strftime(f)}-{now.strftime(f)}"
        if v == "this_month":
            return f"{now.strftime('%Y%m')}01-{now.strftime(f)}"
        return v

    def _identifier(self, q: dict, config: dict | None = None) -> tuple[str, dict]:
        model = q.get("model", "study")
        match = {k: (self._dates(v, config) if k.endswith("Date") else v) for k, v in (q.get("match") or {}).items()}
        if model == "worklist":
            sps = {D.NAMES[k]: match.get(k, "") for k in ("Modality", "ScheduledStationAETitle", "ScheduledProcedureStepStartDate",
                                                           "ScheduledProcedureStepStartTime", "ScheduledProcedureStepStatus",
                                                           "ScheduledStationName")}
            for k in SPS_KEYS & set(match):
                sps[D.NAMES[k]] = match[k]
            ident = {D.NAMES["ScheduledProcedureStepSequence"]: ("SQ", [sps])}
            for k, v in match.items():
                if k not in SPS_KEYS:
                    ident[D.NAMES[k]] = v
            return WORKLIST_FIND, ident
        level = q.get("level", "STUDY")
        ident = {D.NAMES["QueryRetrieveLevel"]: level, D.NAMES["StudyInstanceUID"]: "", D.NAMES["StudyDate"]: "", D.NAMES["StudyTime"]: ""}
        if level == "STUDY":
            ident[D.NAMES["NumberOfStudyRelatedInstances"]] = ""
        else:
            ident.update({D.NAMES["SeriesInstanceUID"]: "", D.NAMES["Modality"]: "", D.NAMES["SeriesDate"]: "", D.NAMES["SeriesTime"]: "",
                          D.NAMES["NumberOfSeriesRelatedInstances"]: ""})
        for k, v in match.items():
            ident[D.NAMES[k]] = v
        return MODELS[model], ident

    def _qkey(self, q: dict) -> str:
        return json.dumps(q, sort_keys=True)

    async def _run_query(self, link, q: dict, limit: int, config: dict | None = None) -> dict:
        abstract, ident = self._identifier(q, config)
        n, inst, newest = 0, 0, None
        tz = self._tz(config)
        worklist = abstract == WORKLIST_FIND
        async for ds in c_find(link, abstract, ident, limit):
            n += 1
            ds = D.scrub(ds)
            if worklist:
                sps = (ds.get(D.NAMES["ScheduledProcedureStepSequence"]) or [{}])[0]
                d, t = sps.get(D.NAMES["ScheduledProcedureStepStartDate"]), sps.get(D.NAMES["ScheduledProcedureStepStartTime"])
            elif q.get("level", "STUDY") == "SERIES":
                d, t = ds.get(D.NAMES["SeriesDate"]) or ds.get(D.NAMES["StudyDate"]), ds.get(D.NAMES["SeriesTime"]) or ds.get(D.NAMES["StudyTime"])
                inst += int(ds.get(D.NAMES["NumberOfSeriesRelatedInstances"]) or 0) if str(ds.get(D.NAMES["NumberOfSeriesRelatedInstances"]) or "0").isdigit() else 0
            else:
                d, t = ds.get(D.NAMES["StudyDate"]), ds.get(D.NAMES["StudyTime"])
                v = str(ds.get(D.NAMES["NumberOfStudyRelatedInstances"]) or "0").strip()
                inst += int(v) if v.isdigit() else 0
            if d and len(d) >= 8 and d[:8].isdigit():
                tt = (t or "000000").split(".")[0].replace(":", "").ljust(6, "0")[:6]
                try:
                    when = datetime.strptime(d[:8] + tt, "%Y%m%d%H%M%S").replace(tzinfo=tz)
                    newest = when if newest is None or when > newest else newest
                except ValueError:
                    pass
        self.stats["finds"] += 1
        self.stats["matches"] += n
        status = getattr(link, "last_status", 0)
        if status not in (0x0000, 0xFE00):
            raise DimseError("PROTOCOL_ERROR", f"C-FIND failed with status 0x{status:04X}")
        age = round((datetime.now(tz) - newest).total_seconds() / 60, 1) if newest else None
        return {"count": n, "instances": inst, "newest_age_min": age, "limited": bool(getattr(link, "last_cancelled", False))}

    async def _poll_node(self, config: dict, cfg: dict, queries: list[dict]) -> dict:
        """One association: C-ECHO and the queries. -> {"echo_ms", "results": {qkey: result}, "peer", "accepted"}"""
        c = config["connection"]
        wanted = {MODELS[q.get("model", "study")] for q in queries}
        abstracts = [(VERIFICATION, [D.IMPLICIT_LE])] + [(a, QUERY_TS) for a in sorted(wanted)]
        link = await associate(cfg["host"], cfg.get("port", 104), c.get("ae_title", "OPCARE_DAQ"), cfg["called_ae"], abstracts,
                               guard=self._guard(), timeout=c.get("timeout_ms", 10000) / 1000, max_pdu=c.get("max_pdu", 16384),
                               ssl=self._ssl(cfg))
        out: dict = {"results": {}, "peer": {"implementation": link.peer.get("impl_version") or link.peer.get("impl_uid"),
                                             "max_pdu": link.peer.get("max_pdu")},
                     "accepted": sorted({a for a, _ in link.contexts.values()})}
        try:
            t0 = time.perf_counter()
            st = await c_echo(link)
            out["echo_ms"] = round((time.perf_counter() - t0) * 1000, 3)
            self.stats["echoes"] += 1
            if st != 0:
                raise DimseError("PROTOCOL_ERROR", f"C-ECHO status 0x{st:04X}")
            limit = self._acq(config).get("max_matches", 5000)
            for q in queries:
                try:
                    context_for(link, MODELS[q.get("model", "study")])
                    out["results"][self._qkey(q)] = await self._run_query(link, q, limit, config)
                except DimseError as e:
                    if e.code in ("CONN_CLOSED", "CONN_TIMEOUT"):
                        raise
                    out["results"][self._qkey(q)] = {"error": e}
            await link.release()
        except BaseException:
            await link.abort()
            raise
        return out

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        for n in config["connection"].get("nodes", []):
            node = self.nodes[n["id"]] = Node(n)
            node.task = asyncio.create_task(self._run(node))
        if config["connection"].get("receiver"):
            await self._start_receiver()

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config.get("connection") != self.config.get("connection") or self._acq(config) != self._acq():
            return False
        self.config, self.table = config, table
        return True

    async def stop(self) -> None:
        tasks = [n.task for n in self.nodes.values() if n.task] + ([self.recv_task] if self.recv_task else [])
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.receiver:
            self._save_tally()
            await self.receiver.stop()
            self.receiver = None
        self.nodes = {}

    def _points(self, device: str) -> list:
        return [p for p in self.table.points.values() if self.device_of(p.address) == device]

    def _set_state(self, node: Node, state: str, exc: ConnectorError | None = None) -> None:
        if state != node.state:
            node.state = state
            self.sink.device_state(node.id, state, exc)

    async def _run(self, node: Node) -> None:
        delay = 2.0
        while True:
            pts = self._points(node.id)
            queries = list({self._qkey(p.address["query"]): p.address["query"] for p in pts if "query" in p.address}.values())
            try:
                res = await self._poll_node(self.config, node.cfg, queries)
                self.stats["cycles"] += 1
                node.last, node.last_at, node.peer, node.accepted = res, time.monotonic(), res["peer"], res["accepted"]
                self._set_state(node, "connected")
                self.sink.device_ok(node.id)
                self._publish_node(node, res)
                delay = 2.0
                await asyncio.sleep(self._acq().get("default_scan_ms", 60000) / 1000)
                continue
            except DimseError as e:
                exc = ConnectorError(e.code, f"{node.id}: {e}")
            except ConnectorError as e:
                exc = e
            except (OSError, D.DicomError) as e:
                exc = ConnectorError("PROTOCOL_ERROR", f"{node.id}: {e}")
            self.stats["errors"] += 1
            if node.state == "connected":
                self.sink.event("dicom.node_down", "high", f"DICOM node {node.id} does not answer: {exc}", device=node.id,
                                attrs={"node": node.id, "reason": str(exc)})
            self._set_state(node, "unreachable", exc)
            for p in self._points(node.id):
                if p.address.get("metric") == "online" and exc.code != "AUTH_FAILED":
                    self.sink.value(p.tag_id, convert(False, p.data_type), Q.GOOD)
                else:
                    self.sink.value(p.tag_id, None, Q.BAD if exc.code == "AUTH_FAILED" else Q.BAD_COMM_FAILURE,
                                    flags=["AUTH"] if exc.code == "AUTH_FAILED" else [])
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 300.0)

    def _publish_node(self, node: Node, res: dict) -> None:
        for p in self._points(node.id):
            a = p.address
            if "metric" in a:
                v = True if a["metric"] == "online" else res.get("echo_ms")
                self.sink.value(p.tag_id, convert(v, p.data_type), Q.GOOD)
                continue
            r = res["results"].get(self._qkey(a["query"]))
            if r is None or "error" in r:
                e = r["error"] if r else None
                flag = "NOT_SUPPORTED" if e is not None and e.code == "OP_UNSUPPORTED" else "QUERY_FAILED"
                self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=[flag])
                continue
            v = r.get(a.get("result", "count"))
            if v is None:
                self.sink.value(p.tag_id, None, Q.UNCERTAIN, flags=["NO_MATCHES"])
                continue
            self.sink.value(p.tag_id, convert(v, p.data_type), Q.UNCERTAIN if r["limited"] else Q.GOOD,
                            flags=["LIMIT"] if r["limited"] else [])

    # ---------------------------------------------------------------- receiver
    def _state_path(self):
        return self.state_file(f"dicom-receiver-{self.config.get('source_id', 'source')}.json")

    def _save_tally(self) -> None:
        if self.tally:
            try:
                self._state_path().write_text(json.dumps(self.tally.to_state()))
            except OSError:
                pass

    async def _start_receiver(self) -> None:
        rc = self.config["connection"]["receiver"]
        self.tally = Tally(self._today())
        try:
            self.tally.load_state(json.loads(self._state_path().read_text()))
        except (OSError, ValueError):
            pass
        self.receiver = StoreReceiver(rc.get("ae_title", self.config["connection"].get("ae_title", "OPCARE_DAQ")),
                                      rc["allowed_callers"], self._on_object, self._on_reject, self._guard(),
                                      max_pdu=rc.get("max_pdu", 65536))
        try:
            await self.receiver.start(rc.get("bind_host", "0.0.0.0"), rc.get("port", 11112))
        except OSError as e:
            self.sink.device_state(RECEIVER, "unreachable", ConnectorError("CONN_REFUSED", f"cannot listen on {rc.get('port', 11112)}: {e}"))
            self.receiver = None
            return
        self.sink.device_state(RECEIVER, "connected", None)
        self.recv_task = asyncio.create_task(self._receiver_loop())

    def _on_object(self, info: dict) -> None:
        self.tally.add(info, self._today())

    def _on_reject(self, ip: str, calling: str, why: str) -> None:
        key = f"{ip}|{calling}"
        now = time.monotonic()
        if now - self.rejects.get(key, -1e9) > 600:
            self.rejects[key] = now
            self.sink.event("dicom.association_rejected", "medium", f"DICOM receiver refused {calling or '?'} from {ip}: {why}",
                            device=RECEIVER, attrs={"ip": ip, "calling_ae": calling, "reason": why})

    def _receiver_value(self, a: dict):
        m = a["receiver"]
        if m == "associations":
            return self.receiver.stats["associations"]
        if m == "rejected":
            return self.receiver.stats["rejected"] + self.receiver.stats["closed_unknown_host"]
        return self.tally.query(m, a.get("modality"), a.get("calling_ae"), a.get("station"), self._today())

    async def _receiver_loop(self) -> None:
        n = 0
        while True:
            await asyncio.sleep(self._acq().get("receiver_publish_ms", 5000) / 1000)
            for p in self._points(RECEIVER):
                v = self._receiver_value(p.address)
                if v is None:
                    self.sink.value(p.tag_id, None, Q.UNCERTAIN, flags=["NOTHING_RECEIVED"])
                else:
                    self.sink.value(p.tag_id, convert(v, p.data_type), Q.GOOD)
            n += 1
            if n % 12 == 0:
                self._save_tally()

    # ---------------------------------------------------------------- admin operations
    async def test_connection(self, config: dict) -> dict:
        out = []
        for n in config["connection"].get("nodes", []):
            t0 = time.monotonic()
            entry: dict = {"id": n["id"]}
            try:
                probe = [{"model": "study", "match": {"StudyDate": "today"}}, {"model": "worklist", "match": {"ScheduledProcedureStepStartDate": "today"}}]
                res = await self._poll_node(config, n, probe)
                names = {VERIFICATION: "Verification", STUDY_ROOT_FIND: "Study Root Query (FIND)", WORKLIST_FIND: "Modality Worklist (FIND)",
                         PATIENT_ROOT_FIND: "Patient Root Query (FIND)"}
                info = {"echo_ms": res["echo_ms"], "services": ", ".join(names.get(a, a) for a in res["accepted"]),
                        "implementation": res["peer"]["implementation"], "max_pdu": res["peer"]["max_pdu"]}
                for k, label in ((self._qkey(probe[0]), "studies_today"), (self._qkey(probe[1]), "worklist_today")):
                    r = res["results"].get(k)
                    if r and "error" not in r:
                        info[label] = r["count"]
                entry.update(ok=True, info={k: v for k, v in info.items() if v not in (None, "")})
            except DimseError as e:
                entry.update(ok=False, error={"code": e.code, "message": str(e)})
            except ConnectorError as e:
                entry.update(ok=False, error=e.as_dict())
            entry["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
            out.append(entry)
        rc = config["connection"].get("receiver")
        if rc:
            entry = {"id": RECEIVER}
            if self.receiver:
                entry.update(ok=True, info={"port": self.receiver.port, "ae_title": self.receiver.ae_title, **self.receiver.stats})
            else:
                entry.update(ok=False, error={"code": "CONN_REFUSED", "message": "the receiver is not running (start the source)"})
            out.append(entry)
        return {"devices": out}

    async def browse(self, args: dict) -> dict:
        cfg = args.get("config") or self.config
        if not cfg:
            raise ConnectorError("CFG_INVALID", "no configuration to browse")
        path = str(args.get("path") or "")
        nodes = {n["id"]: n for n in cfg["connection"].get("nodes", [])}
        if not path:
            items = [{"path": nid, "name": f"{n.get('name') or nid} ({n['called_ae']} @ {n['host']}:{n.get('port', 104)})", "kind": "folder",
                      "has_children": True, "info": {"state": self.nodes[nid].state if nid in self.nodes else "not running"}}
                     for nid, n in nodes.items()]
            if cfg["connection"].get("receiver"):
                items.append({"path": RECEIVER, "name": f"Storage receiver (port {cfg['connection']['receiver'].get('port', 11112)})",
                              "kind": "folder", "has_children": True})
            return {"items": items}
        if path == RECEIVER:
            items = [{"path": f"{RECEIVER}/{m}", "name": m, "kind": "variable", "has_children": False, "address": {"receiver": m},
                      "data_type": "float" if m in ("images_per_min", "last_age_s") else "int",
                      "info": {"sample": "" if not self.tally else str(self._receiver_value({"receiver": m}) or 0)}} for m in RECEIVER_METRICS]
            if self.tally:
                for (ae, mod, station), k in sorted(self.tally.keys.items()):
                    items.append({"path": f"{RECEIVER}/{ae}/{mod}/{station}", "name": f"{mod or '?'} from {ae or '?'} ({station or 'no station name'})",
                                  "kind": "variable", "has_children": False,
                                  "address": {"receiver": "images_today", "calling_ae": ae, "modality": mod, **({"station": station} if station else {})},
                                  "data_type": "int", "info": {"images": k["images"], "studies": len(k["studies"])}})
            return {"items": items}
        nid = path.split("/")[0]
        if nid not in nodes:
            raise ConnectorError("ADDR_INVALID", f"no node '{nid}'")
        items = [{"path": f"{nid}/online", "name": "Online (C-ECHO)", "kind": "variable", "has_children": False,
                  "address": {"node": nid, "metric": "online"}, "data_type": "bool"},
                 {"path": f"{nid}/echo_ms", "name": "C-ECHO round trip (ms)", "kind": "variable", "has_children": False,
                  "address": {"node": nid, "metric": "echo_ms"}, "data_type": "float"}]
        try:
            res = await self._poll_node(cfg, nodes[nid], [{"model": "study", "match": {"StudyDate": "today"}},
                                                         {"model": "worklist", "match": {"ScheduledProcedureStepStartDate": "today"}}])
            r = res["results"].get(self._qkey({"model": "study", "match": {"StudyDate": "today"}}))
            if r and "error" not in r:
                items.append({"path": f"{nid}/studies_today", "name": "Studies today", "kind": "variable", "has_children": False,
                              "address": {"node": nid, "query": {"model": "study", "match": {"StudyDate": "today"}}, "result": "count"},
                              "data_type": "int", "info": {"sample": str(r["count"])}})
                items.append({"path": f"{nid}/last_study_age", "name": "Minutes since the newest study today", "kind": "variable",
                              "has_children": False, "address": {"node": nid, "query": {"model": "study", "match": {"StudyDate": "today"}},
                                                                 "result": "newest_age_min"},
                              "data_type": "float", "info": {"sample": "" if r["newest_age_min"] is None else str(r["newest_age_min"])}})
                # per modality: what today's studies contain
                mods = await self._modalities_today(cfg, nodes[nid])
                for mod, cnt in sorted(mods.items()):
                    items.append({"path": f"{nid}/studies_today/{mod}", "name": f"{mod} studies today", "kind": "variable", "has_children": False,
                                  "address": {"node": nid, "query": {"model": "study", "match": {"StudyDate": "today", "ModalitiesInStudy": mod}},
                                              "result": "count"}, "data_type": "int", "info": {"sample": str(cnt)}})
            w = res["results"].get(self._qkey({"model": "worklist", "match": {"ScheduledProcedureStepStartDate": "today"}}))
            if w and "error" not in w:
                items.append({"path": f"{nid}/worklist_today", "name": "Worklist entries today", "kind": "variable", "has_children": False,
                              "address": {"node": nid, "query": {"model": "worklist", "match": {"ScheduledProcedureStepStartDate": "today"}},
                                          "result": "count"}, "data_type": "int", "info": {"sample": str(w["count"])}})
        except DimseError as e:
            items.append({"path": f"{nid}/error", "name": f"Not reachable: {e}", "kind": "object", "has_children": False})
        return {"items": items}

    async def _modalities_today(self, cfg: dict, node: dict) -> dict:
        c = cfg["connection"]
        link = await associate(node["host"], node.get("port", 104), c.get("ae_title", "OPCARE_DAQ"), node["called_ae"],
                               [(STUDY_ROOT_FIND, QUERY_TS)], guard=self._guard(), timeout=c.get("timeout_ms", 10000) / 1000,
                               max_pdu=c.get("max_pdu", 16384), ssl=self._ssl(node))
        counts: dict[str, int] = {}
        try:
            ident = {D.NAMES["QueryRetrieveLevel"]: "STUDY", D.NAMES["StudyInstanceUID"]: "", D.NAMES["StudyDate"]: self._dates("today", cfg),
                     D.NAMES["ModalitiesInStudy"]: ""}
            async for ds in c_find(link, STUDY_ROOT_FIND, ident, 5000):
                for m in str(ds.get(D.NAMES["ModalitiesInStudy"]) or "").split("\\"):
                    if m.strip():
                        counts[m.strip()] = counts.get(m.strip(), 0) + 1
            await link.release()
        except BaseException:
            await link.abort()
            raise
        return counts

    async def read_now(self, args: dict) -> dict:
        wanted = []
        for t in args.get("tag_ids") or []:
            p = self.table.points.get(t) if self.table else None
            if p is None:
                raise ConnectorError("POINT_NOT_FOUND", f"no point {t}")
            wanted.append((t, p.address, p.data_type))
        for a in args.get("addresses") or []:
            wanted.append((None, a["address"], a.get("data_type") or "int"))
        out = []
        by_node: dict[str, list] = {}
        for tag, a, dt in wanted:
            if "receiver" not in a:
                by_node.setdefault(a["node"], []).append(a)
        fresh: dict[str, dict | Exception] = {}
        for nid, addrs in by_node.items():
            node = self.nodes.get(nid)
            cfg = node.cfg if node else next((n for n in self.config["connection"].get("nodes", []) if n["id"] == nid), None)
            if cfg is None:
                fresh[nid] = ConnectorError("POINT_NOT_FOUND", f"no node {nid}")
                continue
            try:
                qs = list({self._qkey(a["query"]): a["query"] for a in addrs if "query" in a}.values())
                fresh[nid] = await self._poll_node(self.config, cfg, qs)
            except (DimseError, ConnectorError) as e:
                fresh[nid] = e
        for tag, a, dt in wanted:
            entry: dict = {"ts": now_iso()}
            try:
                if "receiver" in a:
                    if not self.receiver:
                        raise ConnectorError("CONN_REFUSED", "no receiver")
                    entry.update(v=convert(self._receiver_value(a), dt), q=Q.GOOD)
                else:
                    r = fresh[a["node"]]
                    if isinstance(r, Exception):
                        if a.get("metric") == "online":
                            entry.update(v=convert(False, dt), q=Q.GOOD)
                        else:
                            entry.update(v=None, q=Q.BAD_COMM_FAILURE)
                    elif "metric" in a:
                        entry.update(v=convert(True if a["metric"] == "online" else r["echo_ms"], dt), q=Q.GOOD)
                    else:
                        res = r["results"].get(self._qkey(a["query"]))
                        entry.update(v=convert(res.get(a.get("result", "count")), dt), q=Q.GOOD)
            except (TypeError, AttributeError, KeyError, ConnectorError):
                entry.update(v=None, q=Q.UNCERTAIN)
            entry.update({"t": tag} if tag else {"address": a})
            out.append(entry)
        return {"values": out}

    async def diagnostics(self) -> dict:
        nodes = {nid: {"state": n.state, "echo_ms": n.last.get("echo_ms"), "services": n.accepted, "peer": n.peer}
                 for nid, n in self.nodes.items()}
        d = {**self.stats, "nodes": nodes}
        if self.receiver:
            d["receiver"] = {**self.receiver.stats, "port": self.receiver.port,
                             "senders": sorted({f"{k[0]}/{k[1]}" for k in self.tally.keys}) if self.tally else []}
        return d
