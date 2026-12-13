"""Alarms › Notify screen (roadmap step 2.2) in a real browser: set up an SMS gateway, add a person and send a test,
build a rota and an escalation policy with the forms, raise an alarm, and see it on the on-call page and in the delivery
log. Then the hosted demo's Notify views.

Run from the repository root:  python -m pytest platform/tests/test_notify_gui.py -q
"""
import asyncio
import os
import pathlib

import pytest

from test_alarms import ROOT, Stack  # noqa: F401
from fake_providers import Providers


def test_notify_screen_in_a_browser():
    pw = pytest.importorskip("playwright.async_api")

    async def run():
        prov = Providers()
        os.environ["OPCARE_SECRET_GW_KEY"] = "gw-secret-key"
        try:
            async with Stack() as s, pw.async_playwright() as p:
                await s.send([("ps.tank.level", 60.0, 192)])
                await s.call("POST", "/api/alarm-rules", body={"rule_id": "tank-lo", "name": "Tank level low", "target": {"tag": "ps.tank.level"},
                                                              "condition": {"type": "low", "limit": 25}, "priority": "high", "message": "Ground tank at {value} %"})
                browser = await p.chromium.launch()
                pg = await browser.new_page(viewport={"width": 1440, "height": 1100})
                errors = []
                pg.on("pageerror", lambda e: errors.append(str(e)))
                await pg.goto(f"{s.base}/?token=t-admin#alarms-notify")
                await pg.wait_for_selector("#notify-oncall")
                assert "No channel is set up yet" in await pg.inner_text("#notify-oncall")

                # channels: an HTTP SMS gateway, and the public address
                await pg.click("#notify-tab-channels")
                await pg.fill("#notify-public-url", s.base)
                await pg.click("#notify-settings-save")
                await pg.wait_for_selector("#toast:has-text('Saved')")
                await pg.click("[data-edit-channel='sms']")
                await pg.select_option("#channel-provider-sms", "http")
                form = "#channel-form-sms"
                await pg.fill(f"{form} [name=url]", prov.base + "/gateway")
                await pg.fill(f"{form} [name=token_ref]", "gw-key")
                await pg.fill(f"{form} [name=headers]", '{"Authorization": "Bearer {secret}"}')
                await pg.fill(f"{form} [name=body]", '{"to": "{to}", "text": "{text}"}')
                await pg.click("#channel-save-sms")
                await pg.wait_for_selector("#toast:has-text('SMS saved')")
                assert "on · another sms gateway" in (await pg.inner_text("[data-channel='sms']")).lower()

                # a person, and a test SMS
                await pg.click("#notify-tab-people")
                await pg.click("#person-new")
                await pg.fill("#person-name", "Omar Hassan")
                await pg.fill("#person-role", "Gate guard")
                await pg.fill("#person-phone", "0100")                       # not international: explained
                await pg.click("#person-save")
                await pg.wait_for_selector("#notify-error:has-text('international format')")
                await pg.fill("#person-phone", "+201001110001")
                await pg.select_option("#person-language", "ar")
                await pg.click("#person-save")
                await pg.wait_for_selector("[data-person='omar-hassan']")
                await pg.click("[data-test='omar-hassan/sms']")
                await pg.wait_for_selector("#toast:has-text('accepted by the provider')")
                g = (await asyncio.to_thread(prov.wait, "gateway", 1))[0]
                assert g["to"] == "+201001110001" and "Opcare" in g["body"] and g["headers"]["Authorization"] == "Bearer gw-secret-key"

                # a rota: one all-day shift
                await pg.click("#notify-tab-rotas")
                await pg.click("#rota-new")
                await pg.fill("#rota-name", "Gate guards")
                await pg.fill("[data-shift='0'] .shift-from", "00:00")
                await pg.fill("[data-shift='0'] .shift-to", "00:00")
                await pg.check("#shift-people-0 input[value='omar-hassan']")
                await pg.click("#rota-save")
                await pg.wait_for_selector("[data-rota='gate-guards']")
                assert "Omar Hassan" in await pg.inner_text("[data-rota='gate-guards']")

                # a policy: at once to the guards by SMS
                await pg.click("#notify-tab-policies")
                await pg.click("#policy-new")
                await pg.fill("#policy-name", "Urgent alarms")
                await pg.check("[data-step='0'] input[value='rota:gate-guards']")
                await pg.uncheck("[data-step='0'] .days label:has-text('WhatsApp') input")
                await pg.click("#step-add")
                await pg.check("[data-step='1'] input[value='person:omar-hassan']")
                await pg.click("#policy-save")
                await pg.wait_for_selector("[data-policy='urgent-alarms']")
                text = await pg.inner_text("[data-policy='urgent-alarms']")
                assert "at once: on call: Gate guards by SMS" in text and "after 10 min: Omar Hassan by SMS" in text

                # the alarm: an SMS within seconds; the escalation shows on the on-call page; the delivery log
                await s.send([("ps.tank.level", 20.0, 192)])
                sms = (await asyncio.to_thread(prov.wait, "gateway", 2, None, 20))[1]
                assert sms["body"].startswith("[عالٍ] Ground tank at 20") and s.base + "/a/" in sms["body"]
                await pg.click("#notify-tab-oncall")
                await pg.wait_for_selector("#notify-open tbody tr")
                row = await pg.inner_text("#notify-open tbody tr")
                assert "Ground tank at 20" in row and "Urgent alarms" in row and "Omar Hassan" in row
                await pg.screenshot(path="/tmp/notify-oncall.png")
                await pg.click("#notify-tab-delivery")
                await pg.wait_for_selector("#notify-log tbody tr")
                log = await pg.inner_text("#notify-log")
                assert "Sent" in log and "Test" in log and "Alarm" in log and "+201001110001" in log
                await pg.screenshot(path="/tmp/notify-delivery.png")
                await pg.click("#notify-tab-policies")
                await pg.click("[data-edit-policy='urgent-alarms']")
                await pg.wait_for_selector("#policy-form")
                await pg.screenshot(path="/tmp/notify-policy.png", full_page=True)
                # an operator sees on call and delivery only, with numbers masked
                await pg.goto(f"{s.base}/?token=t-op#alarms-notify")
                await pg.wait_for_selector("#notify-oncall")
                assert await pg.locator("#notify-tab-people").count() == 0
                await pg.click("#notify-tab-delivery")
                await pg.wait_for_selector("#notify-log tbody tr")
                assert "+201001110001" not in await pg.inner_text("#notify-log")
                await browser.close()
                assert errors == [], errors
        finally:
            prov.close()
            os.environ.pop("OPCARE_SECRET_GW_KEY", None)
    asyncio.run(run())


def test_hosted_demo_notify_views(tmp_path):
    pw = pytest.importorskip("playwright.async_api")
    import importlib.util
    spec = importlib.util.spec_from_file_location("build_web_demo", ROOT / "tools" / "demo" / "build_web_demo.py")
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
            await pg.click("#tab-alarms")
            await pg.click("#alarms-view-notify")
            await pg.wait_for_selector("#notify-oncall [data-rota='substation-duty']")
            assert "control room" in (await pg.inner_text("#notify-oncall")).lower()
            await pg.click("#notify-tab-people")
            await pg.wait_for_selector("[data-person='ahmed']")
            await pg.click("[data-test='ahmed/sms']")
            await pg.wait_for_selector("#toast:has-text('hosted demo')")
            await pg.click("#notify-tab-policies")
            await pg.wait_for_selector("[data-policy='substation-urgent']")
            await pg.click("#notify-tab-channels")
            await pg.wait_for_selector("[data-channel='whatsapp']")
            await pg.click("#notify-tab-delivery")
            await pg.wait_for_selector("#notify-log")
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())
