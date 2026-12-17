"""Energy performance (roadmap step 3.2): EnPIs, regression baselines and savings.

The step's test: savings match an energy engineer's calculation. Sixty days of readings with a known relation are
written (pump energy = 200 kWh + 0.45 kWh per m³ pumped, with noise; from day 40 a measure saves 10 %). The baseline's
coefficients and the savings must equal a hand calculation (least squares in closed form, written out here), the
engineer's workbook recalculated by LibreOffice must give the same figures with its own formulas (LINEST, TINV), and
the savings must agree with the true 10 % within their uncertainty. Also: the balance point of degree days found by
best fit, the validity checks of ASHRAE Guideline 14, EnPIs against a base period, roles, and what a restart keeps.

Run from the repository root:  python -m pytest platform/tests/test_performance.py -q
"""
import asyncio
import csv
import io
import math
import os
import pathlib
import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta

import pytest

from test_alarms import Stack, iso  # noqa: F401  (puts platform/ on sys.path)

DAYS, ECM_DAY = 60, 40
TAGS = [("pump.kwh", "kWh"), ("pump.m3", "m3"), ("pump.flow", "m3/h"), ("site.temp", "°C"), ("villa.kwh", "kWh"), ("lamp.on", None)]


def pumped(i):
    return 1000 + 300 * math.sin(i / 3) + 50 * (i % 5)


def noise(i):
    return 10 * math.sin(i * 12.9898) * math.cos(i * 4.1414)


def pump_kwh(i):
    e = 200 + 0.45 * pumped(i) + noise(i)
    return e * 0.9 if i >= ECM_DAY else e


def mean_temp(i):
    return 20 + 8 * math.sin(i / 7)


def hour_temp(i, h):
    return mean_temp(i) + 5 * math.sin(2 * math.pi * (h + 0.5) / 24)


def villa_kwh(i):          # cooling degree days by the hourly method, balance point 22 °C
    return 500 + 40 * sum(max(0.0, hour_temp(i, h) - 22) for h in range(24)) / 24


async def history(s):
    for t, unit in TAGS:
        await s.store.run(s.store._x, "INSERT INTO tags (tag_id, source_id, site_id, data_type, unit) VALUES (?, 'plc', 'ps', ?, ?) ON CONFLICT (tag_id) DO NOTHING",
                          (t, "bool" if t == "lamp.on" else "float", unit))
    tz = s.store.tz
    d0 = (datetime.now(tz) - timedelta(days=DAYS + 1)).date()
    start = int(datetime(d0.year, d0.month, d0.day, tzinfo=tz).timestamp() * 1000)
    reg = {"pump.kwh": 90_000.0, "pump.m3": 400_000.0, "villa.kwh": 70_000.0}
    rows = []
    for i in range(-1, DAYS):
        for h in range(24):
            ts = start + i * 86_400_000 + h * 3_600_000 + 1_800_000
            if i >= 0:
                reg["pump.kwh"] += pump_kwh(i) / 24
                reg["pump.m3"] += pumped(i) / 24
                reg["villa.kwh"] += villa_kwh(i) / 24
            row = {**reg, "pump.flow": pumped(max(i, 0)) / 24, "site.temp": hour_temp(max(i, 0), h),
                   "lamp.on": h < 6 or h >= 18}
            rows += [{"t": t, "v": v, "q": 192, "ts": iso(ts), "rx": iso(ts)} for t, v in row.items()]
    await s.store.run(s.store.write_values, rows)
    await s.store.run(s.store.flush_rollups)
    return d0


def hand_fit(xs, ys):
    """Simple linear regression in closed form, as an engineer writes it: b = Sxy / Sxx, a = ȳ − b x̄."""
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sxx = sum((x - mx) ** 2 for x in xs)
    b = sxy / sxx
    a = my - b * mx
    sse = sum((y - a - b * x) ** 2 for x, y in zip(xs, ys))
    r2 = 1 - sse / sum((y - my) ** 2 for y in ys)
    return a, b, r2, math.sqrt(sse / (n - 2)) / my * 100


