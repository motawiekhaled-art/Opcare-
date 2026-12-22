"""Roadmap step 7.1 in a real browser: Opcare's admin manages customers and a person's roles on equipment; a customer's
operator signs in and sees only their tabs and alarms; the sign-in box offers the organization's single sign-on;
a customer's admin manages only their own people. English and Arabic.
Run from the repository root:  python -m pytest platform/tests/test_tenancy_gui.py -q
"""
import asyncio
import pathlib

import pytest

from test_tenancy import PW, Stack, setup  # noqa: F401  (also puts platform/ on sys.path)

SHOTS = pathlib.Path("/tmp/opcare-7-1")


def test_customers_roles_and_sign_in_in_a_browser():
    pw = pytest.importorskip("playwright.async_api")
    SHOTS.mkdir(exist_ok=True)

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            tok = await setup(s)
            st, r = await s.call("PUT", "/api/tenants/acme", tok["staff"], {"name": "Zq Developments", "name_ar": "زد كيو للتطوير", "sites": ["zqa"], "roots": ["zqa"],
                                                                            "sso": [{"id": "okta", "kind": "oidc", "name": "Zq staff sign-in", "issuer": "https://idp.example",
                                                                                     "client_id": "opcare", "mapping": [{"group": "ops", "asset": "zqa-ps", "role": "operator"}]}]})
            assert st == 200, r
            browser = await p.chromium.launch()
            errors = []

            async def page(lang="en"):
                ctx = await browser.new_context(viewport={"width": 1440, "height": 1000})
                if lang == "ar":
                    await ctx.add_init_script("try { localStorage.setItem('opcare-lang', 'ar'); } catch (e) {}")
                pg = await ctx.new_page()
                pg.on("pageerror", lambda e: errors.append(str(e)))
                await pg.goto(s.base + "/")
                return pg

            async def sign_in(pg, user):
                await pg.wait_for_selector("#login-form", state="visible")
                await pg.fill("#login-user", user)
                await pg.fill("#login-pass", PW)
                await pg.click("#login-btn")
                await pg.wait_for_selector("#login", state="hidden")

            # Opcare's admin: customers and roles
            pg = await page()
            await sign_in(pg, "admin")
            await pg.goto(s.base + "/#admin")
            await pg.wait_for_selector('[data-tenant="acme"]')
            assert await pg.locator('[data-tenant="bolt"]').count() == 1
            assert "oidc · zq staff sign-in" in (await pg.inner_text('[data-tenant="acme"]')).lower()
            row = pg.locator('tr[data-user="acme-op"]')
            assert "operator · zq pump station" in (await row.inner_text()).lower()
            await row.get_by_role("button", name="Edit roles").click()
            await row.locator("select[aria-label=Equipment]").first.select_option("zqa-p2")
            await row.get_by_role("button", name="Save roles").click()
            await pg.wait_for_function("document.querySelector('tr[data-user=\"acme-op\"]').innerText.toLowerCase().includes('zq pump 2')")
            await pg.screenshot(path=str(SHOTS / "admin-customers.png"), full_page=True)
            await pg.locator('[data-tenant="acme"]').get_by_role("button", name="Edit").click()
            await pg.wait_for_selector("#tenant-form")
            await pg.screenshot(path=str(SHOTS / "admin-customer-form.png"), full_page=True)
            # a customer's operator: their tabs, their alarms
            pg2 = await page()
            await sign_in(pg2, "acme-op")
            await pg2.wait_for_function("document.body.classList.contains('customer')")
            vis = {t: await pg2.is_visible(f"#tab-{t}") for t in ("sources", "admin", "alarms", "live")}
            assert vis == {"sources": False, "admin": False, "alarms": True, "live": True}, vis
            assert "Zq Developments" in await pg2.inner_text("#user")
            await pg2.goto(s.base + "/#alarms")
            await pg2.wait_for_selector("#view-alarms:not([hidden])")
            await pg2.wait_for_timeout(800)
            text = await pg2.inner_text("#view-alarms")
            assert "zq-gate" not in text and "bet" not in text.lower().split("alphabet")[0]
            assert await pg2.locator("#alarms-view-rules").count() == 0
            await pg2.screenshot(path=str(SHOTS / "customer-alarms.png"), full_page=True)
            # a customer's admin, in Arabic
            pg3 = await page("ar")
            await sign_in(pg3, "acme-admin")
            await pg3.goto(s.base + "/#admin")
            await pg3.wait_for_selector('tr[data-user="acme-op"]')
            assert await pg3.locator('tr[data-user="bolt-view"]').count() == 0
            assert await pg3.locator("#h-tenants").count() == 0
            await pg3.screenshot(path=str(SHOTS / "customer-admin-ar.png"), full_page=True)
            # the sign-in box: the organization's single sign-on
            pg4 = await page()
            await pg4.wait_for_selector("#login-form", state="visible")
            await pg4.click("#sso-box summary")
            await pg4.fill("#sso-org", "acme")
            await pg4.click("#sso-find")
            await pg4.wait_for_selector("#sso-choices a")
            assert await pg4.get_attribute("#sso-choices a", "href") == "/api/sso/start/acme/okta"
            await pg4.fill("#sso-org", "bolt")
            await pg4.click("#sso-find")
            await pg4.wait_for_selector("#sso-error:not([hidden])")
            await pg4.fill("#sso-org", "acme")
            await pg4.click("#sso-find")
            await pg4.wait_for_selector("#sso-choices a")
            await pg4.screenshot(path=str(SHOTS / "sign-in-sso.png"))
            await browser.close()
            assert not errors, errors
    asyncio.run(run())


def test_hosted_demo_customers_panel(tmp_path):
    """The hosted demo (tools/demo/web/mock-backend.js, no server): Opcare's admin adds a customer and a person with
    roles on equipment (single sign-on itself needs the real platform)."""
    pw = pytest.importorskip("playwright.async_api")
    import importlib.util
    root = pathlib.Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location("build_web_demo", root / "tools" / "demo" / "build_web_demo.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    page_file = tmp_path / "demo.html"
    page_file.write_text("<!DOCTYPE html><html><head><meta charset='utf-8'></head><body>" + mod.build() + "</body></html>", encoding="utf-8")

    async def run():
        async with pw.async_playwright() as p:
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1440, "height": 1000})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(page_file.as_uri())
            if await pg.locator("#login-user").is_visible():
                await pg.fill("#login-user", "admin")
                await pg.fill("#login-pass", "Opcare@2026")
                await pg.click("#login-btn")
            await pg.wait_for_selector("#source-list")
            await pg.click("#tab-admin")
            await pg.wait_for_selector("#add-tenant")
            await pg.click("#add-tenant")
            await pg.fill("#t-id", "giza-power")
            form = pg.locator("#tenant-form")
            await form.locator("label:has-text('Name') input").first.fill("Giza Power")
            await form.locator("input[type=checkbox]").first.check()
            await pg.click("#t-save")
            await pg.wait_for_selector('[data-tenant="giza-power"]')
            await pg.click("#add-user")
            await pg.fill("#u-name", "Hany Operator")
            await pg.fill("#u-user", "hany")
            await pg.select_option("#u-tenant", "giza-power")
            await pg.click("#u-create")
            await pg.wait_for_selector('tr[data-user="hany"]')
            assert "giza power" in (await pg.inner_text('tr[data-user="hany"]')).lower()
            await browser.close()
            assert not errors, errors
    asyncio.run(run())
