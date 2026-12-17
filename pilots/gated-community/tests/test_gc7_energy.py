"""GC.7 – the compound's energy model (roadmap step 3.1), on the twin with two months of history.

Step 3.1's test: monthly totals within ±2 % of the utility bills. The twin's utility reads its own meters on a reading
day each month and sends bills for the compound's accounts (11 kV intake, bulk water inlet, the clubhouse's two-way
meter with roof PV) and one resident's (villa C-012: electricity, water, gas). Every bill on a real reading agrees
with the platform within ±2 % (quantity, export, and the amount by the tariff); the estimated water bill is shown,
outside the tolerance, and not counted. Also: the virtual meters add up (losses ≈ 1.5 % of the intake, the villas
and the common services make up the transformers, water not billed is positive), the costs follow the Egyptian
tariffs, the clubhouse exports solar energy, and a bill typed in from paper with a wrong amount is caught.
Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import json
import pathlib
import sys
import urllib.request

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))


def call(base, method, path, token="gc-eng", body=None):
    req = urllib.request.Request(base + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def test_monthly_totals_agree_with_the_utility_bills():
    from pilot import Pilot
    import energy_model as EM

    async def run():
        async with Pilot(history_days=66, cameras=False, chargers=False, alarms=False, screens=False,
                         tokens={"gc-eng": {"user": "eng", "role": "engineer"}, "gc-op": {"user": "op", "role": "operator"}}) as p:
            en = p.platform.energy
            assert set(en.meters) == {m["meter_id"] for m in EM.meters()} and set(en.tariffs) == {t["tariff_id"] for t in EM.tariffs()}
            st, rec = await asyncio.to_thread(call, p.base, "GET", "/api/energy/reconcile")
            assert st == 200, rec
            by = {}
            for b in rec["bills"]:
                by.setdefault(b["meter_id"], []).append(b)
            assert set(by) == set(EM.ACCOUNTS) and all(len(v) >= 2 for v in by.values()), {k: len(v) for k, v in by.items()}
            # the test of the step: every bill on a real reading within ±2 %, quantity and amount
            for b in rec["bills"]:
                if b["estimated"]:
                    assert b["status"] == "estimated" and abs(b["quantity_diff"]) > 2, b
                    continue
                assert b["status"] == "pass", b
                assert abs(b["quantity_diff"]) <= 2 and abs(b["amount_diff"]) <= 2, b
                # the utility's meter reads err % off ours: the difference shows it
                # (the bill rounds to 0.1: on a few m³ of gas that alone is some tenths of a per cent)
                assert abs(b["quantity_diff"] + EM.ACCOUNTS[b["meter_id"]] * 100 / (1 + EM.ACCOUNTS[b["meter_id"]])) < 0.6 + 5 / b["billed"], b
            assert rec["verdict"] is True and rec["counted"] == len(rec["bills"]) - 1
            club = by["club-meter"][-1]
            assert club["billed_export"] and club["measured_export"] and abs(club["export_diff"]) <= 2      # solar sent back to the network
            # costs by the tariffs: the intake on the medium-voltage price, the villa in its residential class
            mv = by["mv-intake"][-1]
            assert mv["tariff_amount"] == round(mv["billed"] * 2.55, 2)
            villa = by["c012-elec"][-1]
            assert villa["cost"]["class"] >= 4 and villa["cost"]["lines"][-1]["kind"] == "fixed"
            # last month, the virtual meters
            st, mo = await asyncio.to_thread(call, p.base, "GET", "/api/energy/monthly?months=2", "gc-op")
            assert st == 200
            q = {m["meter_id"]: m["values"][0]["quantity"] for m in mo["meters"]}
            assert 0.010 < q["losses"] / q["mv-intake"] < 0.020, q                       # 11 kV and transformer losses ~1.5 %
            assert abs(q["villas-elec"] + q["common-elec"] - q["t1"] - q["t2"]) < 1
            assert q["nrw"] > 0 and abs(q["water-inlet"] - q["villas-water"] - q["buildings-water"] - q["nrw"]) < 0.01
            assert q["club-pv"] > 1000 and q["school-pv"] > 500                          # kWh from Wh counters
            cost = {m["meter_id"]: m["values"][0]["cost"] for m in mo["meters"]}
            assert cost["mv-intake"] == round(q["mv-intake"] * 2.55, 2) and cost["ev"] and cost["losses"] is None
            # a paper bill with a wrong amount (the tariff gives another), typed in by an operator: caught
            last = by["c012-gas"][-1]
            bad = {"meter_id": "c012-gas", "from": last["from"], "to": last["to"], "quantity": last["billed"], "amount": round(last["amount"] * 1.1, 2), "number": "TG-PAPER"}
            assert (await asyncio.to_thread(call, p.base, "POST", "/api/energy/bills", "gc-op", bad))[0] == 201
            rec = (await asyncio.to_thread(call, p.base, "GET", "/api/energy/reconcile"))[1]
            row = next(b for b in rec["bills"] if b["bill_id"] == f"c012-gas.{last['from']}")
            assert row["status"] == "fail" and row["source"] == "paper" and round(row["amount_diff"]) == -9 and rec["verdict"] is False
    asyncio.run(run())
