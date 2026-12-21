"""The maintenance scorecard, and Gate 4: a pilot plant runs its maintenance from the platform for a month.

The scorecard covers a period, for the whole site or the assets under one asset.

Planned maintenance (the work orders that maintenance plans opened, step 4.1):
- Each has a due time: its opening plus the plan's due_days. The defaults are critical 1, high 3, medium 7, low 14.
- A work order due in the period is on time when done by then. It is late when done after. It is overdue while still
  open past its due time. A cancelled one is missed.
- PM compliance = on time / due.

Every job has a work order, opened and closed in the platform:
- A breakdown on a line is a stop coded with a breakdown reason (step 4.2) that is not a minor stop. It is covered by a
  work order opened from the stop, or by one on the line's equipment opened between 15 minutes before the stop and an
  hour after it ended.
- Work orders opened in the period count as closed in the platform when they are done, with what was done and who
  closed it. A work order still open and not yet past its due time is not counted against this.

MTTR / MTBF and downtime from breakdowns:
- For each line: MTTR = the breakdowns' mean duration; MTBF = run time / number of breakdowns; plus the breakdown
  downtime.
- For each asset, from corrective work orders (those no plan opened): MTTR = mean time from opening to done; MTBF =
  the period's hours / number of work orders.

Gate 4 is passed for a period of at least 28 days when:
- PM compliance is at least the target (90 %);
- every breakdown has its work order;
- at least 95 % of the work orders are closed in the platform;
- MTTR / MTBF have been worked out;
- a monthly report with this scorecard has been accepted by the maintenance manager (the acceptance of Gate 3).
"""
from __future__ import annotations

from datetime import datetime, timedelta

from .maintenance import DUE_DAYS
from .services import ApiError
from .store import iso_to_ms, ms_to_iso

HOUR, DAY, MIN = 3_600_000, 86_400_000, 60_000
TARGETS = {"pm_compliance": 0.90, "breakdown_coverage": 1.0, "closed_in_platform": 0.95, "min_days": 28}


def _r(v, n=4):
    return None if v is None else round(v, n)


