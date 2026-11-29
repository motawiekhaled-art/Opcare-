"""HL7 FHIR R4 client (spec OSS-DAQ-CON-001 section 15.17): Observations from hospital FHIR servers and
device-data platforms (EHR FHIR APIs, HAPI FHIR, Microsoft / Google / AWS health data services, IoMT
connectors that write device readings as Observations), read with searches only.

Each search in acquisition.searches[] runs on its own scan:
  latest   the newest Observation for each point (code, optional component and device), from the first pages
  history  every Observation updated since the last run (_lastUpdated=gt…), in time order, each with its own time;
           the mark is kept in /data so a restart neither repeats nor loses readings.
The connector never creates, updates or deletes a resource and never reads Patient resources: subject references
are pseudonymized (section 14a). Tags name a device or a code, never a patient.
"""
from __future__ import annotations

import asyncio
import json
import random
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk.privacy import Privacy

from .client import FhirClient

GOOD = {"final", "amended", "corrected"}
UNCERTAIN = {"preliminary", "registered", "unknown"}
BAD = {"entered-in-error", "cancelled"}
AUTH_NEEDS = {"basic": ("username", "password_ref"), "bearer": ("token_ref",), "oauth2": ("token_url", "client_id", "client_secret_ref"),
              "smart_backend": ("token_url", "client_id", "private_key_ref")}


def zone(name: str | None):
    if name in (None, "", "UTC", "Etc/UTC"):
        return timezone.utc
    return ZoneInfo(name)


def fhir_time(v: str | None, tz=timezone.utc) -> str | None:
    """FHIR dateTime / instant -> RFC 3339 UTC with ms (a date without a time zone is in tz)."""
    if not v:
        return None
    s = v.strip().replace("Z", "+00:00")
    try:
        if len(s) == 4:
            dt = datetime(int(s), 1, 1)
        elif len(s) == 7:
            dt = datetime(int(s[:4]), int(s[5:7]), 1)
        else:
            dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def codes_of(concept: dict | None) -> set[str]:
    """Every way a point may name a code: 'code', 'system|code', and the text."""
    out = set()
    for c in (concept or {}).get("coding", []) or []:
        if c.get("code"):
            out.add(str(c["code"]).lower())
            if c.get("system"):
                out.add(f"{c['system']}|{c['code']}".lower())
    if (concept or {}).get("text"):
        out.add(concept["text"].lower())
    return out


def label_of(concept: dict | None) -> str:
    c = (concept or {}).get("coding") or [{}]
    return (concept or {}).get("text") or c[0].get("display") or c[0].get("code") or "?"


def value_of(el: dict) -> tuple[object, str]:
    """value[x] of an Observation or component -> (value, unit)."""
    if "valueQuantity" in el:
        q = el["valueQuantity"]
        return q.get("value"), q.get("unit") or q.get("code") or ""
    for k in ("valueString", "valueBoolean", "valueInteger", "valueDateTime", "valueTime"):
        if k in el:
            return el[k], ""
    if "valueCodeableConcept" in el:
        return label_of(el["valueCodeableConcept"]), ""
    if "valueSampledData" in el:
        data = (el["valueSampledData"].get("data") or "").split()
        try:
            last = float(data[-1]) * float(el["valueSampledData"].get("factor", 1)) + float(el["valueSampledData"].get("origin", {}).get("value", 0))
        except (IndexError, ValueError):
            last = None
        return last, el["valueSampledData"].get("origin", {}).get("unit", "")
    if "valueRange" in el:
        return el["valueRange"].get("low", {}).get("value"), el["valueRange"].get("low", {}).get("unit", "")
    return None, ""


