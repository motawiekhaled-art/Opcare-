"""Insights and forecasts in the platform (roadmap 6.1): the models of core.py run on the live history every hour.

Settings (GET/PUT /api/analytics/settings; the backtest's site config is the same "site"):

    {"enabled": true, "interval_min": 60, "history_weeks": 10,
     "site": {...see runner.py...},
     "models": {"pattern": "stat", "water": "stat", "energy": "stat"}    chosen by the backtest (POST /api/analytics/backtest)
     "cfg": {"pattern": {"k": 4.5}, "water": {...}, "limits": {...}},    overrides of the defaults in core.py
     "promote": [{"use_case": "water", "kind": "leak", "min_score": 1, "priority": "medium"}, ...]}

An insight is one episode of one model on one target (a tag, a villa, an area, the network): open while the episode
goes on, then ended. People confirm or dismiss it (with a note): dismissing makes that target's model 25 % less
sensitive (at most 3 times, kept in "adjust"); the confirmed share is the live precision. An insight matching a
"promote" rule also raises an alarm (rule analytics.<use case>.<kind>, the alarm's own priority and notifications),
which clears when the insight ends.

A forecast is tomorrow's hourly demand of each energy target, made just after local midnight (and whenever asked):
24 values, the day's energy and its peak; yesterday's forecast is scored against what came (the error is kept).
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time

import numpy as np

from ..services import ApiError
from ..store import ms_to_iso, now_ms
from . import core, runner

log = logging.getLogger("daq_platform.analytics")
DEFAULTS = {"enabled": True, "interval_min": 60, "history_weeks": 10, "site": {}, "models": {"pattern": "stat", "water": "stat", "energy": "stat"},
            "cfg": {}, "promote": [], "adjust": {}}
GRACE = {"leak": 24 * core.H}
PRIORITIES = ("critical", "high", "medium", "low")
KINDS = {"pattern": ("out_of_pattern", "stuck", "drift", "area_change"), "water": ("leak", "network_loss"),
         "limits": ("tank_low_soon", "bearing_limit_soon", "bin_full_soon")}
NAMES = {"out_of_pattern": "Out of its usual pattern", "stuck": "Reading stuck", "drift": "Drifting", "area_change": "Area changed its pattern",
         "leak": "Water leak", "network_loss": "Network losses", "tank_low_soon": "Tank will run low", "bearing_limit_soon": "Bearing will overheat",
         "bin_full_soon": "Bin will be full"}


def insight_id(use_case: str, kind: str, target: str, start_ms: int) -> str:
    return hashlib.sha1(f"{use_case}|{kind}|{target}|{start_ms}".encode(), usedforsecurity=False).hexdigest()[:12]


class AnalyticsService:
    def __init__(self, store, platform=None, clock=now_ms):
        self.store, self.platform, self.clock = store, platform, clock
        self.settings = dict(DEFAULTS)
        self.insights: dict[str, dict] = {}
        self.forecasts: dict[str, dict] = {}
        self.last_run: dict = {}
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ lifecycle
    async def load(self) -> None:
        self.settings = {**DEFAULTS, **(await self.store.run(self.store.get_setting, "analytics") or {})}
        self.insights = {d["id"]: d for d in await self.store.run(self.store.analytics_docs, "insight")}
        self.forecasts = {d["target"]: d for d in await self.store.run(self.store.analytics_docs, "forecast")}
        self._register_rules()

    def _register_rules(self) -> None:
        alarms = getattr(self.platform, "alarms", None)
        if not alarms:
            return
        for p in self.settings.get("promote", []):
            rid = f"analytics.{p['use_case']}.{p.get('kind') or 'any'}"
            alarms.register_external({"rule_id": rid, "name": f"Insight: {NAMES.get(p.get('kind'), p['use_case'])}", "priority": p["priority"]})

    def start(self) -> None:
        if not self._task:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        await asyncio.sleep(30)
        while True:
            try:
                if self.settings.get("enabled") and self.settings.get("site"):
                    await self.run("schedule")
            except Exception as exc:                                   # noqa: BLE001 - keep running
                log.warning("analytics run failed: %s", exc)
            await asyncio.sleep(max(5, float(self.settings.get("interval_min", 60))) * 60)

    # ------------------------------------------------------------------ settings
    async def save_settings(self, body: dict, user: str) -> dict:
        if not isinstance(body, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        s = {**self.settings}
        for k in ("enabled",):
            if k in body:
                s[k] = bool(body[k])
        for k, lo, hi in (("interval_min", 5, 1440), ("history_weeks", 4, 52)):
            if k in body:
                v = body[k]
                if not isinstance(v, (int, float)) or not lo <= v <= hi:
                    raise ApiError(400, "BAD_REQUEST", f"{k}: {lo} to {hi}")
                s[k] = v
        if "site" in body:
            if not isinstance(body["site"], dict) or set(body["site"]) - {"pattern", "water", "energy", "limits"}:
                raise ApiError(400, "BAD_REQUEST", "site: {pattern, water, energy, limits}")
            s["site"] = body["site"]
        if "models" in body:
            m = body["models"]
            if not isinstance(m, dict) or any(v not in ("stat", "ml", "naive") for v in m.values()):
                raise ApiError(400, "BAD_REQUEST", "models: {use case: stat | ml | naive}")
            if any(v == "ml" for v in m.values()) and not core.ml_available():
                raise ApiError(409, "ML_MISSING", "scikit-learn is not installed on this computer")
            s["models"] = {**s["models"], **m}
        if "cfg" in body:
            if not isinstance(body["cfg"], dict):
                raise ApiError(400, "BAD_REQUEST", "cfg: {use case: {setting: number}}")
            s["cfg"] = {uc: {k: float(v) for k, v in (c or {}).items() if isinstance(v, (int, float))} for uc, c in body["cfg"].items()
                        if uc in ("pattern", "water", "limits")}
        if "promote" in body:
            out = []
            for p in body["promote"] or []:
                if not isinstance(p, dict) or p.get("use_case") not in KINDS or p.get("priority") not in PRIORITIES or \
                        (p.get("kind") and p["kind"] not in KINDS[p["use_case"]]):
                    raise ApiError(400, "BAD_REQUEST", "promote: [{use_case, kind?, min_score?, priority}]")
                out.append({"use_case": p["use_case"], "kind": p.get("kind"), "min_score": float(p.get("min_score") or 0), "priority": p["priority"]})
            s["promote"] = out
        self.settings = s
        await self.store.run(self.store.set_setting, "analytics", s, user)
        await self.store.run(self.store.audit, user, "analytics.settings", "analytics", ", ".join(sorted(body))[:200])
        self._register_rules()
        if self.platform and getattr(self.platform, "alarms", None):
            await self.platform.alarms.rebuild()
        return self.view_settings()

    def view_settings(self) -> dict:
        return {**self.settings, "ml_available": core.ml_available(), "last_run": self.last_run}

    # ------------------------------------------------------------------ runs
    async def run(self, trigger: str = "manual") -> dict:
        if getattr(self.platform, "licensing", None):          # roadmap 7.2: an add-on of the licence
            self.platform.licensing.require("analytics")
        async with self._lock:
            t = time.perf_counter()
            now = self.clock()
            s = self.settings
            if not s.get("site"):
                raise ApiError(409, "NOT_CONFIGURED", "no site configuration: which tags each use case watches (PUT /api/analytics/settings)")
            hour = now - now % core.H
            t0 = hour - int(s.get("history_weeks", 10)) * 7 * 24 * core.H
            d = await self.store.run(lambda: runner.Data(self.store, s["site"], t0, hour + core.H, self.store.tz))
            cfg = s.get("cfg", {})
            adjust = s.get("adjust", {})
            eps = await asyncio.to_thread(self._detect, d, cfg, adjust)
            # still going on in the last complete hour (a leak is seen at night: it stays open through the day)
            live = [e for e in eps if e.end >= hour - GRACE.get(e.kind, 0)]
            changed = await self._upsert(live, eps, hour)
            fc = await self._forecast(d, hour) if trigger != "insights" else 0
            self.last_run = {"at": ms_to_iso(now), "trigger": trigger, "seconds": round(time.perf_counter() - t, 1), "hours": len(d.times),
                             "tags": {"pattern": len(d.pattern), "villas": len(d.villas), "tanks": len(d.tanks), "bearings": len(d.bearings),
                                      "bins": len(d.bins)}, "episodes_now": len(live), "insights_changed": changed, "forecasts": fc}
            return self.last_run

    def _detect(self, d, cfg, adjust) -> list:
        m = self.settings.get("models", {})
        eps = []
        if d.pattern:
            eps += runner.run_pattern(d, m.get("pattern", "stat") if core.ml_available() else "stat", cfg.get("pattern"), adjust)
        eps += runner.run_water(d, "stat", cfg.get("water"), adjust)
        eps += runner.run_limits(d, cfg.get("limits"))
        return eps

    async def _upsert(self, live: list, all_eps: list, hour: int) -> int:
        changed = 0
        open_by = {(i["use_case"], i["kind"], i["target"]): i for i in self.insights.values() if i["state"] == "open"}
        seen = set()
        for e in live:
            key = (e.use_case, e.kind, e.target)
            seen.add(key)
            cur = open_by.get(key)
            if cur is None:
                cur = {"id": insight_id(e.use_case, e.kind, e.target, e.start), "use_case": e.use_case, "kind": e.kind, "name": NAMES.get(e.kind, e.kind),
                       "target": e.target, "first": ms_to_iso(e.start), "first_ms": e.start, "state": "open", "verdict": None, "notes": [], "model": e.model}
                self.insights[cur["id"]] = cur
                await self._promote(cur, e, True)
            cur.update(last=ms_to_iso(e.end), last_ms=e.end, score=round(float(e.score), 2), why=e.why, members=(e.extra or {}).get("members"),
                       extra={k: v for k, v in (e.extra or {}).items() if k != "members"} or None)
            await self.store.run(self.store.save_analytics_doc, "insight", cur["id"], cur, "analytics")
            changed += 1
        for key, cur in open_by.items():
            if key not in seen:
                cur["state"], cur["ended"] = "ended", ms_to_iso(hour)
                await self._promote(cur, None, False)
                await self.store.run(self.store.save_analytics_doc, "insight", cur["id"], cur, "analytics")
                changed += 1
        if changed and self.platform:
            self.platform.hub.publish({"type": "insights", "open": sum(i["state"] == "open" for i in self.insights.values())})
        return changed

    async def _promote(self, ins: dict, e, active: bool) -> None:
        alarms = getattr(self.platform, "alarms", None)
        if not alarms:
            return
        for p in self.settings.get("promote", []):
            if p["use_case"] != ins["use_case"] or (p.get("kind") and p["kind"] != ins["kind"]):
                continue
            if active and e is not None and e.score < p.get("min_score", 0):
                continue
            rid = f"analytics.{p['use_case']}.{p.get('kind') or 'any'}"
            if rid not in alarms.external:
                self._register_rules()
            msg = f"{ins['name']}: {ins['target'].split('.', 1)[-1]} — {e.why}" if e is not None else None
            await alarms.raise_external(rid, ins["target"], None, active, msg[:300] if msg else None)
            ins["alarm"] = rid if active else ins.get("alarm")

    async def _forecast(self, d, hour: int) -> int:
        e = (self.settings.get("site") or {}).get("energy") or {}
        if not e.get("targets"):
            return 0
        model = (self.settings.get("models") or {}).get("energy", "stat")
        if model == "ml" and not core.ml_available():
            model = "stat"
        # tomorrow from local midnight: extend the series by a day of empty hours
        ext_times = np.arange(d.times[0], hour + 49 * core.H, core.H, dtype=np.int64)
        hod, how, off = core.local_clock(ext_times, d.tz)
        start = next(i for i in range(len(ext_times)) if ext_times[i] > hour and hod[i] == 0)
        temp = d.x(e["temperature"]) if e.get("temperature") else np.zeros(len(d.times))
        temp = np.concatenate([temp, np.full(len(ext_times) - len(temp), np.nan)])
        n = 0
        for target in e["targets"]:
            y = np.concatenate([d.x(target), np.full(len(ext_times) - len(d.times), np.nan)])
            if model == "naive":
                f = core.forecast_naive(y, start, 24)
            elif model == "ml":
                f = core.GBForecaster().forecast(y, temp, how, hod, start, 24)
            else:
                f = core.forecast_stat(y, temp, how, hod, start, 24)
            prev = self.forecasts.get(target)
            score = None
            if prev and prev.get("hours"):                        # how yesterday's forecast did
                got = {int(t): v for t, v in zip(d.times, d.x(target))}
                pairs = [(h["kw"], got.get(h["ts_ms"])) for h in prev["hours"] if got.get(h["ts_ms"]) is not None and not np.isnan(got.get(h["ts_ms"]))]
                if len(pairs) >= 20:
                    fsum, asum = sum(p[0] for p in pairs if p[0] is not None), sum(p[1] for p in pairs)
                    score = {"day": prev["day"], "error_pct": round(100 * abs(fsum - asum) / abs(asum), 2) if asum else None, "hours": len(pairs)}
            doc = {"target": target, "model": model, "made": ms_to_iso(self.clock()), "day": self._local_day(int(ext_times[start])),
                   "hours": [{"ts": ms_to_iso(int(ext_times[start + k])), "ts_ms": int(ext_times[start + k]), "kw": core.r(f[k], 2)} for k in range(24)],
                   "energy_kwh": core.r(float(np.nansum(f)), 1), "peak_kw": core.r(float(np.nanmax(f)), 2) if np.any(~np.isnan(f)) else None,
                   "peak_at": ms_to_iso(int(ext_times[start + int(np.nanargmax(f))])) if np.any(~np.isnan(f)) else None,
                   "previous": score or (prev or {}).get("previous")}
            self.forecasts[target] = doc
            await self.store.run(self.store.save_analytics_doc, "forecast", target, doc, "analytics")
            n += 1
        return n

    def _local_day(self, ms: int) -> str:
        from datetime import datetime, timezone
        return datetime.fromtimestamp(ms / 1000, self.store.tz or timezone.utc).date().isoformat()

    # ------------------------------------------------------------------ people
    def list(self, state: str | None = None, use_case: str | None = None) -> dict:
        items = sorted(self.insights.values(), key=lambda i: i.get("last_ms", 0), reverse=True)
        if state and state != "all":
            items = [i for i in items if i["state"] == state or (state == "open" and i["state"] == "open")]
        if use_case:
            items = [i for i in items if i["use_case"] == use_case]
        judged = [i for i in self.insights.values() if i.get("verdict") in ("confirmed", "dismissed")]
        conf = sum(i["verdict"] == "confirmed" for i in judged)
        return {"insights": items[:500], "open": sum(i["state"] == "open" for i in self.insights.values()),
                "judged": len(judged), "confirmed": conf, "live_precision": round(conf / len(judged), 3) if judged else None,
                "last_run": self.last_run}

    def get(self, iid: str) -> dict:
        i = self.insights.get(iid)
        if not i:
            raise ApiError(404, "NOT_FOUND", f"no insight {iid}")
        return i

    async def series(self, iid: str) -> dict:
        """The insight's signal around it (hourly, 3 days before to 1 day after), for its picture."""
        i = self.get(iid)
        tags = i.get("members") or [i["target"]]
        tags = [t for t in tags if t.count(".") >= 2][:4]
        if not tags:
            return {"tags": [], "times": [], "values": []}
        f = i["first_ms"] - 3 * 24 * core.H
        to = min(self.clock(), i.get("last_ms", i["first_ms"]) + 24 * core.H)
        rows = await self.store.run(self.store.rollups, "rollup_1h", tags, f, to)
        times, m = core.hourly_matrix(rows, tags, f, to)
        return {"tags": tags, "times": [int(t) for t in times], "values": [[core.r(v, 4) for v in row] for row in m],
                "from_ms": i["first_ms"], "to_ms": i.get("last_ms")}

    async def feedback(self, iid: str, body: dict, user: str) -> dict:
        i = self.get(iid)
        if not isinstance(body, dict) or body.get("verdict") not in ("confirmed", "dismissed"):
            raise ApiError(400, "BAD_REQUEST", "verdict: confirmed or dismissed, with an optional note")
        note = str(body.get("note") or "").strip()[:500]
        if body["verdict"] == "dismissed" and len(note) < 3:
            raise ApiError(400, "BAD_REQUEST", "say why it is dismissed (3 characters or more): it makes the model less sensitive there")
        was = i.get("verdict")
        i["verdict"] = body["verdict"]
        i["notes"].append({"by": user, "at": ms_to_iso(self.clock()), "verdict": body["verdict"], "note": note})
        if body["verdict"] == "dismissed" and was != "dismissed":
            key = i["target"].split(".")[-2] if i["use_case"] == "water" and i["kind"] == "leak" else i["target"]
            adj = self.settings.setdefault("adjust", {})
            adj[key] = round(min(3.0, adj.get(key, 1.0) * 1.25), 3)
            await self.store.run(self.store.set_setting, "analytics", self.settings, user)
        await self.store.run(self.store.save_analytics_doc, "insight", iid, i, user)
        await self.store.run(self.store.audit, user, f"insight.{body['verdict']}", iid, f"{i['kind']} {i['target']}: {note}"[:300])
        return i

    # ------------------------------------------------------------------ backtest
    async def save_backtest(self, res: dict, user: str, apply: bool = True) -> dict:
        if not isinstance(res, dict) or "use_cases" not in res:
            raise ApiError(400, "BAD_REQUEST", "a backtest result (pilots/gated-community/analytics_backtest.py writes one)")
        slim = {k: res.get(k) for k in ("period", "targets", "passed", "verdict", "history", "ml_available")}
        slim["use_cases"] = {uc: {"chosen": v.get("chosen"),
                                  "candidates": {m: {k: c.get(k) for k in ("precision", "recall", "found", "events", "alerts", "mape_day", "by_kind", "seconds")}
                                                 for m, c in (v.get("candidates") or {}).items()}} for uc, v in res["use_cases"].items()}
        slim["saved"], slim["saved_by"] = ms_to_iso(self.clock()), user
        await self.store.run(self.store.save_analytics_doc, "backtest", "latest", slim, user)
        if apply:
            models = {uc: v["chosen"] for uc, v in slim["use_cases"].items() if uc in ("pattern", "water", "energy") and v.get("chosen")}
            if any(m == "ml" for m in models.values()) and not core.ml_available():
                models = {k: ("stat" if v == "ml" else v) for k, v in models.items()}
            self.settings["models"] = {**self.settings.get("models", {}), **models}
            if res.get("site") and not self.settings.get("site"):
                self.settings["site"] = res["site"]
            await self.store.run(self.store.set_setting, "analytics", self.settings, user)
        await self.store.run(self.store.audit, user, "analytics.backtest", "analytics", f"passed={slim.get('passed')}")
        return slim

    async def backtest(self) -> dict | None:
        docs = await self.store.run(self.store.analytics_docs, "backtest")
        return docs[0] if docs else None
