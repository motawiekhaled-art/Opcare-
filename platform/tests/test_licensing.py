"""Roadmap step 7.2: licences per site with a tag tier, add-ons, warn → grace → restricted, signed files that work
offline, online renewal from Opcare's licence server.
Run from the repository root:  python -m pytest platform/tests/test_licensing.py -q
"""
import asyncio
import copy
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "connectors/sdk-python"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402
import uvicorn  # noqa: E402

from daq_platform.licence_server import create_app as licence_server  # noqa: E402
from daq_platform.licensing import DAY_MS, sign, verify  # noqa: E402
from daq_platform.services import ApiError  # noqa: E402
from test_config_screens import free_port  # noqa: E402
from test_tenancy import Stack  # noqa: E402

DEV_KEY = (ROOT / "tools" / "licensing" / "development-signing-key.pem").read_bytes()
T0 = 1_798_000_000_000          # 2026-12-23


def licence(**kw):
    lic = {"format": 1, "licence_id": "OPC-TEST-1", "customer": "Zq Developments", "issued": "2026-12-20", "valid_from": "2026-12-20",
           "valid_until": "2027-03-15", "sites": [{"site": "zqa", "tier": "1k"}, {"site": "*", "count": 1, "tier": "1k"}],
           "add_ons": ["analytics"], "grace_days": 30}
    lic.update(kw)
    return sign(lic, DEV_KEY, "opcare-dev-1")


async def add_site(s, site, n_tags):
    st = s.store
    await st.run(st._x, """INSERT INTO sources (source_id, site_id, type, name, enabled, revision, config, updated_ms, updated_by)
                           VALUES (?, ?, 'modbus', ?, ?, 1, {J}, 0, 't') ON CONFLICT (source_id) DO NOTHING""",
                 (f"src-{site}", site, site, True, json.dumps({"source_id": f"src-{site}", "site": site, "points": []})))
    await st.run(st._x, "INSERT INTO sites (site_id, name) VALUES (?, ?) ON CONFLICT (site_id) DO NOTHING", (site, site))
    await st.run(lambda: st._x("INSERT INTO tags (tag_id, source_id, site_id, data_type, unit) VALUES (?, ?, ?, 'float', NULL) ON CONFLICT (tag_id) DO NOTHING",
                               many=[(f"{site}.t{i}", f"src-{site}", site) for i in range(n_tags)]))


def test_signed_files():
    good = licence()
    lic, kind = verify(good)
    assert kind == "development" and lic["licence_id"] == "OPC-TEST-1"
    bad = copy.deepcopy(good)
    bad["licence"]["sites"][0]["tier"] = "unlimited"                   # a customer edits the file
    with pytest.raises(ApiError, match="signature"):
        verify(bad)
    with pytest.raises(ApiError, match="unknown key"):
        verify({**good, "key_id": "someone-else"})
    with pytest.raises(ApiError, match="90 days"):
        verify(licence(valid_until="2027-12-31"))                       # development licences are short


