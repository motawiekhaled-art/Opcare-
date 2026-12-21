"""The site acceptance test, SAT (roadmap Gate 5: a site acceptance test signed at a pilot site).

A SAT is made from what the site has configured, run on site with the client's witness, issued as a PDF that the
platform certifies, e-signed by Opcare and the client with any PDF signing tool, and uploaded back. The platform
checks the signatures and that the document is exactly the one it issued. Then Gate 5 is passed.

Sections and tests (made when the SAT is created, from the site's configuration):
  A  Data acquisition: every source connected (A.00); per source, a sample of its points checked against the
     reading on the device or its local display. The engineer reads the field value, and the platform takes its own
     value, quality and time at the same moment. The point passes when they agree within the tolerance and the value
     is Good. Sample: every point of a source with up to `sample_all` points; otherwise `sample_pct` % spread over
     the points (at least `sample_min`, at most `sample_max`).
  B  Alarms, notifications, reports: each alarm rule raised and cleared during the SAT (B.1.nn, from the alarm
     record); on-call people notified within `notify_s` (B.2, from the notification log); each report produced and
     its figures checked (B.3.nn); the screens show live values (B.4, witnessed).
  C  Resilience and performance: link loss (C.01) and power cut (C.02) are windows that the engineer opens and
     closes. While a SAT is being tested, the platform samples every enabled source each 5 s (up = running or
     degraded with a heartbeat younger than 35 s); while a window is open the samples are kept with the test, so they
     survive the power cut, whose own outage shows as a gap in them. The outage runs from the first sample with a
     source down (or the start of the gap) to the first sample after the window with every source up. The link-loss
     test passes when the outage was seen within `detect_s` and every source was back within `recovery_s` after the
     link returned. The power-cut test passes when
     every source was back within `restart_s` and no configuration was lost (sources and their revisions, alarm
     rules, users, reports). Both also report how much data from the outage reached the platform afterwards
     (store-and-forward). `backfill_pct` > 0 makes that a criterion. C.03 latency: 95th percentile of
     arrival - timestamp over the values of the last 5 minutes <= `latency_s`. C.04: no batch lost and no message
     rejected since the SAT started. C.05: platform and data uptime since the SAT started >= `uptime_pct`, leaving out
     the outages of C.01 and C.02, which were made on purpose.
     Once a window test has a result it keeps it; opening its window again repeats the test.
  D  Security and control: D.01 the automated penetration test run against the installation on site, with no failed
     check (`security/pentest/run.py --sat ...` attaches its report); D.02 the site hardening checklist; per writable
     point of a source with control enabled, a command executed with its read-back during the SAT (D.3.nn).

Results: pass, fail, n/a (with a reason) or pending. A failed test needs a punch-list item. Punch items: A blocks
acceptance; B must be fixed by an agreed date; C is an observation.

Flow: draft -> testing (POST start) -> issued (POST issue: every test passed, n/a or failed with a punch item, and no
open A item) -> signed (POST signed: the e-signed PDF). Issuing makes the PDF: results, evidence, punch list, and two
empty signature fields (opcare_signature, client_signature). The platform certifies it, which allows only form filling
and signatures afterwards. A new revision (POST reopen) goes back to testing.
The signed PDF is accepted when it starts with the issued PDF byte for byte (signing appends), the platform's
certification is intact, and both signature fields carry an intact, valid signature that covers the document with no
change beyond filling in the form. Whether the signer's certificate is trusted is reported, not required: clients
sign with their own IDs.

Gate 5 (GET /api/sat/{id}/gate) is passed when the SAT is signed, every test passed, is n/a or failed with a B or C
punch item (accepted subject to the punch list), and no A item is open.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import io
import math
import pathlib
import re
import time
import uuid

from .services import ApiError
from .store import iso_to_ms, ms_to_iso, now_ms

FONTS = pathlib.Path(__file__).parent / "fonts"
SECTIONS = {"A": "Data acquisition: points against field readings", "B": "Alarms, notifications and reports",
            "C": "Resilience and performance", "D": "Security and control"}
DEFAULTS = {"tolerance_pct": 1.0, "tolerance_abs": 0.01, "sample_all": 20, "sample_pct": 2.0, "sample_min": 10, "sample_max": 30,
            "notify_s": 60, "detect_s": 60, "recovery_s": 120, "restart_s": 300, "min_outage_s": 300, "latency_s": 2.0,
            "uptime_pct": 99.5, "backfill_pct": 0}
RESULTS = ("pending", "pass", "fail", "na")
STATES = ("draft", "testing", "issued", "signed")
UP = ("running", "degraded")
HEARTBEAT_MS = 35_000
SAMPLE_S = 5
HARDENING = ["Firewall rules of the zones document in place, deny by default",
             "Platform computer without an interface on the field network (multi-node)",
             "Site CA or company certificate installed in the browsers that use the platform",
             "Sign-in notice (LOGIN_BANNER) wording approved by the site",
             "Named accounts for every person; no shared accounts; machine tokens only for machines",
             "NTP on every computer; host and broker logs forwarded to the site's syslog/SIEM",
             "Full-disk encryption and endpoint protection on the platform and edge computers",
             "UPS for the platform, edge and network equipment",
             "Backup scheduled and a restore tested"]
SIG_FIELDS = ("opcare_signature", "client_signature")


def _num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).strip().replace(",", "."))
    except (TypeError, ValueError):
        return None


def _bool(v):
    s = str(v).strip().lower()
    if s in ("1", "true", "on", "yes", "closed", "run", "running"):
        return True
    if s in ("0", "false", "off", "no", "open", "stop", "stopped"):
        return False
    return None


def compare(platform_v, q, field, data_type: str, settings: dict) -> tuple[str, str]:
    """(result, note) of one point: the platform's value against the field reading."""
    if field is None or (field == "" and data_type != "string"):      # an empty text is a reading of a text point
        return "pending", ""
    if isinstance(field, str) and field.strip().lower() in ("n/a", "na"):
        return "na", "no local reading"
    if q is None:
        return "fail", "no value in the platform"
    if q < 192:
        return "fail", f"quality {q} (not Good)"
    if data_type == "bool":
        a, b = _bool(platform_v), _bool(field)
        if b is None:
            return "fail", f"field reading {field!r} is not on/off"
        return ("pass", "") if a == b else ("fail", f"platform {platform_v} / field {field}")
    a, b = _num(platform_v), _num(field)
    if a is not None and b is not None and data_type not in ("string",):
        tol = max(settings["tolerance_abs"], abs(b) * settings["tolerance_pct"] / 100)
        d = abs(a - b)
        return ("pass", f"difference {d:.4g} (tolerance {tol:.4g})") if d <= tol else ("fail", f"difference {d:.4g} > tolerance {tol:.4g}")
    return ("pass", "") if str(platform_v).strip().lower() == str(field).strip().lower() else ("fail", f"platform {platform_v!r} / field {field!r}")


def sample(tags: list[str], s: dict) -> list[str]:
    tags = sorted(tags)
    if len(tags) <= s["sample_all"]:
        return tags
    k = max(s["sample_min"], min(s["sample_max"], math.ceil(len(tags) * s["sample_pct"] / 100)))
    k = min(k, len(tags))
    step = len(tags) / k
    return [tags[int(i * step)] for i in range(k)]


def p95(xs: list[float]) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(math.ceil(0.95 * len(xs))) - 1)]


