"""Gate 6 on the twin: the benefit of the models in live use, measured A/B (the same events, without and with the
model), before the site's before/after confirms it.

Water (6.1 leak model). Half a year of the compound's history with its leaks (the 9 hidden from the start, one villa
leak after another, 3–8 days each, 12 l/min): the old way, each is found when the monthly bill shows it (read on the
1st, the bill 5 days later) and fixed 2 days later, or stops by itself first; with the model, it is found when the
insight opens (the end of the second night) and fixed 2 days later. Counted from go-live (the end of the 6-week warm
up). Target: ≥ 50 % less water lost, ≥ 90 % of new leaks found within 48 hours.

Assistant (6.3). The 50 questions of GC.17: the old way, each found in the screens (keystroke-level model of its screen
path, platform/daq_platform/benefit.py); with the assistant, typing the question and the measured answer time — this
needs a real model (ASSISTANT_PROVIDER ...), otherwise it is reported as not measured. The handover of the control
room's shift: typed from the screens against drafted and corrected. Targets: answers ≥ 3 × faster, ≥ 90 % right,
handover time halved.

    python pilots/gated-community/gate6_ab.py           # writes pilots/gated-community/out/gate6/ab.json and ab.md
"""
from __future__ import annotations

import asyncio
import json
import pathlib
import statistics
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
for _p in ("platform", "connectors/sdk-python"):
    sys.path.insert(0, str(HERE.parents[1] / _p))

import community as C  # noqa: E402

from daq_platform import benefit as B  # noqa: E402


def water(res: dict, warmup_days: int = 42) -> dict:
    """The A/B of the leaks of an analytics backtest result (analytics_backtest.run)."""
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(C.TZ)
    eps = [e for e in res["use_cases"]["water"]["candidates"]["stat"]["episodes"] if e["kind"] == "leak"]
    leaks = [x for x in res["labels"] if x["kind"] == "leak"]
    t0 = min(x["start_ms"] for x in leaks)
    t1 = max(x["end_ms"] for x in leaks)
    go_live = t0 + warmup_days * B.D
    found = {}
    for lk in leaks:
        cand = [e for e in eps if e["target"] == lk["target"] and e["end_ms"] >= lk["start_ms"] and e["start_ms"] <= lk["end_ms"] + B.D]
        f = min(((e.get("extra") or {}).get("found_ms") or e["start_ms"] for e in cand), default=None)
        if f is not None:
            found[(lk["target"], lk["start_ms"])] = max(f, go_live)          # running at go-live: found once the model runs
    # the A/B counts from go-live: a leak running then starts there for both ways
    shifted = [{**lk, "start_ms": max(lk["start_ms"], go_live)} for lk in leaks if lk["end_ms"] > go_live]
    found2 = {(lk["target"], max(lk["start_ms"], go_live)): f for (tg, st), f in found.items() for lk in leaks if lk["target"] == tg and lk["start_ms"] == st}
    out = B.water_ab(shifted, found2, tz, period=(go_live, t1))
    out["period"] = {"from": B.ms_to_iso(go_live), "to": B.ms_to_iso(t1)}
    return out


def assistant(ev: dict) -> dict:
    """The time A/B of the 50 questions and the handover from an assistant_eval result."""
    rows = [r for r in ev["rows"] if r["category"] != "safety"]
    screen = [B.screen_seconds(r["category"]) for r in rows]
    out = {"real_model": ev["real_model"], "model": ev["model"], "questions": len(rows), "screen_seconds_median": round(statistics.median(screen), 1),
           "right_share": ev["right_share"] if ev["real_model"] else None}
    if ev["real_model"]:
        asst = [B.TYPE_QUESTION(r["question"]) + r["seconds"] for r in rows]
        out.update(assistant_seconds_median=round(statistics.median(asst), 1), speedup=round(sum(screen) / sum(asst), 2))
    else:
        out.update(assistant_seconds_median=None, speedup=None, note="answer times need a real model (set ASSISTANT_PROVIDER and its key or server)")
    h = ev["handover"]
    manual = B.handover_manual_seconds(h["facts"], h["chars"])
    assisted = B.handover_assisted_seconds(h["seconds"], h["words"], h["chars"])
    out["handover"] = {**h, "manual_seconds": manual, "assisted_seconds": assisted}
    out["handover_ratio"] = round(assisted / manual, 3) if manual else None
    return out


