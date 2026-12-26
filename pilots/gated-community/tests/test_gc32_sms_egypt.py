"""GC.32 – SMS through an Egyptian aggregator on the twin.

Opcare Gardens buys its SMS from a local aggregator instead of Twilio. The IT administrator sets the SMS channel to
SMS Misr with the account's user name, the password stored as a secret, and the approved sender token. A resident
whose app is in Arabic asks for a sign-in code: it arrives by SMS Misr as Arabic (Unicode) text to her Egyptian
number, and the code signs her in; SMS Misr's delivery receipt marks it delivered in the log. The compound then moves to Victory Link (local number format, Arabic flag "a")
and the next resident's code goes that way; a wrong password is reported as Victory Link's own reason, not a silent
loss. Last, CEQUENS with its API token. The aggregators are stand-ins (platform/tests/fake_providers.py) that answer
like the real APIs.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import os
import pathlib
import sys
import time

HERE = pathlib.Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
for p in (HERE, ROOT / "platform" / "tests", ROOT / "platform"):
    sys.path.insert(0, str(p))

ENV = {"OPCARE_SECRET_GC_DLR": "gardens-receipts-7f3a9c1e5b", "OPCARE_SECRET_GC_MISR": "misr-pass", "OPCARE_SECRET_GC_VL": "vl-pass", "OPCARE_SECRET_GC_CQ": "cequens-api-token"}


def test_resident_codes_by_egyptian_aggregators():
    from fake_providers import Providers
    from pilot import Pilot
    from test_config_screens import http

    async def run():
        prov = Providers()
        os.environ.update(ENV)
        try:
            async with Pilot(cameras=False, chargers=False, login_hint=False) as p:
                rs = p.platform.residents
                call = lambda m, path, tok=None, body=None: asyncio.to_thread(http, m, p.base + path, tok, body)   # noqa: E731
                st, r = await call("POST", "/api/login", None, {"username": "admin", "password": p.admin_password})
                tok = r["token"]
                villas = [v.id for v in p.twin.community.villas][:4]
                lines = ["villa,name,phone,email,language"] + [f"villa-{v},Owner {v.upper()},+20120{i:07d},,ar" for i, v in enumerate(villas, 1)]
                st, r = await call("POST", "/api/residents/import", tok, {"csv": "\n".join(lines)})
                assert st == 200 and r["saved"] == 4, r

                async def code_by(kind, phone, channel, to):
                    st, r = await call("PUT", "/api/notify/channels/sms", tok, channel)
                    assert st == 200, r
                    st, _ = await call("POST", "/api/resident/login/code", None, {"phone": phone})
                    assert st == 200
                    return (await asyncio.to_thread(prov.wait, kind, 1, to, 30))[-1]

                # SMS Misr: Arabic text, language 2, international number, the code signs her in
                misr = {"provider": "smsmisr", "username": "opcare-gardens", "password_ref": "gc-misr", "sender": "a1b2c3d4e5", "dlr_key_ref": "gc-dlr",
                        "api_base": prov.base + "/smsmisr"}
                got = await code_by("smsmisr", "+201200000001", misr, "201200000001")
                assert got["to"] == "201200000001" and got["query"]["language"] == "2" and "رمز الدخول" in got["body"]
                assert rs.last_code in got["body"]
                st, ses = await call("POST", "/api/resident/login/verify", None, {"phone": "+201200000001", "code": rs.last_code})
                assert st == 200 and ses["resident"]["villa"] == f"villa-{villas[0]}"
                # SMS Misr's delivery receipt (the address set on the account holds the receipt key)
                st, log = await call("GET", "/api/notify/log?hours=1", tok)
                ref = next(m["provider_ref"] for m in log if m["address"] == "+201200000001" and m.get("provider_ref"))
                st, r = await call("POST", f"/api/notify/inbound/sms-dlr/{ENV['OPCARE_SECRET_GC_DLR']}", None, {"SMSID": ref, "Status": "Delivered"})
                assert st == 200 and r["matched"] == 1, r
                st, log = await call("GET", "/api/notify/log?hours=1", tok)
                assert next(m for m in log if m.get("provider_ref") == ref)["status"] == "delivered"
                # Victory Link: local number, Arabic flag
                vl = {"provider": "victorylink", "username": "opcare-gardens", "password_ref": "gc-vl", "sender": "OpcareGdn", "api_base": prov.base + "/victorylink/SendSMS"}
                got = await code_by("victorylink", "+201200000002", vl, "01200000002")
                assert got["to"] == "01200000002" and got["form"]["SMSLang"] == "a" and rs.last_code in got["body"]
                # a wrong password: Victory Link's reason is in the delivery log
                os.environ["OPCARE_SECRET_GC_VL"] = "wrong"
                await call("POST", "/api/resident/login/code", None, {"phone": "+201200000003"})
                t0 = time.time()
                while time.time() - t0 < 30:
                    st, log = await call("GET", "/api/notify/log?hours=1&status=failed", tok)
                    if any("not subscribed" in (m.get("error") or "") for m in log):
                        break
                    await asyncio.sleep(0.3)
                else:
                    raise AssertionError(f"Victory Link's refusal never reached the delivery log: {log}")
                # CEQUENS: Bearer token, Unicode (the fourth resident; the third one's retries may also go this way now)
                cq = {"provider": "cequens", "sender": "OpcareGdn", "token_ref": "gc-cq", "api_base": prov.base + "/cequens"}
                got = await code_by("cequens", "+201200000004", cq, "201200000004")
                assert got["auth"] == "Bearer cequens-api-token" and got["json"]["messageType"] == "unicode" and rs.last_code in got["body"]
        finally:
            prov.close()
            for k in ENV:
                os.environ.pop(k, None)
    asyncio.run(run())
