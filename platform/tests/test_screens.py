"""Screens (roadmap step 2.3): the API, the viewer (live values, alarms, faceplate, phone list, wall display), the
editor, and the Arabic interface.

Run from the repository root:  python -m pytest platform/tests/test_screens.py -q
"""
import asyncio
import os
import re
import time

import pytest

from test_alarms import ROOT, Stack  # noqa: F401  (puts platform/ on sys.path)

PUMP_SCREEN = {"screen_id": "ps", "name": "Pump station", "name_ar": "محطة الضخ", "folder": "Water", "home": True, "elements": [
    {"id": "frame", "type": "frame", "x": 40, "y": 40, "w": 900, "h": 500, "label": "Booster hall", "label_ar": "صالة الضخ"},
    {"id": "tank", "type": "tank", "x": 80, "y": 120, "w": 110, "h": 160, "label": "Ground tank", "label_ar": "الخزان الأرضي", "bind": {"level": {"tag": "ps.tank.level"}}},
    {"id": "pipe", "type": "pipe", "points": [[190, 260], [400, 260]]},
    {"id": "p1", "type": "pump", "x": 360, "y": 225, "w": 70, "h": 70, "label": "P-1", "asset": "p1", "bind": {"running": {"tag": "ps.p1.running"}, "fault": {"tag": "ps.p1.fault"}}},
    {"id": "lvl", "type": "value", "x": 80, "y": 320, "w": 140, "h": 40, "bind": {"value": {"tag": "ps.tank.level"}}},
    {"id": "kpi", "type": "kpi", "x": 1000, "y": 40, "w": 220, "h": 110, "label": "Tank level", "label_ar": "منسوب الخزان", "bind": {"value": {"tag": "ps.tank.level"}}},
    {"id": "al", "type": "alarms", "x": 1000, "y": 180, "w": 600, "h": 220},
    {"id": "go", "type": "button", "x": 1000, "y": 450, "w": 200, "h": 50, "label": "Other screen", "label_ar": "شاشة أخرى", "link": {"screen": "other"}},
]}
OTHER = {"screen_id": "other", "name": "Other", "name_ar": "أخرى", "elements": [{"id": "t", "type": "text", "x": 10, "y": 10, "w": 300, "h": 40, "label": "Second screen"}]}
TANK_LOW = {"rule_id": "tank-lo", "name": "Tank level low", "name_ar": "منسوب منخفض", "target": {"tag": "ps.tank.level"}, "condition": {"type": "low", "limit": 25},
            "priority": "high", "message": "Ground tank at {value} %", "message_ar": "الخزان الأرضي عند {value} %"}


