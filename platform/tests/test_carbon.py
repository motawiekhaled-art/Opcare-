"""Carbon (roadmap step 3.3): a GHG Protocol inventory with factors that keep their versions, and its audit trail.

The step's test: the inventory matches the GHG Protocol worksheet. Ten days of metered electricity and typed-in fuel
and refrigerant are put through the platform; every figure must equal a hand calculation written out here from the
IPCC defaults (CO2, CH4 and N2O per GJ, net calorific values, densities, AR6 / AR5 GWPs), the worksheet recalculated
by LibreOffice with its own formulas must give the same totals, a new factor version must change only the days after
it, and each figure must lead back to its readings or receipts and its factor. Also: market-based Scope 2, the memo
lines (HCFC-22 outside the Kyoto basket; solar avoided, never subtracted), intensity, roles, the report section.

Run from the repository root:  python -m pytest platform/tests/test_carbon.py -q
"""
import asyncio
import os
import shutil
from datetime import timedelta

from test_energy import METERS, Stack, history  # noqa: F401  (puts platform/ on sys.path)
from test_performance import _get, label_value, recalc  # noqa: E402
from daq_platform.carbon import PRESET_FACTORS  # noqa: E402

P = {f["factor_id"]: f for f in PRESET_FACTORS}
GJ_L_DIESEL, GJ_L_PETROL = 43.0 * 0.84 / 1000, 44.3 * 0.74 / 1000


def kg_diesel_stationary(gwp_ch4=29.8, gwp_n2o=273):
    return GJ_L_DIESEL * (74.1 + 0.003 * gwp_ch4 + 0.0006 * gwp_n2o)


def kg_petrol(gwp_ch4=29.8, gwp_n2o=273):
    return GJ_L_PETROL * (69.3 + 0.033 * gwp_ch4 + 0.0032 * gwp_n2o)


async def setup(s):
    d0 = await history(s)
    for m in METERS[:2]:
        m = {k: v for k, v in m.items() if k != "tariff_id"}
        assert (await s.call("PUT", f"/api/energy/meters/{m['meter_id']}", body=m))[0] == 200
    for fid in ("grid-eg", "diesel-stationary", "petrol-mobile", "refrigerant-r-410a", "refrigerant-r-22"):
        r = await s.call("PUT", "/api/energy/carbon/factors", body=P[fid])
        assert r[0] == 200, r
    green = {"factor_id": "supplier-green", "valid_from": "2020-01-01", "name": "Supplier's green tariff", "name_ar": "تعريفة المورد الخضراء", "unit": "kWh", "co2e": 0.1, "source": "Supplier contract (test)"}
    water = {"factor_id": "water-supply", "valid_from": "2020-01-01", "name": "Water supply", "name_ar": "توريد المياه", "unit": "m³", "co2e": 0.35, "source": "Test factor"}
    for f in (green, water):
        assert (await s.call("PUT", "/api/energy/carbon/factors", body=f))[0] == 200
    sources = [
        {"source_id": "grid", "name": "Grid electricity", "name_ar": "كهرباء الشبكة", "scope": 2, "category": "electricity", "activity": {"kind": "meter", "meter": "main"},
         "factor_id": "grid-eg", "market_factor_id": "supplier-green"},
        {"source_id": "genset", "name": "Standby generator", "name_ar": "المولد الاحتياطي", "scope": 1, "category": "stationary", "activity": {"kind": "entries"},
         "factor_id": "diesel-stationary", "quality": "receipts"},
        {"source_id": "cars", "name": "Patrol cars", "name_ar": "سيارات الدوريات", "scope": 1, "category": "mobile", "activity": {"kind": "entries"}, "factor_id": "petrol-mobile", "quality": "receipts"},
        {"source_id": "ac", "name": "Split units", "name_ar": "وحدات التكييف", "scope": 1, "category": "fugitive", "activity": {"kind": "entries"}, "factor_id": "refrigerant-r-410a", "quality": "receipts"},
        {"source_id": "old-ac", "name": "Old R-22 units", "name_ar": "وحدات R-22 القديمة", "scope": 1, "category": "fugitive", "activity": {"kind": "entries"}, "factor_id": "refrigerant-r-22", "quality": "receipts"},
        {"source_id": "homes", "name": "Residents' water", "name_ar": "مياه السكان", "scope": 3, "category": "other", "activity": {"kind": "meter", "meter": "inlet"}, "factor_id": "water-supply"},
    ]
    for x in sources:
        st, b = await s.call("PUT", f"/api/energy/carbon/sources/{x['source_id']}", body=x)
        assert st == 200, b
    f = d0 + timedelta(days=1)
    entries = [("genset", 0, 100, "INV-1001"), ("genset", 4, 50, "INV-1002"), ("cars", 2, 80, "FUEL-77"), ("ac", 3, 3, "WO-12"), ("old-ac", 3, 1, "WO-13")]
    for sid, day, qty, doc in entries:
        r = await s.call("POST", "/api/energy/carbon/entries", token="t-op", body={"source_id": sid, "date": str(f + timedelta(days=day)), "quantity": qty, "document": doc})
        assert r[0] == 201, r
    await s.call("PUT", "/api/energy/carbon/settings", body={"intensity": {"label": "t CO2e per villa", "label_ar": "طن لكل فيلا", "source": {"kind": "constant", "value": 10}},
                                                            "memo": [{"label": "Solar exported, avoided", "label_ar": "طاقة شمسية مُصدّرة", "source": {"kind": "counter", "tag": "el.export"}, "factor_id": "grid-eg"}]})
    return f, f + timedelta(days=10)


