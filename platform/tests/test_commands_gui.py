"""The Control tab in a browser (step 5.2).

- Arabic: the points, a command waiting for approval and the record, with nothing left in English.
- English, as op.sara: a set-point is sent from the form, and the breaker is requested (critical).
- English, as khaled: the waiting command is approved from its card, and the breaker closes.

Run from the repository root:  python -m pytest platform/tests/test_commands_gui.py -q
"""
import asyncio

from test_commands import BRK, CONTROL, SP, ES, LVL, ControlRuntime, http, relay_cfg, stack  # noqa: F401  (puts platform/ on sys.path)
from test_screens import ALLOWED, COLLECT, browser_or_skip  # noqa: E402


def test_control_tab_in_arabic_command_and_approve():
    pw = browser_or_skip()

    async def run():
        sim, store, platform, agent, server, srv, base = await stack()
        call = lambda *a, **k: asyncio.to_thread(http, *a, **k)            # noqa: E731
        try:
            await call("POST", f"{base}/api/sources", "t-eng", relay_cfg(sim.port))
            await call("PUT", f"{base}/api/sources/f1-relay/control", "t-admin", CONTROL)
            await call("PUT", f"{base}/api/control-grants/op.sara", "t-admin", {"command": True, "scope": {"assets": ["f1"]}})
            await call("PUT", f"{base}/api/control-grants/khaled", "t-admin", {"approve": True, "scope": {"sites": ["plant-a"]}})
            key = ("plant-a", "f1-relay")
            for _ in range(100):
                rt = agent.running.get(key, (None,))[0]
                if type(rt) is ControlRuntime and rt.state == "running" and rt.control and len(store.latest_of([ES, LVL])) == 2:
                    break
                await asyncio.sleep(0.1)
            await call("POST", f"{base}/api/commands", "t-op", {"source_id": "f1-relay", "tag_id": SP, "value": 55, "reason": "Morning demand"})
            await call("POST", f"{base}/api/commands", "t-op", {"source_id": "f1-relay", "tag_id": BRK, "value": True, "reason": "إغلاق القاطع بعد الاختبار"})
            async with pw.async_playwright() as p:
                browser = await p.chromium.launch()
                pg = await (await browser.new_context(viewport={"width": 1500, "height": 1000})).new_page()
                errors = []
                pg.on("pageerror", lambda e: errors.append(str(e)))
                pg.on("dialog", lambda d: asyncio.ensure_future(d.accept("Checked on site")))
                await pg.goto(f"{base}/?token=t-admin&lang=ar#control")
                await pg.wait_for_selector("#cmd-pending [data-approve]")
                assert await pg.inner_text("#tab-control") == "التحكم"
                left = {x for x in await pg.evaluate(COLLECT) if not ALLOWED.match(x)}
                assert left == set(), f"English left on the Control tab: {left}"
                await pg.screenshot(path="/tmp/control-ar.png", full_page=True)
                await pg.goto(f"{base}/?token=t-admin&lang=ar#control-grants")
                await pg.wait_for_selector("#grants tr[data-user='op.sara']")
                left = {x for x in await pg.evaluate(COLLECT) if not ALLOWED.match(x)}
                assert left == set(), f"English left on the grants page: {left}"
                # English: op.sara sends a set-point from the form
                await pg.goto(f"{base}/?token=t-op&lang=en#control")
                row = pg.locator(f"#cmd-points tr[data-tag='{SP}']")
                await row.wait_for()
                await row.locator("input[name=value]").fill("47.5")
                await row.locator("input[name=reason]").fill("Lower the pump for the night")
                await row.locator("button[type=submit]").click()
                await pg.wait_for_selector("#cmd-history tr td:has-text('Lower the pump for the night')")
                assert sim.unit(1)["holding_register"][10] == 475
                assert await pg.locator("#cmd-pending [data-approve]").count() == 0 and await pg.locator("#cmd-pending [data-cancel]").count() == 1
                # khaled approves the breaker from its card
                await pg.goto(f"{base}/?token=t-admin&lang=en#control")
                await pg.click("#cmd-pending [data-approve]")
                await pg.wait_for_selector("#cmd-pending", state="detached")
                assert sim.unit(1)["coil"][0] == 1 and await pg.locator("#cmd-history [data-state='executed']").count() == 3
                assert errors == [], errors
                await browser.close()
        finally:
            server.should_exit = True
            await asyncio.gather(srv, return_exceptions=True)
            await agent.stop()
            await platform.stop()
            await sim.stop()
            store.close()
    asyncio.run(run())
