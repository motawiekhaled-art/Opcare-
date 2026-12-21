"""The 6.2 backtest on the twin: a year of compound history in which equipment wears out and fails (wear.py), with
every failure recorded as a breakdown work order; the predictive model is run over it day by day as it would have run
live, and each failure must have been flagged (high risk) at least 7 days before it happened. Target agreed for 6.2:
at least 80 % of the recorded failures flagged 7 days or more ahead, and at most one false high-risk flag per asset
per quarter.

    python pilots/gated-community/predictive_backtest.py                       # 365 days, plan 71 (about 8 minutes)
    python pilots/gated-community/predictive_backtest.py --seed 72             # a held-out plan

Writes pilots/gated-community/out/predictive/backtest.json and backtest.md.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import twin as T  # noqa: E402
import community as C  # noqa: E402
from backfill import backfill  # noqa: E402
from model import Model  # noqa: E402
from pilot import Pilot  # noqa: E402
from wear import WearPlan  # noqa: E402

from daq_platform import predictive as PM  # noqa: E402
from daq_platform.store import Store  # noqa: E402

TARGETS = {"flagged": 0.80, "lead_days": 7, "false_per_asset_quarter": 1.0}
TUNED_SEED = 71


async def make_history(db: str, days: int, seed: int = TUNED_SEED, log=print) -> tuple[Store, WearPlan, float, float]:
    until = time.time() - time.time() % 3600
    start = until - days * 86400
    model = Model(now=start)
    plan = WearPlan(start, until, seed=seed)
    store = Store(db, tz=C.TZ)
    twin = T.Twin.points_only(model=model)
    for cfg in twin.sources():
        await store.run(store.save_source, {**cfg, "revision": 1}, "backtest")
    holder = type("Setup", (), {"twin": twin, "store": store})()
    await Pilot.load_assets(holder)                    # the compound's asset model, every piece from its template
    t = time.perf_counter()
    res = await backfill(store, model, until=until, before_step=plan.before_step)
    n = await store.run(plan.write_work_orders, store)
    log(f"history: {days} days, {res['values']:,} values in {time.perf_counter() - t:.0f} s; {n} failures recorded as breakdown work orders "
        f"({sum(c['sudden'] for c in plan.cycles)} sudden)")
    return store, plan, start, until


async def run(days: int = 365, db: str | None = None, out: pathlib.Path | None = None, log=print, seed: int = TUNED_SEED,
              cfg: dict | None = None) -> dict:
    db = db or f"sqlite:///{pathlib.Path(tempfile.mkdtemp(prefix='gc-6.2-')) / 'history.db'}"
    store, plan, start, until = await make_history(db, days, seed=seed, log=log)
    try:
        res = await store.run(lambda: PM.backtest(store, int(start * 1000), int(until * 1000), TARGETS, cfg=cfg))
        mark_sudden(res, plan)
        res["history"] = {"days": days, "seed": seed, "held_out": seed != TUNED_SEED, "failures": len(plan.cycles),
                          "sudden": sum(c["sudden"] for c in plan.cycles)}
        log(markdown(res))
        if out:
            out.mkdir(parents=True, exist_ok=True)
            (out / "backtest.json").write_text(json.dumps(res, indent=1, default=str, ensure_ascii=False), encoding="utf-8")
            (out / "backtest.md").write_text(markdown(res), encoding="utf-8")
        return res
    finally:
        store.close()


def mark_sudden(res: dict, plan: WearPlan) -> None:
    """The twin knows which failures had no wear before them; the model does not."""
    sudden = {(c["asset"], int(c["fail_at"] * 1000) // 1000) for c in plan.cycles if c["sudden"]}
    from datetime import datetime
    for f in res["score"]["failures_list"]:
        f["sudden"] = (f["asset"], int(datetime.fromisoformat(f["at"].replace("Z", "+00:00")).timestamp())) in sudden


def pct(v):
    return "—" if v is None else f"{100 * v:.1f} %"


def markdown(res: dict) -> str:
    h, s = res["history"], res["score"]
    L = ["# 6.2 predictive-maintenance backtest on the twin", "",
         f"{h['days']} days of history (wear plan {h['seed']}{', held out' if h.get('held_out') else ', the one the thresholds were tuned on'}); "
         f"{h['failures']} failures recorded as breakdown work orders, {h['sudden']} of them sudden (nothing to see before).", "",
         f"Target: ≥ {pct(TARGETS['flagged'])} of the failures flagged high risk ≥ {TARGETS['lead_days']} days ahead; "
         f"≤ {TARGETS['false_per_asset_quarter']:g} false flag per asset per quarter.", "",
         f"**Result: {'PASSED' if res['passed'] else 'NOT passed'}** — flagged {s['flagged']}/{s['failures']} ({pct(s['flagged_share'])}), "
         f"median lead {s['median_lead_days']} days; false flags {s['false_flags']} over {s['asset_quarters']} asset-quarters "
         f"(worst asset-quarter: {s['worst_false_per_asset_quarter']}).", "",
         f"Of the {s['observed']} failures with condition data in the 3 weeks before (the equipment ran and was measured), "
         f"{s['flagged_observed']} were flagged; of the {h['failures'] - h['sudden']} that the twin wore out (not sudden), "
         f"{sum(1 for f in s['failures_list'] if f['flagged'] and not f.get('sudden'))} were flagged.", "",
         "| Equipment | Failures | Flagged ≥ 7 days ahead | Median lead (days) | False flags |", "|---|---|---|---|---|"]
    for t, v in sorted(s["by_template"].items()):
        L.append(f"| {t} | {v['failures']} | {v['flagged']} | {v['median_lead_days'] if v['median_lead_days'] is not None else '—'} | {v['false_flags']} |")
    L += ["", "| Asset | Failure | When | Flagged | Lead (days) | Why | Note |", "|---|---|---|---|---|---|---|"]
    for f in s["failures_list"]:
        note = "sudden" if f.get("sudden") else "" if f.get("observed") else "not running before it"
        L.append(f"| {f['asset']} | {f['what']} | {f['at'][:10]} | {'yes' if f['flagged'] else 'no'} | {f['lead_days'] if f['lead_days'] is not None else '—'} | {f.get('why') or ''} | {note} |")
    if s["false_list"]:
        L += ["", "False flags:", ""] + [f"- {x['asset']} from {x['from'][:10]} to {x['to'][:10]}: {x['why']}" for x in s["false_list"][:30]]
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=365)
    ap.add_argument("--db")
    ap.add_argument("--seed", type=int, default=TUNED_SEED)
    a = ap.parse_args()
    asyncio.run(run(a.days, a.db, HERE / "out" / "predictive", seed=a.seed))
