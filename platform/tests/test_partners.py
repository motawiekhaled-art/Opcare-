"""Roadmap step 7.3: the partner portal, training, the certification exam and certificates.
Run from the repository root:  python -m pytest platform/tests/test_partners.py -q
"""
import asyncio
import json
import pathlib
import sys
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "connectors/sdk-python"):
    sys.path.insert(0, str(ROOT / p))

from daq_platform.licensing import sign  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from daq_platform.training import Training, load_banks  # noqa: E402
from test_tenancy import PW, Stack, setup  # noqa: E402

DEV_KEY = (ROOT / "tools" / "licensing" / "development-signing-key.pem").read_bytes()


def raw(base, path, token=None):
    req = urllib.request.Request(base + path, headers={"Authorization": f"Bearer {token}"} if token else {})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.headers.get("Content-Type"), r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type"), e.read()


def right_answers(store, aid):
    """What a perfect candidate would answer (the test reads the server's own record and bank)."""
    a = store.get_record("exam_attempt", aid)
    bank = {q["id"]: q for q in load_banks()[a["track"]]["questions"]}
    return {x["id"]: x["order"].index(bank[x["id"]]["answer"]) for x in a["questions"]}


def test_banks_are_sound():
    banks = load_banks()
    assert set(banks) == {"operator", "engineer", "developer"}
    from daq_platform.manuals import Library
    lib = Library(ROOT / "docs" / "manuals")
    for t, b in banks.items():
        assert len(b["questions"]) >= b["draw"] >= 15 and b["pass_pct"] == 80, t
        ids = [q["id"] for q in b["questions"]]
        assert len(set(ids)) == len(ids), t
        for q in b["questions"]:
            assert len(q["options"]) == 4 and len(set(q["options"])) == 4 and 0 <= q["answer"] < 4, q["id"]
            m, cid = q["ref"].split("/")
            assert lib.chapter(m, "en", cid), q["ref"]              # every question points at the chapter that answers it
        for mod in b["course"]["modules"]:
            for ref in mod["chapters"]:
                assert lib.chapter(*[ref.split("/")[0], "en", ref.split("/")[1]]), ref
        assert b["course"]["labs"] and all(lab["steps"] and lab["expect"] for lab in b["course"]["labs"])


def test_exam_rules_and_certificate_offline():
    """The exam engine on its own: draw, shuffle, grading, retake wait, lateness, signature, revocation, PDF."""
    async def run():
        st = Store("sqlite://:memory:")
        now = [1_798_000_000_000]
        tr = Training(st, clock=lambda: now[0])
        who = {"user": "mona", "name": "Mona Adel", "scope": None, "partner": None}
        paper = await tr.start("operator", who)
        assert len(paper["questions"]) == 20 and all("answer" not in q for q in paper["questions"])
        try:
            await tr.start("operator", who)
            assert False
        except Exception as e:
            assert getattr(e, "status", None) == 409
        # a wrong paper fails; the next try waits a day
        res = await tr.submit(paper["attempt_id"], {}, who)
        assert res["state"] == "failed" and res["score"] == 0 and res["certificate"] is None
        assert all("read" in v for v in res["topics"].values()) and "answers" not in json.dumps(res)
        try:
            await tr.start("operator", who)
            assert False
        except Exception as e:
            assert e.status == 429
        now[0] += 24 * 3600 * 1000 + 1
        paper = await tr.start("operator", who)
        good = right_answers(st, paper["attempt_id"])
        bad = dict(good)
        for k in list(bad)[:5]:                                  # 15 of 20 = 75 %: below the pass mark
            bad[k] = (bad[k] + 1) % 4
        res = await tr.submit(paper["attempt_id"], bad, who)
        assert res["state"] == "failed" and res["score"] == 75
        now[0] += 24 * 3600 * 1000 + 1
        paper = await tr.start("operator", who)
        good = right_answers(st, paper["attempt_id"])
        for k in list(good)[:4]:                                 # 16 of 20 = 80 %: a pass
            good[k] = (good[k] + 1) % 4
        try:
            await tr.submit(paper["attempt_id"], good, {**who, "user": "someone-else"})
            assert False
        except Exception as e:
            assert e.status == 404
        res = await tr.submit(paper["attempt_id"], good, who)
        assert res["state"] == "passed" and res["score"] == 80
        cert = res["certificate"]
        assert cert["name"] == "Mona Adel" and cert["title"] == "Certified operator" and cert["valid_until"][:4] == str(int(cert["issued"][:4]) + 2)
        try:
            await tr.submit(paper["attempt_id"], good, who)
            assert False
        except Exception as e:
            assert e.status == 409                               # once only
        v = await tr.verify(cert["cert_id"])
        assert v["valid"] and v["reason"] == "genuine and in force"
        # a second instance on the same database (a restart) still verifies: the key is kept
        assert (await Training(st, clock=lambda: now[0]).verify(cert["cert_id"]))["valid"]
        # tampering is caught
        c = st.get_record("certificate", cert["cert_id"])
        st.save_record("certificate", cert["cert_id"], "mona", {**c, "name": "Someone Else"})
        v = await tr.verify(cert["cert_id"])
        assert not v["valid"] and "altered" in v["reason"]
        st.save_record("certificate", cert["cert_id"], "mona", c)
        # expiry and revocation
        assert not (await Training(st, clock=lambda: now[0] + 3 * 365 * 86400_000).verify(cert["cert_id"]))["valid"]
        await tr.revoke(cert["cert_id"], "exam taken by someone else", "khaled")
        v = await tr.verify(cert["cert_id"])
        assert not v["valid"] and v["reason"].startswith("revoked")
        assert (await tr.verify("OPC-2026-NOPE"))["valid"] is False
        # a late paper fails whatever it says
        paper = await tr.start("engineer", who)
        now[0] += 41 * 60_000 + 61_000
        res = await tr.submit(paper["attempt_id"], right_answers(st, paper["attempt_id"]), who)
        assert res["state"] == "failed" and res["late"]
        pdf = tr.pdf(c, "https://daq.example.com/verify/" + c["cert_id"])
        assert pdf.startswith(b"%PDF")
        st.close()
    asyncio.run(run())