class MaintenanceScorecard:
    def __init__(self, store, platform):
        self.store, self.platform = store, platform

    @property
    def clock(self):
        return self.platform.maintenance.clock

    def _scope(self, names: dict, root: str | None):
        if not root:
            return lambda a: True
        if root not in names:
            raise ApiError(404, "NOT_FOUND", f"no asset {root}")
        rep = self.platform.reports

        def inside(a):
            return bool(a) and (a == root or rep._under(names, a, root))
        return inside

    @staticmethod
    def due_ms(w: dict) -> int:
        m = w.get("maintenance") or {}
        if m.get("due"):
            return iso_to_ms(m["due"])
        return w["created_ms"] + int(m.get("due_days") or DUE_DAYS.get(w.get("priority"), 7)) * DAY

    @staticmethod
    def closer(w: dict) -> str | None:
        return next((x["by"] for x in reversed(w.get("log") or []) if x.get("kind") == "state" and x.get("text") == "done"), None)

    async def card(self, f: int, t: int, asset: str | None = None) -> dict:
        if t <= f:
            raise ApiError(400, "BAD_REQUEST", "the period ends before it starts")
        now = self.clock()
        end = min(t, now)
        names = await self.store.run(self.store.asset_names)
        inside = self._scope(names, asset)
        nm = lambda a: names.get(a or "", (a or "", None, None))                           # noqa: E731
        wos = [w for w in await self.store.run(lambda: self.store.work_orders(from_ms=f - 60 * DAY, to_ms=max(t, now + 1), limit=20000)) if inside(w.get("asset_id"))]

        # ------------------------------------------------ planned maintenance
        pm_rows, counts = [], {"on_time": 0, "late": 0, "overdue": 0, "missed": 0}
        for w in wos:
            if not w.get("maintenance"):
                continue
            due = self.due_ms(w)
            if not f <= due < t:
                continue
            done_at = w.get("closed_ms") if w["state"] == "done" else None
            if done_at and done_at <= due:
                st = "on_time"
            elif done_at:
                st = "late"
            elif w["state"] == "cancelled":
                st = "missed"
            elif due < end:
                st = "overdue"
            else:
                continue                                         # due later than now: not yet decided
            counts[st] += 1
            m = w["maintenance"]
            n = nm(w.get("asset_id"))
            pm_rows.append({"wo_id": w["wo_id"], "plan_id": m.get("plan_id"), "title": w.get("title"), "title_ar": m.get("title_ar"), "asset_id": w.get("asset_id"),
                            "asset_name": n[0], "asset_name_ar": n[2], "opened": w["created"], "due": ms_to_iso(due), "done": ms_to_iso(done_at) if done_at else None,
                            "status": st, "days_late": _r((done_at - due) / DAY, 1) if st == "late" else _r((end - due) / DAY, 1) if st == "overdue" else None,
                            "by": self.closer(w)})
        n_due = sum(counts.values())
        pm = {"due": n_due, **counts, "compliance": _r(counts["on_time"] / n_due) if n_due else None,
              "rows": sorted(pm_rows, key=lambda r: (r["status"] == "on_time", r["due"]))}

        # ------------------------------------------------ breakdowns on the lines
        prod = self.platform.production
        reasons = prod.reasons()

        def is_breakdown(code):
            r = reasons.get(code) or {}
            return code.startswith("breakdown") or r.get("parent") == "breakdown"
        lines, breakdowns = [], []
        for ln in prod.lines.values():
            if asset and not inside(ln.get("asset_id")):
                continue
            o = await prod.oee(ln["line_id"], datetime.fromtimestamp(f / 1000, prod.tz).date(), datetime.fromtimestamp((t - 1) / 1000, prod.tz).date() + timedelta(days=1))
            run_s = sum(s["run_s"] for s in o["shifts"] if not s.get("future") and not s.get("no_data") and f <= s["from_ms"] < t)
            mine = []
            for s in o["shifts"]:
                if s.get("future") or s.get("no_data") or not f <= s["from_ms"] < t:
                    continue
                for x in await prod.stops(ln, s["from_ms"], min(s["to_ms"], now)):
                    if x["micro"] or not is_breakdown(x["code"]):
                        continue
                    b = x["start_ms"] + int(x["seconds"] * 1000)
                    under = lambda a: bool(a) and (a == ln.get("asset_id") or (ln.get("asset_id") and self.platform.reports._under(names, a, ln["asset_id"])))   # noqa: E731
                    cover = next((w for w in wos if (w.get("link") or {}).get("kind") == "stop" and w["link"].get("line_id") == ln["line_id"]
                                  and w["link"].get("start_ms") == x["start_ms"]), None) or \
                        next((w for w in wos if not w.get("maintenance") and under(w.get("asset_id")) and x["start_ms"] - 15 * MIN <= w["created_ms"] <= b + HOUR), None)
                    mine.append({**x, "line_id": ln["line_id"], "line": ln["name"], "line_ar": ln.get("name_ar"), "work_order": cover["wo_id"] if cover else None,
                                 "wo_state": cover["state"] if cover else None})
            n = len(mine)
            down = sum(x["seconds"] for x in mine)
            lines.append({"line_id": ln["line_id"], "name": ln["name"], "name_ar": ln.get("name_ar"), "breakdowns": n, "downtime_min": _r(down / 60, 1),
                          "run_h": _r(run_s / 3600, 2), "mttr_min": _r(down / 60 / n, 1) if n else None, "mtbf_h": _r(run_s / 3600 / n, 2) if n else None,
                          "oee": o["total"]["oee"] if o.get("total") else None})
            breakdowns += mine
        covered = sum(1 for x in breakdowns if x["work_order"])

        # ------------------------------------------------ corrective work orders on assets
        hours = (t - f) / HOUR
        corr = [w for w in wos if not w.get("maintenance") and not w.get("prediction") and f <= w["created_ms"] < t and w["state"] != "cancelled"]
        by_asset: dict[str, dict] = {}
        for w in corr:
            a = w.get("asset_id") or ""
            d = by_asset.setdefault(a, {"asset_id": a or None, "name": nm(a)[0] or "(no asset)", "name_ar": nm(a)[2], "work_orders": 0, "repair_h": []})
            d["work_orders"] += 1
            if w["state"] == "done" and w.get("closed_ms"):
                d["repair_h"].append((w["closed_ms"] - w["created_ms"]) / HOUR)
        assets = [{"asset_id": d["asset_id"], "name": d["name"], "name_ar": d["name_ar"], "work_orders": d["work_orders"],
                   "mttr_h": _r(sum(d["repair_h"]) / len(d["repair_h"]), 2) if d["repair_h"] else None, "mtbf_h": _r(hours / d["work_orders"], 1)}
                  for d in by_asset.values()]
        assets.sort(key=lambda x: -x["work_orders"])
        rep_h = [h for d in by_asset.values() for h in d["repair_h"]]

        # ------------------------------------------------ work orders opened in the period, closed in the platform
        # (a request of the predictive model still waiting for the planner, step 6.2, is not a work order yet)
        opened = [w for w in wos if f <= w["created_ms"] < t and w["state"] != "requested"]
        done = [w for w in opened if w["state"] == "done" and (w.get("result") or "").strip() and self.closer(w)]
        waiting = [w for w in opened if w["state"] in ("open", "in_progress") and self.due_ms(w) >= now]
        cancelled = [w for w in opened if w["state"] == "cancelled"]
        counted = len(opened) - len(waiting) - len(cancelled)
        wo = {"opened": len(opened), "done": len(done), "open_not_due": len(waiting), "cancelled": len(cancelled),
              "open_overdue": sum(1 for w in opened if w["state"] in ("open", "in_progress") and self.due_ms(w) < now),
              "closed_in_platform": _r(len(done) / counted) if counted else None, "preventive": sum(1 for w in opened if w.get("maintenance")),
              "corrective": sum(1 for w in opened if not w.get("maintenance") and not w.get("prediction")),
              "predictive": sum(1 for w in opened if w.get("prediction"))}
        bd_total = sum(x["seconds"] for x in breakdowns)
        rel = {"breakdowns": len(breakdowns), "covered": covered, "coverage": _r(covered / len(breakdowns)) if breakdowns else None,
               "downtime_min": _r(bd_total / 60, 1), "mttr_min": _r(bd_total / 60 / len(breakdowns), 1) if breakdowns else None,
               "mtbf_h": _r(sum(x["run_h"] or 0 for x in lines) / len(breakdowns), 2) if breakdowns else None,
               "wo_mttr_h": _r(sum(rep_h) / len(rep_h), 2) if rep_h else None, "lines": lines, "assets": assets[:30],
               "missing": [{k: x[k] for k in ("line_id", "line", "line_ar", "start", "end", "seconds", "code", "reason", "reason_ar")} for x in breakdowns if not x["work_order"]][:50]}
        return {"from": ms_to_iso(f), "to": ms_to_iso(t), "asset": asset, "asset_name": nm(asset)[0] if asset else None, "asset_name_ar": nm(asset)[2] if asset else None,
                "days": _r((t - f) / DAY, 2), "pm": pm, "work_orders": wo, "reliability": rel}

    async def gate(self, f: int, t: int, asset: str | None = None) -> dict:
        """Gate 4 for one period: the scorecard's checks, and the monthly maintenance report accepted."""
        c = await self.card(f, t, asset)
        T = {**TARGETS, **((await self.store.run(self.store.get_setting, "gate4")) or {})}
        pm, wo, rel = c["pm"], c["work_orders"], c["reliability"]
        acc = self.accepted(f, t, asset)
        checks = [
            {"check": "period", "value": c["days"], "target": T["min_days"], "passed": c["days"] >= T["min_days"]},
            {"check": "pm_compliance", "value": pm["compliance"], "target": T["pm_compliance"], "passed": pm["compliance"] is not None and pm["compliance"] >= T["pm_compliance"],
             "detail": {"due": pm["due"], "on_time": pm["on_time"], "late": pm["late"], "overdue": pm["overdue"], "missed": pm["missed"]}},
            {"check": "breakdown_coverage", "value": rel["coverage"], "target": T["breakdown_coverage"],
             "passed": rel["coverage"] is None or rel["coverage"] >= T["breakdown_coverage"], "detail": {"breakdowns": rel["breakdowns"], "covered": rel["covered"]}},
            {"check": "closed_in_platform", "value": wo["closed_in_platform"], "target": T["closed_in_platform"],
             "passed": wo["closed_in_platform"] is not None and wo["closed_in_platform"] >= T["closed_in_platform"],
             "detail": {"opened": wo["opened"], "done": wo["done"], "open_overdue": wo["open_overdue"], "open_not_due": wo["open_not_due"]}},
            {"check": "mttr_mtbf", "value": rel["mttr_min"] if rel["mttr_min"] is not None else rel["wo_mttr_h"], "target": None,
             "passed": rel["mttr_min"] is not None or rel["wo_mttr_h"] is not None,
             "detail": {"mttr_min": rel["mttr_min"], "mtbf_h": rel["mtbf_h"], "downtime_min": rel["downtime_min"], "wo_mttr_h": rel["wo_mttr_h"]}},
            {"check": "report_accepted", "value": acc["by"] if acc else None, "target": None, "passed": bool(acc), "detail": acc},
        ]
        return {**c, "checks": checks, "passed": all(x["passed"] for x in checks), "targets": T}

    def accepted(self, f: int, t: int, asset: str | None) -> dict | None:
        """The first accepted monthly report with a maintenance section whose period covers [f, t) (within a day)."""
        acc = getattr(self.platform, "acceptance", None)
        if not acc:
            return None
        for r in sorted(acc.requests.values(), key=lambda r: r["created_ms"]):
            if r.get("status") != "accepted" or "maintenance" not in (r.get("sections") or []) or not r.get("from") or not r.get("to"):
                continue
            rf, rt = iso_to_ms(r["from"]), iso_to_ms(r["to"])
            if rf <= f + DAY and rt >= t - DAY:
                who = [p for p in r["people"].values() if p["status"] == "accepted"]
                return {"run_id": r["run_id"], "report": r.get("name") or r.get("report_id"), "period": r.get("period"), "by": ", ".join(p["name"] for p in who),
                        "at": max(p["at"] for p in who) if who else None}
        return None