def test_screens_api_validation_roles_versions_and_template_screens():
    async def run():
        async with Stack() as s:
            assert (await s.call("POST", "/api/screens", token="t-op", body=PUMP_SCREEN))[0] == 403
            st, r = await s.call("POST", "/api/screens", body=PUMP_SCREEN)
            assert st == 201 and r["version"] == 1 and r["warnings"] == [] and len(r["elements"]) == 8
            pipe = next(e for e in r["elements"] if e["id"] == "pipe")
            assert pipe["points"] == [[190, 260], [400, 260]]
            assert (await s.call("POST", "/api/screens", body=PUMP_SCREEN))[0] == 409
            # explained, not saved
            bad = [({"type": "rocket"}, "unknown 'rocket'"), ({"type": "pump", "bind": {"level": {"tag": "x"}}}, "a pump has no 'level'"),
                   ({"type": "pump", "bind": {"running": {"role": "running"}}}, "a role needs a screen made for a template"),
                   ({"type": "pump", "x": "left"}, "x: a number")]
            for el, why in bad:
                st, r = await s.call("POST", "/api/screens", body={"screen_id": "bad", "name": "Bad", "elements": [{"id": "e", **el}]})
                assert st == 422 and why in r["error"]["message"], (el, r)
            st, r = await s.call("POST", "/api/screens", body={"screen_id": "Bad Id", "name": "x"})
            assert st == 422
            # warnings: a tag that does not exist yet
            st, r = await s.call("POST", "/api/screens", body={"screen_id": "w", "name": "W", "elements": [{"id": "v", "type": "value", "bind": {"value": {"tag": "ps.nothing"}}}]})
            assert st == 201 and r["warnings"] == ["tag ps.nothing does not exist (yet)"]
            # viewers read; values of the screen's tags
            await s.send([("ps.tank.level", 61.5, 192), ("ps.p1.running", True, 192)])
            st, lst = await s.call("GET", "/api/screens", token="t-view")
            assert st == 200 and {x["screen_id"] for x in lst["screens"]} == {"ps", "w"} and next(x for x in lst["screens"] if x["screen_id"] == "ps")["home"]
            st, d = await s.call("GET", "/api/screens/ps/data", token="t-view")
            assert d["values"]["ps.tank.level"]["v"] == 61.5 and d["values"]["ps.tank.level"]["unit"] == "%" and d["values"]["ps.p1.running"]["v"] is True
            st, v = await s.call("GET", "/api/values?tags=ps.tank.level,ps.nothing", token="t-view")
            assert list(v) == ["ps.tank.level"]
            # versions: every save is kept; a stale save is refused; an old version comes back
            doc = (await s.call("GET", "/api/screens/ps"))[1]
            doc["elements"] = doc["elements"][:3]
            st, r = await s.call("PUT", "/api/screens/ps", body={**doc, "base_version": 1})
            assert st == 200 and r["version"] == 2
            st, r = await s.call("PUT", "/api/screens/ps", body={**doc, "base_version": 1})
            assert st == 409 and "eng saved this screen meanwhile" in r["error"]["message"]
            st, r = await s.call("GET", "/api/screens/ps/versions")
            assert [x["version"] for x in r["versions"]] == [2, 1] and r["versions"][1]["elements"] == 8
            st, r = await s.call("POST", "/api/screens/ps/restore", body={"version": 1})
            assert st == 200 and r["version"] == 3 and len(r["elements"]) == 8
            # a screen for every asset of a template: roles, filled in per asset
            from daq_platform.assets import AssetService
            svc = AssetService(s.store)
            await svc.import_({"assets": [{"asset_id": "site", "kind": "site", "name": "Site"}, {"asset_id": "hall", "kind": "area", "name": "Hall", "parent_id": "site"}]}, "t")
            await svc.instantiate("centrifugal-pump", {"parent_id": "hall", "items": [{"name": "Pump P-1", "asset_id": "p1", "prefix": "ps.p1."},
                                                                                     {"name": "Pump P-2", "asset_id": "p2", "prefix": "ps.p2."}]}, "t")
            tpl = {"screen_id": "pump", "name": "Pump", "template": "centrifugal-pump", "elements": [
                {"id": "p", "type": "pump", "bind": {"running": {"role": "running"}, "fault": {"role": "fault"}}},
                {"id": "f", "type": "value", "bind": {"value": {"role": "flow"}}}]}
            assert (await s.call("POST", "/api/screens", body={**tpl, "elements": [{"id": "p", "type": "pump", "bind": {"running": {"role": "nope"}}}]}))[0] == 422
            st, r = await s.call("POST", "/api/screens", body=tpl)
            assert st == 201, r
            await s.send([("ps.p2.flow", 88.0, 192), ("ps.p2.running", True, 192)])
            st, d = await s.call("GET", "/api/screens/pump/data?asset=p2", token="t-view")
            assert d["roles"]["flow"] == "ps.p2.flow" and d["values"]["ps.p2.flow"]["v"] == 88.0 and d["assets"]["p2"]["name"] == "Pump P-2"
            assert (await s.call("DELETE", "/api/screens/w", token="t-op"))[0] == 403
            assert (await s.call("DELETE", "/api/screens/w"))[0] == 200
            st, audit = await s.call("GET", "/api/audit", token="t-admin")
            acts = {e.get("action") for e in (audit if isinstance(audit, list) else audit.get("entries", []))}
            assert {"screens.create", "screens.update", "screens.restore", "screens.delete"} <= acts
    asyncio.run(run())


def browser_or_skip():
    return pytest.importorskip("playwright.async_api")