def test_states_from_evaluation_to_restricted():
    async def run():
        async with Stack() as s:
            L = s.platform.licensing
            now = [T0]
            L.clock = lambda: now[0]
            L.first_start = T0
            await add_site(s, "zqa", 800)
            st = await L.status(fresh=True)
            assert st["evaluation"] and st["state"] == "ok" and st["banner"] == "Evaluation licence."
            assert all(L.allows(a) for a in ("analytics", "predictive", "assistant", "sso", "multisite"))
            now[0] = T0 + 40 * DAY_MS
            assert (await L.status())["state"] == "warning"                 # the evaluation ends within 30 days
            # the licence: zqa 1k, plus any 1 site of 1k, analytics only
            st = await L.install(licence(), "admin")
            assert not st["evaluation"] and st["development"] and st["state"] == "ok", (st["notes"], st["problems"])
            assert not L.allows("assistant") and L.allows("analytics")
            await add_site(s, "bet", 950)                                    # 95 % of its tier
            st = await L.status(fresh=True)
            assert st["state"] == "warning" and "95%" in st["notes"][0]
            await add_site(s, "third", 10)                                   # one site too many
            st = await L.status(fresh=True)
            assert st["state"] == "grace" and st["problems"][0]["key"] == "site:third" and st["problems"][0]["days_left"] == 30
            L.check_source_change({"points": [1, 2]}, True, None)           # everything works in the grace
            now[0] += 29 * DAY_MS
            st = await L.status(fresh=True)
            assert st["state"] == "grace" and st["problems"][0]["days_left"] == 1
            now[0] += 2 * DAY_MS
            st = await L.status(fresh=True)
            assert st["state"] == "restricted" and "locked" in st["banner"]
            with pytest.raises(ApiError, match="new sources"):
                L.check_source_change({"points": []}, True, None)
            with pytest.raises(ApiError, match="adding points"):
                L.check_source_change({"points": [1, 2, 3], "enabled": True}, False, {"points": [1, 2], "enabled": True})
            L.check_source_change({"points": [1], "enabled": False}, False, {"points": [1, 2], "enabled": True})   # less is fine
            # fixing it ends the restriction: the third site goes
            await s.store.run(s.store._x, "DELETE FROM sources WHERE source_id = 'src-third'")
            st = await L.status(fresh=True)
            assert st["state"] == "warning" and not st["problems"]
            # tags beyond a tier
            await add_site(s, "zqa", 1200)
            st = await L.status(fresh=True)
            assert [p["key"] for p in st["problems"]] == ["tags:zqa"] and st["state"] == "grace"
            audit = await s.store.run(s.store._q, "SELECT detail FROM audit_log WHERE action = 'licence.state'")
            assert any("grace -> restricted" in a for (a,) in audit)
    asyncio.run(run())


def test_installation_binding_and_add_ons_through_the_api():
    async def run():
        async with Stack() as s:
            from test_tenancy import setup
            tok = await setup(s)
            L = s.platform.licensing
            st, r = await s.call("PUT", "/api/licence", tok["staff"], licence(installation_id="another-installation"))
            assert st == 400 and "another-installation" in r["error"]["message"]
            st, r = await s.call("PUT", "/api/licence", tok["staff"], licence(installation_id=L.installation_id))
            assert st == 200 and r["licence"]["licence_id"] == "OPC-TEST-1"
            st, r = await s.call("GET", "/api/licence", tok["staff"])
            assert st == 200 and r["add_ons"]["assistant"]["licensed"] is False
            st, r = await s.call("GET", "/api/licence", tok["acme-admin"])
            assert st == 403                                                # customers do not see Opcare's licence
            st, me = await s.call("GET", "/api/me", tok["staff"])
            assert me["licence"]["development"] is True
            st, me = await s.call("GET", "/api/me", tok["acme-admin"])
            assert "licence" not in me
            st, r = await s.call("POST", "/api/assistant/ask", tok["staff"], {"question": "What is running now?"})
            assert st == 403 and r["error"]["code"] == "LICENCE_ADD_ON"
            st, r = await s.call("PUT", "/api/tenants/newco", tok["staff"], {"name": "New Co", "sites": [], "roots": []})
            assert st == 403 and "Customers" in r["error"]["message"]       # multisite is not in this licence
            st, r = await s.call("PUT", "/api/tenants/acme", tok["staff"], {"name": "Zq Developments", "sites": ["zqa"], "roots": ["zqa"]})
            assert st == 200                                                # existing customers keep working
            st, r = await s.call("POST", "/api/licence/renew", tok["staff"])
            assert st == 400 and r["error"]["code"] == "NO_RENEWAL"
    asyncio.run(run())