METERS = [{"meter_id": "pump", "name": "Pump station", "name_ar": "محطة الضخ", "utility": "electricity", "tag": "pump.kwh"},
          {"meter_id": "villas", "name": "Villas", "name_ar": "الفيلات", "utility": "electricity", "tag": "villa.kwh"}]


def baseline_doc(d0):
    return {"baseline_id": "pump", "name": "Pump station energy", "name_ar": "طاقة محطة الضخ", "interval": "day",
            "energy": [{"kind": "meter", "meter": "pump"}],
            "variables": [{"name": "Water pumped", "name_ar": "المياه المضخوخة", "unit": "m³", "source": {"kind": "counter", "tag": "pump.m3"}}],
            "from": str(d0), "to": str(d0 + timedelta(days=ECM_DAY))}


def recalc(xlsx: bytes) -> dict:
    """Open the workbook in LibreOffice, recalculating every formula, and read each sheet back as values."""
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        assert not os.environ.get("OPCARE_REQUIRE_LIBREOFFICE"), "LibreOffice is required here (CI) to recalculate the engineer's workbook"
        pytest.skip("LibreOffice is not installed")
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="mvwb-"))
    prof = tmp / "profile" / "user"
    prof.mkdir(parents=True)
    (prof / "registrymodifications.xcu").write_text(
        '<?xml version="1.0" encoding="UTF-8"?><oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema">'
        '<item oor:path="/org.openoffice.Office.Calc/Formula/Load"><prop oor:name="OOXMLRecalcMode" oor:op="fuse"><value>0</value></prop></item></oor:items>')
    (tmp / "wb.xlsx").write_bytes(xlsx)
    subprocess.run([soffice, f"-env:UserInstallation={(tmp / 'profile').as_uri()}", "--headless", "--convert-to",
                    "csv:Text - txt - csv (StarCalc):44,34,76,1,,0,false,true,false,false,false,-1", "--outdir", str(tmp), str(tmp / "wb.xlsx")],
                   check=True, capture_output=True, timeout=180)
    return {p.stem.split("-", 1)[1]: list(csv.reader(io.StringIO(p.read_text(encoding="utf-8")))) for p in tmp.glob("wb-*.csv")}


def label_value(sheet, label):
    for row in sheet:
        for j, c in enumerate(row):
            if c == label:
                return float(next(x for x in row[j + 1:] if x != ""))
    raise KeyError(label)


