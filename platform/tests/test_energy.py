"""Energy model (roadmap step 3.1): tariffs, meters, virtual meters, utility bills and their reconciliation.

The step's test: monthly totals within ±2 % of the utility bills. Readings with known increments are written; the
platform's consumption between two reading dates must equal the hand count, a bill 1 % off passes, one 5 % off fails,
an estimated bill is not counted, and the tariff applied to a bill's quantity must give the bill's amount. The tariff
engine is checked against hand-worked Egyptian bills (residential classes, water with sewage, net-metered solar,
time of use, demand and fees).

Run from the repository root:  python -m pytest platform/tests/test_energy.py -q
"""
import asyncio
from datetime import datetime, timedelta

import pytest

from test_alarms import Stack, iso  # noqa: F401  (puts platform/ on sys.path)
from daq_platform.energy import PRESETS, check_tariff, cost  # noqa: E402
from daq_platform.services import ApiError  # noqa: E402

P = {t["tariff_id"]: check_tariff(t) for t in PRESETS}
NET = {**PRESETS[1], "tariff_id": "com-net", "name": "Commercial, net metering", "export": {"mode": "net"}}     # solar: export offsets import
P["com-net"] = check_tariff(NET)


def total(tid, q, **kw):
    return cost(P[tid], q, **kw)["total"]


def test_presets_are_valid_and_carry_their_source():
    for t in PRESETS:
        assert check_tariff(t)["source"], t["tariff_id"]


def test_egyptian_residential_classes_by_hand():
    # class 1: 50 kWh at 0.68 + EGP 1;  class 2: 50 at 0.68, 30 at 0.98 + 2
    assert total("eg-res-2026-08", 50) == round(50 * 0.68 + 1, 2)
    assert total("eg-res-2026-08", 80) == round(50 * 0.68 + 30 * 0.98 + 2, 2)
    # 180 kWh: class 3, all at 1.15 + 6;  300: 200 at 1.15 and 100 at 1.73 + 11;  500: + 150 at 2.14 + 15
    assert total("eg-res-2026-08", 180) == round(180 * 1.15 + 6, 2)
    assert total("eg-res-2026-08", 300) == round(200 * 1.15 + 100 * 1.73 + 11, 2)
    assert total("eg-res-2026-08", 500) == round(200 * 1.15 + 150 * 1.73 + 150 * 2.14 + 15, 2)
    # above 650 kWh the support goes: all of it at one price
    assert total("eg-res-2026-08", 700) == round(700 * 2.41 + 25, 2)
    c = cost(P["eg-res-2026-08"], 1200)
    assert c["total"] == round(1200 * 2.74 + 40, 2) and c["class"] == 7
    # a monthly bill of 31 days is charged as it is; a week is scaled to its days
    assert total("eg-res-2026-08", 300, days=31) == total("eg-res-2026-08", 300)
    wk = cost(P["eg-res-2026-08"], 70, days=7)
    assert wk["scaled"] and wk["class"] == 4             # 70 kWh in a week is ~304 kWh a month: class 4's limits, scaled


def test_water_with_sewage_gas_and_mv_by_hand():
    # 35 m³: 10 at 2, 10 at 3, 10 at 4, 5 at 4.5 = 112.5; sewage 80 % = 90; service 15
    c = cost(P["eg-water-res-2026"], 35)
    assert c["energy"] == 112.5 and c["total"] == 217.5
    assert total("eg-gas-res", 25) == 62.5 and total("eg-gas-res", 45) == round(45 * 3.25, 2) and total("eg-gas-res", 80) == 300.0
    assert total("eg-mv-2026-04", 1_000_000) == 2_550_000.0


def test_solar_export_net_metering_and_feed_in():
    # import 900, export 300: 600 kWh billed, in the commercial class up to 600 kWh
    c = cost(P["com-net"], 900, export=300)
    assert c["billed"] == 600 and c["class"] == 3 and c["total"] == round(600 * 2.64 + 20, 2)
    # more exported than imported: nothing to pay for energy, the surplus carried as a credit
    c = cost(P["com-net"], 200, export=260)
    assert c["billed"] == 0 and c["carried"] == 60 and c["energy"] == 0
    feed = check_tariff({**PRESETS[2], "tariff_id": "feed", "export": {"mode": "price", "price": 1.0}})
    assert cost(feed, 1000, export=100)["total"] == round(1000 * 2.55 - 100, 2)


