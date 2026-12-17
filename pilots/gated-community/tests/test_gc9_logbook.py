"""GC.9 – the compound's shift logbooks (roadmap step 4.2).

Three logbooks with their own shifts:
- the gate guards: 12-hour shifts;
- the utilities control room: three 8-hour shifts;
- the maintenance workshop: working days only.

The test, with 45 days of history and booster pump P-1's bearing worn:
- Service gate 2 is forced open. The gate guards' summary of the current shift counts the alarm; the control room's
  counts it too, since it covers the whole site.
- The maintenance check opens work orders for the pumps. The control room's summary counts them; the gate guards'
  does not, since the pumps are not under the gates.
- A guard writes an open issue in Arabic. The next shift sees it carried over, and the guard closes it.
- The handover of the previous shift is signed once.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import json
import pathlib
import sys
import time
import urllib.error
import urllib.request

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))


def call(base, method, path, token="gc-eng", body=None):
    req = urllib.request.Request(base + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def test_compound_logbooks_summary_issue_and_handover():
    from pilot import Pilot

    async def run():
        async with Pilot(history_days=45, cameras=False, chargers=False, screens=False, wear={0: (40, 0.15)},
                         tokens={"gc-eng": {"user": "eng", "role": "engineer"}, "gc-guard": {"user": "guard.omar", "role": "operator"}}) as p:
            c = lambda *a, **k: asyncio.to_thread(call, p.base, *a, **k)            # noqa: E731
            st, ov = await c("GET", "/api/production")
            assert st == 200 and [a["area_id"] for a in ov["areas"]] == ["security", "control-room", "workshop"]
            _, sec0 = await c("GET", "/api/logbook/security")
            _, cr0 = await c("GET", "/api/logbook/control-room")
            # the gate is forced: the guards' summary counts the alarm
            p.twin.model.incident("gate_forced", gate="gate-2")
            t0 = time.time()
            while True:
                _, sec = await c("GET", "/api/logbook/security")
                if sec["summary"]["alarms"] > sec0["summary"]["alarms"] or time.time() - t0 > 60:
                    break
                await asyncio.sleep(1)
            assert sec["summary"]["alarms"] > sec0["summary"]["alarms"] and sec["summary"]["alarms_by_priority"].get("high"), sec["summary"]
            # the maintenance check opens work orders on the pumps: the control room's summary counts them, the guards' does not
            st, chk = await c("POST", "/api/maintenance/check")
            assert st == 200 and chk["opened"], chk
            _, cr = await c("GET", "/api/logbook/control-room")
            _, sec = await c("GET", "/api/logbook/security")
            assert cr["summary"]["work_orders_opened"] >= cr0["summary"]["work_orders_opened"] + len(chk["opened"]), cr["summary"]
            assert cr["summary"]["alarms"] > cr0["summary"]["alarms"]
            assert sec["summary"]["work_orders_opened"] == sec0["summary"]["work_orders_opened"] and "production" not in sec["summary"]
            # an open issue in Arabic, carried to the next shift, then closed
            st, e = await c("POST", "/api/logbook-entries", "gc-guard", {"area": "security", "text": "حاجز البوابة 2 لا يغلق بالكامل — تم إبلاغ الصيانة", "issue": True})
            assert st == 201 and e["shift"] == sec["shift"]["name"], e
            nxt = sec["next"]
            _, after = await c("GET", f"/api/logbook/security?date={nxt['date']}&shift={nxt['name']}")
            assert [x["entry_id"] for x in after["carried"]] == [e["entry_id"]]
            assert (await c("POST", f"/api/logbook-entries/{e['entry_id']}/close", "gc-guard", {"note": "Barrier motor reset"}))[0] == 200
            _, after = await c("GET", f"/api/logbook/security?date={nxt['date']}&shift={nxt['name']}")
            assert after["carried"] == []
            # the previous shift's handover, signed once
            prev = sec["previous"]
            st, sg = await c("POST", "/api/logbook/security/sign", "gc-guard", {"date": prev["date"], "shift": prev["name"]})
            assert st == 200 and sg["signed_by"] == "guard.omar"
            assert (await c("POST", "/api/logbook/security/sign", "gc-guard", {"date": prev["date"], "shift": prev["name"]}))[0] == 409
            assert (await c("POST", "/api/logbook/security/sign", "gc-guard", {"date": nxt["date"], "shift": nxt["name"]}))[0] == 409   # not over yet
            _, ar = await c("GET", "/api/production")
            assert next(a for a in ar["areas"] if a["area_id"] == "control-room")["shifts"][2]["name_ar"] == "الليلية"
    asyncio.run(run())