def test_savings_match_the_engineers_calculation():
    async def scenario():
        async with Stack() as s:
            d0 = await history(s)
            for m in METERS:
                assert (await s.call("PUT", f"/api/energy/meters/{m['meter_id']}", body=m))[0] == 200
            doc = baseline_doc(d0)
            assert (await s.call("PUT", "/api/energy/baselines/pump", token="t-op", body=doc))[0] == 403
            st, b = await s.call("PUT", "/api/energy/baselines/pump", body=doc)
            assert st == 200, b
            m = b["model"]
            # the hand calculation over the 40 baseline days
            xs, ys = [pumped(i) for i in range(ECM_DAY)], [pump_kwh(i) for i in range(ECM_DAY)]
            a, bb, r2, cv = hand_fit(xs, ys)
            assert m["n"] == ECM_DAY and abs(m["beta"][0] - a) < 1e-6 and abs(m["beta"][1] - bb) < 1e-9
            assert abs(m["r2"] - r2) < 1e-6 and abs(m["cv_rmse"] - cv) < 1e-4 and m["valid"] and m["t"]["Water pumped"] > 2
            assert abs(bb - 0.45) < 0.02 and abs(a - 200) < 25                   # close to the relation the data was made from
            # savings over the 20 reporting days: adjusted baseline − metered
            f, t = d0 + timedelta(days=ECM_DAY), d0 + timedelta(days=DAYS)
            st, sv = await s.call("GET", f"/api/energy/baselines/pump/savings?from={f}&to={t}", token="t-view")
            assert st == 200, sv
            pred = sum(a + bb * pumped(i) for i in range(ECM_DAY, DAYS))
            act = sum(pump_kwh(i) for i in range(ECM_DAY, DAYS))
            assert sv["intervals_counted"] == DAYS - ECM_DAY and abs(sv["predicted"] - pred) < 1e-3 and abs(sv["actual"] - act) < 1e-3
            assert abs(sv["savings"] - (pred - act)) < 1e-3 and sv["outside"] == 0
            # the true savings (10 % of what would have been used) lie inside the reported uncertainty
            true = sum(pump_kwh(i) / 0.9 * 0.1 for i in range(ECM_DAY, DAYS))
            assert abs(sv["savings"] - true) <= sv["uncertainty"]["absolute"], (sv["savings"], true, sv["uncertainty"])
            assert 8 < sv["savings_pct"] < 12
            # the engineer's workbook: the same figures from its own formulas
            raw = await asyncio.to_thread(_get, s.base + f"/api/energy/baselines/pump/workbook?from={f}&to={t}")
            assert raw[:2] == b"PK"
            if shutil.which("soffice") or shutil.which("libreoffice") or os.environ.get("OPCARE_REQUIRE_LIBREOFFICE"):
                sheets = await asyncio.to_thread(recalc, raw)
                assert {"Baseline", "Reporting"} <= set(sheets), sheets.keys()
                assert abs(label_value(sheets["Baseline"], "Intercept") - a) < 1e-6
                assert abs(label_value(sheets["Baseline"], "Coefficient: Water pumped") - bb) < 1e-9
                assert abs(label_value(sheets["Baseline"], "R²") - r2) < 1e-6
                tot = next(r for r in sheets["Reporting"] if r and r[0] == "Total")
                assert abs(float(tot[4]) - pred) < 1e-3 and abs(float(tot[5]) - sv["savings"]) < 1e-3
                assert abs(label_value(sheets["Reporting"], "Savings uncertainty ±") - sv["uncertainty"]["absolute"]) < 0.5
            # the data behind it, for the engineer
            st, data = await s.call("GET", f"/api/energy/baselines/pump/data?from={f}&to={t}", token="t-view")
            assert st == 200 and len(data["baseline_rows"]) == ECM_DAY and len(data["reporting_rows"]) == DAYS - ECM_DAY
    asyncio.run(scenario())


