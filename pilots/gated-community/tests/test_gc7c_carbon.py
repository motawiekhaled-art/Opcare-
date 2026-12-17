"""GC.7c – the compound's greenhouse-gas inventory and monthly ESG report (roadmap step 3.3), on 66 days of history.

Step 3.3's test: the inventory matches the GHG Protocol worksheet. For the last whole month:
- Scope 2 equals the operator's electricity (the 11 kV intake less the villas' feeders, taken from the energy model's
  own monthly figures) × the grid factor;
- Scope 1 equals the receipts typed in × the IPCC default factors, worked out here by hand;
- Scope 3 equals the residents' electricity and gas;
- the worksheet recalculated by LibreOffice gives the same totals.

The monthly ESG report carries the inventory in Arabic and English. Every figure can be traced to its receipts or
meter days and its factor. Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import json
import os
import pathlib
import shutil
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


def test_inventory_matches_the_worksheet_and_the_esg_report():
    from pilot import Pilot
    import energy_model as EM
    from test_performance import recalc

    async def run():
        async with Pilot(history_days=66, cameras=False, chargers=False, screens=False,
                         tokens={"gc-view": {"user": "viewer", "role": "viewer"}}) as p:
            co2 = p.platform.carbon
            assert set(co2.sources) == {s["source_id"] for s in EM.carbon_sources()} and co2.entries
            tz = p.store.tz
            first = datetime.now(tz).date().replace(day=1)
            f = (first - timedelta(days=1)).replace(day=1)
            inv = await asyncio.to_thread(call, p.base, f"/api/energy/carbon/inventory?from={f}&to={first}")
            T = inv["totals"]
            assert inv["complete"] and len(inv["intervals"]) == 1
            # Scope 2 from the energy model's monthly figures (another path through the history)
            mo = await asyncio.to_thread(call, p.base, "/api/energy/monthly?months=2")
            q = {m["meter_id"]: m["values"][0]["quantity"] for m in mo["meters"]}
            assert mo["months"][0]["month"] == f.strftime("%Y-%m")
            op = q["mv-intake"] - q["villas-elec"]
            assert abs(T["scope2_location"] - op * 0.438 / 1000) < 0.002 * T["scope2_location"], (T["scope2_location"], op)
            assert abs(T["scope2_market"] - T["scope2_location"]) < 1e-9          # no supplier factor: the location factor
            # Scope 1 by hand from the receipts of the month
            ents = [e for e in EM.carbon_entries(f, first)]
            litres = lambda sid: sum(e["quantity"] for e in ents if e["source_id"] == sid)   # noqa: E731
            kg = lambda sid: sum(e["quantity"] for e in ents if e["source_id"] == sid)       # noqa: E731
            gj_d, gj_p = 43.0 * 0.84 / 1000, 44.3 * 0.74 / 1000
            s1 = (litres("genset") * gj_d * (74.1 + 0.003 * 29.8 + 0.0006 * 273) + litres("service-truck") * gj_d * (74.1 + 0.0039 * 29.8 + 0.0039 * 273)
                  + litres("patrol-cars") * gj_p * (69.3 + 0.033 * 29.8 + 0.0032 * 273) + kg("chillers-refrigerant") * 1530
                  + kg("split-units") * (0.5 * 771 + 0.5 * 3740)) / 1000
            assert abs(T["scope1"] - s1) < 1e-6, (T["scope1"], s1)
            assert abs(T["memo_not_kyoto"] - kg("old-units") * 1.960) < 1e-9
            s3 = (q["villas-elec"] * 0.438 + q["villas-gas"] * 0.0365 * (56.1 + 0.005 * 29.8 + 0.0001 * 273)) / 1000
            assert abs(T["scope3"] - s3) < 0.002 * s3, (T["scope3"], s3)
            occupied = inv["intervals"][0]["intensity_denominator"]
            assert abs(T["intensity"] - (T["scope1"] + T["scope2_location"]) / occupied) < 1e-6
            assert inv["memo"][0]["co2e_t"] > 0                                      # solar avoided, not subtracted
            # the worksheet, recalculated with its own formulas
            if shutil.which("soffice") or shutil.which("libreoffice") or os.environ.get("OPCARE_REQUIRE_LIBREOFFICE"):
                raw = await asyncio.to_thread(call, p.base, f"/api/energy/carbon/worksheet?from={f}&to={first}", True)
                sheets = await asyncio.to_thread(recalc, raw)
                tot = next(r for r in sheets["Summary"] if r and r[0] == "Total")
                want = [T[k] for k in ("scope1", "scope2_location", "scope2_market", "scope12", "scope3", "memo_not_kyoto")]
                assert all(abs(float(a) - b) < 1e-6 * max(1, b) for a, b in zip(tot[1:7], want)), (tot, want)
            # the audit trail of a figure
            a = await asyncio.to_thread(call, p.base, f"/api/energy/carbon/audit/genset?from={f}&to={first}")
            assert a["entries"] and all(e["document"].startswith("GEN-") for e in a["entries"]) and a["factor"]["source"].startswith("IPCC")
            a = await asyncio.to_thread(call, p.base, f"/api/energy/carbon/audit/electricity?from={f}&to={first}")
            assert len(a["days"]) == (first - f).days and abs(a["activity"] - op) < 0.002 * op
            # the monthly ESG report, in both languages
            r = await asyncio.to_thread(call, p.base, f"/api/reports/monthly-esg/view?month={f:%Y-%m}")
            sec = r["sections"][0]
            assert sec["type"] == "carbon" and abs(sec["totals"]["scope12"] - T["scope12"]) < 1e-6
            assert {x["source_id"] for x in sec["sources"]} >= {"electricity", "genset"}
            for lang in ("ar", "en"):
                pdf = await asyncio.to_thread(call, p.base, f"/api/reports/monthly-esg/file?format=pdf&lang={lang}&month={f:%Y-%m}", True)
                assert pdf[:5] == b"%PDF-"
    asyncio.run(run())
