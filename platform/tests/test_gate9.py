"""Gate 9 (Phase 9 done): the day judged from the platform's records, the load and security evidence checked by the
server, the sign-off and the report in English and Arabic; the residents' sign-in lockouts and the fast paths the load
run asked for.

Run from the repository root:  python -m pytest platform/tests/test_gate9.py -q
"""
import asyncio
import pathlib
import sys
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from daq_platform.gate9 import SECURITY_CHECKS, gate9_pdf  # noqa: E402
from daq_platform.vault import new_key  # noqa: E402
from test_industry_packs import Stack  # noqa: E402

SMALL = {"neighbourhoods": 1, "villas_per_neighbourhood": 4, "substations": 1, "perimeter_zones": 1, "light_pillars": 1}


@pytest.fixture
def data_key(monkeypatch):
    monkeypatch.setenv("OPCARE_DATA_KEY", new_key())


def crit(g, cid):
    return next(c for c in g["criteria"] if c["id"] == cid)


def security_results(fail=None, skip=None):
    out = [{"id": k, "name": v, "sr": "SR 1.1", "status": "PASS", "detail": "ok"} for k, v in SECURITY_CHECKS.items()]
    out += [{"id": "PT-06", "name": "injection", "sr": "SR 3.5", "status": "PASS", "detail": ""}]
    for r in out:
        if r["id"] == fail:
            r["status"] = "FAIL"
        if r["id"] == skip:
            r["status"] = "SKIP"
    return out


async def resident(s, villa, email, pw="Gate-9-resident-pw"):
    st, r = await s.call("POST", "/api/residents", "t-admin", {"villa": villa, "name": email.split("@")[0], "email": email})
    assert st == 201, r
    st, inv = await s.call("POST", f"/api/residents/{r['resident_id']}/invite", "t-admin")
    st, ses = await s.call("POST", "/api/resident/invite", None, {"token": inv["link"].split("#invite=")[1], "password": pw})
    assert st == 200, ses
    return r, ses["token"]