def test_viewer_live_values_alarms_faceplate_phone_and_wall():
    pw = browser_or_skip()

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            await s.send([("ps.tank.level", 60.0, 192), ("ps.p1.running", True, 192), ("ps.p1.fault", False, 192)])
            assert (await s.call("POST", "/api/screens", body=PUMP_SCREEN))[0] == 201
            assert (await s.call("POST", "/api/screens", body=OTHER))[0] == 201
            assert (await s.call("POST", "/api/alarm-rules", body=TANK_LOW))[0] == 201
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1600, "height": 1000})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(f"{s.base}/?token=t-op&lang=en#screens")
            await pg.wait_for_selector("[data-screen='ps']")
            assert "home" in (await pg.inner_text("[data-screen='ps']")).lower()
            await pg.click("[data-screen='ps'] .screen-open")
            await pg.wait_for_selector("#hmi-svg")
            assert "60.0" in await pg.text_content("[data-el='lvl']")
            assert await pg.locator("#hmi-edit").count() == 0                                # operators view, engineers edit
            # live: a new value, then an alarm on the tank
            t0 = time.time()
            await s.send([("ps.tank.level", 21.0, 192)])
            await pg.wait_for_function("document.querySelector(\"[data-el='lvl']\").textContent.includes('21.0')", timeout=5000)
            took = time.time() - t0
            await pg.wait_for_selector("[data-el='tank'] .hmi-amark.hmi-blink[data-prio='high']", timeout=5000)
            assert await pg.locator("[data-el='kpi'] .hmi-amark").count() == 1
            assert "Ground tank at 21" in await pg.text_content("[data-el='al']")
            # faceplate: values, the alarm, acknowledge
            await pg.click("[data-el='tank']")
            await pg.wait_for_selector("#faceplate")
            assert "ps.tank.level" in await pg.inner_text("#faceplate")
            await pg.click("[data-fp-ack]")
            await pg.wait_for_selector("[data-el='tank'] .hmi-amark:not(.hmi-blink)", timeout=5000)
            al, _ = await s.alarms()
            assert al["tank-lo|ps.tank.level"]["acked_by"] == "op.sara"
            await pg.click("#fp-close")
            # navigation by a button
            await pg.click("[data-el='go']")
            await pg.wait_for_selector("[data-el='t']")
            assert "#screen-other" in pg.url
            # a phone: the same screen as a list
            await pg.set_viewport_size({"width": 390, "height": 844})
            await pg.goto(f"{s.base}/?token=t-op&lang=en#screen-ps")
            await pg.wait_for_selector("#hmi-list .hmi-row")
            rows = await pg.inner_text("#hmi-list")
            assert "Ground tank" in rows and "Level: 21.0 %" in rows and "P-1" in rows and "Running: Yes" in rows
            assert await pg.locator("#hmi-list .hmi-row.p-high").count() >= 1
            await pg.click("#hmi-list [data-el='tank']")
            await pg.wait_for_selector("#faceplate")
            await pg.screenshot(path="/tmp/screens-phone.png")
            # the wall display: no menus, cycling
            await pg.set_viewport_size({"width": 1920, "height": 1080})
            await pg.goto(f"{s.base}/?token=t-view&lang=en#wall-ps,other~5")
            await pg.wait_for_selector("#wall-name")
            assert await pg.locator("header.top").is_hidden()
            assert await pg.inner_text("#wall-name") == "Pump station"
            await pg.wait_for_function("document.getElementById('wall-name')?.textContent === 'Other'", timeout=9000)
            await pg.wait_for_function("document.getElementById('wall-name')?.textContent === 'Pump station'", timeout=9000)
            await browser.close()
            assert errors == [], errors
            print(f"\n  value on screen {took:.2f} s after it arrived")
    asyncio.run(run())