def test_time_of_use_demand_fees_and_surcharges():
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("Africa/Cairo")
    peak = int(datetime(2026, 11, 3, 18, tzinfo=tz).timestamp() * 1000)
    night = int(datetime(2026, 11, 3, 3, tzinfo=tz).timestamp() * 1000)
    c = cost(P["tou-template"], 20, hourly={peak: 10.0, night: 10.0}, tz=tz)
    assert {x["label"]: x["amount"] for x in c["lines"]} == {"Peak": 34.5, "Off-peak": 23.0} and c["total"] == 57.5
    # a weekday-only peak: Saturday evening is off-peak
    wk = check_tariff({**PRESETS[3], "tariff_id": "wk", "tou": {**PRESETS[3]["tou"], "periods": [{**PRESETS[3]["tou"]["periods"][0], "days": [0, 1, 2, 3, 6]}]}})
    sat = int(datetime(2026, 11, 7, 18, tzinfo=tz).timestamp() * 1000)
    assert cost(wk, 10, hourly={sat: 10.0}, tz=tz)["total"] == 23.0
    t = check_tariff({"tariff_id": "x", "name": "Contract", "utility": "electricity", "classes": [{"up_to": None, "blocks": [{"up_to": None, "price": 2}]}],
                      "demand": {"price": 50, "min_kw": 100}, "fixed": 30, "fees": [{"name": "Meter rent", "amount": 12.5}],
                      "surcharges": [{"name": "VAT", "percent": 14, "of": "subtotal"}]})
    c = cost(t, 1000, max_kw=80)                     # demand: 100 kW minimum, not 80
    assert c["total"] == round((2000 + 30 + 12.5 + 100 * 50) * 1.14, 2)


@pytest.mark.parametrize("bad, why", [
    ({"classes": []}, "classes"),
    ({"classes": [{"up_to": 100, "blocks": [{"up_to": None, "price": 1}]}]}, "last class"),
    ({"classes": [{"up_to": None, "blocks": [{"up_to": 50, "price": 1}]}]}, "cover"),
    ({"classes": [{"up_to": None, "blocks": [{"up_to": 50, "price": 1}, {"up_to": 40, "price": 2}, {"up_to": None, "price": 3}]}]}, "above"),
    ({"classes": [{"up_to": None, "blocks": [{"up_to": None, "price": -1}]}]}, "price"),
    ({"utility": "steam"}, "utility"),
    ({"utility": "water", "export": {"mode": "net"}}, "electricity"),
    ({"tou": {"periods": [{"name": "P", "from": "25:00", "to": "22:00", "price": 1}], "default_price": 1}}, "HH:MM"),
])
def test_tariffs_are_checked(bad, why):
    doc = {"tariff_id": "t", "name": "T", "utility": "electricity", "classes": [{"up_to": None, "blocks": [{"up_to": None, "price": 1}]}], **bad}
    with pytest.raises(ApiError) as e:
        check_tariff(doc)
    assert why in e.value.message


# ------------------------------------------------------------------------------------------------ the service
COUNTERS = [("el.import", "kWh"), ("el.export", "kWh"), ("el.kw", "kW"), ("w.inlet", "m3"), ("w.v1", "m3"), ("w.v2", "m3"), ("w.vx", "m3")]


async def history(s, days=12):
    """Hourly readings for `days` local days before today: import +10 kWh/h, export +2 kWh/h from 10:00 to 14:00, demand
    peaking at 75 kW at 19:00, water inlet +5 m³/h and two villas +2 m³/h each (so 1 m³/h is not billed)."""
    for t, unit in COUNTERS:
        await s.store.run(s.store._x, "INSERT INTO tags (tag_id, source_id, site_id, data_type, unit) VALUES (?, 'plc', 'ps', 'float', ?) ON CONFLICT (tag_id) DO NOTHING", (t, unit))
    tz = s.store.tz
    start_day = (datetime.now(tz) - timedelta(days=days)).date()
    start = int(datetime(start_day.year, start_day.month, start_day.day, tzinfo=tz).timestamp() * 1000)
    rows, reg = [], {"el.import": 50_000.0, "el.export": 100.0, "w.inlet": 9_000.0, "w.v1": 300.0, "w.v2": 700.0}
    for i in range(-3, days * 24):
        ts = start + i * 3_600_000 + 1_800_000                         # mid-hour readings
        hour = datetime.fromtimestamp(ts / 1000, tz).hour
        if i >= 0:
            reg["el.import"] += 10
            reg["el.export"] += 2 if 10 <= hour < 14 else 0
            reg["w.inlet"] += 5
            reg["w.v1"] += 2
            reg["w.v2"] += 2
        row = {**reg, "el.kw": 75.0 if hour == 19 else 30.0}
        rows += [{"t": t, "v": v, "q": 192, "ts": iso(ts), "rx": iso(ts)} for t, v in row.items()]
    await s.store.run(s.store.write_values, rows)
    await s.store.run(s.store.flush_rollups)
    return start_day