def test_partner_portal_and_training_through_the_api():
    async def run():
        async with Stack() as s:
            tok = await setup(s)
            staff = tok["staff"]
            # Opcare's staff: a partner that owns customer acme, with an admin and an engineer
            st, r = await s.call("PUT", "/api/partners/nile", staff, {"name": "Nile Integrators", "tier": "certified", "country": "Egypt", "tenants": ["acme"]})
            assert st == 200 and r["customers"] == [{"tenant_id": "acme", "name": "Zq Developments"}], r
            st, r = await s.call("PUT", "/api/partners/delta", staff, {"name": "Delta", "tenants": ["acme"]})
            assert st == 409                                              # a customer belongs to one partner
            st, r = await s.call("PUT", "/api/partners/delta", staff, {"name": "Delta", "tenants": ["nope"]})
            assert st == 400
            for u, role in (("nile-admin", "admin"), ("nile-eng", "engineer")):
                st, r = await s.call("POST", "/api/partners/nile/people", staff, {"username": u, "name": u.title(), "password": PW,
                                                                                "partner_role": role, "must_change_password": False})
                assert st == 201 and r["partner"] == "nile", r
            pa, pe = await s.login("nile-admin"), await s.login("nile-eng")
            # the partner's people: their portal, nothing else
            st, r = await s.call("GET", "/api/partner", pa)
            assert st == 200 and r["partner"]["tier"] == "certified" and [c["tenant_id"] for c in r["customers"]] == ["acme"]
            acme = r["customers"][0]
            assert acme["sites"][0]["site"] == "zqa" and acme["sites"][0]["tags"] == 0 and acme["sites"][0]["sources"] == 0   # licensed tags come from sources
            assert {p["username"] for p in acme["people"]} == {"acme-admin", "acme-op"} and sorted(r["team"]) == ["nile-admin", "nile-eng"]
            for path in ("/api/partners", "/api/licence-requests", "/api/tenants", "/api/users", "/api/audit", "/api/licence"):
                st, r = await s.call("GET", path, pa)
                assert st == 403, (path, st, r)
            for path in ("/api/sources", "/api/alarms", "/api/tags"):        # routes that serve customers: a tenant with no sites sees nothing
                st, r = await s.call("GET", path, pa)
                assert st == 200 and not (r if isinstance(r, list) else [v for v in r.values() if isinstance(v, list) and v]), (path, r)
            st, r = await s.call("GET", "/api/me", pa)
            assert st == 200 and r["tenant"]["tenant_id"] == "partner:nile" and "licence" not in r
            st, r = await s.call("GET", "/api/docs", pa)
            assert [m["manual"] for m in r["manuals"]] == ["operator", "admin", "integrator", "roles"]   # partners get the integrator manual
            # customers' people of the partner's own customers only
            st, r = await s.call("POST", "/api/partner/customers/acme/people", pa, {"username": "acme-night", "name": "Night shift", "password": PW,
                                                                                  "roles": [{"asset": "zqa-ps", "role": "operator"}], "must_change_password": False})
            assert st == 201 and r["tenant"] == "acme", r
            st, r = await s.call("POST", "/api/partner/customers/bolt/people", pa, {"username": "x-bolt", "name": "X", "password": PW,
                                                                                  "roles": [{"asset": "*", "role": "viewer"}]})
            assert st == 404
            st, r = await s.call("POST", "/api/partner/customers/acme/people", pe, {"username": "eng-try", "name": "X", "password": PW,
                                                                                  "roles": [{"asset": "*", "role": "viewer"}]})
            assert st == 403                                              # a partner engineer does not manage people
            st, r = await s.call("PUT", "/api/partner/customers/acme/people/acme-night", pa, {"roles": [{"asset": "*", "role": "viewer"}]})
            assert st == 200 and r["roles"] == [{"asset": "*", "role": "viewer"}]
            st, r = await s.call("PUT", "/api/partner/customers/acme/people/bolt-view", pa, {"active": False})
            assert st == 404
            night = await s.login("acme-night")
            st, r = await s.call("GET", "/api/me", night)
            assert r["tenant"]["tenant_id"] == "acme"
            st, r = await s.call("PUT", "/api/partner/customers/acme/people/acme-night", pa, {"active": False})
            assert st == 200
            st, r = await s.call("GET", "/api/me", night)
            assert st == 401                                              # disabled: the session ends
            # licence requests: the partner asks, Opcare's staff issue a file signed offline
            st, r = await s.call("POST", "/api/partner/licence-requests", pe, {"tenant": "acme", "sites": [{"site": "zqa", "tier": "5k"}],
                                                                             "add_ons": ["analytics"], "months": 12, "note": "pilot year"})
            assert st == 201 and r["state"] == "requested", r
            rid = r["request_id"]
            st, r = await s.call("POST", "/api/partner/licence-requests", pe, {"tenant": "bolt", "sites": [{"site": "bet", "tier": "5k"}]})
            assert st == 404
            st, r = await s.call("POST", "/api/partner/licence-requests", pe, {"tenant": "acme", "sites": [{"site": "zqa", "tier": "7k"}]})
            assert st == 400
            st, r = await s.call("POST", f"/api/licence-requests/{rid}/decide", pa, {"action": "refuse", "reason": "no"})
            assert st == 403                                              # partners never decide
            st, r = await s.call("GET", f"/api/partner/licence-requests/{rid}/file", pa)
            assert st == 409
            forged = sign({"format": 1, "licence_id": "OPC-ACME-1", "customer": "Zq Developments", "issued": "2026-12-23", "valid_from": "2026-12-23",
                           "valid_until": "2027-02-20", "sites": [{"site": "zqa", "tier": "5k"}], "add_ons": ["analytics"], "grace_days": 30}, DEV_KEY, "opcare-dev-1")
            bad = {**forged, "licence": {**forged["licence"], "valid_until": "2030-01-01"}}
            st, r = await s.call("POST", f"/api/licence-requests/{rid}/decide", staff, {"action": "issue", "licence": bad})
            assert st == 400 and r["error"]["code"] == "LICENCE_INVALID"
            st, r = await s.call("POST", f"/api/licence-requests/{rid}/decide", staff, {"action": "issue", "licence": forged})
            assert st == 200 and r["state"] == "issued" and r["licence_id"] == "OPC-ACME-1" and r["development"], r
            st, r = await s.call("POST", f"/api/licence-requests/{rid}/decide", staff, {"action": "refuse", "reason": "changed my mind"})
            assert st == 409
            st, r = await s.call("GET", f"/api/partner/licence-requests/{rid}/file", pe)
            assert st == 200 and r["signature"] == forged["signature"]
            st, r = await s.call("GET", "/api/partner", pa)
            assert r["licence_requests"][0]["state"] == "issued" and "licence_file" not in r["licence_requests"][0]
            # staff can look at one partner's portal; customers cannot reach it at all
            st, r = await s.call("GET", "/api/partner?partner=nile", staff)
            assert st == 200 and r["partner"]["name"] == "Nile Integrators"
            st, r = await s.call("GET", "/api/partner", tok["acme-admin"])
            assert st == 403
            st, r = await s.call("GET", "/api/partner", tok["machine"])
            assert st == 403
            # training: the partner engineer passes the developer exam; the certificate checks out in public
            st, r = await s.call("GET", "/api/training", pe)
            assert st == 200 and {c["track"] for c in r["courses"]} == {"operator", "engineer", "developer"} and r["attempts"] == []
            st, paper = await s.call("POST", "/api/training/exams/developer/start", pe)
            assert st == 201 and len(paper["questions"]) == 16 and "answer" not in json.dumps(paper)
            st, r = await s.call("GET", f"/api/training/attempts/{paper['attempt_id']}", pa)
            assert st == 404                                              # someone else's paper
            st, r = await s.call("POST", "/api/training/exams/developer/start", tok["machine"])
            assert st == 403
            answers = await s.store.run(right_answers, s.store, paper["attempt_id"])
            st, r = await s.call("POST", f"/api/training/attempts/{paper['attempt_id']}/submit", pe, {"answers": answers})
            assert st == 200 and r["state"] == "passed" and r["score"] == 100, r
            cert = r["certificate"]
            assert cert["organisation"] == "Nile Integrators" and cert["title"] == "Certified connector developer"
            st, ct, body = await asyncio.to_thread(raw, s.base, f"/api/certificates/{cert['cert_id']}/verify")       # no token
            assert st == 200 and json.loads(body)["valid"] and "signature" not in json.loads(body)
            st, ct, body = await asyncio.to_thread(raw, s.base, f"/verify/{cert['cert_id']}")
            assert st == 200 and b"Valid" in body and b"Nile Integrators" in body
            st, ct, body = await asyncio.to_thread(raw, s.base, "/verify/OPC-2026-00000000")
            assert st == 200 and b"Not valid" in body
            st, ct, body = await asyncio.to_thread(raw, s.base, f"/api/training/certificates/{cert['cert_id']}/pdf", pe)
            assert st == 200 and ct == "application/pdf" and body.startswith(b"%PDF")
            st, ct, body = await asyncio.to_thread(raw, s.base, f"/api/training/certificates/{cert['cert_id']}/pdf", pa)
            assert st == 200                                              # the partner's admin may print the team's certificates
            st, ct, body = await asyncio.to_thread(raw, s.base, f"/api/training/certificates/{cert['cert_id']}/pdf", tok["acme-op"])
            assert st == 404
            st, r = await s.call("GET", "/api/partner", pa)
            assert [c["cert_id"] for c in r["certificates"]] == [cert["cert_id"]]
            st, r = await s.call("POST", f"/api/training/certificates/{cert['cert_id']}/revoke", pa, {"reason": "x"})
            assert st == 403
            st, r = await s.call("POST", f"/api/training/certificates/{cert['cert_id']}/revoke", staff, {"reason": "test revocation"})
            assert st == 200 and r["revoked"]["reason"] == "test revocation"
            st, ct, body = await asyncio.to_thread(raw, s.base, f"/api/certificates/{cert['cert_id']}/verify")
            assert not json.loads(body)["valid"]
            # a customer's operator may train and certify too
            st, paper = await s.call("POST", "/api/training/exams/operator/start", tok["acme-op"])
            assert st == 201
            # deleting a partner with people is refused
            st, r = await s.call("DELETE", "/api/partners/nile", staff)
            assert st == 409
            st, r = await s.call("GET", "/api/audit?limit=500", staff)
            assert st == 200
            acts = {e.get("action") for e in (r if isinstance(r, list) else r.get("entries") or r.get("events") or [])}
            assert {"partner.save", "licence.request", "licence.request.issued", "certificate.issue", "certificate.revoke", "exam.submit"} <= acts, acts
    asyncio.run(run())