class SatService:
    def __init__(self, store, platform, clock=now_ms):
        self.store, self.platform, self.clock = store, platform, clock
        self.docs: dict[str, dict] = {}
        self.timeline: list[tuple[int, dict[str, bool]]] = []     # (ms, {source: up}) while a SAT is being tested
        self._task: asyncio.Task | None = None
        self._key = None

    # ------------------------------------------------------------------ lifecycle
    async def load(self) -> None:
        self.docs = {d["sat_id"]: d for d in await self.store.run(self.store.sat_docs)}

    def start(self) -> None:
        if not self._task:
            self._task = asyncio.create_task(self._sampler())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _sampler(self) -> None:
        while True:
            try:
                if any(d["status"] == "testing" for d in self.docs.values()):
                    await self.sample_sources()
                else:
                    self.timeline = []
            except Exception:                                          # noqa: BLE001 - keep sampling
                pass
            await asyncio.sleep(SAMPLE_S)

    async def sample_sources(self) -> None:
        now = self.clock()
        up = {}
        for s in await self.store.run(self.store.list_sources):
            if not s["enabled"]:
                continue
            st = s.get("status") or {}
            ts = iso_to_ms(st["ts"]) if st.get("ts") else 0
            up[s["source_id"]] = s["state"] in UP and now - ts <= HEARTBEAT_MS
        self.timeline.append((now, up))
        down, total = sum(not v for v in up.values()), len(up)
        for d in self.docs.values():
            if d["status"] != "testing":
                continue
            changed = False
            for t in d["tests"]:
                w = t.get("window") or {}
                if t["kind"] != "window" or not w.get("from_ms") or w.get("final"):
                    continue
                w.setdefault("samples", []).append([now, down, total])        # every sample: a gap means the platform was off
                if len(w["samples"]) > 5000:
                    del w["samples"][:1000]
                changed = True
            if changed:
                await self._save(d, "platform")
        cut = now - 6 * 3600_000
        while self.timeline and self.timeline[0][0] < cut:
            self.timeline.pop(0)

    # ------------------------------------------------------------------ documents
    def get(self, sid: str) -> dict:
        d = self.docs.get(sid)
        if not d:
            raise ApiError(404, "NOT_FOUND", f"no SAT {sid}")
        return d

    def summary(self, d: dict) -> dict:
        n = {r: sum(t["result"] == r for t in d["tests"]) for r in RESULTS}
        return {k: d.get(k) for k in ("sat_id", "title", "site", "client", "revision", "status", "created", "started", "issued", "signed")} | {
            "tests": len(d["tests"]), "results": n, "punch_open": sum(p["status"] == "open" for p in d["punch"])}

    async def _save(self, d: dict, user: str, action: str | None = None, detail: str = "") -> dict:
        d["updated"] = ms_to_iso(self.clock())
        self.docs[d["sat_id"]] = d
        await self.store.run(self.store.save_sat_doc, d, user)
        if action:
            await self.store.run(self.store.audit, user, f"sat.{action}", d["sat_id"], detail[:300])
        return d

    def _editable(self, d: dict, states=("draft", "testing")) -> None:
        if d["status"] not in states:
            raise ApiError(409, "SAT_LOCKED", f"the SAT is {d['status']}; reopen it as a new revision to change it")

    async def create(self, body: dict, user: str) -> dict:
        if not isinstance(body, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        title = str(body.get("title") or "").strip()
        if len(title) < 3:
            raise ApiError(400, "BAD_REQUEST", "title: at least 3 characters")
        settings = {**DEFAULTS, **{k: v for k, v in (body.get("settings") or {}).items() if k in DEFAULTS and _num(v) is not None}}
        settings = {k: (float(v) if isinstance(DEFAULTS[k], float) else int(v)) for k, v in settings.items()}
        sid = re.sub(r"[^a-z0-9-]+", "-", str(body.get("sat_id") or f"sat-{uuid.uuid4().hex[:8]}").lower()).strip("-")[:40]
        if sid in self.docs:
            raise ApiError(409, "EXISTS", f"SAT {sid} exists")
        sources = [s for s in await self.store.run(self.store.list_sources) if s["enabled"]]
        site = body.get("site") or (sources[0]["site"] if sources else "site")
        d = {"sat_id": sid, "title": title[:200], "site": str(site), "client": str(body.get("client") or "")[:200],
             "location": str(body.get("location") or "")[:200], "revision": 1, "status": "draft",
             "created": ms_to_iso(self.clock()), "created_by": user, "settings": settings,
             "signatories": self._signatories(body.get("signatories")), "tests": await self._tests(sources, settings),
             "punch": [], "history": []}
        return await self._save(d, user, "created", f"{len(d['tests'])} tests")

    @staticmethod
    def _signatories(s) -> dict:
        s = s if isinstance(s, dict) else {}
        out = {}
        for k in ("opcare", "client"):
            v = s.get(k) if isinstance(s.get(k), dict) else {}
            out[k] = {f: str(v.get(f) or "")[:120] for f in ("name", "title", "company")}
        out["opcare"]["company"] = out["opcare"]["company"] or "Opcare Smart Services"
        return out

    async def _tests(self, sources: list[dict], s: dict) -> list[dict]:
        T = []

        def t(tid, section, title, kind, procedure, criteria, **kw):
            T.append({"id": tid, "section": section, "title": title, "kind": kind, "procedure": procedure, "criteria": criteria,
                      "result": "pending", "measured": "", "remarks": "", "by": None, "at": None, **kw})
        # A
        t("A.00", "A", "Every enabled source connected", "auto", "Open Sources. Compare the list with the signed point list.",
          "Every enabled source is running (connected) with a recent heartbeat.")
        for i, src in enumerate(sources, 1):
            tags = await self.store.run(self.store.list_tags, src["source_id"])
            types = {x["tag_id"]: (x["data_type"], x["unit"]) for x in tags}
            pts = [{"tag_id": tg, "data_type": types[tg][0], "unit": types[tg][1], "v": None, "q": None, "ts": None, "field": None,
                    "result": "pending", "note": ""} for tg in sample(list(types), s)]
            t(f"A.{i:02d}", "A", f"{src['name'] or src['source_id']} ({src['type']}): {len(pts)} of {len(tags)} points", "points",
              "For each point, read the value on the device or its local display and enter it; the platform takes its own value at the same moment.",
              f"Each point agrees within {s['tolerance_pct']:g} % (at least {s['tolerance_abs']:g}) and is Good; on/off and text points are equal.",
              source_id=src["source_id"], points=pts)
        # B
        rules = await self.store.run(self.store.list_alarm_rules)
        for i, r in enumerate(rules[:99], 1):
            t(f"B.1.{i:02d}", "B", f"Alarm: {r.get('name') or r['rule_id']}", "alarm",
              "Bring about the alarm condition on the device or by simulation; check the alarm on the screen; acknowledge; return to normal.",
              "The alarm became active and cleared during the SAT, with the right priority and text.", rule_id=r["rule_id"])
        t("B.2", "B", "On-call people notified", "auto", "With an alarm active, check that the on-call people receive it on their channels.",
          f"At least one notification sent during the SAT, each within {s['notify_s']} s, none failed.")
        reps = await self.store.run(self.store.list_reports)
        for i, r in enumerate(reps[:99], 1):
            rid = r.get("report_id") or r.get("_id")
            t(f"B.3.{i:02d}", "B", f"Report: {r.get('name') or rid}", "report",
              "Produce the report for a period of the SAT; check its figures against the history and the field readings.",
              "The report was produced during the SAT and its figures were checked by the witness.", report_id=rid)
        t("B.4", "B", "Screens show live values", "manual", "Open each screen and dashboard; check values move and match section A.",
          "Every screen opens and shows live values; nothing is stale or wrong.")
        # C
        t("C.01", "C", "Communication link lost and restored", "window",
          f"Open the window, cut the link between the edge and the platform (or stop the broker) for at least {s['min_outage_s']} s, restore it, close the window.",
          f"The outage is shown within {s['detect_s']} s; every source is back within {s['recovery_s']} s"
          + (f"; at least {s['backfill_pct']:g} % of the outage's data arrives afterwards." if s["backfill_pct"] else "; data kept from the outage is reported."))
        t("C.02", "C", "Power cut and restart", "window",
          "Open the window, cut the power of the platform and edge computers, restore it, close the window once the platform answers.",
          f"Every source is back within {s['restart_s']} s of closing the window; no configuration lost.")
        t("C.03", "C", "Data latency", "auto", "Measured by the platform over the values of the last 5 minutes.",
          f"95 % of values arrive within {s['latency_s']:g} s of their time stamp.")
        t("C.04", "C", "No data lost in transfer", "auto", "Measured by the platform since the SAT started.",
          "No batch missing in the sequence and no message rejected.")
        t("C.05", "C", "Uptime during the SAT", "auto", "Measured by the platform since the SAT started.",
          f"Platform and data uptime at least {s['uptime_pct']:g} %.")
        # D
        t("D.01", "D", "Penetration test on site", "pentest",
          "Run python security/pentest/run.py against the installation with --sat <SAT id> (see security/README.md).",
          "The report is attached, from a run during the SAT, with no failed check.")
        t("D.02", "D", "Site hardening checklist", "checklist", "Check each item with the site's IT/OT team.",
          "Every item done, or n/a with a reason.", checklist=[{"item": x, "done": None, "note": ""} for x in HARDENING])
        i = 1
        for src in sources:
            doc = await self.store.run(self.store.get_setting, f"control:{src['source_id']}")
            if not doc or not doc.get("enabled"):
                continue
            for p in doc.get("points", [])[:40]:
                t(f"D.3.{i:02d}", "D", f"Control: {p.get('label') or p['tag_id']}" + (" (critical)" if p.get("critical") else ""), "control",
                  "A person with a control grant sends a command with a reason; a second person approves if critical; check the device.",
                  "A command executed during the SAT with its read-back, and the device did what was asked.",
                  source_id=src["source_id"], tag_id=p["tag_id"])
                i += 1
        return T

    async def update(self, sid: str, body: dict, user: str) -> dict:
        d = self.get(sid)
        self._editable(d)
        if not isinstance(body, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        for k in ("title", "client", "location"):
            if k in body:
                d[k] = str(body[k] or "")[:200]
        if "signatories" in body:
            d["signatories"] = self._signatories(body["signatories"])
        if isinstance(body.get("settings"), dict):
            for k, v in body["settings"].items():
                if k in DEFAULTS and _num(v) is not None:
                    d["settings"][k] = float(v) if isinstance(DEFAULTS[k], float) else int(_num(v))
        return await self._save(d, user, "updated")

    async def delete(self, sid: str, user: str) -> None:
        d = self.get(sid)
        if d["status"] in ("issued", "signed"):
            raise ApiError(409, "SAT_LOCKED", "an issued or signed SAT is kept")
        await self.store.run(self.store.delete_sat, sid)
        self.docs.pop(sid, None)
        await self.store.run(self.store.audit, user, "sat.deleted", sid, "")

    async def begin(self, sid: str, user: str) -> dict:
        d = self.get(sid)
        if d["status"] != "draft":
            raise ApiError(409, "SAT_STATE", f"the SAT is {d['status']}")
        d["status"], d["started"], d["started_ms"] = "testing", ms_to_iso(self.clock()), self.clock()
        await self.sample_sources()
        d["baseline"] = await self._config_snapshot()
        self.start()
        return await self._save(d, user, "started")

    async def _config_snapshot(self) -> dict:
        srcs = await self.store.run(self.store.list_sources)
        users = await self.store.run(self.store.list_users)
        rules = await self.store.run(self.store.list_alarm_rules)
        reps = await self.store.run(self.store.list_reports)
        return {"sources": {s["source_id"]: s["revision"] for s in srcs}, "users": sorted(u["username"] for u in users),
                "alarm_rules": len(rules), "reports": len(reps)}

    # ------------------------------------------------------------------ recording
    def _test(self, d: dict, tid: str) -> dict:
        for t in d["tests"]:
            if t["id"] == tid:
                return t
        raise ApiError(404, "NOT_FOUND", f"no test {tid}")

    async def record(self, sid: str, tid: str, body: dict, user: str) -> dict:
        """Points (field readings), a result for a manual test, a checklist, remarks, a window, or an attachment."""
        d = self.get(sid)
        if d["status"] != "testing":
            raise ApiError(409, "SAT_STATE", "start the SAT before recording results" if d["status"] == "draft" else f"the SAT is {d['status']}")
        if not isinstance(body, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        t = self._test(d, tid)
        now = self.clock()
        if "points" in body:
            if t["kind"] != "points" or not isinstance(body["points"], list):
                raise ApiError(400, "BAD_REQUEST", "points: a list of {tag_id, field}, for a points test")
            by_tag = {p["tag_id"]: p for p in t["points"]}
            given = {str(x.get("tag_id")): x for x in body["points"] if isinstance(x, dict)}
            unknown = [g for g in given if g not in by_tag]
            if unknown:
                raise ApiError(400, "BAD_REQUEST", f"not in this test: {unknown[:5]}")
            latest = await self.store.run(self.store.latest_of, list(given))
            for tag, x in given.items():
                p = by_tag[tag]
                v, q, ts = latest.get(tag, (None, None, None))
                p.update({"v": v, "q": q, "ts": ms_to_iso(ts) if ts else None, "at": ms_to_iso(now), "by": user,
                          "field": x.get("field") if x.get("field") is not None and (x.get("field") != "" or p["data_type"] == "string") else None})
                p["result"], p["note"] = compare(v, q, p["field"], p["data_type"], d["settings"])
                if x.get("note"):
                    p["note"] = (p["note"] + "; " if p["note"] else "") + str(x["note"])[:200]
            rs = [p["result"] for p in t["points"]]
            t["result"] = "fail" if "fail" in rs else "pending" if "pending" in rs else "pass" if "pass" in rs else "na"
            n = {r: rs.count(r) for r in ("pass", "fail", "na", "pending")}
            t["measured"] = f"{n['pass']} agree, {n['fail']} differ, {n['na']} n/a, {n['pending']} to read"
        if "checklist" in body:
            if t["kind"] != "checklist" or not isinstance(body["checklist"], list):
                raise ApiError(400, "BAD_REQUEST", "checklist: a list of {item index or text, done, note}")
            for x in body["checklist"]:
                if not isinstance(x, dict):
                    continue
                idx = x.get("index")
                item = t["checklist"][idx] if isinstance(idx, int) and 0 <= idx < len(t["checklist"]) else \
                    next((c for c in t["checklist"] if c["item"] == x.get("item")), None)
                if item is None:
                    raise ApiError(400, "BAD_REQUEST", f"no checklist item {idx if idx is not None else x.get('item')}")
                item["done"] = x.get("done") if x.get("done") in (True, False, "na") else item["done"]
                item["note"] = str(x.get("note") or item["note"])[:200]
                if item["done"] == "na" and not item["note"]:
                    raise ApiError(400, "BAD_REQUEST", "n/a needs a reason in note")
            ds = [c["done"] for c in t["checklist"]]
            t["result"] = "fail" if False in ds else "pending" if None in ds else "pass"
            t["measured"] = f"{ds.count(True)} done, {ds.count('na')} n/a, {ds.count(False)} not done, {ds.count(None)} open"
        if "window" in body:
            if t["kind"] != "window" or body["window"] not in ("open", "close"):
                raise ApiError(400, "BAD_REQUEST", "window: open or close, for a window test")
            w = t.setdefault("window", {})
            if body["window"] == "open":
                await self.sample_sources()
                t["window"] = {"from_ms": now, "from": ms_to_iso(now), "baseline": await self._config_snapshot(),
                               "rate": await self._rates(now - 300_000, now)}
                t["result"], t["measured"] = "pending", "window open"
            else:
                if not w.get("from_ms") or w.get("to_ms"):
                    raise ApiError(409, "SAT_STATE", "open the window first")
                if now - w["from_ms"] < d["settings"]["min_outage_s"] * 1000:
                    raise ApiError(409, "TOO_SHORT", f"the outage must last at least {d['settings']['min_outage_s']} s")
                w.update({"to_ms": now, "to": ms_to_iso(now)})
                t["measured"] = "window closed: evaluate once the sources are back"
        if "attachment" in body:
            a = body["attachment"]
            if t["kind"] != "pentest" or not isinstance(a, dict) or not isinstance(a.get("results"), list):
                raise ApiError(400, "BAD_REQUEST", "attachment: {name, results: [...]} of security/pentest, for the penetration test")
            t["attachment"] = {"name": str(a.get("name") or "pentest.json")[:100], "at": ms_to_iso(now), "by": user,
                               "results": [{k: str(r.get(k, ""))[:300] for k in ("id", "name", "sr", "status", "detail")} for r in a["results"][:200] if isinstance(r, dict)]}
            self._eval_pentest(d, t)
        if "result" in body:
            if body["result"] not in RESULTS:
                raise ApiError(400, "BAD_REQUEST", f"result: one of {RESULTS}")
            if t["kind"] not in ("manual", "report", "alarm", "control") and body["result"] != "na":
                raise ApiError(400, "BAD_REQUEST", "this test's result comes from its readings or the platform's records (only n/a may be set)")
            if body["result"] == "na" and len(str(body.get("remarks") or t["remarks"]).strip()) < 3:
                raise ApiError(400, "BAD_REQUEST", "n/a needs a reason in remarks")
            if body["result"] == "pass" and t["kind"] in ("report", "alarm", "control"):
                ok, why = await self._auto(d, t, check_only=True)
                if not ok:
                    raise ApiError(409, "NOT_SHOWN", f"the platform has no record of it yet: {why}")
            t["result"] = body["result"]
        for k in ("remarks", "witness"):
            if k in body:
                t[k] = str(body[k] or "")[:500]
        t["by"], t["at"] = user, ms_to_iso(now)
        return await self._save(d, user, "recorded", f"{tid} {t['result']}")

    # ------------------------------------------------------------------ evaluation from the platform's records
    async def evaluate(self, sid: str, user: str) -> dict:
        d = self.get(sid)
        if d["status"] != "testing":
            raise ApiError(409, "SAT_STATE", f"the SAT is {d['status']}")
        await self.sample_sources()
        for t in d["tests"]:
            if t["kind"] in ("auto", "window", "pentest"):
                if t["result"] == "na" or (t["kind"] == "window" and (t.get("window") or {}).get("final")):
                    continue
                await self._auto(d, t)
            elif t["kind"] in ("alarm", "report", "control") and t["result"] == "pending":
                ok, why = await self._auto(d, t, check_only=True)
                t["measured"] = why
                if ok:
                    t["result"] = "pass"
        return await self._save(d, user, "evaluated")

    async def _auto(self, d: dict, t: dict, check_only: bool = False) -> tuple[bool, str]:
        s, start, now = d["settings"], d["started_ms"], self.clock()
        tid = t["id"]
        if tid == "A.00":
            srcs = [x for x in await self.store.run(self.store.list_sources) if x["enabled"]]
            last = self.timeline[-1][1] if self.timeline else {}
            down = [x["source_id"] for x in srcs if not last.get(x["source_id"])]
            return self._set(t, not down, f"{len(srcs) - len(down)} of {len(srcs)} connected" + (f"; not: {', '.join(down[:8])}" if down else ""))
        if t["kind"] == "alarm":
            ev = await self.store.run(lambda: [e for e in self.store.alarm_events(start, now + 1, limit=5000) if e["rule_id"] == t["rule_id"]])
            acts, clears = sum(e["event"] == "active" for e in ev), sum(e["event"] == "cleared" for e in ev)
            ok = acts > 0 and clears > 0
            return ok, f"active {acts}×, cleared {clears}× during the SAT" if ev else "not raised during the SAT yet"
        if t["kind"] == "report":
            runs = [r for r in await self.store.run(self.store.report_runs, t["report_id"], 50) if iso_to_ms(r["created"]) >= start]
            return (bool(runs), f"produced {len(runs)}× during the SAT" if runs else "not produced during the SAT yet")
        if t["kind"] == "control":
            cs = [c for c in self.platform.commands.commands.values() if c["tag_id"] == t["tag_id"] and c.get("requested_ms", 0) >= start]
            ex = [c for c in cs if c["state"] == "executed"]
            if ex:
                c = ex[-1]
                return True, f"executed by {c['requested_by']}, value {c['value']!r}, read back {(c.get('result') or {}).get('readback')!r}" + \
                    (f", approved by {c['approval']['by']}" if c.get("approval") else "")
            return False, f"{len(cs)} command(s) during the SAT, none executed" if cs else "no command during the SAT yet"
        if tid == "B.2":
            log = await self.store.run(self.store.notify_log, start, now + 1)
            sent = [m for m in log if m["status"] in ("sent", "delivered", "acked")]
            failed = [m for m in log if m["status"] == "failed"]
            lat = [m["latency_ms"] / 1000 for m in sent if m.get("latency_ms") is not None]
            slow = [x for x in lat if x > s["notify_s"]]
            ok = bool(sent) and not slow and not failed
            return self._set(t, ok, f"{len(sent)} sent ({', '.join(sorted({m['channel'] for m in sent})) or '-'}), slowest {max(lat):.1f} s, {len(failed)} failed"
                             if sent else "no notification during the SAT yet", pending=not sent)
        if tid == "C.03":
            tags = await self.store.run(self.store._q, "SELECT ts_ms, rx_ms FROM latest WHERE rx_ms >= ?", (now - 300_000,))
            lat = [max(0, rx - ts) / 1000 for ts, rx in tags if ts and rx and rx - ts < 3600_000]
            v = p95(lat)
            return self._set(t, v is not None and v <= s["latency_s"], f"p95 {v:.2f} s over {len(lat)} values" if v is not None else "no values in the last 5 minutes",
                             pending=v is None)
        if tid == "C.04":
            st = self.platform.stats
            base = d.setdefault("stats_base", {"missing_batches": st.get("missing_batches", 0), "rejected": st.get("rejected", 0)})
            miss, rej = st.get("missing_batches", 0) - base["missing_batches"], st.get("rejected", 0) - base["rejected"]
            return self._set(t, miss <= 0 and rej <= 0, f"{max(miss, 0)} batches missing, {max(rej, 0)} messages rejected since the SAT started")
        if tid == "C.05":
            await self.platform.pilot.flush()
            until = now - now % 60_000
            rows = {m: (tot, up, n) for m, tot, up, n in await self.store.run(self.store.minutes, start, until)} if until > start else {}
            share = float(self.platform.pilot.settings["source_share"]) / 100
            skip = []
            for x in d["tests"]:
                w = x.get("window") or {}
                if x["kind"] == "window" and w.get("from_ms"):
                    skip.append((w["from_ms"] - 60_000, (w.get("outage_to_ms") or w.get("to_ms") or now) + 120_000))
            mins = [m for m in range(start - start % 60_000 + 60_000, until, 60_000) if not any(a <= m <= b for a, b in skip)]
            good = sum(1 for m in mins if m in rows and rows[m][2] > 0 and not (rows[m][0] and rows[m][1] / rows[m][0] < share))
            up = 100 * good / len(mins) if mins else None
            return self._set(t, up is not None and up >= s["uptime_pct"],
                             f"uptime {up:.2f} % over {len(mins)} min (the C.01/C.02 outages left out)" if up is not None else "not enough minutes yet",
                             pending=up is None)
        if t["kind"] == "window":
            return await self._window(d, t)
        if t["kind"] == "pentest":
            return self._eval_pentest(d, t)
        return False, ""

    @staticmethod
    def _set(t: dict, ok: bool, measured: str, pending: bool = False) -> tuple[bool, str]:
        t["result"] = "pending" if pending else ("pass" if ok else "fail")
        t["measured"] = measured
        return ok, measured

    def _eval_pentest(self, d: dict, t: dict) -> tuple[bool, str]:
        a = t.get("attachment")
        if not a:
            return self._set(t, False, "no report attached yet", pending=True)
        res = a["results"]
        failed = [r["id"] for r in res if r["status"] == "FAIL"]
        passed = sum(r["status"] == "PASS" for r in res)
        late = iso_to_ms(a["at"]) < d["started_ms"]
        return self._set(t, not failed and passed > 0 and not late,
                         f"{passed} passed, {len(failed)} failed" + (f" ({', '.join(failed[:8])})" if failed else "") + f", {len(res) - passed - len(failed)} skipped")

    async def _rates(self, f: int, to: int) -> dict:
        """Readings per minute of each polled tag that a link-loss test follows (a few per source)."""
        out = {}
        for s in await self.store.run(self.store.list_sources):
            if not s["enabled"]:
                continue
            tags = [x["tag_id"] for x in (await self.store.run(self.store.list_tags, s["source_id"]))[:3]]
            for tg in tags:
                n = await self.store.run(self.store._q, "SELECT COUNT(*) FROM readings WHERE tag_id = ? AND ts_ms >= ? AND ts_ms < ?", (tg, f, to))
                if n[0][0]:
                    out[tg] = n[0][0] / ((to - f) / 60000)
        return out

    async def _window(self, d: dict, t: dict) -> tuple[bool, str]:
        s, w = d["settings"], t.get("window") or {}
        if not w.get("to_ms"):
            return self._set(t, False, "window open" if w.get("from_ms") else "window not opened yet", pending=True)
        f, to, now = w["from_ms"], w["to_ms"], self.clock()
        smp = [x for x in w.get("samples", []) if x[0] >= f]
        gap_ms = (2 * SAMPLE_S + 2) * 1000
        start = None
        for k, (ms, down, _total) in enumerate(smp):
            if down > 0:
                start = ms
                break
            if k + 1 < len(smp) and smp[k + 1][0] - ms > gap_ms and ms <= to:        # the platform itself was off
                start = ms
                break
        notes, ok = [], True
        if start is None or start > to:
            notes.append("the outage was not seen")
            ok = False
            start = f
        elif t["id"] == "C.01":
            det = (start - f) / 1000
            notes.append(f"outage seen after {det:.0f} s")
            ok &= det <= s["detect_s"] + SAMPLE_S
        limit = s["recovery_s"] if t["id"] == "C.01" else s["restart_s"]
        back = next((ms for ms, down, total in smp if ms >= to and down == 0 and total > 0), None)
        if back is None:
            if (now - to) / 1000 <= limit:
                return self._set(t, False, "; ".join(notes + ["waiting for every source to come back"]), pending=True)
            notes.append(f"not every source back within {limit} s")
            ok = False
            back = now
        else:
            rec = (back - to) / 1000
            notes.append(f"outage {(back - start) / 1000:.0f} s, every source back {rec:.0f} s after the window closed")
            ok &= rec <= limit + SAMPLE_S
        if t["id"] == "C.02":
            now_cfg, base = await self._config_snapshot(), w.get("baseline") or {}
            lost = [k for k in ("sources", "users", "alarm_rules", "reports") if base.get(k) != now_cfg.get(k)]
            notes.append("configuration unchanged" if not lost else f"configuration changed: {', '.join(lost)}")
            ok &= not lost
        kept = await self._kept(w.get("rate") or {}, start, back)
        if kept is not None:
            notes.append(f"{kept:.0f} % of the outage's data reached the platform")
            if s["backfill_pct"]:
                ok &= kept >= s["backfill_pct"]
        w.update({"evaluated": ms_to_iso(now), "final": True, "outage_from_ms": start, "outage_to_ms": back})
        return self._set(t, ok, "; ".join(notes))

    async def _kept(self, rate: dict, f: int, to: int) -> float | None:
        if not rate:
            return None
        got = want = 0.0
        for tg, per_min in rate.items():
            n = await self.store.run(self.store._q, "SELECT COUNT(*) FROM readings WHERE tag_id = ? AND ts_ms >= ? AND ts_ms < ?", (tg, f, to))
            got += min(n[0][0], per_min * (to - f) / 60000)
            want += per_min * (to - f) / 60000
        return 100 * got / want if want else None

    # ------------------------------------------------------------------ punch list
    async def punch(self, sid: str, body: dict, user: str, pid: str | None = None) -> dict:
        d = self.get(sid)
        self._editable(d)
        if not isinstance(body, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        if pid is None:
            text = str(body.get("text") or "").strip()
            if len(text) < 3 or body.get("category") not in ("A", "B", "C"):
                raise ApiError(400, "BAD_REQUEST", "text (3+ characters) and category A, B or C")
            if body.get("test_id"):
                self._test(d, body["test_id"])
            if body["category"] == "B" and not body.get("due"):
                raise ApiError(400, "BAD_REQUEST", "a B item needs an agreed due date")
            p = {"id": f"P-{len(d['punch']) + 1:02d}", "test_id": body.get("test_id"), "category": body["category"], "text": text[:500],
                 "owner": str(body.get("owner") or "")[:100], "due": str(body.get("due") or "")[:10] or None, "status": "open",
                 "raised_by": user, "raised": ms_to_iso(self.clock())}
            d["punch"].append(p)
            return await self._save(d, user, "punch", f"{p['id']} {p['category']}")
        p = next((x for x in d["punch"] if x["id"] == pid), None)
        if not p:
            raise ApiError(404, "NOT_FOUND", f"no punch item {pid}")
        for k in ("owner", "due", "text"):
            if k in body:
                p[k] = str(body[k] or "")[:500] or None
        if body.get("status") in ("open", "closed"):
            p["status"] = body["status"]
            if p["status"] == "closed":
                p["closed_by"], p["closed"], p["closing_note"] = user, ms_to_iso(self.clock()), str(body.get("note") or "")[:300]
        return await self._save(d, user, "punch", f"{pid} {p['status']}")

    # ------------------------------------------------------------------ issue, sign, gate
    def blockers(self, d: dict) -> list[str]:
        out = []
        with_punch = {p["test_id"] for p in d["punch"] if p["test_id"]}
        for t in d["tests"]:
            if t["result"] == "pending":
                out.append(f"{t['id']} has no result")
            elif t["result"] == "fail" and t["id"] not in with_punch:
                out.append(f"{t['id']} failed without a punch item")
        out += [f"{p['id']} (A) is open" for p in d["punch"] if p["category"] == "A" and p["status"] == "open"]
        for k in ("opcare", "client"):
            if not d["signatories"][k]["name"]:
                out.append(f"the {k} signatory's name is missing")
        return out

    async def issue(self, sid: str, user: str) -> dict:
        d = self.get(sid)
        if d["status"] != "testing":
            raise ApiError(409, "SAT_STATE", f"the SAT is {d['status']}")
        b = self.blockers(d)
        if b:
            raise ApiError(409, "NOT_READY", "cannot issue: " + "; ".join(b[:10]))
        now = self.clock()
        d["issued"] = ms_to_iso(now)
        d["issued_by"] = user
        d["status"] = "issued"
        pdf = await asyncio.to_thread(self.render, d)
        pdf, cert_fp = await asyncio.to_thread(self.certify, pdf, d)
        digest = hashlib.sha256(pdf).hexdigest()
        await self.store.run(self.store.save_sat_file, sid, f"issued-r{d['revision']}.pdf", pdf, digest)
        d["issue"] = {"revision": d["revision"], "sha256": digest, "certificate_sha256": cert_fp, "bytes": len(pdf), "at": d["issued"], "by": user}
        d["history"].append({"event": "issued", "revision": d["revision"], "at": d["issued"], "by": user, "sha256": digest})
        return await self._save(d, user, "issued", f"revision {d['revision']} sha256 {digest[:16]}")

    async def reopen(self, sid: str, body: dict, user: str) -> dict:
        d = self.get(sid)
        if d["status"] != "issued":
            raise ApiError(409, "SAT_STATE", "only an issued, unsigned SAT can be reopened")
        why = str((body or {}).get("reason") or "").strip()
        if len(why) < 3:
            raise ApiError(400, "BAD_REQUEST", "say why it is reopened")
        d["history"].append({"event": "reopened", "revision": d["revision"], "at": ms_to_iso(self.clock()), "by": user, "reason": why[:300]})
        d["revision"] += 1
        d["status"] = "testing"
        d.pop("issue", None)
        d.pop("issued", None)
        return await self._save(d, user, "reopened", why)

    async def pdf(self, sid: str) -> tuple[bytes, str]:
        d = self.get(sid)
        if d["status"] == "signed":
            return await self.store.run(self.store.get_sat_file, sid, "signed.pdf"), f"{sid}-signed.pdf"
        if d["status"] == "issued":
            return await self.store.run(self.store.get_sat_file, sid, f"issued-r{d['revision']}.pdf"), f"{sid}-r{d['revision']}.pdf"
        return await asyncio.to_thread(self.render, d), f"{sid}-{'protocol' if d['status'] == 'draft' else 'progress'}.pdf"

    async def upload_signed(self, sid: str, data: bytes, user: str) -> dict:
        d = self.get(sid)
        if d["status"] != "issued":
            raise ApiError(409, "SAT_STATE", "upload the signed PDF of an issued SAT" if d["status"] != "signed" else "the SAT is signed already")
        if not data.startswith(b"%PDF"):
            raise ApiError(400, "BAD_REQUEST", "not a PDF")
        issued = await self.store.run(self.store.get_sat_file, sid, f"issued-r{d['revision']}.pdf")
        check = await asyncio.to_thread(self.verify, data, issued, d["issue"]["certificate_sha256"])
        d["signature_check"] = {**check, "checked": ms_to_iso(self.clock()), "by": user}
        if not check["ok"]:
            await self._save(d, user, "signed_refused", "; ".join(check["problems"])[:300])
            raise ApiError(422, "SIGNATURES_NOT_ACCEPTED", "; ".join(check["problems"]))
        digest = hashlib.sha256(data).hexdigest()
        await self.store.run(self.store.save_sat_file, sid, "signed.pdf", data, digest)
        d["status"], d["signed"] = "signed", ms_to_iso(self.clock())
        d["signed_pdf"] = {"sha256": digest, "bytes": len(data)}
        d["history"].append({"event": "signed", "revision": d["revision"], "at": d["signed"], "by": user, "sha256": digest,
                             "signers": [f"{s['field']}: {s['signer']}" for s in check["signatures"]]})
        return await self._save(d, user, "signed", ", ".join(f"{s['field']}={s['signer']}" for s in check["signatures"])[:300])

    def gate(self, sid: str) -> dict:
        d = self.get(sid)
        rs = [t["result"] for t in d["tests"]]
        pending = "pending" in rs
        covered = {p["test_id"] for p in d["punch"] if p["category"] in ("B", "C") or p["status"] == "closed"}
        uncovered = [t["id"] for t in d["tests"] if t["result"] == "fail" and t["id"] not in covered]
        checks = [
            {"check": "SAT signed by Opcare and the client", "ok": d["status"] == "signed",
             "detail": ", ".join(f"{s['field']}: {s['signer']}" for s in (d.get("signature_check") or {}).get("signatures", [])) or d["status"]},
            {"check": "Every test passed or n/a, or failed with a B/C punch item", "ok": not pending and not uncovered,
             "detail": f"{rs.count('pass')} passed, {rs.count('na')} n/a, {rs.count('fail')} failed, {rs.count('pending')} pending"
                       + (f"; failed without a B/C item: {', '.join(uncovered)}" if uncovered else "")},
            {"check": "No open A punch item", "ok": not any(p["category"] == "A" and p["status"] == "open" for p in d["punch"]),
             "detail": f"{sum(p['status'] == 'open' for p in d['punch'])} open item(s): " +
                       ", ".join(f"{p['id']} ({p['category']}, due {p['due'] or '-'})" for p in d["punch"] if p["status"] == "open")},
        ]
        return {"sat_id": sid, "site": d["site"], "revision": d["revision"], "passed": all(c["ok"] for c in checks), "checks": checks}

    # ------------------------------------------------------------------ PDF
    def render(self, d: dict) -> bytes:
        from reportlab.lib import colors
        from reportlab.lib.enums import TA_LEFT
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.platypus import KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
        if "Plex" not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont("Plex", str(FONTS / "IBMPlexSansArabic-Regular.ttf"), shapable=False))
            pdfmetrics.registerFont(TTFont("Plex-Bold", str(FONTS / "IBMPlexSansArabic-Bold.ttf"), shapable=False))
        NAVY, LINE = colors.HexColor("#1F3B5C"), colors.HexColor("#C9D3DE")
        FILL = {"pass": colors.HexColor("#D9F2E3"), "fail": colors.HexColor("#F9D6D5"), "na": colors.HexColor("#EEEEEE"), "pending": colors.HexColor("#FFF1CC")}
        st = {n: ParagraphStyle(n, fontName=f, fontSize=z, leading=z * 1.3, textColor=c, alignment=TA_LEFT, spaceAfter=a)
              for n, f, z, c, a in (("body", "Plex", 9, colors.black, 4), ("small", "Plex", 7.5, colors.black, 0),
                                     ("h1", "Plex-Bold", 16, NAVY, 8), ("h2", "Plex-Bold", 12, NAVY, 6), ("title", "Plex-Bold", 24, NAVY, 10),
                                     ("cell", "Plex", 7.5, colors.black, 0), ("head", "Plex-Bold", 7.5, colors.white, 0))}

        def P(x, s="body"):
            x = str(x if x is not None else "")
            return Paragraph(x.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\n", "<br/>"), st[s])

        def table(head, rows, widths, fills=None):
            data = [[P(h, "head") for h in head]] + [[P(c, "cell") for c in r] for r in rows]
            ts = [("GRID", (0, 0), (-1, -1), 0.4, LINE), ("BACKGROUND", (0, 0), (-1, 0), NAVY), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                  ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3)]
            for (r, c), col in (fills or {}).items():
                ts.append(("BACKGROUND", (c, r + 1), (c, r + 1), col))
            tb = Table(data, colWidths=[w * mm for w in widths], repeatRows=1)
            tb.setStyle(TableStyle(ts))
            return tb
        label = {"pass": "PASS", "fail": "FAIL", "na": "N/A", "pending": "PENDING"}
        state_note = {"draft": "PROTOCOL (not yet run)", "testing": f"IN PROGRESS, revision {d['revision']}",
                      "issued": f"ISSUED FOR SIGNATURE, revision {d['revision']}", "signed": f"ISSUED, revision {d['revision']}"}[d["status"]]
        story = [Spacer(1, 30 * mm), P("Opcare Smart Services", "h2"), P("Site Acceptance Test", "title"), P(d["title"], "h1"),
                 Spacer(1, 6 * mm)]
        rs = [t["result"] for t in d["tests"]]
        story.append(table(["Item", "Detail"], [
            ["Site", d["site"] + (f" · {d['location']}" if d.get("location") else "")], ["Client", d["client"] or "-"],
            ["SAT", f"{d['sat_id']} · {state_note}"], ["Started", d.get("started") or "-"], ["Issued", d.get("issued") or "-"],
            ["Tests", f"{len(rs)}: {rs.count('pass')} passed, {rs.count('fail')} failed, {rs.count('na')} n/a, {rs.count('pending')} pending"],
            ["Punch list", f"{len(d['punch'])} items, {sum(p['status'] == 'open' for p in d['punch'])} open"],
            ["System", "Opcare Data Acquisition Platform"]], [40, 130]))
        story += [Spacer(1, 6 * mm), P("This document records the site acceptance test of the system named above. Each test gives its "
                  "procedure, its acceptance criterion and the result found on site; the figures under 'Measured' come from the platform's own "
                  "records at the time of the test. The platform certified this document when it was issued: any change other than the two "
                  "signatures on the last page breaks that certification."), PageBreak()]
        story.append(P("1. Summary", "h1"))
        rows, fills = [], {}
        for i, (sec, name) in enumerate(SECTIONS.items()):
            ts_ = [t for t in d["tests"] if t["section"] == sec]
            r_ = [t["result"] for t in ts_]
            rows.append([f"{sec}  {name}", str(len(ts_)), str(r_.count("pass")), str(r_.count("fail")), str(r_.count("na")), str(r_.count("pending"))])
        story.append(table(["Section", "Tests", "Pass", "Fail", "N/A", "Pending"], rows, [90, 16, 16, 16, 16, 16]))
        story += [Spacer(1, 4 * mm), P("Settings: " + ", ".join(f"{k} {v}" for k, v in d["settings"].items()), "small")]
        n = 2
        for sec, name in SECTIONS.items():
            story += [PageBreak(), P(f"{n}. {sec} {name}", "h1")]
            n += 1
            for t in [t for t in d["tests"] if t["section"] == sec]:
                block = [P(f"{t['id']}  {t['title']}", "h2"),
                         table(["Procedure", "Acceptance criterion", "Measured", "Result"],
                               [[t["procedure"], t["criteria"], (t["measured"] or "-") + (f"\nRemarks: {t['remarks']}" if t.get("remarks") else "")
                                 + (f"\nBy {t['by']} at {t['at']}" if t.get("by") else ""), label[t["result"]]]],
                               [52, 52, 52, 18], {(0, 3): FILL[t["result"]]})]
                if t.get("points"):
                    prow, pf = [], {}
                    for j, p in enumerate(t["points"]):
                        prow.append([p["tag_id"], p.get("unit") or "", "" if p["v"] is None else str(p["v"]), "" if p["field"] is None else str(p["field"]),
                                     "" if p["q"] is None else str(p["q"]), (p.get("ts") or "")[11:19], p.get("note") or "", label[p["result"]]])
                        pf[(j, 7)] = FILL[p["result"]]
                    block += [Spacer(1, 2 * mm), table(["Tag", "Unit", "Platform", "Field", "Q", "Time", "Note", "Result"], prow,
                                                        [58, 12, 20, 20, 8, 14, 28, 14], pf)]
                if t.get("checklist"):
                    block += [Spacer(1, 2 * mm), table(["Item", "Done", "Note"], [[c["item"], {True: "yes", False: "no", "na": "n/a", None: "-"}[c["done"]], c["note"]]
                                                                                for c in t["checklist"]], [110, 14, 50])]
                if t.get("window"):
                    w = t["window"]
                    block += [P(f"Window: {w.get('from', '-')} to {w.get('to', '-')}", "small")]
                if t.get("attachment"):
                    a = t["attachment"]
                    block += [Spacer(1, 2 * mm), table(["Check", "Attack", "Result"], [[r["id"], r["name"], r["status"]] for r in a["results"]], [16, 140, 18])]
                story += [KeepTogether(block[:2]), *block[2:], Spacer(1, 4 * mm)]
        story += [PageBreak(), P(f"{n}. Punch list", "h1")]
        if d["punch"]:
            story.append(table(["Item", "Test", "Cat.", "Description", "Owner", "Due", "Status"],
                               [[p["id"], p["test_id"] or "-", p["category"], p["text"] + (f"\nClosed: {p.get('closing_note')}" if p.get("closing_note") else ""),
                                 p["owner"] or "-", p["due"] or "-", p["status"]] for p in d["punch"]], [14, 14, 10, 80, 22, 18, 16]))
        else:
            story.append(P("No punch items."))
        story += [Spacer(1, 3 * mm), P("A: blocks acceptance. B: to be fixed by the agreed date; acceptance is given. C: observation.", "small")]
        story += [PageBreak(), P(f"{n + 1}. Acceptance", "h1"),
                  P("By signing, Opcare Smart Services and the client confirm that the tests above were carried out as recorded, and that the system "
                    "is accepted subject to the open B and C items of the punch list. Sign in the fields below with a digital signature (PAdES), "
                    "for example in Adobe Acrobat Reader: Tools › Certificates › Digitally sign. Then upload the signed file in the platform "
                    "(SAT › Upload signed PDF)."), Spacer(1, 6 * mm)]
        sg = d["signatories"]
        story.append(table(["", "Opcare Smart Services", "Client"], [["Name", sg["opcare"]["name"], sg["client"]["name"]],
                                                                       ["Position", sg["opcare"]["title"], sg["client"]["title"]],
                                                                       ["Company", sg["opcare"]["company"], sg["client"]["company"] or d["client"]]], [30, 70, 70]))
        story += [Spacer(1, 4 * mm), P("Digital signatures: Opcare Smart Services on the left, the client on the right.")]

        def page(c, doc):
            c.saveState()
            c.setFont("Plex", 7.5)
            c.setFillColor(colors.HexColor("#7A8794"))
            c.drawString(18 * mm, 10 * mm, f"Opcare Smart Services · SAT {d['sat_id']} rev. {d['revision']} · {state_note}")
            c.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Page {doc.page}")
            if d["status"] in ("draft", "testing"):
                c.setFont("Plex-Bold", 60)
                c.setFillColor(colors.HexColor("#EEF2F6"))
                c.translate(A4[0] / 2, A4[1] / 2)
                c.rotate(35)
                c.drawCentredString(0, 0, "PROTOCOL" if d["status"] == "draft" else "NOT ISSUED")
            c.restoreState()
        buf = io.BytesIO()
        doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm, bottomMargin=18 * mm,
                                title=f"SAT {d['sat_id']} — {d['title']}", author="Opcare Smart Services", subject="Site acceptance test")
        doc.build(story, onFirstPage=page, onLaterPages=page)
        return buf.getvalue()

    # ------------------------------------------------------------------ signatures
    def _signing_identity(self):
        """The platform's document-signing key and certificate (kept in the secrets folder when there is one)."""
        if self._key:
            return self._key
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
        folder = getattr(self.platform, "secrets_dir", None)
        kp, cp = (folder / "sat-signing.key", folder / "sat-signing.pem") if folder else (None, None)
        if kp and kp.exists() and cp.exists():
            key = serialization.load_pem_private_key(kp.read_bytes(), None)
            cert = x509.load_pem_x509_certificate(cp.read_bytes())
        else:
            key = ec.generate_private_key(ec.SECP256R1())
            now = dt.datetime.now(dt.timezone.utc)
            name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Opcare DAQ platform (document signing)"),
                              x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Opcare Smart Services")])
            cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                    .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(minutes=5))
                    .not_valid_after(now + dt.timedelta(days=3650))
                    .add_extension(x509.KeyUsage(True, True, False, False, False, False, False, False, False), True)
                    .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.EMAIL_PROTECTION]), False)
                    .sign(key, hashes.SHA256()))
            if kp:
                try:
                    kp.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
                    kp.chmod(0o600)
                    cp.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
                except OSError:
                    pass
        self._key = (key, cert)
        return self._key

    def certify(self, pdf: bytes, d: dict) -> tuple[bytes, str]:
        """Add the two signature fields to the last page and certify the document (only form filling and signing allowed)."""
        from asn1crypto import keys as akeys
        from asn1crypto import x509 as ax509
        from cryptography.hazmat.primitives import serialization
        from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
        from pyhanko.sign import fields, signers
        from pyhanko_certvalidator.registry import SimpleCertificateStore
        key, cert = self._signing_identity()
        der = cert.public_bytes(serialization.Encoding.DER)
        acert = ax509.Certificate.load(der)
        akey = akeys.PrivateKeyInfo.load(key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        w = IncrementalPdfFileWriter(io.BytesIO(pdf))
        pages = int(w.root["/Pages"]["/Count"])
        last = pages - 1
        fields.append_signature_field(w, fields.SigFieldSpec("opcare_signature", on_page=last, box=(51, 410, 286, 490)))
        fields.append_signature_field(w, fields.SigFieldSpec("client_signature", on_page=last, box=(310, 410, 545, 490)))
        signer = signers.SimpleSigner(signing_cert=acert, signing_key=akey, cert_registry=SimpleCertificateStore.from_certs([acert]))
        meta = signers.PdfSignatureMetadata(field_name="platform_certification", certify=True, docmdp_permissions=fields.MDPPerm.FILL_FORMS,
                                            reason=f"Issued by the Opcare platform: SAT {d['sat_id']} revision {d['revision']}",
                                            location=d["site"], name="Opcare DAQ platform")
        out = signers.sign_pdf(w, meta, signer=signer)
        return out.getvalue(), hashlib.sha256(der).hexdigest()

    @staticmethod
    def verify(data: bytes, issued: bytes, cert_sha256: str) -> dict:
        from pyhanko.pdf_utils.reader import PdfFileReader
        from pyhanko.sign.diff_analysis import ModificationLevel
        from pyhanko.sign.validation import validate_pdf_signature
        from pyhanko_certvalidator import ValidationContext
        import logging
        logging.getLogger("pyhanko").setLevel(logging.CRITICAL)        # untrusted personal IDs are expected; reported below
        problems, sigs = [], []
        if not issued or not data.startswith(issued):
            problems.append("this is not the issued document with signatures added: its content differs from what the platform issued")
        try:
            r = PdfFileReader(io.BytesIO(data))
            embedded = list(r.embedded_signatures)
        except Exception as exc:                                       # noqa: BLE001
            return {"ok": False, "problems": [f"the PDF cannot be read: {exc}"], "signatures": []}
        found = {}
        for es in embedded:
            name = es.field_name
            try:
                cert_der = es.signer_cert.dump()
                status = validate_pdf_signature(es, ValidationContext(trust_roots=[es.signer_cert] if name == "platform_certification" else [],
                                                                       allow_fetching=False))
                lvl = status.modification_level
                info = {"field": name, "signer": es.signer_cert.subject.human_friendly, "intact": bool(status.intact), "valid": bool(status.valid),
                        "trusted": bool(status.trusted), "covers": str(status.coverage).split(".")[-1] if status.coverage else None,
                        "changes": lvl.name if lvl is not None else None, "time": str(status.signer_reported_dt or ""),
                        "certificate_sha256": hashlib.sha256(cert_der).hexdigest()}
            except Exception as exc:                                   # noqa: BLE001
                info = {"field": name, "signer": "?", "intact": False, "valid": False, "trusted": False, "error": str(exc)[:200]}
            found[name] = info
            if name != "platform_certification":
                sigs.append(info)
            ok_change = info.get("changes") in (None, ModificationLevel.NONE.name, ModificationLevel.LTA_UPDATES.name, ModificationLevel.FORM_FILLING.name)
            if not (info["intact"] and info["valid"]):
                problems.append(f"{name}: signature not intact or not valid")
            elif not ok_change:
                problems.append(f"{name}: the document was changed after this signature beyond filling in the form ({info.get('changes')})")
        cert = found.get("platform_certification")
        if not cert:
            problems.append("the platform's certification is missing")
        elif cert.get("certificate_sha256") != cert_sha256:
            problems.append("the certification is not this platform's")
        for f in SIG_FIELDS:
            if f not in found:
                problems.append(f"{f} is not signed")
        return {"ok": not problems, "problems": problems, "signatures": sigs,
                "certification": {k: cert.get(k) for k in ("signer", "intact", "valid", "changes")} if cert else None}


def now_iso() -> str:                                                  # for tools
    return ms_to_iso(int(time.time() * 1000))
