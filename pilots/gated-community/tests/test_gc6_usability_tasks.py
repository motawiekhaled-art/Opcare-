"""GC.6 — the ten usability tasks (docs/usability/hmi-2.3-usability-test.md), done by a script, in Arabic, as an operator.

The step test of roadmap 2.3 is three compound staff doing these ten tasks unaided. This script does the same tasks
the way an operator would: from the screen they are on, following what is visible (Arabic labels, alarm markers), and
checks every answer against the platform's own values. It does not replace the people; it proves every task can be done
on the screens, counts the clicks and the time, and catches a screen that would make a task impossible.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import pathlib
import sys
import time

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import pytest  # noqa: E402

PASSWORD = "Opcare-test-2026"


@pytest.fixture(scope="module")
def gc():
    from pilot import Pilot
    loop = asyncio.new_event_loop()
    p = loop.run_until_complete(Pilot(cameras=False, chargers=False, history_days=1).start())
    loop.run_until_complete(p.accounts.create_user("moderator", {"username": "operator1", "name": "Operator 1", "role": "operator",
                                                                 "password": PASSWORD, "must_change_password": False}))
    yield p, loop
    loop.run_until_complete(p.stop())
    loop.close()


def test_ten_tasks_in_arabic(gc):
    p, loop = gc
    pw = pytest.importorskip("playwright.async_api")
    m = p.twin.model
    results = []

    async def values(*tags):
        return await p.store.run(p.store.tag_values, list(tags))

    async def go():
        async with pw.async_playwright() as play:
            browser = await play.chromium.launch()
            ctx = await browser.new_context(viewport={"width": 1600, "height": 1000}, locale="en-GB")
            pg = await ctx.new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            clicks = [0]

            async def click(sel, **kw):
                clicks[0] += 1
                await pg.click(sel, **kw)

            async def task(n, title, fn):
                clicks[0], t0 = 0, time.time()
                answer = await fn()
                results.append((n, title, clicks[0], time.time() - t0, answer))

            overview = "#hmi-svg [data-type='button']"
            button = lambda text: f"{overview}:has(text:text-is('{text}'))"            # noqa: E731

            # 1 sign in and switch to Arabic
            async def t1():
                await pg.goto(p.base + "/")
                await pg.fill("#login-user", "operator1")
                await pg.fill("#login-pass", PASSWORD)
                await click("#login-btn")
                await pg.wait_for_selector("#hmi-svg")                            # the home screen, without asking
                await click("#lang-btn")
                await pg.wait_for_function("document.documentElement.dir === 'rtl'")
                await pg.wait_for_selector("#hmi-svg")
                assert "نظرة عامة على الكمبوند" in await pg.inner_text("#hmi-title")
                return "signed in, overview in Arabic"
            await task(1, "Sign in, show the screens in Arabic", t1)

            # 2 the level of ground tank T-1
            async def t2():
                await click(button("المياه والضخ"))
                tank = "#hmi-svg [data-asset='ps1-tank-1'][data-type='tank']"
                await pg.wait_for_selector(tank)
                shown = float((await pg.text_content(tank)).split("%")[0].strip().split()[-1])
                real = (await values("gc.ps1.tank-1.level"))["gc.ps1.tank-1.level"]["v"]
                assert abs(shown - real) <= 1.5, (shown, real)
                return f"{shown:.0f} % (platform {real:.1f} %)"
            await task(2, "Level of ground tank T-1", t2)

            # 3 which booster pumps are running
            async def t3():
                dark = await pg.evaluate("""() => [...document.querySelectorAll("#hmi-svg [data-type='pump'][data-asset^='ps1-p']")]
                    .filter((g) => g.querySelector("circle").getAttribute("fill") === "#4E5661").map((g) => g.dataset.asset).sort()""")
                v = await values(*[f"gc.ps1.p{i}.running" for i in (1, 2, 3)])
                real = sorted(f"ps1-p{i}" for i in (1, 2, 3) if v[f"gc.ps1.p{i}.running"]["v"])
                assert dark == real, (dark, real)
                return ", ".join(x.replace("ps1-p", "P-") for x in dark)
            await task(3, "Which booster pumps are running", t3)

            # 4 an alarm appears: find it, acknowledge it
            running = next(i for i, x in enumerate(m.v["ps"]["pumps"]) if x["running"])
            await click(f"#hmi-svg [data-type='button']:has(text:text-is('› نظرة عامة'))")
            await pg.wait_for_selector(button("المياه والضخ"))
            m.incident("pump_trip", pump=running)

            async def t4():
                await pg.wait_for_selector(f"{button('المياه والضخ')} .hmi-amark.hmi-blink", timeout=20000)
                await click(button("المياه والضخ"))
                blinking = f"#hmi-svg [data-type='pump'] .hmi-amark.hmi-blink"
                await pg.wait_for_selector(blinking)
                asset = await pg.evaluate(f"document.querySelector(\"{blinking}\").closest('[data-asset]').dataset.asset")
                await click(f"#hmi-svg [data-asset='{asset}'][data-type='pump']")
                await click("#faceplate [data-fp-ack]")
                await pg.wait_for_selector(f"#hmi-svg [data-asset='{asset}'] .hmi-amark:not(.hmi-blink)")
                assert asset == f"ps1-p{running + 1}"
                await click("#fp-close")
                return f"P-{running + 1} tripped, acknowledged"
            await task(4, "An alarm: find it and acknowledge it", t4)
            m.clear()

            # 5 electricity of neighbourhood C
            async def t5():
                await click(f"#hmi-svg [data-type='button']:has(text:text-is('› نظرة عامة'))")
                await pg.wait_for_selector(button("الحي C"))
                doc = (await p.store.run(p.store.get_screen, "overview"))
                el = next(e["id"] for e in doc["elements"] if e.get("bind", {}).get("value", {}).get("tag") == "gc.zone-c.total.elec-kw")
                shown = float((await pg.text_content(f"#hmi-svg [data-el='{el}']")).replace(",", "").split()[0].rstrip("kW"))
                real = (await values("gc.zone-c.total.elec-kw"))["gc.zone-c.total.elec-kw"]["v"]
                assert abs(shown - real) <= max(2, real * 0.1), (shown, real)
                return f"{shown:.0f} kW"
            await task(5, "Electricity of neighbourhood C", t5)

            # 6 gate 2: open or closed, visitors inside
            async def t6():
                await click(button("الأمن والبوابات"))
                await pg.wait_for_selector("#hmi-svg [data-asset='gate-2']")
                doc = (await p.store.run(p.store.get_screen, "security"))
                st = next(e["id"] for e in doc["elements"] if e["type"] == "state" and e["bind"]["value"]["tag"] == "gc.gate-2.barrier")
                vis = next(e["id"] for e in doc["elements"] if e["type"] == "value" and e["bind"]["value"]["tag"] == "gc.gate-2.visitors-inside")
                state, visitors = (await pg.text_content(f"#hmi-svg [data-el='{st}']")).strip(), int((await pg.text_content(f"#hmi-svg [data-el='{vis}']")).strip())
                v = await values("gc.gate-2.barrier", "gc.gate-2.visitors-inside")
                assert state == {"closed": "مغلقة", "open": "مفتوحة", "forced": "فتح بالقوة"}[v["gc.gate-2.barrier"]["v"]]
                assert visitors == v["gc.gate-2.visitors-inside"]["v"]
                return f"{state}, {visitors} visitors"
            await task(6, "Gate 2: open or closed, visitors inside", t6)

            # 7 tank T-1 over the last 24 hours
            async def t7():
                await click(f"#hmi-svg [data-type='button']:has(text:text-is('› نظرة عامة'))")
                await click(button("المياه والضخ"))
                await click("#hmi-svg [data-asset='ps1-tank-1'][data-type='tank']")
                await click("#faceplate [data-trend='gc.ps1.tank-1.level']")
                await pg.wait_for_selector("#fp-trend-svg path[fill='none']")
                n = await pg.evaluate("document.querySelector(\"#fp-trend-svg path[fill='none']\").getAttribute('d').split('L').length")
                assert n >= 10, n
                await click("#fp-close")
                return f"24-hour trend with {n} points"
            await task(7, "Tank T-1 over the last 24 hours", t7)

            # 8 who is the maintenance technician on call
            async def t8():
                await click(f"#hmi-svg [data-type='button']:has(text:text-is('› نظرة عامة'))")
                await click(button("من المناوب"))
                await pg.wait_for_selector("#notify-oncall [data-rota='maintenance']")
                shown = (await pg.inner_text("#notify-oncall [data-rota='maintenance'] b")).strip()
                real = next(r for r in p.platform.notify.on_call_now() if r["rota_id"] == "maintenance")["people"][0]["name_ar"]     # Arabic names (2.4)
                assert shown == real, (shown, real)
                return shown
            await task(8, "Maintenance technician on call", t8)

            # 9 a villa leak: find the villa, shelve the alarm for an hour with a reason
            villa = p.twin.community.villas[111]
            m.incident("villa_leak", villa=villa.id)
            await pg.goto(p.base + "/#screen-overview")

            async def t9():
                zone = villa.zone.upper()
                await pg.wait_for_selector(f"{button('الحي ' + zone)} .hmi-amark", timeout=40000)
                await click(button("الحي " + zone))
                asset = f"villa-{villa.id}"                                       # the moderator names the villa: "C-012"
                await pg.wait_for_selector(f"#hmi-svg [data-asset='{asset}'] .hmi-amark", timeout=40000)
                await click(f"#hmi-svg [data-asset='{asset}']")
                await click("#faceplate [data-fp-shelve]")
                await pg.wait_for_timeout(3000)                 # a person takes seconds to type; live values keep arriving
                assert await pg.locator("#faceplate .fp-shelve-reason").count() == 1, "the shelve form vanished while typing"
                await pg.fill("#faceplate .fp-shelve-reason", "الفني في الطريق")
                await click("#faceplate [data-fp-shelve-go]")
                await pg.wait_for_selector("#toast:has-text('تم التأجيل')")
                al = (await p.store.run(p.store.load_alarm_states))
                shelved = [a for a in al if a.get("rule_id") == "villa-leak" and a.get("shelved_until") and a["asset_id"] == asset]
                assert shelved and shelved[0]["shelve_reason"] == "الفني في الطريق"
                await click("#fp-close")
                return f"{asset.replace('villa-', '').upper()} shelved, 1 h"
            await task(9, "A villa leak: find it, shelve it with a reason", t9)
            m.clear()

            # 10 on a phone: the main header pressure
            async def t10():
                await pg.set_viewport_size({"width": 390, "height": 844})
                await pg.goto(p.base + "/#screens")
                await click("[data-screen='water'] .screen-open")
                await pg.wait_for_selector("#hmi-list .hmi-row")
                row = pg.locator("#hmi-list .hmi-row", has_text="ضغط الخط").first
                text = await row.inner_text()
                shown = float(text.split(":")[-1].split()[0])
                real = (await values("gc.ps1.header-pressure"))["gc.ps1.header-pressure"]["v"]
                assert abs(shown - real) <= 0.2, (shown, real)
                return f"{shown} bar"
            await task(10, "On a phone: main header pressure", t10)

            # found in the simulated staff session: a phone list must speak the screen's language, not tag ids
            for sid, must in (("overview", ["الحي C · الكهرباء", "من المناوب"]), ("security", ["زوار بالداخل", "مغلقة"]),
                              ("water", ["تدفق P-2", "ضغط الخط"])):
                await pg.goto(p.base + f"/#screen-{sid}")
                await pg.wait_for_selector("#hmi-list .hmi-row")
                await pg.wait_for_timeout(1500)
                labels = await pg.locator("#hmi-list .hmi-row b").all_inner_texts()
                assert not [x for x in labels if x.startswith("gc.")], (sid, [x for x in labels if x.startswith("gc.")])
                text = await pg.inner_text("#hmi-list")
                assert all(m_ in text for m_ in must), (sid, must)
                assert "صمام عدم رجوع" not in text                      # drawing-only symbols stay off the list
            await browser.close()
            assert errors == [], errors

    loop.run_until_complete(go())
    print("\n  task                                                clicks   time   answer")
    for n, title, c, t, a in results:
        print(f"  {n:>2}. {title:<48} {c:>4} {t:>6.1f} s   {a}")
    assert len(results) == 10
    assert all(c <= 6 for _, _, c, _, _ in results)