def test_manuals_training_and_portal_in_a_browser():
    import pytest
    pw = pytest.importorskip("playwright.async_api")
    shots = pathlib.Path("/tmp/opcare-7-3")
    shots.mkdir(exist_ok=True)

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            tok = await setup(s)
            staff = tok["staff"]
            await s.call("PUT", "/api/partners/nile", staff, {"name": "Nile Integrators", "tier": "certified", "tenants": ["acme"]})
            await s.call("POST", "/api/partners/nile/people", staff, {"username": "nile-admin", "name": "Nile Admin", "password": PW,
                                                                    "partner_role": "admin", "must_change_password": False})
            browser = await p.chromium.launch()
            errors = []

            async def page(user, lang="en"):
                ctx = await browser.new_context(viewport={"width": 1440, "height": 1000})
                if lang == "ar":
                    await ctx.add_init_script("try { localStorage.setItem('opcare-lang', 'ar'); } catch (e) {}")
                pg = await ctx.new_page()
                pg.on("pageerror", lambda e: errors.append(str(e)))
                await pg.goto(s.base + "/")
                await pg.fill("#login-user", user)
                await pg.fill("#login-pass", PW)
                await pg.click("#login-btn")
                await pg.wait_for_selector("#login", state="hidden")
                return pg

            # the manuals and the "?" help of a page
            pg = await page("admin")
            await pg.goto(s.base + "/#alarms")
            await pg.click("#help-btn")
            await pg.wait_for_function("location.hash.startsWith('#docs/operator/en/03-alarms')")
            await pg.wait_for_selector("#doc-body h1")
            assert (await pg.inner_text("#doc-body h1")) == "Alarms"
            await pg.screenshot(path=str(shots / "docs-alarms-en.png"))
            await pg.goto(s.base + "/#docs/integrator/en/03-protocol-catalogue")
            await pg.wait_for_function("document.querySelectorAll('#doc-body table tr').length > 40")
            # an exam, start to certificate
            await pg.goto(s.base + "/#training")
            await pg.wait_for_selector("#course-developer")
            await pg.screenshot(path=str(shots / "training.png"))
            pg.once("dialog", lambda d: asyncio.ensure_future(d.accept()))
            await pg.click('[data-start="developer"]')
            await pg.wait_for_selector("#exam-form fieldset[data-q]")
            aid = (await pg.evaluate("location.hash")).split("-exam-")[1]
            answers = await s.store.run(right_answers, s.store, aid)
            for qid, k in answers.items():
                await pg.check(f'fieldset[data-q="{qid}"] input[value="{k}"]')
            await pg.screenshot(path=str(shots / "exam.png"))
            await pg.click("#exam-submit")
            await pg.wait_for_selector("#exam-result")
            assert "Passed: 100 %" in await pg.inner_text("#exam-result")
            await pg.screenshot(path=str(shots / "exam-passed.png"))
            # Opcare's staff: the partners page, from Admin → Licence
            await pg.goto(s.base + "/#admin")
            await pg.click("#to-partners")
            await pg.wait_for_selector('[data-partner="nile"]')
            await pg.screenshot(path=str(shots / "partners-staff.png"))
            # Gate 7, from Reports
            await pg.goto(s.base + "/#reports")
            await pg.click("#launch-gate-card")
            await pg.wait_for_selector('#gate7-criteria [data-criterion="partners"]')
            assert (await pg.inner_text("#gate7-status")) == "Not yet"
            await pg.fill('#g7-audit [name="body"]', "Example Certification GmbH")
            await pg.fill('#g7-audit [name="date"]', "2027-03-15")
            await pg.click('#g7-audit button[type="submit"]')
            await pg.wait_for_selector('#gate7-criteria tr[data-criterion="audit"]:not(.bad)')
            await pg.screenshot(path=str(shots / "gate7.png"), full_page=True)
            # a partner's person: only the portal, training and the manuals
            pp = await page("nile-admin")
            await pp.wait_for_function("location.hash === '#partners'")
            await pp.wait_for_selector('[data-customer="acme"]')
            visible = await pp.evaluate("[...document.querySelectorAll('nav .tab')].filter((t) => t.offsetParent).map((t) => t.id)")
            assert visible == ["tab-training", "tab-partners"], visible
            await pp.fill('#lr-form [name="note"]', "pilot year")
            await pp.click('#lr-form button[type="submit"]')
            await pp.wait_for_selector("#p-requests [data-req]")
            await pp.screenshot(path=str(shots / "partner-portal.png"), full_page=True)
            # Arabic: the operator manual and the training page
            pa = await page("acme-op", "ar")
            await pa.goto(s.base + "/#docs/operator/ar/03-alarms")
            await pa.wait_for_selector("#doc-body h1")
            assert (await pa.inner_text("#doc-body h1")) == "الإنذارات"
            await pa.screenshot(path=str(shots / "docs-alarms-ar.png"))
            await pa.goto(s.base + "/#training")
            await pa.wait_for_selector("#course-operator")
            assert "التدريب والاعتماد" in await pa.inner_text("#view-training")
            await pa.screenshot(path=str(shots / "training-ar.png"))
            await browser.close()
            assert not errors, errors
    asyncio.run(run())
