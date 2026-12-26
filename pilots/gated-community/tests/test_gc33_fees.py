"""GC.33 – residents' fees on the twin (Paymob and Fawry, test mode).

The owners' association of Opcare Gardens bills January's service charge, EGP 1,500, to all 300 villas at once. The
resident of C-012 pays by card on Paymob's hosted page; the resident of A-001 pays at a Fawry outlet with the reference
the app shows; the resident of B-020 pays cash at the office, recorded by hand. Only the gateways' signed callbacks
mark a charge paid: a forged Paymob callback and a Fawry notice for the wrong amount change nothing. At the end the
association's list says 3 paid and 297 due, and C-012's resident downloads an Arabic receipt.

The gateways are stand-ins (platform/tests/test_payments.py) that answer like Paymob's intention API and Fawry's charge
API. Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import os
import pathlib
import sys
import urllib.request

HERE = pathlib.Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
for p in (HERE, ROOT / "platform" / "tests", ROOT / "platform"):
    sys.path.insert(0, str(p))


def test_service_charge_for_300_villas():
    from pilot import Pilot
    from test_config_screens import http
    from test_payments import ENV, Gateways, paymob_tx, post
    from daq_platform import payments as P

    async def run():
        gw = Gateways()
        os.environ.update(ENV)
        try:
            async with Pilot(cameras=False, chargers=False, login_hint=False) as p:
                rs = p.platform.residents
                call = lambda m, path, tok=None, body=None: asyncio.to_thread(http, m, p.base + path, tok, body)   # noqa: E731
                st, r = await call("POST", "/api/login", None, {"username": "admin", "password": p.admin_password})
                tok = r["token"]
                await call("PUT", "/api/notify/settings", tok, {"public_url": p.base})
                villas = [v.id for v in p.twin.community.villas]
                await p.platform.tenancy.tree.ready()
                site = p.platform.tenancy.tree.root_of(f"villa-{villas[0]}")
                people = {"c012": "+201110000012", "a001": "+201110000001", "b020": "+201110000020"}
                lines = ["villa,name,phone,email,language"] + [f"villa-{v},Owner {v.upper()},{ph},,ar" for v, ph in people.items()]
                st, r = await call("POST", "/api/residents/import", tok, {"csv": "\n".join(lines)})
                assert r["saved"] == 3, r
                cfg = {"paymob": {"enabled": True, "public_key": "egy_pk_test_gardens", "secret_key_ref": "pm-secret", "hmac_secret_ref": "pm-hmac",
                                  "integration_ids": [4097558], "api_base": gw.base},
                       "fawry": {"enabled": True, "merchant_code": "770000017341", "secure_key_ref": "fw-key", "api_base": gw.base}}
                st, r = await call("PUT", f"/api/residents/payment-settings/{site}", tok, cfg)
                assert st == 200, r
                st, r = await call("POST", "/api/residents/charges", tok, {"site": site, "title": "Service charge, January 2027", "title_ar": "رسوم الخدمة، يناير 2027",
                                                                           "amount": "1500", "due": "2027-01-31", "villas": "all"})
                assert st == 201 and r["issued"] == 300, r

                async def resident(v):
                    await call("POST", "/api/resident/login/code", None, {"phone": people[v]})
                    st, ses = await call("POST", "/api/resident/login/verify", None, {"phone": people[v], "code": rs.last_code})
                    t = ses["token"]
                    st, mine = await call("GET", "/api/resident/charges", t)
                    assert len(mine["charges"]) == 1
                    return t, mine["charges"][0]["charge_id"]

                # C-012 by card: a forged callback first, then Paymob's signed one
                t1, c1 = await resident("c012")
                st, r = await call("POST", f"/api/resident/charges/{c1}/pay", t1, {"gateway": "paymob"})
                assert "unifiedcheckout" in r["redirect"]
                tx = paymob_tx(gw.got[-1]["json"]["special_reference"], 150000)
                cb = p.base + "/api/payments/paymob/callback"
                assert (await asyncio.to_thread(post, cb + "?hmac=" + "f" * 128, {"type": "TRANSACTION", "obj": tx}))[0] == 403
                st, r = await asyncio.to_thread(post, cb + "?hmac=" + P.paymob_hmac(tx, ENV["OPCARE_SECRET_PM_HMAC"]), {"type": "TRANSACTION", "obj": tx})
                assert r["result"] == "paid"
                # A-001 at Fawry: a notice for the wrong amount is kept aside, the right one pays
                t2, c2 = await resident("a001")
                st, r = await call("POST", f"/api/resident/charges/{c2}/pay", t2, {"gateway": "fawry"})
                ref, mref = r["reference"], gw.got[-1]["json"]["merchantRefNum"]
                fcb = p.base + "/api/payments/fawry/callback"
                bad = {"fawryRefNumber": ref, "merchantRefNumber": mref, "orderAmount": 150, "paymentAmount": 150, "orderStatus": "PAID", "paymentMethod": "PAYATFAWRY"}
                st, r = await asyncio.to_thread(post, fcb, {**bad, "messageSignature": P.fawry_notification_signature(bad, ENV["OPCARE_SECRET_FW_KEY"])})
                assert r["result"] == "amount mismatch"
                st, r = await call("POST", f"/api/resident/charges/{c2}/pay", t2, {"gateway": "fawry"})
                ok = {"fawryRefNumber": r["reference"], "merchantRefNumber": gw.got[-1]["json"]["merchantRefNum"], "orderAmount": 1500, "paymentAmount": 1505,
                      "orderStatus": "PAID", "paymentMethod": "PAYATFAWRY", "paymentRefrenceNumber": "88123"}
                st, r = await asyncio.to_thread(post, fcb, {**ok, "messageSignature": P.fawry_notification_signature(ok, ENV["OPCARE_SECRET_FW_KEY"])})
                assert r["result"] == "paid"
                # B-020 cash at the office
                t3, c3 = await resident("b020")
                st, r = await call("PATCH", f"/api/residents/charges/{c3}", tok, {"action": "paid", "note": "Cash, office receipt 0007"})
                assert st == 200
                # the association's list
                st, r = await call("GET", f"/api/residents/charges?site={site}", tok)
                assert r["summary"] == {"due": f"{297 * 1500}.00", "paid": "4500.00", "due_count": 297, "paid_count": 3}, r["summary"]
                assert any(a["status"] == "mismatch" for c in r["charges"] if c["charge_id"] == c2 for a in c["attempts"])
                # an Arabic receipt for C-012
                req = urllib.request.Request(f"{p.base}/api/resident/charges/{c1}/receipt?lang=ar", headers={"Authorization": f"Bearer {t1}"})
                pdf = await asyncio.to_thread(lambda: urllib.request.urlopen(req, timeout=30).read())
                assert pdf.startswith(b"%PDF")
                (HERE / "out" / "fees").mkdir(parents=True, exist_ok=True)
                (HERE / "out" / "fees" / "gc33-receipt-ar.pdf").write_bytes(pdf)
        finally:
            gw.close()
            for k in ENV:
                os.environ.pop(k, None)
    asyncio.run(run())
