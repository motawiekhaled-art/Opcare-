"""Residents' fees: the association issues charges to villas; residents pay by Paymob (hosted checkout) or at Fawry
(a reference number); a charge is marked paid only by the gateway's signed callback with the right amount. The gateways
are stand-ins on this machine that answer like the real APIs; the callbacks are signed as Paymob and Fawry sign them.

Run from the repository root:  python -m pytest platform/tests/test_payments.py -q
"""
import asyncio
import hashlib
import io
import json
import os
import pathlib
import sys
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from daq_platform import payments as P  # noqa: E402
from daq_platform.services import ApiError  # noqa: E402
from test_industry_packs import Stack  # noqa: E402

SMALL = {"neighbourhoods": 1, "villas_per_neighbourhood": 4, "substations": 1, "perimeter_zones": 1, "light_pillars": 1}
ENV = {"OPCARE_SECRET_PM_SECRET": "egy_sk_test_abc123", "OPCARE_SECRET_PM_HMAC": "hmac-secret-0123456789", "OPCARE_SECRET_FW_KEY": "fawry-secure-key-42",
       "OPCARE_SECRET_PM_LIVE": "egy_sk_live_zzz"}


class Gateways:
    """Paymob's intention API and Fawry's charge API, recording what they receive."""
    def __init__(self):
        self.got: list[dict] = []
        gw = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                path = urllib.parse.urlsplit(self.path).path
                if path.endswith("/v1/intention/"):
                    gw.got.append({"kind": "paymob", "json": body, "auth": self.headers.get("Authorization")})
                    out = {"id": f"pi_test_{len(gw.got)}", "client_secret": f"egy_csk_test_{len(gw.got)}", "status": "intended"}
                elif path.endswith("/payments/charge"):
                    want = P.fawry_charge_signature(body["merchantCode"], body["merchantRefNum"], "", "PAYATFAWRY", int(round(float(body["amount"]) * 100)), ENV["OPCARE_SECRET_FW_KEY"])
                    gw.got.append({"kind": "fawry", "json": body})
                    out = {"type": "ChargeResponse", "referenceNumber": f"9{len(gw.got):08d}", "merchantRefNumber": body["merchantRefNum"], "statusCode": 200,
                           "statusDescription": "Operation done successfully"} if body.get("signature") == want else {"statusCode": 9946, "statusDescription": "Invalid signature"}
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                data = json.dumps(out).encode()
                self.send_response(201 if "intention" in path else 200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()


def paymob_tx(ref: str, amount: int, success=True, **kw) -> dict:
    return {"id": 192036465, "pending": False, "amount_cents": amount, "success": success, "is_auth": False, "is_capture": False, "is_standalone_payment": True,
            "is_voided": False, "is_refunded": False, "is_3d_secure": True, "integration_id": 4097558, "has_parent_transaction": False,
            "order": {"id": 217503754, "merchant_order_id": ref}, "created_at": "2026-12-26T15:10:44.592345", "currency": "EGP",
            "source_data": {"pan": "2346", "type": "card", "sub_type": "MasterCard"}, "error_occured": False, "owner": 302852, **kw}


def post(url: str, body: dict) -> tuple[int, dict]:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_amounts_and_signatures():
    assert P.piastres("1500") == 150000 and P.piastres("1,250.5") == 125050 and P.egp(125050) == "1250.50"
    for bad in ("0", "-5", "abc", "1.234", "2000000"):
        with pytest.raises(ApiError):
            P.piastres(bad)
    # Paymob's own worked example: the 20 fields in order, booleans as true/false
    obj = {"amount_cents": 100, "created_at": "2020-03-25T18:39:44.719228", "currency": "OMR", "error_occured": False, "has_parent_transaction": False,
           "id": 2556706, "integration_id": 6741, "is_3d_secure": True, "is_auth": False, "is_capture": False, "is_refunded": False,
           "is_standalone_payment": True, "is_voided": False, "order": {"id": 4778239}, "owner": 4705, "pending": False,
           "source_data": {"pan": "2346", "sub_type": "MasterCard", "type": "card"}, "success": True}
    assert P.paymob_hmac_string(obj) == "1002020-03-25T18:39:44.719228OMRfalsefalse25567066741truefalsefalsefalsetruefalse47782394705false2346MasterCardcardtrue"
    # Fawry: SHA-256 of the seven fields and the key, amounts with two decimals
    n = {"fawryRefNumber": "970177", "merchantRefNumber": "9708f1", "paymentAmount": 152, "orderAmount": "150", "orderStatus": "PAID", "paymentMethod": "PAYATFAWRY"}
    assert P.fawry_notification_signature(n, "k") == hashlib.sha256(b"9701779708f1152.00150.00PAIDPAYATFAWRYk").hexdigest()


def test_charges_paid_by_paymob_and_fawry_only_when_signed():
    async def run():
        gw = Gateways()
        os.environ.update(ENV)
        try:
            async with Stack() as s:
                pay = s.platform.payments
                rs = s.platform.residents
                st, r = await s.call("POST", "/api/industry-packs/buildings/compound/apply", body={"site_id": "c1", "name": "Palm Gardens", "answers": SMALL})
                assert st == 200, r
                villas = sorted(a["asset_id"] for a in await s.store.run(s.store.list_assets) if a.get("template") == "villa")
                v1, v2 = villas[0], villas[1]
                await s.call("PUT", "/api/notify/settings", "t-admin", {"public_url": s.base})
                await s.call("POST", "/api/residents", "t-admin", {"villa": v1, "name": "Mona Adel", "phone": "+201001112233", "email": "mona@example.com"})
                await s.call("POST", "/api/residents", "t-admin", {"villa": v2, "name": "Karim Samy", "phone": "+201002223344", "language": "ar"})

                async def signin(phone):
                    await s.call("POST", "/api/resident/login/code", None, {"phone": phone})
                    return (await s.call("POST", "/api/resident/login/verify", None, {"phone": phone, "code": rs.last_code}))[1]["token"]
                mona, karim = await signin("+201001112233"), await signin("+201002223344")

                # gateway settings: secrets by name only; both refused until complete
                st, r = await s.call("PUT", "/api/residents/payment-settings/c1", "t-admin", {"paymob": {"enabled": True, "secret_key": "egy_sk_test_x"}})
                assert st == 400 and "store it as a secret" in r["error"]["message"]
                st, r = await s.call("PUT", "/api/residents/payment-settings/c1", "t-admin", {"paymob": {"enabled": True, "public_key": "egy_pk_test_1"}})
                assert st == 400 and "secret_key_ref: required" in r["error"]["message"]
                st, r = await s.call("PUT", "/api/residents/payment-settings/c1", "t-admin", {"fawry": {"enabled": True, "merchant_code": "m", "secure_key_ref": "fw-key",
                                                                                                     "environment": "production"}})
                assert st == 400 and "live payments are not allowed" in r["error"]["message"]
                assert (await s.call("PUT", "/api/residents/payment-settings/c1", "t-eng", {}))[0] == 403
                cfg = {"paymob": {"enabled": True, "public_key": "egy_pk_test_1", "secret_key_ref": "pm-secret", "hmac_secret_ref": "pm-hmac",
                                  "integration_ids": "4097558, 4097559", "api_base": gw.base},
                       "fawry": {"enabled": True, "merchant_code": "770000017341", "secure_key_ref": "fw-key", "expiry_hours": 48, "api_base": gw.base}}
                st, r = await s.call("PUT", "/api/residents/payment-settings/c1", "t-admin", cfg)
                assert st == 200 and r["paymob"]["integration_ids"] == [4097558, 4097559] and r["live_allowed"] is False
                assert r["callbacks"]["paymob"] == s.base + "/api/payments/paymob/callback"

                # charges: one per villa; engineers may not; bad amounts explained
                assert (await s.call("POST", "/api/residents/charges", "t-eng", {"site": "c1", "title": "x", "amount": 1, "villas": "all"}))[0] == 403
                st, r = await s.call("POST", "/api/residents/charges", "t-admin", {"site": "c1", "title": "Service charge", "amount": "abc", "villas": "all"})
                assert st == 400 and "amount" in r["error"]["message"]
                st, r = await s.call("POST", "/api/residents/charges", "t-admin", {"site": "c1", "title": "Gate card", "amount": 5, "villas": ["nope"]})
                assert st == 400 and "nope" in r["error"]["message"]
                st, r = await s.call("POST", "/api/residents/charges", "t-admin", {"site": "c1", "title": "Service charge, January", "title_ar": "رسوم الخدمة، يناير",
                                                                                  "amount": "1500", "due": "2027-01-31", "villas": "all"})
                assert st == 201 and r["issued"] == 4 and r["amount"] == "1500.00", r
                st, r = await s.call("GET", "/api/residents/charges?site=c1", "t-admin")
                assert r["summary"] == {"due": "6000.00", "paid": "0.00", "due_count": 4, "paid_count": 0}

                # a resident sees only the villa's charges
                st, mine = await s.call("GET", "/api/resident/charges", mona)
                assert len(mine["charges"]) == 1 and mine["gateways"] == ["paymob", "fawry"] and mine["charges"][0]["amount"] == "1500.00"
                c1 = mine["charges"][0]["charge_id"]
                c2 = (await s.call("GET", "/api/resident/charges", karim))[1]["charges"][0]["charge_id"]
                assert (await s.call("POST", f"/api/resident/charges/{c1}/pay", karim, {"gateway": "paymob"}))[0] == 404
                assert (await s.call("GET", f"/api/resident/charges/{c1}/receipt", mona))[0] == 409

                # Paymob: the intention, then the hosted checkout
                st, r = await s.call("POST", f"/api/resident/charges/{c1}/pay", mona, {"gateway": "paymob"})
                assert st == 200 and r["redirect"].startswith(gw.base + "/unifiedcheckout/?publicKey=egy_pk_test_1&clientSecret=egy_csk_test_"), r
                it = gw.got[-1]
                assert it["auth"] == "Token egy_sk_test_abc123" and it["json"]["amount"] == 150000 and it["json"]["currency"] == "EGP"
                assert it["json"]["payment_methods"] == [4097558, 4097559] and it["json"]["notification_url"] == s.base + "/api/payments/paymob/callback"
                ref = it["json"]["special_reference"]
                assert ref == f"{c1}.1"
                # forged, unsigned, wrong amount: not paid
                tx = paymob_tx(ref, 150000)
                cb = s.base + "/api/payments/paymob/callback"
                assert (await asyncio.to_thread(post, cb, {"type": "TRANSACTION", "obj": tx}))[0] == 403
                assert (await asyncio.to_thread(post, cb + "?hmac=" + "0" * 128, {"type": "TRANSACTION", "obj": tx}))[0] == 403
                low = paymob_tx(ref, 100)
                st, r = await asyncio.to_thread(post, cb + "?hmac=" + P.paymob_hmac(low, ENV["OPCARE_SECRET_PM_HMAC"]), {"type": "TRANSACTION", "obj": low})
                assert st == 200 and r["result"] == "amount mismatch"
                assert (await pay.get(c1))["state"] == "due"
                # the right one: paid, once
                st, r = await s.call("POST", f"/api/resident/charges/{c1}/pay", mona, {"gateway": "paymob"})
                ref = gw.got[-1]["json"]["special_reference"]
                tx = paymob_tx(ref, 150000)
                url = cb + "?hmac=" + P.paymob_hmac(tx, ENV["OPCARE_SECRET_PM_HMAC"])
                st, r = await asyncio.to_thread(post, url, {"type": "TRANSACTION", "obj": tx})
                assert st == 200 and r["result"] == "paid", r
                st, r = await asyncio.to_thread(post, url, {"type": "TRANSACTION", "obj": tx})
                assert r["result"] == "already recorded"
                c = await pay.get(c1)
                assert c["state"] == "paid" and c["paid_via"] == "paymob" and c["paid_ref"] == "192036465"
                assert (await s.call("POST", f"/api/resident/charges/{c1}/pay", mona, {"gateway": "paymob"}))[0] == 409
                # the receipt, in English and Arabic
                for lang in ("en", "ar"):
                    req = urllib.request.Request(f"{s.base}/api/resident/charges/{c1}/receipt?lang={lang}", headers={"Authorization": f"Bearer {mona}"})
                    pdf = await asyncio.to_thread(lambda: urllib.request.urlopen(req, timeout=20).read())
                    assert pdf.startswith(b"%PDF")
                try:
                    import pdfplumber
                    text = pdfplumber.open(io.BytesIO(pdf)).pages[0].extract_text()
                    assert "1500.00 EGP" in text and "192036465" in text
                except ImportError:
                    pass

                # Fawry: a reference to pay at an outlet; the notification marks it paid
                st, r = await s.call("POST", f"/api/resident/charges/{c2}/pay", karim, {"gateway": "fawry"})
                assert st == 200 and r["reference"].startswith("9") and r["amount"] == "1500.00", r
                fj = gw.got[-1]["json"]
                assert fj["customerMobile"] == "01002223344" and fj["language"] == "ar-eg" and fj["merchantRefNum"] == f"{c2}.1"
                st, mine = await s.call("GET", "/api/resident/charges", karim)
                assert mine["charges"][0]["fawry"]["reference"] == r["reference"]
                n = {"requestId": "c728", "fawryRefNumber": r["reference"], "merchantRefNumber": fj["merchantRefNum"], "paymentAmount": 1505.0, "orderAmount": 1500.0,
                     "fawryFees": 5.0, "orderStatus": "PAID", "paymentMethod": "PAYATFAWRY", "paymentRefrenceNumber": "1234567"}
                fcb = s.base + "/api/payments/fawry/callback"
                assert (await asyncio.to_thread(post, fcb, {**n, "messageSignature": "ab" * 32}))[0] == 403
                st, r2 = await asyncio.to_thread(post, fcb, {**n, "messageSignature": P.fawry_notification_signature(n, ENV["OPCARE_SECRET_FW_KEY"])})
                assert st == 200 and r2["result"] == "paid", r2
                assert (await pay.get(c2))["paid_via"] == "fawry"

                # an expired Fawry reference leaves the charge due; the office records a cash payment; a charge is cancelled
                c3, c4 = [c["charge_id"] for c in (await s.call("GET", "/api/residents/charges?site=c1&state=due", "t-admin"))[1]["charges"]]
                cc3 = await pay.get(c3)
                cc3["attempts"].append({"gateway": "fawry", "ref": f"{c3}.1", "at": 0, "status": "pending", "fawry_ref": "900000099"})
                await s.store.run(s.store.save_record, "resident_charge", c3, cc3["villa"], cc3)
                ne = {"fawryRefNumber": "900000099", "merchantRefNumber": f"{c3}.1", "orderAmount": 1500, "paymentAmount": 1500, "orderStatus": "EXPIRED", "paymentMethod": "PAYATFAWRY"}
                st, r = await asyncio.to_thread(post, fcb, {**ne, "messageSignature": P.fawry_notification_signature(ne, ENV["OPCARE_SECRET_FW_KEY"])})
                assert r["result"] == "expired" and (await pay.get(c3))["state"] == "due"
                st, r = await s.call("PATCH", f"/api/residents/charges/{c3}", "t-admin", {"action": "paid"})
                assert st == 400 and "note" in r["error"]["message"]
                st, r = await s.call("PATCH", f"/api/residents/charges/{c3}", "t-admin", {"action": "paid", "note": "Cash, receipt 1182"})
                assert st == 200 and r["paid_via"] == "office"
                assert (await s.call("PATCH", f"/api/residents/charges/{c4}", "t-admin", {"action": "cancel"}))[1]["state"] == "cancelled"
                assert (await s.call("PATCH", f"/api/residents/charges/{c4}", "t-admin", {"action": "paid", "note": "x y z"}))[0] == 409
                st, r = await s.call("GET", "/api/residents/charges?site=c1", "t-admin")
                assert r["summary"] == {"due": "0.00", "paid": "4500.00", "due_count": 0, "paid_count": 3}

                # live keys are refused on a test server, and the reason is kept for the office
                st, r = await s.call("POST", "/api/residents/charges", "t-admin", {"site": "c1", "title": "Gate card", "amount": "150", "villas": [v1]})
                c5 = r["charges"][0]
                cfg["paymob"]["secret_key_ref"] = "pm-live"
                await s.call("PUT", "/api/residents/payment-settings/c1", "t-admin", cfg)
                st, r = await s.call("POST", f"/api/resident/charges/{c5}/pay", mona, {"gateway": "paymob"})
                assert st == 502
                assert "live Paymob keys are not allowed" in (await pay.get(c5))["attempts"][-1]["error"]
                # the audit trail has the story
                trail = " ".join(f"{a.get('action')} {a.get('detail') or a.get('details') or ''}" for a in await s.store.run(s.store.audit_list, 200)) \
                    if hasattr(s.store, "audit_list") else ""
                assert not trail or "payments.paid" in trail
        finally:
            gw.close()
            for k in ENV:
                os.environ.pop(k, None)
    asyncio.run(run())


def test_fees_in_the_browser_association_and_resident():
    from test_screens import browser_or_skip
    pw = browser_or_skip()

    async def run():
        gw = Gateways()
        os.environ.update(ENV)
        try:
            async with Stack() as s, pw.async_playwright() as p:
                rs = s.platform.residents
                await s.call("POST", "/api/industry-packs/buildings/compound/apply", body={"site_id": "c1", "name": "Palm Gardens", "answers": SMALL})
                villa = sorted(a["asset_id"] for a in await s.store.run(s.store.list_assets) if a.get("template") == "villa")[0]
                await s.call("POST", "/api/residents", "t-admin", {"villa": villa, "name": "Mona Adel", "phone": "+201001112233", "language": "ar"})
                browser = await p.chromium.launch()
                errors = []
                # the association: gateways and a charge, from Admin → Residents
                pg = await browser.new_page(viewport={"width": 1400, "height": 1000})
                pg.on("pageerror", lambda e: errors.append(str(e)))
                await pg.goto(f"{s.base}/?token=t-admin#residents")
                await pg.wait_for_selector("#res-fees #fees-gateways")
                assert await pg.is_visible("#fees-test-only")
                f = "#fees-gateways"
                await pg.fill(f"{f} [name=fw_code]", "770000017341")
                await pg.fill(f"{f} [name=fw_key]", "fw-key")
                await pg.check(f"{f} [name=fw_on]")
                await pg.click(f"{f} button[type=submit]")
                await pg.wait_for_selector("#toast:not([hidden])")
                cfg = await s.platform.payments.settings("c1")
                assert cfg["fawry"]["enabled"] and cfg["fawry"]["merchant_code"] == "770000017341"
                cfg = {"paymob": cfg["paymob"], "fawry": {**cfg["fawry"], "api_base": gw.base}}       # the stand-in, not Fawry's staging
                await s.platform.payments.save_settings("c1", cfg, "test")
                await pg.fill("#fees-issue [name=title]", "Service charge, January")
                await pg.fill("#fees-issue [name=title_ar]", "رسوم الخدمة، يناير")
                await pg.fill("#fees-issue [name=amount]", "1500")
                await pg.fill("#fees-issue [name=villas]", "all")
                await pg.click("#fees-issue button[type=submit]")
                await pg.wait_for_selector("#fees-charges [data-charge]")
                assert "6000.00 EGP (4)" in await pg.inner_text("#fees-summary")
                # the resident: the charge, a Fawry reference to pay
                ctx = await browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, locale="ar-EG")
                ph = await ctx.new_page()
                ph.on("pageerror", lambda e: errors.append(str(e)))
                await s.call("POST", "/api/resident/login/code", None, {"phone": "+201001112233"})
                st, ses = await s.call("POST", "/api/resident/login/verify", None, {"phone": "+201001112233", "code": rs.last_code})
                await ph.goto(f"{s.base}/resident/")
                await ph.evaluate(f"localStorage.setItem('opcare-resident-token', {json.dumps(ses['token'])})")
                await ph.goto(f"{s.base}/resident/#charges")
                await ph.wait_for_selector("[data-charge] [data-pay=fawry]")
                assert "رسوم الخدمة، يناير" in await ph.inner_text("[data-charge]")
                assert await ph.inner_text("#badge-pay") == "1"
                await ph.click("[data-charge] [data-pay=fawry]")
                await ph.wait_for_selector("[data-charge] .fawry .code")
                ref = (await ph.inner_text("[data-charge] .fawry .code")).strip()
                assert ref.startswith("9") and len(ref) == 9
                await ph.screenshot(path="/tmp/resident-fawry.png")
                # Fawry says it is paid: the receipt button appears
                c = (await s.platform.payments.charges(villa=villa))[0]
                n = {"fawryRefNumber": ref, "merchantRefNumber": c["attempts"][-1]["ref"], "orderAmount": 1500, "paymentAmount": 1500, "orderStatus": "PAID", "paymentMethod": "PAYATFAWRY"}
                st, r = await asyncio.to_thread(post, s.base + "/api/payments/fawry/callback", {**n, "messageSignature": P.fawry_notification_signature(n, ENV["OPCARE_SECRET_FW_KEY"])})
                assert r["result"] == "paid"
                await ph.reload()
                await ph.wait_for_selector("[data-charge] [data-receipt]")
                assert await ph.is_hidden("#badge-pay")
                assert not errors, errors
                await browser.close()
        finally:
            gw.close()
            for k in ENV:
                os.environ.pop(k, None)
    asyncio.run(run())
