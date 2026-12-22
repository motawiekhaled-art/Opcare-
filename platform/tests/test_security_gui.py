"""Step 5.3: the screens under the platform's real Content-Security-Policy.

The other browser tests open pages with bypass_csp (conftest.py) because Playwright's wait_for_function needs eval.
This one does not: a person signs in through the form, the live stream opens with a one-use ticket, every tab is
opened, and the test fails on any CSP violation or script error. A source and an asset carry a stored-XSS payload
in their names; it must stay text.
"""
import asyncio
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_config_screens import Stack, pump_cfg  # noqa: E402

XSS = '<img src=x onerror="window.__xss=1">'
TABS = ["live", "sources", "assets", "alarms", "screens", "reports", "energy", "maintenance", "production", "control", "insights", "assistant", "sat", "admin"]


def test_screens_work_under_the_content_security_policy():
    pytest.importorskip("playwright")
    asyncio.run(_run())


async def _run():
    from playwright.async_api import async_playwright
    from daq_platform.accounts import Accounts
    async with Stack() as s, async_playwright() as p:
        await Accounts(s.store).ensure_admin("admin", "Csp-check-2026")
        cfg = pump_cfg(s.sim_port)
        cfg["name"] = "Pump " + XSS
        assert (await s.call("POST", f"{s.base}/api/sources", "t-admin", cfg))[0] in (200, 201)
        assert (await s.call("POST", f"{s.base}/api/assets", "t-admin",
                             {"asset_id": "xss-site", "kind": "site", "name": "Site " + XSS}))[0] in (200, 201)
        b = await p.chromium.launch()
        ctx = await b.new_context(bypass_csp=False, viewport={"width": 1440, "height": 1000})
        await ctx.add_init_script("window.__csp = []; document.addEventListener('securitypolicyviolation', "
                                  "e => window.__csp.push(e.violatedDirective + ' ' + (e.blockedURI || '') + ' ' + (e.sample || '')));")
        pg = await ctx.new_page()
        errors = []
        pg.on("pageerror", lambda e: errors.append(f"pageerror {e}"))
        pg.on("console", lambda m: errors.append(m.text) if m.type == "error" and "Content Security Policy" in m.text else None)
        resp = await pg.goto(f"{s.base}/")
        assert "script-src 'self'" in resp.headers["content-security-policy"]
        await pg.fill("#login-user", "admin")
        await pg.fill("#login-pass", "Csp-check-2026")
        await pg.click("#login-btn")
        await pg.wait_for_selector('#live[data-state="live"]', timeout=20000)    # stream opened with a ticket
        for tab in TABS:
            link = pg.locator(f'a[href="#{tab}"]').first
            if await link.count() and await link.is_visible():
                await link.click()
                await asyncio.sleep(0.8)
        await pg.goto(f"{s.base}/#assets")
        await asyncio.sleep(1.0)
        violations = await pg.evaluate("window.__csp")
        xss = await pg.evaluate("window.__xss === undefined ? null : window.__xss")
        await b.close()
        assert not violations, violations
        assert not errors, errors
        assert xss is None
