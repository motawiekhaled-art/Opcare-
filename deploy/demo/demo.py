"""The public demo compound: the Opcare Gardens twin (300 villas, 17 sources, 11 protocols) with the platform, set up
for store reviewers and sales demonstrations, and fresh every night.

- About 40 days of history, last month's utility bills issued, a monthly service charge, notices, a visitor pass and a
  service request, so every screen has something on it.
- A reviewer resident (e-mail and password) for Google Play and App Store reviewers, and Opcare's admin account; both
  passwords come from the environment, never from the repository.
- Payments through the demo gateways (demo_gateways.py): a payment page that says no money moves, Fawry references
  "paid" by themselves after a few minutes, the same signed callbacks as the real gateways.
- Everything is in memory: at 03:30 Cairo time the process ends and the container starts it again, from scratch.

    DEMO_ADMIN_PASSWORD=… DEMO_REVIEWER_PASSWORD=… python deploy/demo/demo.py --public-url https://demo.opcareservices.com
"""
from __future__ import annotations

import argparse
import asyncio
import os
import pathlib
import secrets
import sys
from datetime import date, datetime, timedelta

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in (ROOT / "deploy" / "demo", ROOT / "pilots" / "gated-community", ROOT / "platform"):
    sys.path.insert(0, str(p))

TARIFF = {"electricity": {"enabled": True, "method": "progressive", "fixed_fee": 25, "bands": "100:0.68, 250:0.95, 650:1.55, 1000:1.95, *:2.23"},
          "water": {"enabled": True, "fixed_fee": 5, "bands": "30:4.5, 60:6, *:8"}, "gas": {"enabled": True, "bands": "*:3.5"}, "due_days": 15}
RESET_AT = (3, 30)                     # local time: the demo starts again from scratch


def seconds_to_reset(now: datetime) -> float:
    nxt = now.replace(hour=RESET_AT[0], minute=RESET_AT[1], second=0, microsecond=0)
    if nxt <= now:
        nxt += timedelta(days=1)
    return (nxt - now).total_seconds()