def test_online_renewal_from_opcares_licence_server(tmp_path):
    async def run():
        url_port = free_port()
        url = f"http://127.0.0.1:{url_port}/api/licence/renew"
        first = licence(renewal={"url": url, "every_days": 7})
        (tmp_path / "a.opcare-licence").write_text(json.dumps(first))
        srv = uvicorn.Server(uvicorn.Config(licence_server(tmp_path), host="127.0.0.1", port=url_port, log_level="error"))
        task = asyncio.create_task(srv.serve())
        while not srv.started:
            await asyncio.sleep(0.05)
        try:
            async with Stack() as s:
                L = s.platform.licensing
                await L.install(first, "admin")
                st = await L.renew("manual", "admin")
                assert st["renewal"]["last_result"] == "the licence is up to date"
                # Opcare issues the next year's licence: the installation picks it up
                nxt = licence(issued="2027-03-01", valid_from="2027-03-01", valid_until="2027-05-30", add_ons=["analytics", "assistant"],
                              renewal={"url": url, "every_days": 7})
                (tmp_path / "b.opcare-licence").write_text(json.dumps(nxt))
                st = await L.renew("manual", "admin")
                assert st["licence"]["valid_until"] == "2027-05-30" and L.allows("assistant")
                assert "newer licence was installed" in st["renewal"]["last_result"]
                usage = [json.loads(x) for x in (tmp_path / "usage.jsonl").read_text().splitlines()]
                assert len(usage) == 2 and usage[0]["installation_id"] == L.installation_id
                # somebody without a licence's signature gets nothing
                L.file = {**L.file, "signature": "AAAA"}
                with pytest.raises(ApiError, match="no licence issued"):
                    await L.renew("manual", "admin")
                # a forged answer is refused by the signature check
                L.file = nxt
                async def forged(u, b):
                    f = copy.deepcopy(nxt)
                    f["licence"]["issued"] = "2027-04-01"
                    f["licence"]["sites"] = [{"site": "*", "count": 99, "tier": "unlimited"}]
                    f["signature"] = sign(f["licence"], other_key, "opcare-dev-1")["signature"]   # signed, but not by Opcare
                    return {"licence": f}
                from cryptography.hazmat.primitives import serialization
                from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
                other_key = Ed25519PrivateKey.generate().private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
                L.http_post = forged
                with pytest.raises(ApiError, match="signature"):
                    await L.renew("manual", "admin")
                assert L.lic["valid_until"] == "2027-05-30"                   # unchanged
        finally:
            srv.should_exit = True
            await asyncio.gather(task, return_exceptions=True)
    asyncio.run(run())


def test_licence_panel_and_banner_in_a_browser(tmp_path):
    pw = pytest.importorskip("playwright.async_api")
    shots = pathlib.Path("/tmp/opcare-7-2")
    shots.mkdir(exist_ok=True)

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            from test_tenancy import PW, setup
            tok = await setup(s)
            await add_site(s, "zqa", 600)
            await add_site(s, "bet", 950)
            await add_site(s, "third", 40)
            f = tmp_path / "zq.opcare-licence"
            f.write_text(json.dumps(licence()))
            browser = await p.chromium.launch()
            errors = []

            async def page(user, lang="en"):
                ctx = await browser.new_context(viewport={"width": 1440, "height": 1100})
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
            pg = await page("admin")
            await pg.goto(s.base + "/#admin")
            await pg.wait_for_selector("#licence-state")
            assert (await pg.inner_text("#licence-state")) == "Evaluation"
            await pg.set_input_files("#licence-file", str(f))
            await pg.wait_for_function("document.querySelector('#licence-state')?.innerText.includes('grace')")
            await pg.wait_for_selector("#licence-banner:not([hidden])")
            banner = await pg.inner_text("#licence-banner")
            assert "Development licence" in banner and "Site third is not in the licence" in banner and "30 more days" in banner
            assert "not licensed" in (await pg.inner_text('[data-addon="assistant"]')).lower()
            assert "95 %" in await pg.inner_text('tr[data-site="bet"]')
            await pg.screenshot(path=str(shots / "licence-panel.png"), full_page=True)
            # customers never see Opcare's licence
            pg2 = await page("acme-admin")
            assert await pg2.is_hidden("#licence-banner")
            await pg2.goto(s.base + "/#admin")
            await pg2.wait_for_selector('tr[data-user="acme-op"]')
            assert await pg2.locator("#h-licence").count() == 0
            pg3 = await page("admin", "ar")
            await pg3.goto(s.base + "/#admin")
            await pg3.wait_for_selector("#licence-state")
            await pg3.screenshot(path=str(shots / "licence-panel-ar.png"), full_page=True)
            await browser.close()
            assert not errors, errors
    asyncio.run(run())
