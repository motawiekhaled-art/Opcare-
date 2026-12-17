"""Gate 3 rehearsal on the twin: the developer accepts the compound's monthly carbon and ESG report.

The monthly carbon and ESG report names the developer's general manager as the person who accepts it. Sending it
gives him a link; he opens it with no account and reads the report. He asks for corrections: the
generator's refill on the 18th is missing. The operator types the receipt in, and the report is sent again with
Scope 1 higher by the hand-worked amount. He accepts it, and Gate 3 is passed. Run from the repository root:
python -m pytest pilots -q
"""
import asyncio
import json
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))


def call(base, method, path, token="gc-eng", body=None, form=None):
    data = json.dumps(body).encode() if body is not None else urllib.parse.urlencode(form).encode() if form is not None else None
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    headers["Content-Type"] = "application/json" if body is not None else "application/x-www-form-urlencoded"
    req = urllib.request.Request(base + path, method=method, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            raw = r.read()
            return r.status, json.loads(raw) if r.headers.get_content_type() == "application/json" else raw.decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_the_developer_accepts_the_monthly_report_after_a_correction():
    from pilot import Pilot

    async def run():
        async with Pilot(history_days=40, cameras=False, chargers=False, screens=False,
                         tokens={"gc-eng": {"user": "eng", "role": "engineer"}, "gc-op": {"user": "op", "role": "operator"}}) as p:
            tz = p.store.tz
            first = datetime.now(tz).date().replace(day=1)
            month = (first - timedelta(days=1)).strftime("%Y-%m")
            st, sent = await asyncio.to_thread(call, p.base, "POST", "/api/reports/monthly-esg/send", body={"month": month})
            assert st == 200 and sent["acceptance"]["origin"] == "report", sent
            link = sent["acceptance"]["links"][0]
            assert link["person_id"] == "gm"
            st, page = await asyncio.to_thread(call, p.base, "GET", link["path"], token=None)
            assert st == 200 and "Monthly carbon and ESG report" in page and "Scope 1" in page and 'id="accept"' in page
            st, page = await asyncio.to_thread(call, p.base, "POST", link["path"], token=None,
                                               form={"decision": "reject", "comment": "The generator refill on the 18th is missing."})
            assert st == 200
            st, acc = await asyncio.to_thread(call, p.base, "GET", "/api/acceptance")
            assert acc["gate"]["passed"] is False and acc["requests"][0]["status"] == "rejected"
            st, inv = await asyncio.to_thread(call, p.base, "GET", f"/api/energy/carbon/inventory?from={month}-01&to={first}")
            before = inv["totals"]["scope1"]
            # the correction: the missing receipt, typed in by the operator
            st, e = await asyncio.to_thread(call, p.base, "POST", "/api/energy/carbon/entries", token="gc-op",
                                            body={"source_id": "genset", "date": f"{month}-18", "quantity": 200, "document": "GEN-REFILL-18"})
            assert st == 201, e
            st, sent2 = await asyncio.to_thread(call, p.base, "POST", "/api/reports/monthly-esg/send", body={"month": month})
            st, run2 = await asyncio.to_thread(call, p.base, "GET", f"/api/report-runs/{sent2['run_id']}")
            s1 = run2["doc"]["sections"][0]["totals"]["scope1"]
            assert abs(s1 - before - 200 * 43.0 * 0.84 / 1000 * (74.1 + 0.003 * 29.8 + 0.0006 * 273) / 1000) < 1e-6
            st, page = await asyncio.to_thread(call, p.base, "POST", sent2["acceptance"]["links"][0]["path"], token=None, form={"decision": "accept", "comment": "Accepted."})
            assert st == 200
            st, acc = await asyncio.to_thread(call, p.base, "GET", "/api/acceptance")
            g = acc["gate"]
            assert g["passed"] and g["first_accepted"]["run_id"] == sent2["run_id"] and g["rejected"] == 1
    asyncio.run(run())