def test_editor_builds_a_screen():
    pw = browser_or_skip()

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            await s.send([("ps.tank.level", 55.0, 192), ("ps.p1.running", True, 192)])
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1600, "height": 1000})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(f"{s.base}/?token=t-eng&lang=en#screens")
            await pg.click("#screen-new")
            await pg.wait_for_selector("#ed-canvas")
            await pg.fill("#s-id", "station")
            await pg.fill("#s-name", "Station")
            await pg.fill("#s-name-ar", "المحطة")
            await pg.click("#ed-canvas", position={"x": 5, "y": 5})
            # a tank, by clicking the palette; bound to a tag
            await pg.click(".pal-item[data-type='tank']")
            await pg.wait_for_selector("[name='bind-level']")
            await pg.fill("[name='bind-level']", "ps.tank.level")
            await pg.press("[name='bind-level']", "Tab")
            await pg.fill("#p-label", "Ground tank")
            await pg.press("#p-label", "Tab")
            await pg.fill("#p-label-ar", "الخزان الأرضي")
            await pg.press("#p-label-ar", "Tab")
            await pg.wait_for_function("document.querySelector(\"#ed-canvas [data-el='tank-1']\").textContent.includes('55')", timeout=5000)
            # drag it with the mouse (snapped to the 10 px grid)
            box = await pg.locator("#ed-canvas [data-el='tank-1'] rect[fill='transparent']").bounding_box()
            await pg.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            await pg.mouse.down()
            await pg.mouse.move(box["x"] + box["width"] / 2 - 300, box["y"] + box["height"] / 2 - 200, steps=8)
            await pg.mouse.up()
            x_after = int(await pg.input_value(".xy input[aria-label='x']"))
            assert x_after < 900 and x_after % 10 == 0
            # a pump, dropped from the palette
            await pg.drag_and_drop(".pal-item[data-type='pump']", "#ed-canvas", target_position={"x": 500, "y": 300})
            await pg.wait_for_selector("#ed-canvas [data-el='pump-1']")
            # undo, redo
            await pg.click("#ed-undo")
            assert await pg.locator("#ed-canvas [data-el='pump-1']").count() == 0
            await pg.click("#ed-redo")
            assert await pg.locator("#ed-canvas [data-el='pump-1']").count() == 1
            # a pipe: three points and a double-click
            await pg.click("#ed-pipe")
            c = await pg.locator("#ed-canvas").bounding_box()
            for x, y in ((100, 100), (300, 100), (300, 250)):
                await pg.mouse.click(c["x"] + x, c["y"] + y)
            await pg.mouse.dblclick(c["x"] + 300, c["y"] + 250)
            await pg.wait_for_selector("#ed-canvas [data-el='pipe-1'] polyline")
            # duplicate with the keyboard, then delete it
            await pg.click("#ed-canvas [data-el='pump-1'] rect[fill='transparent']", force=True)
            await pg.keyboard.press("Control+d")
            await pg.wait_for_selector("#ed-canvas [data-el='pump-2']")
            await pg.keyboard.press("Delete")
            assert await pg.locator("#ed-canvas [data-el='pump-2']").count() == 0
            await pg.click("#ed-save")
            await pg.wait_for_selector("#toast:has-text('Saved (version 1)')")
            await pg.wait_for_function("location.hash === '#screen-edit-station'")
            st, doc = await s.call("GET", "/api/screens/station")
            types = sorted(e["type"] for e in doc["elements"])
            assert types == ["pipe", "pump", "tank"], types
            tank = next(e for e in doc["elements"] if e["type"] == "tank")
            assert tank["bind"] == {"level": {"tag": "ps.tank.level"}} and tank["label_ar"] == "الخزان الأرضي" and doc["name_ar"] == "المحطة"
            pipe = next(e for e in doc["elements"] if e["type"] == "pipe")
            assert len(pipe["points"]) == 3
            # change, save again, bring the first version back
            await pg.wait_for_selector("#ed-canvas")
            await pg.click("#ed-canvas [data-el='pump-1'] rect[fill='transparent']", force=True)
            await pg.keyboard.press("Delete")
            await pg.click("#ed-save")
            await pg.wait_for_selector("#toast:has-text('Saved (version 2)')")
            await pg.click("#ed-versions")
            await pg.click("[data-restore='1']")
            await pg.wait_for_selector("#toast:has-text('brought back as version 3')")
            st, doc = await s.call("GET", "/api/screens/station")
            assert doc["version"] == 3 and len(doc["elements"]) == 3
            await pg.screenshot(path="/tmp/screens-editor.png")
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())


# what operators see must be in Arabic; data and a few technical words may stay as they are
ALLOWED = re.compile(r"^([A-Z]{1,4}[-‑]?\d*|[\d.,:%/ ·°]+|kW|kWh|m³/h|m3/h|bar|mg/l|Hz|kV|ppm|A|V|°C|pH|CO₂|EN|Opcare.*|eng · engineer|op · operator|Webhook|WhatsApp Cloud API \(Meta\)|Account SID|Template \(Content SID\))$")
COLLECT = r"""() => {
  const out = new Set();
  const skip = (el) => el.closest("[translate='no'], .notr, script, style, textarea, code, pre, .mono");
  const walk = (n) => {
    if (n.nodeType === 3) { const p = n.parentElement; if (!p || skip(p)) return; const s = n.nodeValue.trim(); if (/[A-Za-z]{2,}/.test(s) && p.getClientRects().length) out.add(s); return; }
    if (n.nodeType !== 1 || skip(n)) return;
    for (const a of ["placeholder", "title", "aria-label"]) { const v = n.getAttribute(a); if (v && /[A-Za-z]{2,}/.test(v) && n.getClientRects().length) out.add(v); }
    for (let c = n.firstChild; c; c = c.nextSibling) walk(c);
  };
  walk(document.body);
  return [...out];
}"""