class FhirConnector(Connector):
    type = "fhir"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.client: FhirClient | None = None
        self.task: asyncio.Task | None = None
        self.state = "connecting"
        self.privacy = Privacy("drop")
        self.searches: dict[str, dict] = {}
        self.marks: dict[str, str] = {}
        self.failed: dict[str, str] = {}
        self.latest: dict[str, tuple] = {}
        self.stats = {"searches": 0, "pages": 0, "observations": 0, "values": 0, "errors": 0, "last_ms": None}
        self._wake = asyncio.Event()

    def device_of(self, address: dict) -> str:
        return "server"

    def devices(self, config: dict) -> list[str]:
        return ["server"]

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked FHIR {request}", attrs={"request": request})

    async def validate(self, config: dict) -> list[str]:
        errs = []
        conn, acq = config["connection"], config.get("acquisition") or {}
        try:
            zone(conn.get("time_zone"))
        except (ZoneInfoNotFoundError, ValueError):
            errs.append(f"connection/time_zone: '{conn.get('time_zone')}' is not an IANA time zone")
        auth = conn.get("auth", "none")
        for f in AUTH_NEEDS.get(auth, ()):
            if not conn.get(f):
                errs.append(f"connection/{f}: needed for {auth} authentication")
        ss = acq.get("searches", [])
        if not ss:
            errs.append("acquisition/searches: at least one search is needed")
        ids = [s["id"] for s in ss]
        if len(set(ids)) != len(ids):
            errs.append("acquisition/searches: a search id is used twice")
        for s in ss:
            bad = [k for k in (s.get("params") or {}) if k in ("_lastUpdated",) and s.get("mode") == "history"]
            if bad:
                errs.append(f"acquisition/searches/{s['id']}: history sets _lastUpdated itself; remove it from params")
            if any(k.startswith("_include") or k.startswith("_revinclude") or k in ("_has",) for k in (s.get("params") or {})):
                errs.append(f"acquisition/searches/{s['id']}: _include, _revinclude and _has are not used (they would read Patient resources)")
        for p in config["points"]:
            if p["address"]["search"] not in ids:
                errs.append(f"{p['tag_id']}: unknown search '{p['address']['search']}'")
            if p["address"].get("field") in ("status", "interpretation") and p["data_type"] != "string":
                errs.append(f"{p['tag_id']}: field {p['address']['field']} is text: use data_type string")
        return errs

    def _make_client(self, config: dict) -> FhirClient:
        return FhirClient(config["connection"], self.secret, self.secret_path, ReadOnlyGuard("fhir", ALLOW["fhir"], on_block=self._blocked))

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.searches = {s["id"]: s for s in config["acquisition"]["searches"]}
        self.privacy = Privacy.from_config(config["connection"].get("privacy"), self.secret,
                                           self.state_file(f"fhir-privacy-{config.get('source_id', 'source')}.key"))
        try:
            self.marks = json.loads(self._marks_file().read_text())
        except (OSError, ValueError):
            self.marks = {}
        self.task = asyncio.create_task(self._run())

    def _marks_file(self):
        return self.state_file(f"fhir-marks-{self.config.get('source_id', 'source')}.json")

    def _save_marks(self) -> None:
        try:
            f = self._marks_file()
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.marks))
            tmp.replace(f)
        except OSError:
            pass

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config.get("connection") != self.config.get("connection") or config.get("acquisition") != self.config.get("acquisition"):
            return False
        self.config, self.table = config, table
        self._wake.set()
        return True

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None

    def _set_state(self, state: str, exc: ConnectorError | None = None) -> None:
        if state != self.state:
            self.state = state
            self.sink.device_state("server", state, exc)

    async def _run(self) -> None:
        delay = 2.0
        while True:
            try:
                self.client = self._make_client(self.config)
                await asyncio.to_thread(self.client.get, "metadata")
                self._set_state("connected")
                delay = 2.0
                await self._schedule()
            except ConnectorError as exc:
                self.stats["errors"] += 1
                self._set_state("unreachable", exc)
                if exc.code == "AUTH_FAILED":
                    delay = max(delay, 30.0)
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 120.0)

    async def _schedule(self) -> None:
        default = (self.config.get("acquisition") or {}).get("default_scan_ms", 60000)
        due = {sid: 0.0 for sid in self.searches}
        while True:
            now = time.monotonic()
            for sid in [s for s, t in due.items() if t <= now]:
                await self._run_search(self.searches[sid])
                due[sid] = time.monotonic() + self.searches[sid].get("scan_ms", default) / 1000
            self.sink.device_ok("server")
            try:
                await asyncio.wait_for(self._wake.wait(), max(0.05, min(due.values()) - time.monotonic()))
                self._wake.clear()
                due = {sid: 0.0 for sid in self.searches}
            except asyncio.TimeoutError:
                pass

    # ---------------------------------------------------------------- searches
    def _query(self, s: dict, since: str | None = None, count: int = 100, sort: bool = True) -> str:
        params = dict(s.get("params") or {})
        params.setdefault("_count", str(count))
        if s.get("mode") == "history":
            params["_lastUpdated"] = f"gt{since}"
            if sort:
                params.setdefault("_sort", "_lastUpdated")
        elif sort:
            params.setdefault("_sort", "-date")
        return f"{s.get('resource', 'Observation')}?{urllib.parse.urlencode(params)}"

    async def _fetch(self, client: FhirClient, s: dict, since: str | None = None, max_pages: int | None = None) -> list[dict]:
        """The resources of a search, following next links (on the server's origin) up to max_pages pages. A server
        that refuses the _sort the connector added is asked again without it."""
        added_sort = "_sort" not in (s.get("params") or {})
        url, out, pages = self._query(s, since), [], 0
        limit = max_pages or s.get("max_pages", 5)
        while url and pages < limit:
            try:
                bundle = await asyncio.to_thread(client.get, url)
            except ConnectorError as exc:
                if pages == 0 and added_sort and exc.code == "ADDR_INVALID":
                    added_sort = False
                    url = self._query(s, since, sort=False)
                    continue
                raise
            pages += 1
            self.stats["pages"] += 1
            self.stats["last_ms"] = client.last_ms
            if bundle.get("resourceType") != "Bundle":
                raise ConnectorError("PROTOCOL_ERROR", f"search answered a {bundle.get('resourceType')}, not a Bundle")
            out += [e["resource"] for e in bundle.get("entry", []) or [] if (e.get("resource") or {}).get("resourceType")]
            url = next((ln["url"] for ln in bundle.get("link", []) if ln.get("relation") == "next"), None)
        return out

    def _points_of(self, sid: str) -> list:
        return [p for p in self.table.points.values() if p.address["search"] == sid]

    async def _run_search(self, s: dict) -> None:
        points = self._points_of(s["id"])
        if not points:
            return
        self.stats["searches"] += 1
        tz = zone(self.config["connection"].get("time_zone"))
        try:
            if s.get("mode") == "history":
                since = self.marks.get(s["id"]) or (datetime.now(timezone.utc) - timedelta(seconds=s.get("history_backfill_s", 3600))) \
                    .strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
                obs = await self._fetch(self.client, s, since, max_pages=50)
            else:
                obs = await self._fetch(self.client, s)
        except ConnectorError as exc:
            if exc.code in ("ADDR_INVALID", "PROTOCOL_ERROR"):
                if self.failed.get(s["id"]) != exc.message:
                    self.failed[s["id"]] = exc.message
                    self.sink.event("config.rejected", "medium", f"Search {s['id']} failed: {exc.message}", device="server",
                                    attrs={"search": s["id"]})
                for p in points:
                    self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["SEARCH_ERROR"])
                return
            raise
        self.failed.pop(s["id"], None)
        obs = [o for o in obs if o.get("resourceType") == "Observation"]
        self.stats["observations"] += len(obs)
        if s.get("mode") == "history":
            obs.sort(key=lambda o: (fhir_time(self._effective(o), tz) or "", o.get("meta", {}).get("lastUpdated", "")))
            for o in obs:
                for p in points:
                    r = self._match(p, o, tz)
                    if r:
                        v, q, flags, ts = r
                        self.latest[p.tag_id] = r
                        self.stats["values"] += 1
                        self.sink.value(p.tag_id, v, q, ts=ts, flags=flags, record=True)
            stamps = [o.get("meta", {}).get("lastUpdated") for o in obs if o.get("meta", {}).get("lastUpdated")]
            if stamps:
                self.marks[s["id"]] = max(stamps)
                self._save_marks()
            return
        for p in points:                                       # latest: the newest matching Observation
            best = None
            for o in obs:
                r = self._match(p, o, tz)
                if r and (best is None or (r[3] or "") > (best[3] or "")):
                    best = r
            if best is None:
                self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["NOT_FOUND"])
                continue
            self.latest[p.tag_id] = best
            self.stats["values"] += 1
            self.sink.value(p.tag_id, best[0], best[1], ts=best[3], flags=best[2])

    @staticmethod
    def _effective(o: dict) -> str | None:
        return o.get("effectiveDateTime") or o.get("effectiveInstant") or (o.get("effectivePeriod") or {}).get("start") or o.get("issued")

    def _match(self, p, o: dict, tz) -> tuple | None:
        a = p.address
        code = a["code"].strip().lower()
        if a.get("device"):
            ref = (o.get("device") or {}).get("reference", "")
            ident = ((o.get("device") or {}).get("identifier") or {}).get("value", "")
            want = a["device"].strip()
            if not (ref == want or ref.endswith("/" + want) or ident == want or (o.get("device") or {}).get("display") == want):
                return None
        el = None
        if a.get("component"):
            if code not in codes_of(o.get("code")):
                return None
            comp = a["component"].strip().lower()
            el = next((c for c in o.get("component", []) or [] if comp in codes_of(c.get("code"))), None)
            if el is None:
                return None
        else:
            if code in codes_of(o.get("code")):
                el = o
            else:                                              # a component code on its own (e.g. systolic in a BP panel)
                el = next((c for c in o.get("component", []) or [] if code in codes_of(c.get("code"))), None)
                if el is None:
                    return None
        ts = fhir_time(self._effective(o), tz)
        status = (o.get("status") or "unknown").lower()
        field = a.get("field", "value")
        if field == "status":
            return status, Q.GOOD, [], ts
        if field == "interpretation":
            interp = el.get("interpretation") or o.get("interpretation") or []
            return ",".join(label_of(i) for i in interp), Q.GOOD, [], ts
        if status in BAD:
            return None, Q.BAD, [f"STATUS:{status}"[:32]], ts
        q = Q.GOOD if status in GOOD else Q.UNCERTAIN
        flags = [] if q == Q.GOOD else [f"STATUS:{status}"[:32]]
        interp = [c.get("code") for i in el.get("interpretation") or o.get("interpretation") or [] for c in i.get("coding", []) if c.get("code")]
        flags += [f"ABN:{x}"[:32] for x in interp if x not in ("N",)][:4]
        if "dataAbsentReason" in el:
            reason = (el["dataAbsentReason"].get("coding") or [{}])[0].get("code", "unknown")
            return None, Q.BAD, [f"ABSENT:{reason}"[:32]], ts
        v, _unit = value_of(el)
        if v is None:
            return None, Q.BAD, flags + ["NULL"], ts
        if p.data_type in ("float", "int", "double"):
            if isinstance(v, bool):
                return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"], ts
            try:
                n = float(v)
            except (TypeError, ValueError):
                return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"], ts
            return (int(n) if p.data_type == "int" and n.is_integer() else n), q, flags, ts
        if p.data_type == "bool":
            if isinstance(v, bool):
                return v, q, flags, ts
            return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"], ts
        return str(v), q, flags, ts

    # ---------------------------------------------------------------- admin operations
    async def test_connection(self, config: dict) -> dict:
        t0 = time.monotonic()
        entry: dict = {"id": "server"}
        client = self._make_client(config)
        try:
            cap = await asyncio.to_thread(client.get, "metadata")
            if cap.get("resourceType") != "CapabilityStatement":
                raise ConnectorError("PROTOCOL_ERROR", f"{config['connection']['base_url']}/metadata is not a FHIR CapabilityStatement")
            info = {"fhir_version": cap.get("fhirVersion", ""), "software": " ".join(filter(None, [(cap.get("software") or {}).get("name"),
                                                                                                     (cap.get("software") or {}).get("version")])),
                    "searches": []}
            bad = []
            for s in (config.get("acquisition") or {}).get("searches", []):
                try:
                    obs = await self._fetch(client, s if s.get("mode") != "history" else {**s, "mode": "latest"}, max_pages=1)
                    info["searches"].append(f"{s['id']}: {len(obs)} resource(s) on the first page")
                except ConnectorError as exc:
                    info["searches"].append(f"{s['id']}: error ({exc.message[:150]})")
                    bad.append(info["searches"][-1])
            entry.update(ok=not bad, info=info)
            if bad:
                entry["error"] = {"code": "CFG_INVALID", "message": "; ".join(bad)[:500]}
        except ConnectorError as exc:
            entry.update(ok=False, error=exc.as_dict())
        entry["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return {"devices": [entry]}

    async def browse(self, args: dict) -> dict:
        """'' -> the configured searches; a search -> every code (and component) in its first pages, per device,
        with the last value, unit and time. address 'Observation?category=vital-signs' -> runs that search once
        and lists the same, each item carrying a suggested search."""
        cfg = args.get("config") or self.config
        if not cfg:
            raise ConnectorError("CFG_INVALID", "no configuration to browse")
        searches = {s["id"]: s for s in (cfg.get("acquisition") or {}).get("searches", [])}
        path, address = str(args.get("path") or ""), str(args.get("address") or "").strip()
        if not path and not address:
            return {"items": [{"path": sid, "name": sid, "kind": "folder", "has_children": True,
                               "info": {"resource": s.get("resource", "Observation"), "params": s.get("params") or {}, "mode": s.get("mode", "latest")}}
                              for sid, s in searches.items()]}
        suggested = None
        if address:
            res, _, qs = address.lstrip("/").partition("?")
            if res != "Observation":
                raise ConnectorError("ADDR_INVALID", "only Observation searches are read")
            params = dict(urllib.parse.parse_qsl(qs))
            if any(k.startswith(("_include", "_revinclude", "_has")) for k in params):
                raise ConnectorError("ADDR_INVALID", "_include, _revinclude and _has are not used")
            sid = "-".join(v for v in params.values())[:40].lower()
            sid = "".join(ch if ch.isalnum() else "-" for ch in sid).strip("-") or "observations"
            s = suggested = {"id": sid, "resource": "Observation", "params": params}
        else:
            s = searches.get(path)
            if s is None:
                raise ConnectorError("ADDR_INVALID", f"no search '{path}'")
        client = self.client if self.client and cfg.get("connection") == self.config.get("connection") else self._make_client(cfg)
        obs = await self._fetch(client, {**s, "mode": "latest"}, max_pages=2)
        tz = zone(cfg["connection"].get("time_zone"))
        privacy = self.privacy if self.task else Privacy.from_config(cfg["connection"].get("privacy"), self.secret, None)
        seen: dict[tuple, dict] = {}
        for o in obs:
            if o.get("resourceType") != "Observation":
                continue
            device = (o.get("device") or {}).get("reference") or ""
            ts = fhir_time(self._effective(o), tz) or ""
            coding = (o.get("code") or {}).get("coding") or [{}]
            main = f"{coding[0].get('system')}|{coding[0].get('code')}" if coding[0].get("system") else str(coding[0].get("code", ""))
            entries = [(None, o)] + [(c, c) for c in o.get("component", []) or []]
            for comp, el in entries:
                v, unit = value_of(el)
                if v is None and comp is None and o.get("component"):
                    continue                                       # a panel without its own value
                cc = ((comp or {}).get("code") or {}).get("coding") or [{}]
                ccode = (f"{cc[0].get('system')}|{cc[0].get('code')}" if cc[0].get("system") else str(cc[0].get("code", ""))) if comp else None
                key = (device, main, ccode)
                if key in seen and seen[key]["ts"] >= ts:
                    continue
                seen[key] = {"name": label_of((comp or o).get("code")), "panel": label_of(o.get("code")) if comp else "", "v": v, "unit": unit,
                             "ts": ts, "status": o.get("status", ""), "patient": privacy.patient_id((o.get("subject") or {}).get("reference"))}
        items = []
        for (device, main, ccode), e in sorted(seen.items(), key=lambda kv: (kv[0][0], kv[1]["panel"], kv[1]["name"])):
            addr = {"search": s["id"], "code": main, **({"component": ccode} if ccode else {}), **({"device": device} if device else {})}
            dt = "bool" if isinstance(e["v"], bool) else "float" if isinstance(e["v"], (int, float)) else "string"
            items.append({"path": f"{s['id']}/{device}/{main}/{ccode or ''}", "name": f"{e['panel']} › {e['name']}" if e["panel"] else e["name"],
                          "kind": "variable", "has_children": False, "address": addr, "data_type": dt,
                          "info": {"code": main, "component": ccode or "", "device": device, "unit": e["unit"], "sample": "" if e["v"] is None else str(e["v"])[:60],
                                   "ts": e["ts"], "status": e["status"], **({"patient": e["patient"]} if e["patient"] else {})},
                          **({"search_entry": suggested} if suggested else {})})
        return {"items": items[: min(int(args.get("max_items", 2000)), 5000)]}

    async def read_now(self, args: dict) -> dict:
        out = []
        for t in args.get("tag_ids") or []:
            if not self.table or t not in self.table.points:
                raise ConnectorError("POINT_NOT_FOUND", f"no point {t}")
            v, q, _, ts = self.latest.get(t, (None, Q.UNCERTAIN, [], None))
            out.append({"t": t, "v": v, "q": q, "ts": ts or now_iso()})
        if args.get("addresses"):
            if self.client is None:
                raise ConnectorError("CONN_CLOSED", "the FHIR client is not running")
            tz = zone(self.config["connection"].get("time_zone"))
            cache = {}
            for a in args["addresses"]:
                p = SimpleNamespace(address=a["address"], data_type=a.get("data_type", "float"))
                s = self.searches.get(a["address"].get("search"))
                if s is None:
                    out.append({"address": a["address"], "v": None, "q": Q.BAD_CONFIG_ERROR, "ts": now_iso()})
                    continue
                if s["id"] not in cache:
                    cache[s["id"]] = await self._fetch(self.client, {**s, "mode": "latest"}, max_pages=1)
                best = None
                for o in cache[s["id"]]:
                    r = self._match(p, o, tz)
                    if r and (best is None or (r[3] or "") > (best[3] or "")):
                        best = r
                out.append({"address": a["address"], "v": best[0] if best else None, "q": best[1] if best else Q.BAD_CONFIG_ERROR,
                            "ts": (best[3] if best else None) or now_iso()})
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, "state": self.state, "marks": dict(self.marks), "failing_searches": dict(self.failed),
                "privacy": self.privacy.mode}