def test_inventory_matches_the_hand_calculation_and_the_worksheet():
    async def scenario():
        async with Stack() as s:
            f, t = await setup(s)
            st, inv = await s.call("GET", f"/api/energy/carbon/inventory?from={f}&to={t}&interval=day", token="t-view")
            assert st == 200, inv
            T = inv["totals"]
            # by hand: 2,400 kWh at 438 g; 150 L diesel and 80 L petrol from the IPCC defaults; 3 kg R-410A at its AR6 GWP
            s2 = 2400 * 0.438 / 1000
            s1 = (150 * kg_diesel_stationary() + 80 * kg_petrol() + 3 * (0.5 * 771 + 0.5 * 3740)) / 1000
            assert abs(T["scope2_location"] - s2) < 1e-6 and abs(T["scope2_market"] - 2400 * 0.1 / 1000) < 1e-6
            assert abs(T["scope1"] - s1) < 1e-6, (T["scope1"], s1)
            assert abs(T["memo_not_kyoto"] - 1.960) < 1e-9                         # 1 kg HCFC-22: outside the Kyoto basket
            assert abs(T["scope3"] - 1200 * 0.35 / 1000) < 1e-6                     # 120 m³ a day of water in the test history
            assert abs(T["intensity"] - (s1 + s2) / 10) < 1e-6
            assert abs(inv["memo"][0]["co2e_t"] - 80 * 0.438 / 1000) < 1e-6          # 8 kWh exported a day × 10, at the grid factor
            assert inv["complete"] and len(inv["intervals"]) == 10
            genset = next(x for x in inv["sources"] if x["source_id"] == "genset")
            assert genset["activity"] == 150 and abs(genset["values"][0]["co2"] - 100 * 74.1 * GJ_L_DIESEL) < 1e-6
            # the worksheet, recalculated with its own formulas
            raw = await asyncio.to_thread(_get, s.base + f"/api/energy/carbon/worksheet?from={f}&to={t}")
            assert raw[:2] == b"PK"
            st, inv_m = await s.call("GET", f"/api/energy/carbon/inventory?from={f}&to={t}&interval=month", token="t-view")
            if shutil.which("soffice") or shutil.which("libreoffice") or os.environ.get("OPCARE_REQUIRE_LIBREOFFICE"):
                sheets = await asyncio.to_thread(recalc, raw)
                tot = next(r for r in sheets["Summary"] if r and r[0] == "Total")
                got = [float(x) for x in tot[1:7]]
                want = [inv_m["totals"][k] for k in ("scope1", "scope2_location", "scope2_market", "scope12", "scope3", "memo_not_kyoto")]
                assert all(abs(a - b) < 1e-6 for a, b in zip(got, want)), (got, want)
                assert abs(float(next(r for r in sheets["GWP"] if r and r[0] == "R-410A")[1]) - 2255.5) < 1e-9
            # a new version of the grid factor from the sixth day: the first five days keep the old one
            v2 = {**P["grid-eg"], "valid_from": str(f + timedelta(days=5)), "co2e": 0.40, "source": "Updated factor (test)"}
            assert (await s.call("PUT", "/api/energy/carbon/factors", token="t-op", body=v2))[0] == 403
            assert (await s.call("PUT", "/api/energy/carbon/factors", body=v2))[0] == 200
            inv2 = (await s.call("GET", f"/api/energy/carbon/inventory?from={f}&to={t}&interval=day", token="t-view"))[1]
            assert abs(inv2["totals"]["scope2_location"] - (1200 * 0.438 + 1200 * 0.40) / 1000) < 1e-6
            grid = next(x for x in inv2["sources"] if x["source_id"] == "grid")
            assert grid["values"][4]["factor"]["valid_from"] == "2025-01-01" and grid["values"][5]["factor"]["valid_from"] == str(f + timedelta(days=5))
            # AR5 instead of AR6
            assert (await s.call("PUT", "/api/energy/carbon/settings", body={"gwp": "AR5"}))[0] == 200
            inv3 = (await s.call("GET", f"/api/energy/carbon/inventory?from={f}&to={t}&interval=day", token="t-view"))[1]
            s1_ar5 = (150 * kg_diesel_stationary(28, 265) + 80 * kg_petrol(28, 265) + 3 * (0.5 * 677 + 0.5 * 3170)) / 1000
            assert inv3["gwp"] == "AR5" and abs(inv3["totals"]["scope1"] - s1_ar5) < 1e-6
    asyncio.run(scenario())


