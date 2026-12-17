"""Report acceptance in a browser (roadmap Gate 3): an engineer sends a report made for acceptance from its page; the
customer answers from the link; the Gate 3 page, in Arabic, shows the answer with nothing left in English.
Run from the repository root:  python -m pytest platform/tests/test_acceptance_gui.py -q
"""
import asyncio

from test_acceptance import ESG, Stack, setup  # noqa: F401  (puts platform/ on sys.path)
from test_screens import ALLOWED, COLLECT, browser_or_skip  # noqa: E402


def test_send_for_acceptance_answer_and_the_gate3_page():
    pw = browser_or_skip()

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            f, t = await setup(s)
            assert (await s.call("POST", "/api/notify/people", body={"person_id": "dev", "name": "Mona Farid", "email": "mona@developer.example", "language": "en"}))[0] == 201
            await s.call("POST", "/api/reports", body=ESG)
            run_ = await s.platform.reports.run("esg", s.platform.energy.local(f), s.platform.energy.local(t), None, "manual")
            browser = await p.chromium.launch()
            pg = await (await browser.new_context(viewport={"width": 1400, "height": 1000})).new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(f"{s.base}/?token=t-eng&lang=en#report-run-{run_['run_id']}")
            await pg.wait_for_selector("#ask-acceptance input[value='dev']")
            await pg.check("#ask-acceptance input[value='dev']")
            await pg.click("#acceptance-send")
            await pg.wait_for_selector("#acceptance-links a")
            href = await pg.get_attribute("#acceptance-links a", "href")
            # the customer, in a page of his own
            cust = await browser.new_page()
            await cust.goto(s.base + href)
            await cust.fill("#comment", "Looks right.")
            await cust.click("#accept")
            await cust.wait_for_selector("text=the report is accepted")
            await pg.goto(f"{s.base}/?token=t-eng&lang=ar#acceptance-gate")
            await pg.wait_for_selector("#acceptance-table [data-person='dev'] [data-status='accepted']")
            assert await pg.inner_text("#gate3-status") == "اجتازت"
            left = {x for x in await pg.evaluate(COLLECT) if not ALLOWED.match(x)}
            assert left == set(), f"English left on the Gate 3 page: {left}"
            await pg.goto(f"{s.base}/?token=t-eng&lang=ar#reports")
            await pg.wait_for_selector("#acceptance-gate-card")
            assert errors == [], errors
            await browser.close()
    asyncio.run(run())