def _get(url):
    import urllib.request
    req = urllib.request.Request(url, headers={"Authorization": "Bearer t-view"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def test_balance_point_validity_enpis_and_a_restart():
    async def scenario():
        async with Stack() as s:
            d0 = await history(s)
            for m in METERS:
                await s.call("PUT", f"/api/energy/meters/{m['meter_id']}", body=m)
            # villas on cooling degree days, the balance point found by best fit: 22 °C, the data's own
            vb = {"baseline_id": "villas", "name": "Villas on weather", "interval": "day", "energy": [{"kind": "meter", "meter": "villas"}],
                  "variables": [{"name": "CDD", "source": {"kind": "cdd", "tag": "site.temp", "base": "auto"}}], "from": str(d0), "to": str(d0 + timedelta(days=DAYS))}
            st, b = await s.call("PUT", "/api/energy/baselines/villas", body=vb)
            assert st == 200, b
            assert b["model"]["cdd_base"] == 22.0 and b["model"]["r2"] > 0.999 and abs(b["model"]["beta"][1] - 40) < 0.5
            # a variable that explains nothing: the model is kept but marked not valid, with the reasons
            bad = {**baseline_doc(d0), "baseline_id": "weak", "variables": [{"name": "Lamp hours", "source": {"kind": "hours", "tag": "lamp.on"}},
                                                                             {"name": "Flow", "source": {"kind": "integral", "tag": "pump.flow"}}]}
            st, w = await s.call("PUT", "/api/energy/baselines/weak", body=bad)
            assert st == 400 and "vary" in w["error"]["message"], w                 # lamp hours are 12 every day: no model
            bad["variables"] = [{"name": "Temperature", "source": {"kind": "avg", "tag": "site.temp"}}]
            st, w = await s.call("PUT", "/api/energy/baselines/weak", body=bad)
            assert st == 200 and not w["model"]["valid"] and any("t-statistic" in r for r in w["model"]["reasons"]), w["model"]
            assert any("R²" in x for x in w["model"]["warnings"])
            # definitions are checked
            for broken in ({**vb, "interval": "week"}, {**vb, "energy": [{"kind": "meter", "meter": "nope"}]}, {**vb, "to": str(d0)},
                           {**vb, "variables": [{"name": "x", "source": {"kind": "cdd", "tag": "site.temp", "base": "auto"}}] * 2}):
                assert (await s.call("PUT", "/api/energy/baselines/x", body=broken))[0] == 400, broken
            # EnPIs: pump kWh per m³ (the integral of the flow in m³/h gives the m³ too), against the first 40 days
            enpi = {"enpi_id": "pump-kwh-m3", "name": "Pumping energy", "name_ar": "طاقة الضخ", "unit": "kWh/m³", "decimals": 3,
                    "numerator": [{"kind": "meter", "meter": "pump"}], "denominator": [{"kind": "counter", "tag": "pump.m3"}],
                    "base": {"from": str(d0), "to": str(d0 + timedelta(days=ECM_DAY))}}
            assert (await s.call("PUT", "/api/energy/enpis/pump-kwh-m3", body=enpi))[0] == 200
            per_day = {"enpi_id": "pump-kwh-day", "name": "Pump energy per day", "unit": "kWh/day", "numerator": [{"kind": "meter", "meter": "pump"}],
                       "denominator": [{"kind": "constant", "value": 1}], "per": [{"kind": "days"}]}
            assert (await s.call("PUT", "/api/energy/enpis/pump-kwh-day", body=per_day))[0] == 200
            f, t = d0 + timedelta(days=ECM_DAY), d0 + timedelta(days=DAYS)
            st, ev = await s.call("GET", f"/api/energy/enpis/values?from={f}&to={t}&interval=day", token="t-view")
            assert st == 200, ev
            e = {x["enpi_id"]: x for x in ev["enpis"]}["pump-kwh-m3"]
            base = sum(pump_kwh(i) for i in range(ECM_DAY)) / sum(pumped(i) for i in range(ECM_DAY))
            now = sum(pump_kwh(i) for i in range(ECM_DAY, DAYS)) / sum(pumped(i) for i in range(ECM_DAY, DAYS))
            assert abs(e["base_value"] - base) < 1e-6 and abs(e["value"] - now) < 1e-6
            assert abs(e["change_pct"] - (now - base) / base * 100) < 0.01 and e["change_pct"] < -5
            ratio = sum(x["saved_by_ratio"] for x in e["intervals"])            # the simple method: (base − EnPI) × m³
            assert abs(ratio - (base * sum(pumped(i) for i in range(ECM_DAY, DAYS)) - sum(pump_kwh(i) for i in range(ECM_DAY, DAYS)))) < 0.1
            d = {x["enpi_id"]: x for x in ev["enpis"]}["pump-kwh-day"]
            assert abs(d["intervals"][0]["value"] - pump_kwh(ECM_DAY)) < 1e-6
            assert (await s.call("PUT", "/api/energy/enpis/x", body={**enpi, "enpi_id": "x", "numerator": []}))[0] == 400
            assert (await s.call("GET", f"/api/energy/enpis/values?from={t}&to={f}", token="t-view"))[0] == 400
            # a restart keeps the definitions and the fitted models
            await s.platform.performance.load()
            assert set(s.platform.performance.baselines) == {"villas", "weak"} and s.platform.performance.baselines["villas"]["model"]["cdd_base"] == 22.0
            st, ov = await s.call("GET", "/api/energy/performance", token="t-view")
            assert {x["enpi_id"] for x in ov["enpis"]} == {"pump-kwh-m3", "pump-kwh-day"}
            assert (await s.call("DELETE", "/api/energy/baselines/weak"))[0] == 200 and "weak" not in s.platform.performance.baselines
    asyncio.run(scenario())
