"""History for the twin: the model run through past days (hourly by default) and its values written to the store
exactly as live values are (raw readings, then the hourly and daily rollups), so history queries, reports and
calculations have a past to work on. The same model object then carries on live, so history and live values join up.

    model = Model(now=time.time() - 365 * 86400)
    await backfill(store, model, until=time.time(), step_s=3600)        # ~1,000 tags x 8,760 hours
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

import twin as T
from model import Model

# what is kept: the plant at full detail, and each villa's meter registers (the basis of consumption reports)
VILLA_SIGNALS = (".elec-kwh", ".water-m3", ".gas-m3")


def history_points(model: Model) -> list:
    t = T.Twin.points_only(model=model)
    out = []
    for s in t.systems.values():
        if s.type in ("camera", "ocpp"):
            continue
        for p in s.points:
            if p.tag.startswith("zone-") and not p.tag.endswith(VILLA_SIGNALS):
                continue
            out.append(p)
    return out


def _iso(sec: float) -> str:
    return datetime.fromtimestamp(sec, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


async def backfill(store, model: Model, until: float | None = None, step_s: float = 3600.0, batch: int = 20000,
                   watch: set | None = None, on_step=None, before_step=None, alter=None) -> dict:
    """watch / on_step: on_step(t, {tag: value}) after each step with the values of the watched tags (the twin's utility
    reads its meters this way, step 3.1). before_step(t, model): switch incidents on and off (the fault plan of the 6.1
    backtest); alter(t, tag, value) -> value: what a faulty sensor reports instead."""
    until = until or time.time()
    points = history_points(model)
    t, n, rows = model.t, 0, []
    started = time.perf_counter()
    while t + step_s <= until:
        t += step_s
        if before_step:
            before_step(t, model)
        v = model.step(t, max_dt=step_s)
        ts = _iso(t)
        seen = {} if on_step else None
        for p in points:
            val = p.get(v)
            if p.dtype == "bool":
                val = bool(val)
            elif p.dtype == "enum" or p.dtype == "int":
                val = int(val)
            if alter:
                val = alter(t, p.tag, val)
            rows.append({"t": f"{T.SITE}.{p.tag}", "v": val, "q": 192, "ts": ts, "rx": ts})
            if seen is not None and rows[-1]["t"] in watch:
                seen[rows[-1]["t"]] = val
        if on_step:
            on_step(t, seen)
        if len(rows) >= batch:
            await store.run(store.write_values, rows)
            n += len(rows)
            rows = []
    if rows:
        await store.run(store.write_values, rows)
        n += len(rows)
    await store.run(store.flush_rollups)
    return {"values": n, "tags": len(points), "seconds": round(time.perf_counter() - started, 1)}
