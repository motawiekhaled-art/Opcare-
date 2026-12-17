"""Report acceptance (roadmap Gate 3): a customer accepts its monthly energy and carbon report.

The flow, end to end:
- a monthly report with the carbon section is made and sent for acceptance;
- the customer opens the link with no account, reads the report and downloads its PDF, and asks for corrections with
  a comment;
- the corrected report is sent again and the customer accepts it;
- Gate 3 is then passed.

Also checked:
- a link that is not valid, or that has already been answered;
- an Arabic page for an Arabic-speaking person;
- the message with the link queued in the notification outbox;
- a report whose definition names who accepts it, which asks on every send;
- roles, and what a restart keeps.

Run from the repository root:  python -m pytest platform/tests/test_acceptance.py -q
"""
import asyncio
import re
import urllib.error
import urllib.parse
import urllib.request

from test_carbon import Stack, setup  # noqa: F401  (puts platform/ on sys.path)

ESG = {"report_id": "esg", "name": "Monthly energy and carbon report", "name_ar": "التقرير الشهري للطاقة والكربون", "period": "month", "send_at": "08:00",
       "sections": [{"type": "carbon", "title": "Greenhouse gases", "title_ar": "غازات الاحتباس الحراري"}],
       "delivery": {"people": [], "channels": ["email"], "formats": ["pdf"]}}


def raw(method, url, data=None):
    req = urllib.request.Request(url, method=method, data=None if data is None else urllib.parse.urlencode(data).encode(),
                                 headers={"Content-Type": "application/x-www-form-urlencoded"} if data is not None else {})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read(), {k.lower(): v for k, v in r.headers.items()}
    except urllib.error.HTTPError as e:
        return e.code, e.read(), {k.lower(): v for k, v in e.headers.items()}


def test_the_customer_asks_for_corrections_then_accepts_and_gate3_passes():
    async def scenario():
        async with Stack() as s:
            f, t = await setup(s)
            for p in ({"person_id": "dev", "name": "Mona Farid", "email": "mona@developer.example", "language": "en"},
                      {"person_id": "gm", "name": "Karim Adel", "name_ar": "كريم عادل", "whatsapp": "+201000000033", "language": "ar"}):
                assert (await s.call("POST", "/api/notify/people", body=p))[0] == 201
            assert (await s.call("PUT", "/api/notify/settings", token="t-admin", body={"public_url": "https://opcare.compound.example"}))[0] == 200
            assert (await s.call("POST", "/api/reports", body=ESG))[0] in (200, 201)
            rp = s.platform.reports
            run = await rp.run("esg", s.platform.energy.local(f), s.platform.energy.local(t), None, "manual")
            assert (await s.call("POST", f"/api/report-runs/{run['run_id']}/acceptance", token="t-op", body={"people": ["dev"]}))[0] == 403
            assert (await s.call("POST", f"/api/report-runs/{run['run_id']}/acceptance", body={"people": ["nobody"]}))[0] == 400
            st, req = await s.call("POST", f"/api/report-runs/{run['run_id']}/acceptance", body={"people": ["dev", "gm"]})
            assert st == 201, req
            links = {x["person_id"]: x["path"] for x in req["links"]}
            assert all(re.fullmatch(r"/r/[A-Za-z0-9_-]{20,}", p) for p in links.values())
            # the messages with the links, in the outbox
            out = [m for m in s.platform.notify.outbox if m.get("content", {}).get("payload", {}).get("type") == "acceptance"]
            assert {(m["person_id"], m["channel"]) for m in out} == {("dev", "email"), ("gm", "whatsapp")}
            assert any("https://opcare.compound.example/r/" in m["content"]["text"] for m in out)
            assert any(m["content"]["subject"].startswith("مطلوب اعتماد التقرير") for m in out if m["person_id"] == "gm")
            # the customer's page: no account needed
            st, page, hdr = await asyncio.to_thread(raw, "GET", s.base + links["dev"])
            html = page.decode()
            assert st == 200 and "Monthly energy and carbon report" in html and "Scope 1" in html and 'id="accept"' in html
            assert hdr.get("cache-control") == "no-store" and hdr.get("x-frame-options") == "DENY"
            pdf_path = re.search(r'href="(/r/[^"]+format=pdf[^"]*)"', html).group(1).replace("&amp;", "&")
            st, pdf, _ = await asyncio.to_thread(raw, "GET", s.base + pdf_path)
            assert st == 200 and pdf[:5] == b"%PDF-"
            st, page, _ = await asyncio.to_thread(raw, "GET", s.base + links["gm"])
            assert 'dir="rtl"' in page.decode() and "اعتماد التقرير" in page.decode() and "النطاق 1" in page.decode()
            assert (await asyncio.to_thread(raw, "GET", s.base + "/r/not-a-real-token-at-all-xxxx"))[0] == 404
            # corrections requested: a comment is required
            st, page, _ = await asyncio.to_thread(raw, "POST", s.base + links["dev"], {"decision": "reject", "comment": ""})
            assert st == 400 and "Say what should be corrected" in page.decode()
            st, page, _ = await asyncio.to_thread(raw, "POST", s.base + links["dev"], {"decision": "reject", "comment": "Please add the solar figure for the school."})
            assert st == 200 and "corrected report will follow" in page.decode()
            assert (await asyncio.to_thread(raw, "POST", s.base + links["dev"], {"decision": "accept"}))[0] == 409
            st, acc = await s.call("GET", "/api/acceptance", token="t-view")
            assert acc["requests"][0]["status"] == "rejected" and acc["gate"]["passed"] is False and acc["gate"]["rejected"] == 1
            dev = next(p for p in acc["requests"][0]["people"] if p["person_id"] == "dev")
            assert dev["comment"].startswith("Please add") and "token_hash" not in dev and "ip" not in dev
            # the corrected report, sent again: accepted by both
            run2 = await rp.run("esg", s.platform.energy.local(f), s.platform.energy.local(t), None, "manual")
            st, req2 = await s.call("POST", f"/api/report-runs/{run2['run_id']}/acceptance", body={"people": ["dev", "gm"]})
            for pid, path in ((x["person_id"], x["path"]) for x in req2["links"]):
                st, page, _ = await asyncio.to_thread(raw, "POST", s.base + path, {"decision": "accept", "comment": "Agreed." if pid == "dev" else ""})
                assert st == 200, page
            st, acc = await s.call("GET", "/api/acceptance", token="t-view")
            g = acc["gate"]
            assert g["passed"] and g["first_accepted"]["run_id"] == run2["run_id"] and acc["requests"][0]["status"] == "accepted"
            # a report that names who accepts it asks on every send
            await s.call("PUT", "/api/reports/esg", body={**ESG, "delivery": {"people": ["dev"], "channels": ["email"], "formats": ["pdf"]}, "acceptance": {"people": ["dev"], "due_days": 7}})
            run3 = await rp.run("esg", s.platform.energy.local(f), s.platform.energy.local(t), None, "schedule", deliver=True)
            assert run3["acceptance"]["origin"] == "schedule" and [x["person_id"] for x in run3["acceptance"]["links"]] == ["dev"]
            # a restart keeps the requests and the links work
            await s.platform.acceptance.load()
            assert len(s.platform.acceptance.requests) == 3 and s.platform.acceptance.gate()["passed"]
            path3 = run3["acceptance"]["links"][0]["path"]
            assert (await asyncio.to_thread(raw, "GET", s.base + path3))[0] == 200
    asyncio.run(scenario())
