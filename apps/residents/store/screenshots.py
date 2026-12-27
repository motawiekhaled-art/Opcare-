"""Store screenshots of Opcare Residents from the digital twin (Opcare Gardens), in Arabic and English:
the villa's meters, the monthly bill with its meters and the Fawry reference, a visitor pass with its QR, a service
request, and a notice. Sizes the stores take: App Store 6.9" (1320×2868) and 6.5" (1284×2778), Google Play phone
(1080×1920).

Run from the repository root (needs Playwright's Chromium):
    python apps/residents/store/screenshots.py            # writes apps/residents/store/screenshots/<size>/<lang>-NN-<screen>.png
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import sys
from datetime import date, timedelta

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in (ROOT / "pilots" / "gated-community", ROOT / "platform" / "tests", ROOT / "platform"):
    sys.path.insert(0, str(p))
OUT = pathlib.Path(__file__).resolve().parent / "screenshots"
SIZES = {"appstore-6.9": (440, 956, 3), "appstore-6.5": (428, 926, 3), "play-phone": (360, 640, 3)}      # CSS px × scale
TARIFF = {"electricity": {"enabled": True, "method": "progressive", "fixed_fee": 25, "bands": "100:0.68, 250:0.95, 650:1.55, 1000:1.95, *:2.23"},
          "water": {"enabled": True, "fixed_fee": 5, "bands": "30:4.5, 60:6, *:8"}, "gas": {"enabled": True, "bands": "*:3.5"}, "due_days": 15}


async def main() -> None:
    from playwright.async_api import async_playwright
    from pilot import Pilot
    from test_config_screens import http
    from test_payments import ENV, Gateways
    os.environ.update(ENV)
    gw = Gateways()
    first_prev = (date.today().replace(day=1) - timedelta(days=1)).replace(day=1)
    async with Pilot(cameras=False, chargers=False, login_hint=False, history_days=(date.today() - first_prev).days + 3, screens=False) as p:
        call = lambda m, path, tok=None, body=None: asyncio.to_thread(http, m, p.base + path, tok, body)   # noqa: E731
        st, r = await call("POST", "/api/login", None, {"username": "admin", "password": p.admin_password})
        tok = r["token"]
        await p.platform.tenancy.tree.ready()
        site = p.platform.tenancy.tree.root_of("villa-c012")
        st, r = await call("PUT", f"/api/assets/{site}", tok, {"name": "Opcare Gardens", "name_ar": "حدائق أوبكير"})     # without "(digital twin)"
        assert st == 200, r
        await call("POST", "/api/residents", tok, {"villa": "villa-c012", "name": "Nour Hassan", "phone": "+201110000012", "language": "ar"})
        await call("PUT", f"/api/residents/tariffs/{site}", tok, TARIFF)
        st, run = await call("POST", "/api/residents/bills", tok, {"site": site, "month": first_prev.strftime("%Y-%m")})
        for ln in [x for x in run["lines"] if set(x["flags"]) & {"no readings", "no meter", "meter went backwards"}]:
            await call("PATCH", f"/api/residents/bills/{run['run_id']}/lines", tok, {"villa": ln["villa"], "utility": ln["utility"], "exclude": True, "note": "screenshots"})
        await call("POST", f"/api/residents/bills/{run['run_id']}/issue", tok)
        await call("PUT", f"/api/residents/payment-settings/{site}", tok,
                   {"paymob": {"enabled": True, "public_key": "egy_pk_test_1", "secret_key_ref": "pm-secret", "hmac_secret_ref": "pm-hmac", "integration_ids": [1], "api_base": gw.base},
                    "fawry": {"enabled": True, "merchant_code": "770000017341", "secure_key_ref": "fw-key", "api_base": gw.base}})
        await call("POST", "/api/resident-notices", tok, {"site": site, "title": "Pool maintenance on Saturday", "title_ar": "صيانة حمام السباحة يوم السبت",
                                                         "text": "The clubhouse pool is closed from 8:00 to 14:00.", "text_ar": "حمام السباحة بالنادي مغلق من 8:00 إلى 14:00."})
        rs = p.platform.residents
        await call("POST", "/api/resident/login/code", None, {"phone": "+201110000012"})
        st, ses = await call("POST", "/api/resident/login/verify", None, {"phone": "+201110000012", "code": rs.last_code})
        rt = ses["token"]
        await call("POST", "/api/resident/requests", rt, {"title": "ضوء الحديقة الأمامية لا يعمل", "text": "بجوار البوابة"})
        await call("POST", "/api/resident/passes", rt, {"visitor": "Ahmed Fathy", "hours": 6})
        bill = next(c for c in (await call("GET", "/api/resident/charges", rt))[1]["charges"] if c.get("kind") == "utility")
        await call("POST", f"/api/resident/charges/{bill['charge_id']}/pay", rt, {"gateway": "fawry"})
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            for size, (w, h, scale) in SIZES.items():
                for lang in ("ar", "en"):
                    ctx = await browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=scale, is_mobile=True, has_touch=True,
                                                    locale="ar-EG" if lang == "ar" else "en-GB")
                    pg = await ctx.new_page()
                    await pg.goto(f"{p.base}/resident/")
                    await pg.evaluate(f"localStorage.setItem('opcare-resident-token', '{rt}'); localStorage.setItem('opcare-resident-lang', '{lang}')")
                    folder = OUT / size
                    folder.mkdir(parents=True, exist_ok=True)
                    for n, (tab, ready) in enumerate((("home", "[data-meter]"), ("charges", "[data-charge] .breakdown"), ("passes", "[data-pass] img.qr"),
                                                      ("requests", "[data-wo]"), ("notices", "[data-notice]")), 1):
                        await pg.goto(f"{p.base}/resident/#{tab}")
                        await pg.reload()
                        await pg.wait_for_selector(ready)
                        await pg.wait_for_timeout(400)
                        await pg.screenshot(path=str(folder / f"{lang}-{n:02d}-{tab}.png"))
                    await ctx.close()
            await browser.close()
    gw.close()
    print(f"screenshots in {OUT}")


if __name__ == "__main__":
    asyncio.run(main())
