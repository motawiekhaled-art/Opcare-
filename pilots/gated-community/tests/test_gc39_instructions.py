"""GC.39 — instructions behind a button: every page of the compound opens with its title, not a paragraph of how-to.

Each page's explanation is folded away under an "Instructions" button beside its title. On the twin, an operator:
1. goes through every page the menu offers: each page with a heading shows the button, closed, and no explanation
   outside it (status lines, marked "keep", may stay);
2. opens the instructions on Energy, sees the explanation, moves to another Energy tab and reloads: still open;
3. closes it again; in Arabic the button reads "التعليمات".
Screenshots: pilots/gated-community/out/instructions/ (not committed).

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import pytest  # noqa: E402

PASSWORD = "Opcare-test-2026"
OUT = HERE / "out" / "instructions"
VIEW = "main:not([hidden])"
STATE = f"""() => {{
  const head = document.querySelector('{VIEW} .page-head');
  if (!head) return null;
  const btn = head.querySelector('.ins-btn'), panel = head.querySelector('.ins-panel');
  const loose = [...head.querySelectorAll('p')].filter((p) => !p.closest('.ins-panel') && !p.classList.contains('keep') && p.textContent.trim());
  return {{button: !!btn, open: btn ? btn.getAttribute('aria-expanded') === 'true' : null, label: btn ? btn.textContent.trim() : '',
          shown: !!panel && !panel.hidden, text: panel ? panel.textContent.trim() : '', loose: loose.map((p) => p.textContent.slice(0, 60))}};
}}"""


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


def test_instructions_are_behind_a_button_on_every_page(gc):
    p, loop = gc
    pw = pytest.importorskip("playwright.async_api")
    OUT.mkdir(parents=True, exist_ok=True)

    async def sign_in(pg, lang):
        await pg.goto(f"{p.base}/?lang={lang}")
        await pg.wait_for_selector("#login-user:visible, #user:has-text('Operator 1')")
        if await pg.is_visible("#login-user"):           # the second time the session is still signed in
            await pg.fill("#login-user", "operator1")
            await pg.fill("#login-pass", PASSWORD)
            await pg.click("#login-btn")
            await pg.wait_for_selector("#user:has-text('Operator 1')")

    async def visit(pg, href, head=False):
        await pg.evaluate(f"location.hash = '{href}'")
        if head:   # this page has a heading: wait until it is drawn and its button is in place
            await pg.wait_for_selector(f"{VIEW} .page-head .ins-btn")
        else:
            await pg.wait_for_timeout(700)
        return await pg.evaluate(STATE)

    async def go():
        async with pw.async_playwright() as play:
            browser = await play.chromium.launch()
            pg = await (await browser.new_context(viewport={"width": 1600, "height": 1000})).new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))

            # 1 every page the operator's menu offers: button closed, no explanation outside it
            await sign_in(pg, "en")
            hrefs = await pg.evaluate("[...document.querySelectorAll('#sidenav a')].filter((a) => a.offsetParent).map((a) => a.getAttribute('href'))")
            assert len(hrefs) > 10, hrefs
            with_head = 0
            for href in hrefs:
                s = await visit(pg, href)
                if s is None:
                    continue
                with_head += 1
                assert not s["loose"], (href, s["loose"])
                if s["button"]:
                    assert s["open"] is False and not s["shown"] and s["label"] == "Instructions", (href, s)
            assert with_head > 10

            # 2 open on Energy; another Energy tab and a reload keep it open
            s = await visit(pg, "#energy", head=True)
            assert s["button"] and not s["shown"]
            await pg.click(f"{VIEW} .page-head .ins-btn")
            s = await pg.evaluate(STATE)
            assert s["open"] and s["shown"] and len(s["text"]) > 40 and s["label"] == "Hide instructions", s
            await pg.screenshot(path=str(OUT / "energy-open.png"))
            s = await visit(pg, "#energy-carbon", head=True)
            assert s["open"] and s["shown"], s
            await pg.reload()
            await pg.wait_for_selector(f"{VIEW} .page-head .ins-btn")
            s = await pg.evaluate(STATE)
            assert s["open"] and s["shown"], s

            # 3 close it; in Arabic the button names itself in Arabic
            await pg.click(f"{VIEW} .page-head .ins-btn")
            s = await pg.evaluate(STATE)
            assert not s["open"] and not s["shown"]
            await sign_in(pg, "ar")
            s = await visit(pg, "#alarms", head=True)
            assert s["button"] and s["label"] == "التعليمات" and not s["shown"], s
            await pg.screenshot(path=str(OUT / "alarms-ar.png"))
            assert not errors, errors
            await browser.close()

    loop.run_until_complete(go())