METERS = [
    {"meter_id": "main", "name": "Main meter", "name_ar": "العداد الرئيسي", "utility": "electricity", "tag": "el.import", "export_tag": "el.export",
     "demand_tag": "el.kw", "tariff_id": "com-net", "account": "123-456"},
    {"meter_id": "inlet", "name": "Water inlet", "name_ar": "عداد المياه الرئيسي", "utility": "water", "tag": "w.inlet", "tariff_id": "eg-water-res-2026"},
    {"meter_id": "villas", "name": "All villas", "name_ar": "كل الفيلات", "utility": "water", "kind": "virtual", "terms": [{"tags": "w.v*"}]},
    {"meter_id": "nrw", "name": "Water not billed", "name_ar": "مياه غير محاسب عليها", "utility": "water", "kind": "virtual", "terms": [{"meter": "inlet"}, {"meter": "villas", "factor": -1}]},
]


def test_meters_virtual_meters_and_usage_from_history():
    async def scenario():
        async with Stack() as s:
            d0 = await history(s)
            for t in PRESETS[:2] + PRESETS[4:5] + [NET]:
                r = await s.call("PUT", f"/api/energy/tariffs/{t['tariff_id']}", body=t)
                assert r[0] == 200, r
            for m in METERS:
                r = await s.call("PUT", f"/api/energy/meters/{m['meter_id']}", body=m)
                assert r[0] == 200, r
            # roles, loops, unknown references
            assert (await s.call("PUT", "/api/energy/meters/x", token="t-op", body=METERS[1]))[0] == 403
            r = await s.call("PUT", "/api/energy/meters/villas", body={**METERS[2], "terms": [{"meter": "nrw"}]})
            assert r[0] == 400 and "loop" in r[1]["error"]["message"], r
            assert (await s.call("PUT", "/api/energy/meters/y", body={**METERS[3], "meter_id": "y", "terms": [{"meter": "main"}]}))[0] == 400
            assert (await s.call("DELETE", "/api/energy/tariffs/com-net"))[0] == 409
            assert (await s.call("DELETE", "/api/energy/meters/villas"))[0] == 409
            # two whole local days: by hand 480 kWh, 16 kWh exported (4 h × 2 × 2 days), 240 m³, 192 m³ by the villas, 48 not billed
            f, t = d0 + timedelta(days=2), d0 + timedelta(days=4)
            st, u = await s.call("GET", f"/api/energy/usage?from={f}&to={t}", token="t-view")
            assert st == 200, u
            got = {m["meter_id"]: m for m in u["meters"]}
            assert got["main"]["quantity"] == 480 and got["main"]["export"] == 16 and got["main"]["max_kw"] == 75
            assert got["inlet"]["quantity"] == 240 and got["villas"]["quantity"] == 192 and got["villas"]["counters"] == 2   # w.vx: no history, not summed
            assert got["nrw"]["quantity"] == 48
            # the cost follows the tariff: two days are scaled from a month; net metering takes off the export
            c = got["main"]["cost"]
            assert c["billed"] == 464 and c["scaled"]
            assert got["villas"]["cost"] is None                   # no tariff: no cost
            # months: this month and the one before, consumption the same as the usage call
            st, mo = await s.call("GET", "/api/energy/monthly?months=2", token="t-view")
            assert st == 200 and len(mo["months"]) == 2 and mo["months"][-1]["partial"]
            st, ov = await s.call("GET", "/api/energy", token="t-view")
            assert {m["meter_id"] for m in ov["meters"]} == {"main", "inlet", "villas", "nrw"} and len(ov["presets"]) == len(PRESETS)
    asyncio.run(scenario())


