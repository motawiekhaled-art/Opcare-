"""GC.7b – energy performance on the twin (roadmap step 3.2): EnPIs, baselines and the savings of two measures.

66 days of history; 21 days ago two energy conservation measures took effect in the twin: the street lighting's
lanterns retrofitted to LED (38 % less power) and the pump station's pressure set-point lowered (45 → 41 m of head).
The baselines are fitted on the days before. Step 3.2's test: the savings match an energy engineer's calculation —
the engineer's workbook, recalculated by LibreOffice with its own formulas, gives the platform's figures; and the
savings agree with the true ones, worked out by running the twin's model again without the measures, within the
reported uncertainty. The villas, with no measure, show savings near zero once the weather is normalised (their
simple EnPI falls by a third from October to December: weather, not savings). Run from the repository root:
python -m pytest pilots -q
"""
import asyncio
import json
import os
import pathlib
import sys
import urllib.request
from datetime import datetime, timedelta

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "platform" / "tests"))


def call(base, path, raw=False):
    req = urllib.request.Request(base + path, headers={"Authorization": "Bearer gc-view"})
    with urllib.request.urlopen(req, timeout=120) as r:
        data = r.read()
        return data if raw else json.loads(data)


def true_savings(start: float, ecm_at: float, until_day, tz) -> dict:
    """The twin's model run again from the same start, with and without the measures, stepped as the history was;
    the registers at the last step before each local midnight of the reporting period."""
    from model import Model
    end = datetime(until_day.year, until_day.month, until_day.day, tzinfo=tz).timestamp()
    out = {}
    for name, ecm in (("with", {"lighting-led": ecm_at, "pump-pressure": ecm_at}), ("without", {})):
        m = Model(now=start)
        m.ecm = dict(ecm)
        t, marks = m.t, {}
        while t + 3600 <= end:
            if t < ecm_at <= t + 3600:
                marks["from"] = (m.reg["ps.kwh"], m.reg["light.kwh"])
            t += 3600
            m.step(t, max_dt=3600)
        marks["to"] = (m.reg["ps.kwh"], m.reg["light.kwh"])
        out[name] = {"pump": marks["to"][0] - marks["from"][0], "lighting": marks["to"][1] - marks["from"][1]}
    return {k: out["without"][k] - out["with"][k] for k in ("pump", "lighting")} | {"metered": out["with"]}


def test_savings_match_the_engineers_calculation_and_the_truth():
    from pilot import Pilot
    import community as C
    from test_performance import label_value, recalc
    import shutil

    async def run():
        async with Pilot(history_days=66, ecm_days=21, cameras=False, chargers=False, alarms=False, screens=False,
                         tokens={"gc-view": {"user": "viewer", "role": "viewer"}}) as p:
            pf = p.platform.performance
            assert set(pf.enpis) == {"villa-kwh", "pump-kwh-m3", "chiller-kw-tr", "lighting-kwh-km", "solar-share", "network-losses"}
            assert set(pf.baselines) == {"pump-station", "street-lighting", "villas"}
            for b in pf.baselines.values():
                assert b["model"]["valid"], (b["baseline_id"], b["model"]["reasons"])
            tz = p.store.tz
            ecm = datetime.fromtimestamp(p.ecm_at, tz).date()
            today = datetime.now(tz).date()
            assert all(b["to"] == str(ecm) for b in pf.baselines.values())
            truth = await asyncio.to_thread(true_savings, p.history_start, p.ecm_at, today, tz)
            sv = {bid: await asyncio.to_thread(call, p.base, f"/api/energy/baselines/{bid}/savings?from={ecm}&to={today}") for bid in pf.baselines}
            # the platform's metered energy is the twin's own
            assert abs(sv["pump-station"]["actual"] - truth["metered"]["pump"]) < 1.0
            assert abs(sv["street-lighting"]["actual"] - truth["metered"]["lighting"]) < 1.0
            # savings against the truth: within the 90 % uncertainty (lighting is a deterministic load: within 1 %)
            pump = sv["pump-station"]
            assert pump["savings"] > 0 and abs(pump["savings"] - truth["pump"]) <= pump["uncertainty"]["absolute"], (pump["savings"], truth["pump"], pump["uncertainty"])
            light = sv["street-lighting"]
            assert abs(light["savings"] - truth["lighting"]) <= 0.01 * truth["lighting"] and 36 < light["savings_pct"] < 40, (light["savings"], truth["lighting"])
            villas = sv["villas"]
            # no measure: no savings. The band is the 90 % one, so 1 run in 10 lands outside it by design, more often in winter
            # when the reporting weather leaves the base period's range; twice the band (about 3.3 sigma) still catches a
            # real error, which would be the whole villa load, not a few percent of it
            assert abs(villas["savings"]) <= 2 * villas["uncertainty"]["absolute"], villas
            assert abs(villas["savings"]) <= 0.05 * villas["actual"], villas
            # the engineer's workbook, its own formulas recalculated by LibreOffice
            if shutil.which("soffice") or shutil.which("libreoffice") or os.environ.get("OPCARE_REQUIRE_LIBREOFFICE"):
                for bid in ("pump-station", "street-lighting"):
                    raw = await asyncio.to_thread(call, p.base, f"/api/energy/baselines/{bid}/workbook?from={ecm}&to={today}", True)
                    sheets = await asyncio.to_thread(recalc, raw)
                    m = pf.baselines[bid]["model"]
                    assert abs(label_value(sheets["Baseline"], "Intercept") - m["beta"][0]) < 1e-6 * max(1, abs(m["beta"][0]))
                    tot = next(r for r in sheets["Reporting"] if r and r[0] == "Total")
                    assert abs(float(tot[5]) - sv[bid]["savings"]) < 1e-3 * max(1, abs(sv[bid]["savings"])), (bid, tot, sv[bid]["savings"])
            # EnPIs over the reporting period against the base period
            ev = await asyncio.to_thread(call, p.base, f"/api/energy/enpis/values?from={ecm}&to={today}&interval=day")
            e = {x["enpi_id"]: x for x in ev["enpis"]}
            assert 25 < -e["lighting-kwh-km"]["change_pct"] < 50      # the LED retrofit, ± the nights getting longer or shorter (not normalised)
            assert 4 < -e["pump-kwh-m3"]["change_pct"] < 12                                         # the lower pressure
            assert abs(e["chiller-kw-tr"]["value"] - 3.517 / 4.6) < 0.01                            # the chillers' COP of 4.6
            assert 1.0 < e["network-losses"]["value"] < 2.0 and e["solar-share"]["value"] > 0
            occupied = sum(v.occupied for v in C.build().villas)
            assert e["villa-kwh"]["intervals"][0]["denominator"] == occupied
            # the simple EnPI moves with the weather (Oct → Dec: down by a third), the normalised savings do not
            assert abs(e["villa-kwh"]["change_pct"]) > abs(villas["savings_pct"])
    asyncio.run(run())