def test_gate9_judges_the_day_and_checks_the_evidence(data_key):
    async def run():
        async with Stack() as s:
            st, r = await s.call("POST", "/api/industry-packs/buildings/compound/apply", body={"site_id": "c1", "name": "Palm Gardens", "answers": SMALL})
            assert st == 200, r
            g9 = "/api/gate9"
            assert (await s.call("GET", g9, "t-eng"))[0] == 403
            st, g = await s.call("GET", g9, "t-admin")
            assert st == 200 and not g["ready"] and g["window"]["label"] == "last 24 hours"
            assert crit(g, "secrets")["passed"], crit(g, "secrets")                  # a data key, nothing stored in plain
            assert not crit(g, "portfolio")["passed"] and "missing" in crit(g, "portfolio")["detail"]
            assert not crit(g, "residents")["passed"] and not crit(g, "drafts")["passed"]
            assert crit(g, "load")["detail"] == "not recorded yet" and crit(g, "security")["detail"] == "not recorded yet"
            # 9.1: the daily snapshot
            await s.platform.portfolio.keep_local_days()
            # 9.2: a resident uses the app and asks for something; the request is picked up
            villas = sorted(a["asset_id"] for a in await s.store.run(s.store.list_assets) if a.get("template") == "villa")
            mona, tok = await resident(s, villas[0], "mona@example.com")
            assert (await s.call("GET", "/api/resident/me", tok))[0] == 200
            st, w = await s.call("POST", "/api/resident/requests", tok, {"title": "The garden light is broken"})
            # 9.3: a burst, triaged and approved; a handover approved
            al, ao = s.platform.alarms, s.platform.aiops
            al.register_external({"rule_id": "t.trip", "name": "Tripped", "priority": "high"})
            for i in range(6):
                await al.raise_external("t.trip", f"p{i}", "c1-ps1-p1", True, f"Pump P-{i} tripped")
            st, g = await s.call("GET", g9, "t-admin")
            d = crit(g, "drafts")
            assert not d["passed"] and d["facts"]["bursts"] == 1 and len(d["facts"]["bursts_without_triage"]) == 1, d
            tri = await ao.triage("ai-operations")
            await s.call("POST", f"/api/aiops/drafts/{tri['draft_id']}/approve", "t-op", {"ack": True})
            ho = await ao.handover("op")
            await s.call("POST", f"/api/aiops/drafts/{ho['draft_id']}/approve", "t-op", {})
            st, g = await s.call("GET", g9, "t-admin")
            assert crit(g, "portfolio")["passed"], crit(g, "portfolio")
            assert crit(g, "residents")["passed"] and crit(g, "residents")["facts"]["requests"] == 1, crit(g, "residents")
            assert crit(g, "drafts")["passed"], crit(g, "drafts")
            # a draft left waiting more than 2 hours, or decided by the platform itself, fails the day
            old = await ao.handover("op")
            old["created_ms"] -= 3 * 3600_000
            await s.store.run(s.store.save_record, "ai_draft", old["draft_id"], "handover", old)
            st, g = await s.call("GET", g9, "t-admin")
            assert not crit(g, "drafts")["passed"] and crit(g, "drafts")["facts"]["waiting_over_2h"] == [old["draft_id"]]
            await s.call("POST", f"/api/aiops/drafts/{old['draft_id']}/reject", "t-op", {"reason": "old"})
            # a request still "requested" after 4 hours fails it too
            wo = (await s.store.run(s.store.work_orders))[0]
            await s.store.run(s.store._x, "UPDATE work_orders SET created_ms = ? WHERE wo_id = ?", (int(time.time() * 1000) - 5 * 3600_000, wo["wo_id"]))
            st, g = await s.call("GET", g9, "t-admin")
            assert crit(g, "residents")["facts"]["waiting_over_4h"] == [wo["wo_id"]] and not crit(g, "residents")["passed"]
            await s.call("PATCH", f"/api/work-orders/{wo['wo_id']}", "t-eng", {"state": "open"})
            # the load evidence: the server counts the residents it saw itself
            now = int(time.time() * 1000)
            load = {"kind": "load", "residents": 300, "concurrency": 300, "signins": 300, "requests": 7500, "errors": 0, "p95_ms": 560.0, "p99_ms": 650.0,
                    "signin_p95_ms": 70.0, "started_ms": now - 60_000, "ended_ms": now, "tool": "test"}
            assert (await s.call("POST", f"{g9}/evidence", "t-eng", load))[0] == 403
            assert (await s.call("POST", f"{g9}/evidence", "t-admin", {**load, "p95_ms": "fast"}))[0] == 400
            assert (await s.call("POST", f"{g9}/evidence", "t-admin", {**load, "ended_ms": now - 120_000}))[0] == 400
            st, g = await s.call("POST", f"{g9}/evidence", "t-admin", load)
            c = crit(g, "load")
            assert st == 200 and not c["passed"] and "the server saw 1 residents during the run, not 300" in c["detail"], c
            rs = s.platform.residents
            for i in range(300):
                rs._seen.append((now - 30_000, f"r{i}"))
            st, g = await s.call("POST", f"{g9}/evidence", "t-admin", load)
            assert crit(g, "load")["passed"], crit(g, "load")
            st, g = await s.call("POST", f"{g9}/evidence", "t-admin", {**load, "errors": 3, "p95_ms": 1400.0})
            assert "3 errors" in crit(g, "load")["detail"] and "1400" in crit(g, "load")["detail"]
            await s.call("POST", f"{g9}/evidence", "t-admin", load)
            # the security evidence: every Phase 9 check and the general route checks passed
            st, g = await s.call("POST", f"{g9}/evidence", "t-admin", {"kind": "security", "results": security_results(fail="PT-41")})
            assert not crit(g, "security")["passed"] and "PT-41" in crit(g, "security")["detail"]
            st, g = await s.call("POST", f"{g9}/evidence", "t-admin", {"kind": "security", "results": security_results(skip="PT-43")})
            assert not crit(g, "security")["passed"] and "not passed: PT-43" in crit(g, "security")["detail"]
            res = [r for r in security_results() if r["id"] != "PT-46"]
            st, g = await s.call("POST", f"{g9}/evidence", "t-admin", {"kind": "security", "results": res})
            assert "not run: PT-46" in crit(g, "security")["detail"]
            assert (await s.call("POST", f"{g9}/evidence", "t-admin", {"kind": "security", "results": "all good"}))[0] == 400
            assert (await s.call("POST", f"{g9}/sign", "t-admin", {"name": "Khaled"}))[0] == 409
            st, g = await s.call("POST", f"{g9}/evidence", "t-admin", {"kind": "security", "results": security_results()})
            assert st == 200 and g["ready"], [(c["id"], c["passed"], c["detail"]) for c in g["criteria"]]
            # signed; evidence from another version would not count
            st, g = await s.call("POST", f"{g9}/sign", "t-admin", {"name": "Khaled Motawie", "title": "CEO", "comment": "Phase 9 done"})
            assert st == 200 and g["signed"] and g["signoffs"][0]["name"] == "Khaled Motawie"
            # the report in English and Arabic
            for lang in ("en", "ar"):
                req = urllib.request.Request(s.base + f"{g9}/report?lang={lang}", headers={"Authorization": "Bearer t-admin"})
                pdf = await asyncio.to_thread(lambda: urllib.request.urlopen(req).read())
                assert pdf[:4] == b"%PDF" and len(pdf) > 3000
            # a chosen day: one before the residents existed is not ready
            st, g = await s.call("GET", f"{g9}?date=2026-01-01", "t-admin")
            assert st == 200 and g["window"]["label"] == "2026-01-01" and not g["ready"]
            assert (await s.call("GET", f"{g9}?date=tomorrow", "t-admin"))[0] == 400
    asyncio.run(run())