def test_arabic_interface_right_to_left_and_translated():
    pw = browser_or_skip()

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            await s.send([("ps.tank.level", 60.0, 192), ("ps.p1.running", True, 192)])
            await s.call("POST", "/api/screens", body=PUMP_SCREEN)
            await s.call("POST", "/api/alarm-rules", body=TANK_LOW)
            await s.send([("ps.tank.level", 21.0, 192)])
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1600, "height": 1000})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            # the language button switches, and it is remembered
            await pg.goto(f"{s.base}/?token=t-op#live")
            await pg.wait_for_selector("#lang-btn")
            assert await pg.evaluate("document.documentElement.dir") == "ltr"
            await pg.click("#lang-btn")
            await pg.wait_for_function("document.documentElement.dir === 'rtl'")
            assert await pg.inner_text("#tab-screens") == "الشاشات" and await pg.inner_text("#lang-btn") == "EN"
            await pg.goto(f"{s.base}/?token=t-op#alarms")
            await pg.wait_for_selector("#alarm-rows tr.arow")
            assert await pg.evaluate("document.documentElement.lang") == "ar"
            assert "الخزان الأرضي عند 21" in await pg.inner_text("#alarm-rows")     # the rule's Arabic message
            left = {}
            pages = [("#screens", []), ("#screen-ps", ["[data-el='tank']"]), ("#live", []), ("#alarms", ["[data-shelve]"]), ("#alarms-history", []),
                     ("#alarms-figures", []), ("#alarms-notify", []), ("#alarms-notify", ["#notify-tab-delivery"])]
            for hash_, clicks in pages:
                await pg.goto(f"{s.base}/?token=t-op{hash_}")
                await pg.wait_for_timeout(900)
                for c in clicks:
                    await pg.click(c)
                    await pg.wait_for_timeout(400)
                for t in await pg.evaluate(COLLECT):
                    if not ALLOWED.match(t):
                        left.setdefault(t, hash_)
            await pg.goto(f"{s.base}/?token=t-op#screen-ps")
            await pg.wait_for_selector("#hmi-svg")
            assert "صالة الضخ" in await pg.text_content("#hmi-svg") and "منسوب الخزان" in await pg.text_content("#hmi-svg")
            await pg.screenshot(path="/tmp/screens-arabic.png")
            await browser.close()
            assert errors == [], errors
            assert left == {}, f"English left on operator pages: {left}"
    asyncio.run(run())


def test_hosted_demo_screens(tmp_path):
    pw = browser_or_skip()
    import importlib.util
    spec = importlib.util.spec_from_file_location("build_web_demo", ROOT / "tools" / "demo" / "build_web_demo.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    page_file = tmp_path / "demo.html"
    page_file.write_text("<!DOCTYPE html><html><head><meta charset='utf-8'></head><body>" + mod.build() + "</body></html>", encoding="utf-8")

    async def run():
        async with pw.async_playwright() as p:
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1600, "height": 1000})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(page_file.as_uri())
            # the sign-in box can appear a moment after the page: wait until the page is either asking or signed in
            await pg.wait_for_function("() => { const u = document.querySelector('#login-user'); return (u && u.offsetParent !== null) "
                                       "|| ((document.querySelector('#user') || {}).textContent || '').trim() !== ''; }")
            if await pg.locator("#login-user").is_visible():
                await pg.fill("#login-user", "admin")
                await pg.fill("#login-pass", "Opcare@2026")
                await pg.click("#login-btn")
            await pg.wait_for_selector("#login", state="hidden")
            await pg.wait_for_selector("#source-list")
            await pg.click("#tab-screens")
            await pg.wait_for_selector("[data-screen='mcc01']")
            await pg.click("[data-screen='mcc01'] .screen-open")
            await pg.wait_for_selector("#hmi-svg [data-el='incomer-kw']")
            await pg.wait_for_function("/\\d/.test(document.querySelector(\"[data-el='incomer-kw']\").textContent)", timeout=10000)
            await pg.click("#hmi-edit")
            await pg.wait_for_selector("#ed-canvas")
            await pg.click(".pal-item[data-type='kpi']")
            await pg.click("#ed-save")
            await pg.wait_for_selector("#toast:has-text('Saved')")
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())
