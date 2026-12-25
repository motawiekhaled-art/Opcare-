"""GC.30 – AI operations (roadmap step 9.3) on the twin: drafts that a person approves.

Zone C of Opcare Gardens loses its power: some fifty villa alarms in a minute. A triage draft makes itself: a power
loss, grouped by villa, with the first checks; the control-room operator acknowledges the burst by approving it.
Booster pump P-2 trips and stays tripped for half an hour with nobody on it: a work-order draft makes itself, and the
operator approves it to the electrician. At the end of the shift the operator asks for the handover, adds a line and
approves it into the control room's logbook. The utility offers an 11 kV time-of-use tariff; the engineer asks what
moving the booster pumps out of the peak would save over the last 7 days of the twin, and approves the schedule as
a work order. Nothing is written to the equipment. With no language model the drafts are the rule text.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import pathlib
import sys
import time

HERE = pathlib.Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
for p in (HERE, ROOT / "platform" / "tests", ROOT / "platform"):
    sys.path.insert(0, str(p))


def test_ai_operations_on_the_twin():
    from pilot import Pilot
    from test_config_screens import http

    async def run():
        async with Pilot(cameras=False, chargers=False, login_hint=False, history_days=8, screens=False) as p:
            ao, al = p.platform.aiops, p.platform.alarms
            ao.settings["auto"] = False                                       # the test runs the scan itself
            call = lambda m, path, tok=None, body=None: asyncio.to_thread(http, m, p.base + path, tok, body)   # noqa: E731
            st, r = await call("POST", "/api/login", None, {"username": "admin", "password": p.admin_password})
            tok = r["token"]
            # 1. zone C loses its power: a burst, triaged as a power loss
            zone_c = p.twin.community.zone("c")
            p.twin.model.incident("power_cut", zone="c")
            t0 = time.time()
            while time.time() - t0 < 60:
                if sum(1 for a in al.alarms.values() if a["rule_id"] == "villa-power-off" and a["active"]) >= len(zone_c):
                    break
                await asyncio.sleep(1)
            else:
                raise AssertionError("zone C's villas never all raised villa-power-off")
            ao.settings["auto"] = True
            made = await ao.scan()
            tri = [d for d in made if d["kind"] == "triage"]
            assert len(tri) == 1, made
            d = tri[0]
            assert d["facts"]["cause"]["kind"] == "power" and d["facts"]["alarms"] >= len(zone_c), d["facts"]
            assert d["facts"]["groups"][0]["alarms"] >= len(zone_c), d["facts"]["groups"]           # zone C as one line, not 50
            assert "generator" in d["text"] and "انقطاع كهرباء" in d["text_ar"] and d["model"] is None
            st, r = await call("POST", f"/api/aiops/drafts/{d['draft_id']}/approve", tok, {"ack": True})
            assert st == 200 and r["result"]["acknowledged"] >= len(zone_c), r
            assert all(a["acked"] for a in al.alarms.values() if a["rule_id"] == "villa-power-off" and a["active"])
            p.twin.model.clear("power_cut")
            # 2. P-2 trips and stays tripped: a work-order draft, approved to the electrician
            p.twin.model.incident("pump_trip", pump=1)
            t0 = time.time()
            while time.time() - t0 < 60:
                trip = next((a for a in al.alarms.values() if a["rule_id"] == "pump-trip" and a["active"]), None)
                if trip:
                    break
                await asyncio.sleep(1)
            else:
                raise AssertionError("P-2 never raised pump-trip")
            trip["activated_ms"] -= 31 * 60_000
            wo = [x for x in await ao.scan() if x["kind"] == "work_order"]
            assert len(wo) == 1 and wo[0]["alarm_id"] == trip["alarm_id"] and wo[0]["facts"]["trade"] == "electrician", wo
            assert wo[0]["title"].startswith("Find why it tripped and restart it")
            st, r = await call("POST", f"/api/aiops/drafts/{wo[0]['draft_id']}/approve", tok, {"assignee": "electrician"})
            assert st == 200, r
            st, w = await call("GET", f"/api/work-orders/{r['result']['work_order']}", tok)
            assert w["alarm_id"] == trip["alarm_id"] and w["assignee"] == "electrician" and w["priority"] == "high", w
            p.twin.model.clear("pump_trip")
            # 3. the shift handover, into the control room's logbook
            st, h = await call("POST", "/api/aiops/drafts", tok, {"kind": "handover", "area": "control-room"})
            assert st == 201, h
            assert h["facts"]["alarms_came_on"] >= len(zone_c) + 1 and h["facts"]["work_orders_opened"] >= 1, h["facts"]
            st, r = await call("POST", f"/api/aiops/drafts/{h['draft_id']}/approve", tok, {"text": h["text"] + "\nZone C supply restored by the utility."})
            assert st == 200 and r["result"]["area"] == "control-room", r
            v = await p.platform.production.shift_view("control-room")
            assert any(e["text"].endswith("Zone C supply restored by the utility.") for e in v["entries"])
            # 4. a time-of-use offer: what moving the booster pumps out of the peak would save
            tpl = next(t for t in p.platform.energy.tariffs.values() if t.get("tou"))
            await p.platform.energy.save_tariff({**{k: v for k, v in tpl.items() if k not in ("updated", "updated_by")}, "tariff_id": "mv-tou-offer",
                                                 "name": "11 kV time of use (utility offer)"}, "admin")
            st, r = await call("PUT", "/api/aiops/settings", tok, {"tariff_id": "mv-tou-offer"})
            assert st == 200 and r["tariff_id"] == "mv-tou-offer", r
            st, sc = await call("POST", "/api/aiops/drafts", tok, {"kind": "schedule", "days": 7})
            assert st == 201, sc
            names = {i["name"] for i in sc["items"]}
            assert any(n.startswith("Booster pump P-") for n in names) and "Station header and analysers" not in names, names   # not counted twice
            assert sc["facts"]["tariff"] == "11 kV time of use (utility offer)" and sc["facts"]["saving_month_total"] > 0
            assert all(i["peak_kwh_day"] > 0 and i["move_kwh_day"] < i["peak_kwh_day"] for i in sc["items"])
            st, r = await call("POST", f"/api/aiops/drafts/{sc['draft_id']}/approve", tok, {})
            assert st == 200 and r["result"]["work_order"], r
            # nothing was written to the equipment: no command was sent
            assert await p.store.run(p.store.command_docs, "command") == [] and p.platform.commands.commands == {}
    asyncio.run(run())