def test_audit_trail_roles_checks_and_the_report_section():
    async def scenario():
        async with Stack() as s:
            f, t = await setup(s)
            st, a = await s.call("GET", f"/api/energy/carbon/audit/genset?from={f}&to={t}", token="t-view")
            assert st == 200, a
            assert [e["document"] for e in a["entries"]] == ["INV-1001", "INV-1002"] and all(e["entered_by"] == "op.sara" for e in a["entries"])
            assert a["factor"]["source"].startswith("IPCC 2006") and "43.0 GJ/t" in a["factor"]["derivation"] and a["activity"] == 150
            assert a["formula"].startswith("150 L ×") and abs(a["emissions"]["co2e_t"] - 150 * kg_diesel_stationary() / 1000) < 1e-9
            assert any(c["action"] == "carbon.entry" for c in a["changes"]) and any(c["action"] == "carbon.factor" for c in a["changes"])
            st, g = await s.call("GET", f"/api/energy/carbon/audit/grid?from={f}&to={t}", token="t-view")
            assert len(g["days"]) == 10 and all(d["activity"] == 240 for d in g["days"])
            # roles and checks
            assert (await s.call("POST", "/api/energy/carbon/entries", token="t-view", body={"source_id": "genset", "date": str(f), "quantity": 1}))[0] == 403
            for bad in ({"source_id": "grid", "date": str(f), "quantity": 1}, {"source_id": "nope", "date": str(f), "quantity": 1},
                        {"source_id": "genset", "date": "x", "quantity": 1}, {"source_id": "genset", "date": str(f), "quantity": -1}):
                assert (await s.call("POST", "/api/energy/carbon/entries", token="t-op", body=bad))[0] == 400, bad
            assert (await s.call("PUT", "/api/energy/carbon/sources/x", body={"source_id": "x", "name": "X", "scope": 1, "category": "stationary",
                                                                              "activity": {"kind": "entries"}, "factor_id": "grid-eg", "market_factor_id": "grid-eg"}))[0] == 400
            assert (await s.call("PUT", "/api/energy/carbon/factors", body={"factor_id": "f", "valid_from": "2020-01-01", "name": "F", "unit": "kg", "refrigerant": "R-999", "source": "x"}))[0] == 400
            assert (await s.call("DELETE", "/api/energy/carbon/sources/genset"))[0] == 409
            assert (await s.call("DELETE", "/api/energy/carbon/factors/diesel-stationary/2006-01-01"))[0] == 409
            # the report section, and the PDF in Arabic
            rep = {"report_id": "esg", "name": "ESG", "name_ar": "تقرير الاستدامة", "period": "month", "send_at": "08:00",
                   "sections": [{"type": "carbon", "title": "Greenhouse gases", "title_ar": "غازات الاحتباس الحراري"}], "delivery": {"people": [], "channels": [], "formats": ["pdf"]}}
            assert (await s.call("POST", "/api/reports", body=rep))[0] in (200, 201)
            from datetime import date as _d
            from daq_platform.report_files import pdf, xlsx, whatsapp_text
            r = await s.platform.reports.compute(s.platform.reports.reports["esg"], s.platform.energy.local(f), s.platform.energy.local(t))
            sec = r["sections"][0]
            assert sec["totals"]["scope12"] > 0 and sec["sources"][0]["co2e_t"] >= sec["sources"][-1]["co2e_t"]
            assert pdf(r, "ar")[:5] == b"%PDF-" and xlsx(r, "en")[:2] == b"PK" and "CO2e" in whatsapp_text(r, "en", None)
            # a restart keeps everything
            await s.platform.carbon.load()
            assert len(s.platform.carbon.entries) == 5 and s.platform.carbon.settings["intensity"]["source"]["value"] == 10
    asyncio.run(scenario())
