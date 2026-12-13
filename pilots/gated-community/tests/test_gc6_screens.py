"""GC.6 — the compound's operator screens (roadmap step 2.3 on the Gated Community).

Twelve screens built from the asset model (screens.py): overview, water, power, security, clubhouse, six neighbourhoods
and a pump screen for every booster pump. The checks:

- every tag on every screen exists, every link goes to a screen that exists, every asset is in the model;
- in Arabic, a pump trip shows on the water screen at the right pump (high priority marker, blinking) and rolls up to
  the overview's "Water and pumping" button; an operator acknowledges it from the pump's faceplate;
- the zone C power cut shows on the zone C screen: 50 villas without power, each with its (low) alarm marker;
- a phone sees the water screen as a list; the wall display cycles through the overview and the subsystems;
- the pump screen shows P-2 when opened for P-2.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import pathlib
import sys
import time

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import pytest  # noqa: E402

TOKENS = {"gc6-op": {"user": "control.room", "role": "operator"}, "gc6-view": {"user": "wall", "role": "viewer"}}


@pytest.fixture(scope="module")
def gc():
    from pilot import Pilot
    loop = asyncio.new_event_loop()
    p = loop.run_until_complete(Pilot(tokens=TOKENS, cameras=False, chargers=False).start())
    yield p, loop
    loop.run_until_complete(p.stop())
    loop.close()


def test_every_screen_is_complete(gc):
    p, loop = gc
    from daq_platform.screens import screen_tags

    async def go():
        docs = await p.store.run(p.store.list_screens)
        ids = {d["screen_id"] for d in docs}
        assets = set((await p.store.run(p.store.asset_names)).keys())
        problems, tags_total = [], 0
        for d in docs:
            tags = screen_tags(d)
            tags_total += len(tags)
            got = await p.store.run(p.store.tag_values, tags)
            problems += [f"{d['screen_id']}: tag {t}" for t in tags if t not in got]
            for e in d["elements"]:
                if e.get("link", {}).get("screen") and e["link"]["screen"] not in ids:
                    problems.append(f"{d['screen_id']}: link to {e['link']['screen']}")
                for a in (e.get("asset"), e.get("link", {}).get("asset")):
                    if a and a not in assets:
                        problems.append(f"{d['screen_id']}: asset {a}")
                if not (e.get("label_ar") or not e.get("label")):
                    problems.append(f"{d['screen_id']}: {e['id']} has no Arabic label")
                # a figure needs a name on a phone too: its own label or a caption just to its left (as the list reads it)
                if e["type"] in ("value", "kpi", "bar", "gauge") and e.get("bind") and not e.get("label_ar") and not any(
                        t["type"] == "text" and t.get("label_ar") and 0 <= e["x"] - (t["x"] + t["w"]) < 60
                        and abs(t["y"] + t["h"] / 2 - (e["y"] + e["h"] / 2)) <= max(e["h"], t["h"]) / 2 + 4 for t in d["elements"]):
                    problems.append(f"{d['screen_id']}: {e['id']} has no name for the phone list")
        return docs, tags_total, problems
    docs, n, problems = loop.run_until_complete(go())
    assert len(docs) == 12 and problems == [], problems[:10]
    assert next(d for d in docs if d["screen_id"] == "overview")["home"]
    print(f"\n  12 screens, {sum(len(d['elements']) for d in docs)} elements, {n} tag bindings; all tags, links and assets exist; all labels in Arabic")


def test_incidents_on_the_screens_in_arabic(gc):
    p, loop = gc
    pw = pytest.importorskip("playwright.async_api")
    m = p.twin.model

    async def go():
        async with pw.async_playwright() as play:
            browser = await play.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1920, "height": 1150})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(f"{p.base}/?token=gc6-op&lang=ar#screens")
            await pg.wait_for_selector("[data-screen='overview']")
            await pg.click("[data-screen='overview'] .screen-open")
            await pg.wait_for_selector("#hmi-svg")
            assert "نظرة عامة على الكمبوند" in await pg.inner_text("#hmi-title")
            # the pump trip
            running = next(i for i, x in enumerate(m.v["ps"]["pumps"]) if x["running"])
            asset = f"ps1-p{running + 1}"
            t0 = time.time()
            m.incident("pump_trip", pump=running)
            water_btn = "#hmi-svg [data-type='button']:has(text)"
            await pg.wait_for_function("""() => [...document.querySelectorAll("#hmi-svg [data-type='button']")]
                .some((g) => g.textContent.includes('المياه والضخ') && g.querySelector('.hmi-amark[data-prio="high"]'))""", timeout=20000)
            rolled = time.time() - t0
            await pg.screenshot(path="/tmp/gc6-overview-ar.png")
            await pg.goto(f"{p.base}/?token=gc6-op&lang=ar#screen-water")
            sel = f"#hmi-svg [data-asset='{asset}'][data-type='pump']"
            await pg.wait_for_selector(f"{sel} .hmi-amark.hmi-blink[data-prio='high']", timeout=10000)
            await pg.screenshot(path="/tmp/gc6-water-ar.png")
            await pg.click(sel)
            await pg.wait_for_selector("#faceplate [data-fp-ack]")
            assert f"مضخة رفع P-{running + 1}" in await pg.inner_text("#faceplate")   # the asset's Arabic name (2.4)
            await pg.click("#faceplate [data-fp-ack]")
            await pg.wait_for_selector(f"{sel} .hmi-amark:not(.hmi-blink)", timeout=10000)
            await pg.click("#fp-close")
            m.clear()
            # the zone C power cut
            m.incident("power_cut", zone="c")
            await pg.goto(f"{p.base}/?token=gc6-op&lang=ar#screen-zone-c")
            await pg.wait_for_function("document.querySelectorAll(\"#hmi-svg [data-type='villa'] path[stroke-dasharray]\").length >= 50", timeout=40000)
            await pg.wait_for_function("document.querySelectorAll(\"#hmi-svg [data-type='villa'] .hmi-amark[data-prio='low']\").length >= 50", timeout=40000)
            await pg.screenshot(path="/tmp/gc6-zone-c-ar.png")
            m.clear()
            # a phone: the water screen as a list
            await pg.set_viewport_size({"width": 390, "height": 844})
            await pg.goto(f"{p.base}/?token=gc6-op&lang=ar#screen-water")
            await pg.wait_for_selector("#hmi-list .hmi-row")
            text = await pg.inner_text("#hmi-list")
            assert "الخزان الأرضي T-1" in text and "محطة الضخ PS-1" in text
            await pg.screenshot(path="/tmp/gc6-phone-ar.png", full_page=True)
            # the pump screen, for P-2
            await pg.set_viewport_size({"width": 1920, "height": 1150})
            await pg.goto(f"{p.base}/?token=gc6-op&lang=ar#screen-pump-detail~ps1-p2")
            await pg.wait_for_selector("#hmi-svg")
            assert "مضخة رفع P-2" in await pg.inner_text("#hmi-title")
            await pg.wait_for_function("[...document.querySelectorAll(\"#hmi-svg [data-type='bar']\")].some((g) => /\\d/.test(g.textContent))")
            # the wall display
            await pg.goto(f"{p.base}/?token=gc6-view&lang=ar#wall-overview,water,power,security~5")
            await pg.wait_for_selector("#wall-name")
            seen = set()
            end = time.time() + 25
            while time.time() < end and len(seen) < 4:
                seen.add(await pg.inner_text("#wall-name"))
                await pg.wait_for_timeout(500)
            assert len(seen) == 4, seen
            await browser.close()
            assert errors == [], errors
            return rolled
    rolled = loop.run_until_complete(go())
    print(f"\n  pump trip on the overview's Water button {rolled:.1f} s after it happened; acknowledged from the faceplate; zone C power cut on 50 villas; phone list; wall display cycles 4 screens")