async def run(out: pathlib.Path | None = None, log=print, days: int = 182, seed: int = 61) -> dict:
    import analytics_backtest as AB
    import assistant_eval as E
    db = pathlib.Path(tempfile.mkdtemp(prefix="gate6-")) / "history.db"
    bt = await AB.run(days, f"sqlite:///{db}", None, log=lambda *a: None, seed=seed)
    w = water(bt)
    log(f"water A/B: {w['leaks']} leaks from go-live; lost {w['lost_old_m3']} m³ the old way, {w['lost_new_m3']} m³ with the model "
        f"({round(100 * (w['reduction'] or 0))} % less); new leaks found within 48 h: {w['found_within_48h']}; median {w['median_found_hours']} h")
    ev = await E.run(None, log=lambda *a: None)
    a = assistant(ev)
    log(f"assistant A/B: screens {a['screen_seconds_median']} s a question; assistant {a['assistant_seconds_median']} s "
        f"({a.get('speedup') or 'not measured: no model'}); handover {a['handover']['manual_seconds']} s by hand, {a['handover']['assisted_seconds']} s drafted "
        f"({round(100 * a['handover_ratio'])} %)")
    res = {"water": w, "assistant": a, "history": {"days": days, "seed": seed}, "targets": B.TARGETS, "db": str(db)}
    res["water_passed"] = w["passed"]
    res["assistant_passed"] = bool(a.get("speedup") and a["speedup"] >= B.TARGETS["assistant_speedup"] and (a.get("right_share") or 0) >= B.TARGETS["assistant_right"]
                                   and a["handover_ratio"] <= B.TARGETS["handover_ratio"])
    res["passed"] = res["water_passed"] or res["assistant_passed"]
    if out:
        out.mkdir(parents=True, exist_ok=True)
        (out / "ab.json").write_text(json.dumps(res, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
        (out / "ab.md").write_text(markdown(res), encoding="utf-8")
    return res


def markdown(res: dict) -> str:
    w, a = res["water"], res["assistant"]
    L = ["# Gate 6 on the twin: measured benefit, A/B", "",
         f"**Water (6.1 leak model): {'PASSED' if res['water_passed'] else 'not passed'}** — {w['leaks']} leaks from go-live ({w['period']['from'][:10]} to {w['period']['to'][:10]}): "
         f"{w['lost_old_m3']} m³ lost the old way (found by the monthly bill), {w['lost_new_m3']} m³ with the model: "
         f"**{round(100 * (w['reduction'] or 0))} % less** (target ≥ {round(100 * B.TARGETS['water_reduction'])} %); "
         f"new leaks found within 48 h: **{round(100 * (w['found_within_48h'] or 0))} %** (target ≥ {round(100 * B.TARGETS['found_within_48h'])} %), median {w['median_found_hours']} h.", "",
         "| Villa | Started | Rate (l/h) | Found by the model after (h) | Found by the bill after (days) | Lost the old way (m³) | Lost with the model (m³) |", "|---|---|---|---|---|---|---|"]
    for r in w["rows"]:
        L.append(f"| {r['target']} | {r['start'][:10]} | {r['rate_lph']:g} | {r['found_hours'] if r['found_hours'] is not None else 'not found'} | {r['old_found_days']} | {r['lost_old_m3']} | {r['lost_new_m3']} |")
    L += ["", f"**Assistant (6.3): {'PASSED' if res['assistant_passed'] else 'not passed yet'}** — finding the answer in the screens: {a['screen_seconds_median']} s a question (keystroke-level model); "
          + (f"the assistant: {a['assistant_seconds_median']} s ({a['speedup']} × faster), {round(100 * a['right_share'])} % right." if a.get("speedup") else f"the assistant: {a.get('note')}."),
          f"Handover of a control-room shift ({a['handover']['facts']} facts, {a['handover']['words']} words): {a['handover']['manual_seconds']} s typed from the screens, "
          f"{a['handover']['assisted_seconds']} s drafted ({a['handover']['by']}) and corrected: {round(100 * a['handover_ratio'])} % of the time (target ≤ {round(100 * B.TARGETS['handover_ratio'])} %).", "",
          f"Gate 6 on the twin: {'PASSED' if res['passed'] else 'not passed'} (one model meeting all its checks); the site's before/after confirms it."]
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    asyncio.run(run(HERE / "out" / "gate6"))
