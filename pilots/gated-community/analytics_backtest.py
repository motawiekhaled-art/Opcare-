"""The 6.1 backtest on the twin: months of compound history with faults written down beforehand (faults.py), the
anomaly and forecasting models run over it hour by hour as they would have run live, and their alerts scored
against the truth. Targets agreed for 6.1: precision >= 80 %, recall >= 80 %, day-ahead energy error (MAPE) <= 10 %.

    python pilots/gated-community/analytics_backtest.py              # 182 days (about 4 minutes)
    python pilots/gated-community/analytics_backtest.py --days 365 --db /tmp/gc-backtest.db

Writes pilots/gated-community/out/analytics/backtest.json and backtest.md. The platform keeps the result too
(Insights › Backtest), where it also decides which model each use case runs live.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import sys
import tempfile
import os
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import twin as T  # noqa: E402,F401  (paths)
import community as C  # noqa: E402
from backfill import backfill  # noqa: E402
from faults import FaultPlan, spreads  # noqa: E402
from model import Model  # noqa: E402

from daq_platform.analytics import runner  # noqa: E402
from daq_platform.store import Store  # noqa: E402

TARGETS = {"precision": 0.80, "recall": 0.80, "mape": 0.10}
WARMUP_DAYS = 42


def site_config() -> dict:
    """Which tags each 6.1 use case watches on the compound (the pilot's analytics settings)."""
    s = C.SITE
    return {"pattern": {"include": [f"{s}.*"], "exclude": [f"{s}.zone-*", f"{s}.waste.*", f"{s}.lighting.*", f"{s}.gate-*", f"{s}.perimeter.*",
                                                           f"{s}.ps1.tank-*", f"{s}.ps1.p*.bearing-temp", f"{s}.ev.*"]},
            "water": {"villa_registers": f"{s}.zone-*.water-m3", "outflow": f"{s}.ps1.outflow", "subtract": [f"{s}.irrigation.main-meter.flow"]},
            "energy": {"targets": [f"{s}.mv.intake.p-total", f"{s}.ss1.t1-meter.p-total", f"{s}.ss2.t2-meter.p-total"],
                       "temperature": f"{s}.clubhouse.weather.outdoor-temp"},
            "limits": {"tanks": [f"{s}.ps1.tank-1.level", f"{s}.ps1.tank-2.level"],
                       "bearings": [{"tag": f"{s}.ps1.p{i}.bearing-temp", "running": f"{s}.ps1.p{i}.running"} for i in (1, 2, 3)],
                       "outdoor": f"{s}.clubhouse.weather.outdoor-temp", "bins": f"{s}.waste.bin-*.fill"}}


# The simulated history ends at a fixed hour, so a backtest or gate gives the same result whatever day it runs: the
# season, the hour of day and where the faults fall all depend on the dates. 2026-12-22 09:00 UTC is the window Gate 6
# was signed off on (51 % less water, 10 of 11 new leaks found within 48 h). Other windows with the same seed gave 38-51 %
# (docs/analytics/gate6-measured-benefit.md, "How robust"). OPCARE_BACKTEST_UNTIL=now gives a window ending now; an ISO
# time (2027-03-01T00:00) moves the anchor.
HISTORY_END = "2026-12-22T09:00"


def history_end() -> float:
    import datetime as _dt
    v = os.environ.get("OPCARE_BACKTEST_UNTIL", HISTORY_END)
    if v == "now":
        return time.time() - time.time() % 3600
    return _dt.datetime.fromisoformat(v).replace(tzinfo=_dt.timezone.utc).timestamp()


async def make_history(db: str, days: int, seed: int = 61, log=print) -> tuple[Store, FaultPlan, float, float]:
    until = history_end()
    start = until - days * 86400
    model = Model(now=start)
    plan = FaultPlan(start, until, seed=seed, community=model.c, scales=spreads(start))
    store = Store(db, tz=C.TZ)
    for cfg in T.Twin.points_only(model=model).sources():
        await store.run(store.save_source, {**cfg, "revision": 1}, "backtest")
    t = time.perf_counter()
    res = await backfill(store, model, until=until, before_step=plan.before_step, alter=plan.alter)
    log(f"history: {days} days, {res['values']:,} values in {time.perf_counter() - t:.0f} s; faults: {len(plan.sensor)} sensor, "
        f"{sum(p['kind'] == 'leak' for p in plan.process)} leaks (+{len(plan.hidden)} hidden), {sum(p['kind'] == 'network_loss' for p in plan.process)} bursts, "
        f"{sum(p['kind'] == 'supply_cut' for p in plan.process)} supply cuts, {len(plan.wear)} wearing bearings")
    return store, plan, start, until


async def run(days: int = 182, db: str | None = None, out: pathlib.Path | None = None, log=print, seed: int = 61) -> dict:
    """seed 61 is the plan the thresholds were tuned on; any other seed is a held-out check."""
    db = db or f"sqlite:///{pathlib.Path(tempfile.mkdtemp(prefix='gc-6.1-')) / 'history.db'}"
    store, plan, start, until = await make_history(db, days, seed=seed, log=log)
    try:
        t0, t1 = int(start * 1000), int(until * 1000)
        d = await store.run(lambda: runner.Data(store, site_config(), t0, t1, store.tz))
        log(f"models over {len(d.times)} hours: {len(d.pattern)} pattern tags, {len(d.villas)} villa meters, {len(d.tanks)} tanks, "
            f"{len(d.bearings)} bearings, {len(d.bins)} bins, {len((site_config()['energy'])['targets'])} energy meters")
        res = runner.backtest(d, plan.labels(), plan.windows(), TARGETS, t0 + WARMUP_DAYS * 86400_000, log=log)
        res["labels"] = [x for x in plan.labels() if x["use_case"] == "water"]          # the leaks, for the Gate 6 A/B
        res["history"] = {"days": days, "seed": seed, "held_out": seed != 61, "faults": {"sensor": len(plan.sensor), "process": len(plan.process), "hidden_leaks": len(plan.hidden),
                                                               "wear": len(plan.wear)}}
        res["site"] = site_config()
        if out:
            out.mkdir(parents=True, exist_ok=True)
            (out / "backtest.json").write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
            (out / "backtest.md").write_text(markdown(res), encoding="utf-8")
        return res
    finally:
        store.close()


def pct(v):
    return "—" if v is None else f"{100 * v:.1f} %"


def markdown(res: dict) -> str:
    u = res["use_cases"]
    L = ["# 6.1 backtest on the twin", "", f"{res['history']['days']} days of history (fault plan {res['history']['seed']}"
         f"{', held out: the thresholds were not tuned on it' if res['history'].get('held_out') else ', the one the thresholds were tuned on'}), the first {WARMUP_DAYS} for warm-up; "
         f"targets: precision ≥ {pct(TARGETS['precision'])}, recall ≥ {pct(TARGETS['recall'])}, day-ahead energy MAPE ≤ {pct(TARGETS['mape'])}.", "",
         f"**Result: {'PASSED' if res['passed'] else 'NOT passed'}**", "",
         "| Use case | Model | Precision | Recall | Events found | Alerts | Chosen |", "|---|---|---|---|---|---|---|"]
    for uc in ("pattern", "water", "limits"):
        for m, c in u[uc]["candidates"].items():
            L.append(f"| {uc} | {m} | {pct(c['precision'])} | {pct(c['recall'])} | {c['found']}/{c['events']} | {c['alerts']} | {'✓' if u[uc]['chosen'] == m else ''} |")
    L += ["", "| Energy forecast | Model | Day-ahead MAPE (daily energy) | Chosen |", "|---|---|---|---|"]
    for m, c in u["energy"]["candidates"].items():
        L.append(f"| {', '.join(t.split('.', 1)[1] for t in c['targets'])} | {m} | {pct(c['mape_day'])} | {'✓' if u['energy']['chosen'] == m else ''} |")
    for uc in ("pattern", "water", "limits"):
        c = u[uc]["candidates"][u[uc]["chosen"]]
        if c["missed"]:
            L += ["", f"Missed ({uc}): " + "; ".join(f"{m.get('kind', '')} {m['target']}" for m in c["missed"][:15])]
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=182)
    ap.add_argument("--db")
    ap.add_argument("--seed", type=int, default=61, help="the fault plan; 61 is the one the thresholds were tuned on")
    a = ap.parse_args()
    r = asyncio.run(run(a.days, a.db, HERE / "out" / "analytics", seed=a.seed))
    print(markdown(r))