async def seed(p, gw, public_url: str, reviewer_email: str, reviewer_password: str) -> dict:
    """The demo's content, through the platform's own API and services (as an association would set it up)."""
    plat, store = p.platform, p.store
    await plat.tenancy.tree.ready()
    site = plat.tenancy.tree.root_of("villa-c012")
    await plat.notify.save_doc("settings", "general", {"public_url": public_url}, "demo")       # links in letters and invitations
    secrets_env = {"OPCARE_SECRET_DEMO_PAYMOB_SECRET": "egy_sk_test_demo", "OPCARE_SECRET_DEMO_PAYMOB_HMAC": gw.hmac_secret, "OPCARE_SECRET_DEMO_FAWRY_KEY": gw.fawry_key}
    os.environ.update(secrets_env)
    gw_url = f"http://127.0.0.1:{gw.port}"
    await plat.payments.save_settings(site, {
        "paymob": {"enabled": True, "public_key": "egy_pk_test_demo", "secret_key_ref": "demo-paymob-secret", "hmac_secret_ref": "demo-paymob-hmac",
                   "integration_ids": [1], "api_base": gw_url, "checkout_base": f"{public_url.rstrip('/')}/demo-pay"},
        "fawry": {"enabled": True, "merchant_code": "DEMO", "secure_key_ref": "demo-fawry-key", "api_base": gw_url, "expiry_hours": 24}}, "demo")
    villas = await plat.payments.villas_of_site(site)
    rs = plat.residents
    reviewer = await rs.save(None, {"villa": "villa-c012", "name": "App Reviewer", "email": reviewer_email, "phone": "+201000000012", "language": "en"}, "demo")
    await rs._set_password(await store.run(store.get_record, "resident", reviewer["resident_id"]), reviewer_password)
    for v, name, phone in (("villa-a001", "Nour Hassan", "+201000000001"), ("villa-b020", "Karim Samy", "+201000000020")):
        await rs.save(None, {"villa": v, "name": name, "phone": phone, "language": "ar"}, "demo")
    # last month's utility bills from the meters, issued
    await plat.bills.save_tariff(site, TARIFF, "demo")
    first_prev = (date.today().replace(day=1) - timedelta(days=1)).replace(day=1)
    run = await plat.bills.draft(site, first_prev.strftime("%Y-%m"), "demo", plat.payments.villas_of_site)
    for ln in [x for x in run["lines"] if set(x["flags"]) & {"no readings", "no meter", "meter went backwards"}]:
        await plat.bills.edit_line(run["run_id"], {"villa": ln["villa"], "utility": ln["utility"], "exclude": True, "note": "No reading in the demo"}, "demo")
    await plat.bills.issue(run["run_id"], "demo")
    # the monthly service charge, from next month (this month's already issued below by hand)
    await plat.fees.save_recurring(None, {"site": site, "title": "Service charge", "title_ar": "رسوم الخدمة", "amount": "1500", "day": 1, "due_days": 14,
                                          "start": "next"}, "demo", plat.payments.villas_of_site)
    await plat.payments.issue({"site": site, "title": f"Service charge, {date.today():%B %Y}", "title_ar": "رسوم الخدمة", "amount": "1500",
                               "due": (date.today() + timedelta(days=10)).isoformat(), "villas": "all"}, "demo", plat.payments.villas_of_site)
    await rs.save_notice({"site": site, "title": "Pool maintenance on Saturday", "title_ar": "صيانة حمام السباحة يوم السبت",
                          "text": "The clubhouse pool is closed from 8:00 to 14:00.", "text_ar": "حمام السباحة بالنادي مغلق من 8:00 إلى 14:00."}, "demo")
    await rs.save_notice({"site": site, "title": "Welcome to the demo compound", "title_ar": "مرحبًا بك في المجمع التجريبي",
                          "text": "This is Opcare's demo: everything is simulated and starts again every night.",
                          "text_ar": "هذا هو العرض التجريبي من أوبكير: كل شيء محاكى ويبدأ من جديد كل ليلة."}, "demo")
    return {"site": site, "villas": len(villas), "reviewer": reviewer["resident_id"], "bills": run["run_id"]}


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--public-url", default=os.environ.get("DEMO_PUBLIC_URL", "http://127.0.0.1:8090"))
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--gateway-port", type=int, default=8091)
    ap.add_argument("--history-days", type=float, default=float(os.environ.get("DEMO_HISTORY_DAYS", 40)))
    ap.add_argument("--reviewer-email", default=os.environ.get("DEMO_REVIEWER_EMAIL", "reviewer@opcareservices.com"))
    args = ap.parse_args()
    admin_pw, reviewer_pw = os.environ.get("DEMO_ADMIN_PASSWORD"), os.environ.get("DEMO_REVIEWER_PASSWORD")
    if not admin_pw or not reviewer_pw:
        sys.exit("set DEMO_ADMIN_PASSWORD and DEMO_REVIEWER_PASSWORD (in deploy/demo/.env, never in the repository)")
    from demo_gateways import DemoGateways
    from pilot import Pilot
    gw = DemoGateways(f"http://127.0.0.1:{args.port}", secrets.token_hex(24), secrets.token_hex(24), port=args.gateway_port,
                      fawry_after_s=float(os.environ.get("DEMO_FAWRY_AFTER_S", 180)))
    first_prev = (date.today().replace(day=1) - timedelta(days=1)).replace(day=1)
    days = max(args.history_days, (date.today() - first_prev).days + 3)
    async with Pilot(port=args.port, host="0.0.0.0", admin_password=admin_pw, history_days=days, cameras=False, login_hint=False) as p:
        info = await seed(p, gw, args.public_url, args.reviewer_email, reviewer_pw)
        print(f"demo compound ready at {args.public_url}: {info}", flush=True)
        wait = seconds_to_reset(datetime.now(p.store.tz))
        print(f"fresh start in {wait / 3600:.1f} h", flush=True)
        await asyncio.sleep(wait)
    gw.close()


if __name__ == "__main__":
    asyncio.run(main())