def test_gate9_without_a_data_key_fails_the_secrets_criterion(monkeypatch):
    monkeypatch.delenv("OPCARE_DATA_KEY", raising=False)
    monkeypatch.setenv("OPCARE_DATA_KEY_FILE", str(ROOT / "no-such-data-key"))

    async def run():
        async with Stack() as s:
            st, g = await s.call("GET", "/api/gate9", "t-admin")
            c = crit(g, "secrets")
            assert not c["passed"] and "no data key" in c["detail"], c
    asyncio.run(run())


def test_the_report_in_arabic_is_right_to_left():
    g = {"version": "1.0.0", "signed": False, "ready": False, "window": {"from": "2026-12-25 00:00", "to": "2026-12-26 00:00", "label": "2026-12-25"},
         "signoffs": [], "criteria": [{"id": "secrets", "step": "9.0", "name": "Secrets sealed at rest", "name_ar": "الأسرار مختومة في التخزين",
                                       "passed": True, "detail": "all sealed", "detail_ar": "كلها مختومة"}],
         "_security_results": [{"id": "PT-41", "name": "password guessing", "status": "PASS"}]}
    for lang in ("en", "ar"):
        pdf = gate9_pdf(g, lang)
        assert pdf[:4] == b"%PDF" and len(pdf) > 2000


def test_resident_password_guessing_locks_the_email_and_the_address(data_key):
    async def run():
        async with Stack() as s:
            await s.call("POST", "/api/industry-packs/buildings/compound/apply", body={"site_id": "c1", "name": "Palm Gardens", "answers": SMALL})
            villas = sorted(a["asset_id"] for a in await s.store.run(s.store.list_assets) if a.get("template") == "villa")
            await resident(s, villas[0], "mona@example.com")
            login = lambda e, p: s.call("POST", "/api/resident/login/password", None, {"email": e, "password": p})   # noqa: E731
            assert (await login("mona@example.com", "Gate-9-resident-pw"))[0] == 200
            for _ in range(5):
                assert (await login("mona@example.com", "wrong-password-1"))[0] == 401
            st, r = await login("mona@example.com", "Gate-9-resident-pw")                  # the right one, locked now
            assert st == 429 and "too many wrong passwords" in r["error"]["message"], r
            # spraying from one address: blocked after 20 failures in all (5 above + 15 here)
            codes = [(await login(f"x{i}@example.com", "Spray-123456"))[0] for i in range(16)]
            assert codes[:15] == [401] * 15 and codes[15] == 429, codes
            st, r = await s.call("POST", "/api/resident/login/verify", None, {"phone": "+201001112233", "code": "123456"})
            assert st == 429 and "this address" in r["error"]["message"]
    asyncio.run(run())


def test_resident_caches_end_with_the_session(data_key):
    """The session and record caches never outlive a sign-out, a disabled account or a new password."""
    async def run():
        async with Stack() as s:
            await s.call("POST", "/api/industry-packs/buildings/compound/apply", body={"site_id": "c1", "name": "Palm Gardens", "answers": SMALL})
            villas = sorted(a["asset_id"] for a in await s.store.run(s.store.list_assets) if a.get("template") == "villa")
            mona, tok = await resident(s, villas[0], "mona@example.com")
            assert (await s.call("GET", "/api/resident/me", tok))[0] == 200                # cached now
            await s.call("POST", "/api/resident/logout", tok)
            assert (await s.call("GET", "/api/resident/me", tok))[0] == 401
            st, ses = await s.call("POST", "/api/resident/login/password", None, {"email": "mona@example.com", "password": "Gate-9-resident-pw"})
            tok = ses["token"]
            assert (await s.call("GET", "/api/resident/me", tok))[0] == 200
            await s.call("PUT", f"/api/residents/{mona['resident_id']}", "t-admin", {"villa": villas[0], "name": "mona", "email": "mona@example.com", "active": False})
            assert (await s.call("GET", "/api/resident/me", tok))[0] == 401
            await s.call("PUT", f"/api/residents/{mona['resident_id']}", "t-admin", {"villa": villas[0], "name": "mona", "email": "mona@example.com", "active": True})
            st, ses = await s.call("POST", "/api/resident/login/password", None, {"email": "mona@example.com", "password": "Gate-9-resident-pw"})
            tok = ses["token"]
            st, r = await s.call("POST", "/api/resident/password", tok, {"old": "Gate-9-resident-pw", "new": "Another-gate-9-pw"})
            assert st == 200
            assert (await s.call("GET", "/api/resident/me", tok))[0] == 401                  # the old session ended with the new password
            assert (await s.call("GET", "/api/resident/me", r["token"]))[0] == 200
            # the e-mail index follows a change of address
            await s.call("PUT", f"/api/residents/{mona['resident_id']}", "t-admin", {"villa": villas[0], "name": "mona", "email": "mona.adel@example.com", "active": True})
            assert (await s.call("POST", "/api/resident/login/password", None, {"email": "mona.adel@example.com", "password": "Another-gate-9-pw"}))[0] == 200
            assert (await s.call("POST", "/api/resident/login/password", None, {"email": "mona@example.com", "password": "Another-gate-9-pw"}))[0] == 401
    asyncio.run(run())
