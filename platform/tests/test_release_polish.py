"""Before 1.0.0: the residents' welcome letter (Admin → Residents → Welcome letter) and the fallback model on Assistant →
Settings, through the API and in a browser.

Run from the repository root:  python -m pytest platform/tests/test_release_polish.py -q
"""
import asyncio
import io
import pathlib
import sys
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from test_industry_packs import Stack  # noqa: E402

SMALL = {"neighbourhoods": 1, "villas_per_neighbourhood": 4, "substations": 1, "perimeter_zones": 1, "light_pillars": 1}


def get(s, path, token):
    req = urllib.request.Request(s.base + path, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.read(), r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers


def test_the_welcome_letter_carries_the_compounds_address_and_qr_code():
    pypdf = pytest.importorskip("pypdf")

    async def run():
        async with Stack() as s:
            await s.call("POST", "/api/industry-packs/buildings/compound/apply", body={"site_id": "c1", "name": "Palm Gardens", "name_ar": "حدائق النخيل", "answers": SMALL})
            st, pdf, h = await asyncio.to_thread(get, s, "/api/residents/welcome?site=c1&lang=en&contact=Office%200100%20123%204567", "t-admin")
            assert st == 200 and pdf[:4] == b"%PDF" and "residents-welcome-c1-en.pdf" in h["Content-Disposition"]
            doc = pypdf.PdfReader(io.BytesIO(pdf))
            text = doc.pages[0].extract_text()
            assert len(doc.pages) == 1
            assert "Palm Gardens" in text and f"{s.base}/resident/" in text and "Office 0100 123 4567" in text, text
            assert doc.pages[0].images, "the QR code"
            # with a public address, the letter carries it
            st, r = await s.call("PUT", "/api/notify/settings", "t-admin", {"public_url": "https://residents.palmgardens.example"})
            assert st == 200, r
            st, pdf, _ = await asyncio.to_thread(get, s, "/api/residents/welcome?site=c1&lang=en", "t-admin")
            assert "https://residents.palmgardens.example/resident/" in pypdf.PdfReader(io.BytesIO(pdf)).pages[0].extract_text()
            st, pdf, _ = await asyncio.to_thread(get, s, "/api/residents/welcome?site=c1&lang=ar", "t-admin")
            assert st == 200 and len(pypdf.PdfReader(io.BytesIO(pdf)).pages) == 1
            assert (await asyncio.to_thread(get, s, "/api/residents/welcome?site=c1&lang=fr", "t-admin"))[0] == 400
            assert (await asyncio.to_thread(get, s, "/api/residents/welcome?site=nope&lang=en", "t-admin"))[0] == 404
            assert (await asyncio.to_thread(get, s, "/api/residents/welcome?site=c1&lang=en", "t-eng"))[0] == 403
    asyncio.run(run())


def test_the_fallback_model_round_trips_through_the_settings():
    async def run():
        async with Stack() as s:
            fb = {"provider": "openai", "model": "qwen", "base_url": "http://10.0.0.5:8000/v1", "api_key_secret": ""}
            st, r = await s.call("PUT", "/api/assistant/settings", "t-admin", {"fallback": fb})
            assert st == 200 and r["fallback"] == fb
            st, r = await s.call("GET", "/api/assistant/settings", "t-eng")
            assert r["fallback"]["base_url"] == "http://10.0.0.5:8000/v1"
            st, r = await s.call("PUT", "/api/assistant/settings", "t-admin", {"fallback": None})
            assert "fallback" not in r
    asyncio.run(run())


def test_welcome_letter_and_fallback_in_a_browser(tmp_path):
    pw = pytest.importorskip("playwright.async_api")
    from test_tenancy import PW
    from test_tenancy import Stack as TStack

    async def run():
        async with TStack() as s, pw.async_playwright() as p:
            browser = await p.chromium.launch()
            errors = []
            ctx = await browser.new_context(viewport={"width": 1440, "height": 1000}, accept_downloads=True)
            pg = await ctx.new_page()
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(s.base + "/")
            await pg.wait_for_selector("#login-form", state="visible")
            await pg.fill("#login-user", "admin")
            await pg.fill("#login-pass", PW)
            await pg.click("#login-btn")
            await pg.wait_for_selector("#login", state="hidden")
            # the assistant's fallback model
            await pg.goto(s.base + "/#assistant-settings")
            await pg.wait_for_selector("#as-fb-provider")
            await pg.select_option("#as-fb-provider", "openai")
            await pg.fill("input[name=fb_model]", "qwen")
            await pg.fill("input[name=fb_base_url]", "http://10.0.0.5:8000/v1")
            await pg.click("#as-save")
            await pg.wait_for_function("document.querySelector('#as-fb-provider') && document.querySelector('#as-fb-provider').value === 'openai' && !document.getElementById('toast').hidden")
            assert s.platform.assistant.settings["fallback"]["base_url"] == "http://10.0.0.5:8000/v1"
            # the welcome letter, from Admin → Residents (a site id typed: no residents yet)
            await pg.goto(s.base + "/#residents")
            await pg.wait_for_selector("#res-welcome-panel")
            sites = [a["asset_id"] for a in await s.store.run(s.store.list_assets)]
            await pg.fill("#res-welcome-site", sites[0] if sites else "")
            for lang in ("en", "ar"):
                async with pg.expect_download() as dl:
                    await pg.click("#res-welcome-export")   # the file is in the Export menu
                    await pg.click(f"#res-welcome-{lang}")
                path = tmp_path / f"w-{lang}.pdf"
                await (await dl.value).save_as(path)
                assert path.read_bytes()[:4] == b"%PDF"
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())
