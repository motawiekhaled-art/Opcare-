"""The hosted web demo page (tools/demo/build_web_demo.py) is self-contained and carries the current GUI."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_web_demo_page_is_self_contained():
    spec = importlib.util.spec_from_file_location("build_web_demo", ROOT / "tools" / "demo" / "build_web_demo.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    page = mod.build()
    assert page.startswith('<meta charset="utf-8">\n<title>')
    assert "/static/" not in page and "<script src" not in page and "<!doctype" not in page.lower()
    assert "window.__DEMO_CATALOG__" in page and "Energy & Utilities" in page
    # the stand-in server loads before the GUI scripts, so they use its fetch and EventSource
    assert page.index("window.EventSource = DemoEventSource") < page.index("es = new EventSource(")


def _load():
    spec = importlib.util.spec_from_file_location("build_web_demo", ROOT / "tools" / "demo" / "build_web_demo.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_web_demo_carries_every_gui_script_and_the_side_menu():
    """The demo takes its scripts from index.html, so a new screen or the side menu cannot be left out again."""
    import re
    mod = _load()
    html = (ROOT / "platform" / "web" / "index.html").read_text(encoding="utf-8")
    page = mod.build()
    names = mod.gui_scripts(html)
    assert "sidenav.js" in names and "board.js" in names and names.index("share.js") < names.index("app.js")
    for name in names:   # each script's first line appears in the page
        first = next(l for l in (ROOT / "platform" / "web" / name).read_text(encoding="utf-8").splitlines() if l.strip())
        assert first.replace("</script", "<\\/script") in page, name
    assert 'id="sidenav"' in page
    assert page.index("window.EventSource = DemoEventSource") < page.index('$("nav-backdrop").addEventListener')
    # the entries the demo hides are real menu entries (the list does not go stale)
    menu = set(re.findall(r'<a href="(#[a-z0-9-]+)"', html))
    assert set(mod.DEMO_NOT_SERVED) <= menu


def test_web_demo_side_menu_in_a_browser(tmp_path):
    """Signed in to the demo page: the menu is on the left in English and on the right in Arabic, and every entry it
    shows opens a page the in-browser server can serve (no "No route")."""
    import asyncio
    import pytest
    pw = pytest.importorskip("playwright.async_api")
    out = tmp_path / "demo.html"
    out.write_text(_load().build(), encoding="utf-8")

    async def sign_in(page):   # the demo always opens on its sign-in form (data lives in the page)
        await page.wait_for_selector("#login-user", state="visible")
        await page.fill("#login-user", "admin")
        await page.fill("#login-pass", "Opcare@2026")
        await page.click("#login-form button[type=submit]")
        await page.wait_for_function("() => document.getElementById('login').hidden")

    async def run():
        async with pw.async_playwright() as p:
            browser = await p.chromium.launch()
            try:
                page = await browser.new_page(viewport={"width": 1400, "height": 900})
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                await page.goto(out.as_uri())
                await sign_in(page)
                box = await page.evaluate("() => document.getElementById('sidenav').getBoundingClientRect().toJSON()")
                assert box["left"] == 0 and box["width"] > 200
                hrefs = await page.evaluate("""() => [...document.querySelectorAll('#sidenav a')]
                    .filter((a) => !a.closest('.demo-off')).map((a) => a.getAttribute('href'))""")
                assert "#live" in hrefs and "#board" not in hrefs
                # the demo notice is one line; its instructions open from a button, closed at first
                banner = await page.evaluate("""() => { const b = document.querySelector('.demo-banner .ins-btn');
                    const p = document.querySelector('.demo-banner .ins-panel');
                    return {btn: !!b, open: b && b.getAttribute('aria-expanded'), hidden: !!p && p.hidden} }""")
                assert banner == {"btn": True, "open": "false", "hidden": True}, banner
                await page.click(".demo-banner .ins-btn")
                assert await page.is_visible(".demo-banner .ins-panel")
                # "?" opens the manual's chapter for the page, from the manuals built into the demo; search works
                await page.evaluate("location.hash = '#alarms'")
                await page.wait_for_timeout(300)
                await page.click("#help-btn")
                await page.wait_for_selector("#doc-body h1")
                assert (await page.evaluate("location.hash")).startswith("#docs/operator/en/03-alarms")
                await page.fill("#doc-search", "shelve")
                await page.wait_for_selector("#doc-results li")
                assert not await page.is_visible("#doc-pdf")          # the manual's PDF needs the platform
                for h in hrefs:
                    await page.evaluate(f"location.hash = '{h}'")
                    await page.wait_for_timeout(250)
                    text = await page.evaluate("() => ([...document.querySelectorAll('main')].find((m) => !m.hidden) || {}).innerText || ''")
                    assert "No route" not in text, h
                async with page.expect_navigation():   # the language button reloads the page
                    await page.click("#lang-btn")
                await sign_in(page)
                await page.wait_for_function("() => document.documentElement.dir === 'rtl'")
                box = await page.evaluate("() => document.getElementById('sidenav').getBoundingClientRect().toJSON()")
                assert box["right"] == 1400
                assert not errors, errors
            finally:
                await browser.close()

    asyncio.run(run())


def test_web_demo_carries_the_manuals(tmp_path):
    """Every chapter of every manual is in the demo, in both languages where written; with images=, the screenshots
    are files beside the page instead of data: URIs."""
    mod = _load()
    inline = mod.docs_bundle()
    assert len(inline["chapters"]) >= 70 and {m["manual"] for m in inline["manuals"]} == {"operator", "admin", "integrator", "roles"}
    assert any("data:image/" in c["html"] for c in inline["chapters"].values()) and inline["search"]
    split = mod.docs_bundle(tmp_path)
    assert not any("data:image/" in c["html"] for c in split["chapters"].values())
    shots = list((tmp_path / "manual-img").rglob("*.jpg"))
    assert shots and all(f'src="{f.relative_to(tmp_path).as_posix()}"' in "".join(c["html"] for c in split["chapters"].values()) for f in shots[:5])