def test_bills_reconcile_within_two_percent():
    async def scenario():
        async with Stack() as s:
            d0 = await history(s)
            for t in PRESETS[:1] + PRESETS[4:5]:
                await s.call("PUT", f"/api/energy/tariffs/{t['tariff_id']}", body=t)
            res_net = {**PRESETS[0], "tariff_id": "res-net", "export": {"mode": "net"}}
            await s.call("PUT", "/api/energy/tariffs/res-net", body=res_net)
            main = {**METERS[0], "tariff_id": "res-net"}
            for m in (main, METERS[1]):
                assert (await s.call("PUT", f"/api/energy/meters/{m['meter_id']}", body=m))[0] == 200
            f, t = d0 + timedelta(days=1), d0 + timedelta(days=11)        # 10 days: 2,400 kWh imported, 80 exported
            res = cost(check_tariff(res_net), 2400 * 1.01, export=80, days=10)
            assert res["billed"] == round(2400 * 1.01 - 80, 3)
            bills = [
                {"meter_id": "main", "from": str(f), "to": str(t), "quantity": round(2400 * 1.01, 1), "export": 80, "amount": res["total"], "number": "E-1"},
                {"meter_id": "inlet", "from": str(f), "to": str(f + timedelta(days=5)), "quantity": 600 * 1.05,
                 "amount": cost(P["eg-water-res-2026"], 630, days=5)["total"]},
                {"meter_id": "inlet", "from": str(f + timedelta(days=5)), "to": str(t), "quantity": 700, "estimated": True},
            ]
            assert (await s.call("POST", "/api/energy/bills", token="t-view", body=bills[0]))[0] == 403
            for b in bills:
                r = await s.call("POST", "/api/energy/bills", token="t-op", body=b)
                assert r[0] == 201, r
            st, rec = await s.call("GET", "/api/energy/reconcile", token="t-view")
            assert st == 200, rec
            rows = {b["bill_id"]: b for b in rec["bills"]}
            e = rows[f"main.{f}"]
            assert e["measured"] == 2400 and e["quantity_diff"] == -0.99 and e["measured_export"] == 80 and e["export_diff"] == 0
            assert e["amount_diff"] == 0 and e["status"] == "pass"
            w = rows[f"inlet.{f}"]
            assert w["measured"] == 600 and w["quantity_diff"] == round((600 - 630) / 630 * 100, 2) and w["status"] == "fail"
            assert rows[f"inlet.{f + timedelta(days=5)}"]["status"] == "estimated"
            assert rec["counted"] == 2 and rec["passed"] == 1 and rec["verdict"] is False
            # a wrong amount on the bill (the tariff does not give it) fails too; the corrected bill replaces it
            r = await s.call("POST", "/api/energy/bills", token="t-op", body={**bills[0], "amount": res["total"] * 1.03})
            assert r[0] == 201
            rec = (await s.call("GET", "/api/energy/reconcile", token="t-view"))[1]
            assert {b["bill_id"]: b for b in rec["bills"]}[f"main.{f}"]["status"] == "fail" and len(rec["bills"]) == 3
            await s.call("POST", "/api/energy/bills", token="t-op", body=bills[0])
            assert (await s.call("DELETE", f"/api/energy/bills/inlet.{f}", token="t-op"))[0] == 200
            rec = (await s.call("GET", "/api/energy/reconcile", token="t-view"))[1]
            assert rec["verdict"] is True and rec["counted"] == 1
            # bad bills
            for bad in ({**bills[0], "to": str(f)}, {**bills[0], "meter_id": "nope"}, {**bills[1], "export": 3}, {**bills[0], "quantity": -1}):
                assert (await s.call("POST", "/api/energy/bills", token="t-op", body=bad))[0] == 400, bad
            # tolerance setting, and what survives a restart
            assert (await s.call("PUT", "/api/energy/settings", body={"tolerance": 0.5}))[0] == 200
            await s.platform.energy.load()
            assert s.platform.energy.settings["tolerance"] == 0.5 and len(s.platform.energy.bills) == 2 and "main" in s.platform.energy.meters
            rec = (await s.call("GET", "/api/energy/reconcile", token="t-view"))[1]
            assert rec["verdict"] is False                             # 0.99 % is outside ±0.5 %
            # a cost preview for the tariff editor
            st, c = await s.call("POST", "/api/energy/cost", token="t-view", body={"tariff": PRESETS[4], "quantity": 35})
            assert st == 200 and c["total"] == 217.5
    asyncio.run(scenario())
