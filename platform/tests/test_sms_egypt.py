"""Egyptian SMS aggregators as named SMS providers: CEQUENS, Victory Link and SMS Misr. Each sender talks HTTP to a
stand-in that answers like the real API (fake_providers.py); the end-to-end part sends a platform test message and an
alarm escalation through each provider with the secrets taken from the environment, as in production."""
from __future__ import annotations

import asyncio
import os

import pytest

from test_alarms import Stack  # noqa: E402  (puts platform/ on sys.path)
from test_notify import configure, SECRETS  # noqa: E402
from fake_providers import Providers  # noqa: E402

from daq_platform import notify as N  # noqa: E402
from daq_platform.notify_channels import CequensSender, SendError, SmsMisrSender, VictoryLinkSender, make_sender, _eg_number  # noqa: E402
from daq_platform.services import ApiError  # noqa: E402

EG_SECRETS = {"cq-token": "cequens-api-token", "vl-pass": "vl-pass", "misr-pass": "misr-pass"}
ARABIC = "إنذار: مستوى الخزان منخفض"


def secret(name):
    return EG_SECRETS.get(name)


def test_validation_of_the_egyptian_providers():
    ok = N.clean_channel({"provider": "cequens", "sender": "OpcareGdn", "token_ref": "cq-token"}, "sms")
    assert ok["provider"] == "cequens" and ok["enabled"] is True
    N.clean_channel({"provider": "victorylink", "username": "opcare", "password_ref": "vl-pass", "sender": "Opcare", "number_format": "international"}, "sms")
    N.clean_channel({"provider": "smsmisr", "username": "opcare", "password_ref": "misr-pass", "sender": "b611afb996655a94c8e942a823f1421de42bf8335d24ba1f84c437b2ab11ca27",
                     "environment": 2}, "sms")
    cases = [({"provider": "cequens", "sender": "Opcare"}, "token_ref: required"),
             ({"provider": "victorylink", "username": "u", "sender": "S"}, "password_ref: required"),
             ({"provider": "smsmisr", "username": "u", "password": "plain", "password_ref": "x", "sender": "t"}, "do not put passwords"),
             ({"provider": "smsmisr", "username": "u", "password_ref": "x", "sender": "t", "environment": 3}, "environment: 1 (live) or 2"),
             ({"provider": "cequens", "sender": "OpcareGardensCompound", "token_ref": "x"}, "at most 11 characters"),
             ({"provider": "victorylink", "username": "u", "password_ref": "x", "sender": "S", "number_format": "e164"}, "number_format"),
             ({"provider": "vodafone"}, "provider: twilio or cequens or victorylink or smsmisr or http")]
    for doc, text in cases:
        with pytest.raises(ApiError) as e:
            N.clean_channel(doc, "sms")
        assert text in e.value.message, (doc, e.value.message)


def test_numbers_and_sender_classes():
    assert _eg_number("+201001234567", "local") == "01001234567"
    assert _eg_number("+201001234567", "international") == "201001234567"
    assert _eg_number("+971501234567", "local") == "971501234567"        # only Egyptian numbers have a local form
    assert isinstance(make_sender("sms", {"provider": "cequens"}, secret, None), CequensSender)
    assert isinstance(make_sender("sms", {"provider": "victorylink"}, secret, None), VictoryLinkSender)
    assert isinstance(make_sender("sms", {"provider": "smsmisr"}, secret, None), SmsMisrSender)


def test_each_provider_over_http():
    prov = Providers()
    try:
        # CEQUENS: Bearer token, JSON, Unicode for Arabic, the message id from the answer
        cq = make_sender("sms", {"provider": "cequens", "sender": "OpcareGdn", "token_ref": "cq-token", "api_base": prov.base + "/cequens"}, secret, None)
        assert cq.send({"to": "+201001110001", "text": "Tank level low"}) == "cq0"
        assert cq.send({"to": "+201001110002", "text": ARABIC}).startswith("cq")
        a, b = prov.of("cequens")
        assert a["auth"] == "Bearer cequens-api-token" and a["to"] == "201001110001" and a["json"]["senderName"] == "OpcareGdn"
        assert a["json"]["messageType"] == "text" and b["json"]["messageType"] == "unicode" and b["body"] == ARABIC
        # Victory Link: form post, local number by default, language e / a, the platform's own SMSID as the reference
        vl_cfg = {"provider": "victorylink", "username": "opcare", "password_ref": "vl-pass", "sender": "Opcare", "api_base": prov.base + "/victorylink/SendSMS"}
        ref = make_sender("sms", vl_cfg, secret, None).send({"to": "+201001110003", "text": ARABIC})
        v = prov.of("victorylink")[0]["form"]
        assert v["SMSReceiver"] == "01001110003" and v["SMSLang"] == "a" and v["SMSSender"] == "Opcare" and v["SMSID"] == ref and v["Password"] == "vl-pass"
        with pytest.raises(SendError, match="not subscribed"):
            make_sender("sms", {**vl_cfg, "password_ref": "cq-token"}, secret, None).send({"to": "+201001110003", "text": "x"})
        # SMS Misr: query parameters, international number, language 1 / 2, code 1901 means sent
        sm_cfg = {"provider": "smsmisr", "username": "opcare", "password_ref": "misr-pass", "sender": "tok123", "environment": 2, "api_base": prov.base + "/smsmisr"}
        ref = make_sender("sms", sm_cfg, secret, None).send({"to": "+201001110004", "text": "Pump trip"})
        q = prov.of("smsmisr")[0]["query"]
        assert ref.startswith("7") and q["mobile"] == "201001110004" and q["language"] == "1" and q["environment"] == "2" and q["sender"] == "tok123"
        with pytest.raises(SendError, match="code 1903 Invalid username"):
            make_sender("sms", {**sm_cfg, "password_ref": "vl-pass"}, secret, None).send({"to": "+201001110004", "text": "x"})
        # a missing secret is named
        with pytest.raises(SendError, match="secret 'nope'"):
            make_sender("sms", {**sm_cfg, "password_ref": "nope"}, secret, None).send({"to": "+201001110004", "text": "x"})
    finally:
        prov.close()


def test_platform_sends_through_each_egyptian_provider():
    env = {"OPCARE_SECRET_CQ_TOKEN": "cequens-api-token", "OPCARE_SECRET_VL_PASS": "vl-pass", "OPCARE_SECRET_MISR_PASS": "misr-pass"}

    async def run():
        prov = Providers()
        os.environ.update(env)
        try:
            async with Stack() as s:
                await configure(s, prov)
                channels = [("cequens", {"provider": "cequens", "sender": "OpcareGdn", "token_ref": "cq-token", "api_base": prov.base + "/cequens"}, "201001110004"),
                            ("victorylink", {"provider": "victorylink", "username": "opcare", "password_ref": "vl-pass", "sender": "Opcare",
                                             "api_base": prov.base + "/victorylink/SendSMS"}, "01001110004"),
                            ("smsmisr", {"provider": "smsmisr", "username": "opcare", "password_ref": "misr-pass", "sender": "tok123",
                                         "api_base": prov.base + "/smsmisr"}, "201001110004")]
                for kind, cfg, number in channels:
                    st, r = await s.call("PUT", "/api/notify/channels/sms", token="t-admin", body=cfg)
                    assert st == 200, r
                    st, r = await s.call("POST", "/api/notify/test", body={"person": "mona", "channel": "sms"})
                    assert st == 200 and r["status"] == "sent", (kind, r)
                    got = prov.wait(kind, 1)[0]
                    assert got["to"] == number and "work" in got["body"], (kind, got)
                st, r = await s.call("GET", "/api/notify/channels")
                sms = next(c for c in r["channels"] if c["channel"] == "sms")
                assert sms["provider"] == "smsmisr" and "password" not in sms and set(sms["providers"]) >= {"cequens", "victorylink", "smsmisr"}
                # an alarm escalation goes out by the configured aggregator too (the guards' step uses WhatsApp and SMS)
                await s.send([("ps.tank.level", 60.0, 192)])
                await s.send([("ps.tank.level", 20.5, 192)])
                got = prov.wait("smsmisr", 2, timeout=30)
                assert any("Ground tank" in g["body"] for g in got[1:]), got
        finally:
            prov.close()
            for k in list(SECRETS) + list(env):
                os.environ.pop(k, None)
    asyncio.run(run())


def test_channel_form_offers_the_egyptian_providers():
    pw = pytest.importorskip("playwright.async_api")

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1440, "height": 1000})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(f"{s.base}/?token=t-admin#alarms-notify")
            await pg.click("#notify-tab-channels")
            await pg.click("[data-edit-channel='sms']")
            options = await pg.eval_on_selector_all("#channel-provider-sms option", "els => els.map(e => e.textContent)")
            assert {"CEQUENS", "Victory Link", "SMS Misr"} <= set(options), options
            await pg.select_option("#channel-provider-sms", "smsmisr")
            form = "#channel-form-sms"
            assert "registered with the provider" in await pg.inner_text(form)
            await pg.fill(f"{form} [name=username]", "opcare")
            await pg.fill(f"{form} [name=password_ref]", "misr-pass")
            await pg.fill(f"{form} [name=sender]", "tok123")
            await pg.fill(f"{form} [name=environment]", "3")                # explained
            await pg.click("#channel-save-sms")
            await pg.wait_for_selector("#notify-error:has-text('environment')")
            await pg.fill(f"{form} [name=environment]", "2")
            await pg.click("#channel-save-sms")
            await pg.wait_for_selector("#toast:has-text('SMS saved')")
            card = (await pg.inner_text("[data-channel='sms']")).lower()
            assert "on · sms misr" in card and "sender token: tok123" in card and "environment: 2" in card
            st, r = await s.call("GET", "/api/notify/channels")
            sms = next(c for c in r["channels"] if c["channel"] == "sms")
            assert sms["environment"] == 2 and sms["password_ref"] == "misr-pass"
            assert not errors, errors
            await browser.close()
    asyncio.run(run())


def test_receipt_fields_whatever_the_provider_calls_them():
    from daq_platform.notify_channels import dlr_fields
    assert dlr_fields({"messageId": "cq1", "status": "Delivered"}) == ("cq1", "delivered", None)
    assert dlr_fields({"SMSID": "u-1", "DLRStatus": "UNDELIV", "ErrorCode": "34"}) == ("u-1", "undelivered", "34")
    assert dlr_fields({"data": [{"SMSId": "x", "Status": "rejected", "Reason": "blocked number"}]}) == ("x", "undelivered", "blocked number")
    assert dlr_fields({"smsid": "7001", "status": "2"})[1] is None                 # numeric codes are not guessed
    assert dlr_fields({"status": "delivered"})[0] is None


def test_delivery_receipts_from_the_egyptian_providers():
    key = "k3y-For-Receipts-0123456789"
    env = {"OPCARE_SECRET_CQ_TOKEN": "cequens-api-token", "OPCARE_SECRET_VL_PASS": "vl-pass", "OPCARE_SECRET_MISR_PASS": "misr-pass",
           "OPCARE_SECRET_SMS_DLR": key, "OPCARE_SECRET_SHORT_DLR": "short"}

    def post(url, body: bytes, ctype="application/json", method="POST"):
        import urllib.request
        req = urllib.request.Request(url, data=body if method == "POST" else None, method=method, headers={"Content-Type": ctype})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    async def run():
        import json
        import urllib.parse
        prov = Providers()
        os.environ.update(env)
        try:
            async with Stack() as s:
                await configure(s, prov)

                async def status_of(ref):
                    st, log = await s.call("GET", "/api/notify/log?hours=1", token="t-eng")
                    return next(m for m in log if m.get("provider_ref") == ref or m.get("ref") == ref)

                # CEQUENS: the receipt address goes with the message; a JSON receipt marks it delivered
                cfg = {"provider": "cequens", "sender": "OpcareGdn", "token_ref": "cq-token", "dlr_key_ref": "sms-dlr", "api_base": prov.base + "/cequens"}
                assert (await s.call("PUT", "/api/notify/channels/sms", token="t-admin", body=cfg))[0] == 200
                st, r = await s.call("POST", "/api/notify/test", body={"person": "mona", "channel": "sms"})
                assert r["status"] == "sent", r
                dlr = prov.wait("cequens", 1)[0]["json"]["dlrUrl"]
                assert dlr == f"{s.base}/api/notify/inbound/sms-dlr/{key}"
                st, _ = await asyncio.to_thread(post, dlr.replace(key, "wrong-key-0123456789"), json.dumps({"messageId": r["provider_ref"], "status": "Delivered"}).encode())
                assert st == 403
                st, body = await asyncio.to_thread(post, dlr, json.dumps({"messageId": r["provider_ref"], "status": "Delivered"}).encode())
                assert st == 200 and json.loads(body)["matched"] == 1
                assert (await status_of(r["provider_ref"]))["status"] == "delivered"
                # Victory Link: a GET receipt with our SMSID; undelivered, with the reason
                cfg = {"provider": "victorylink", "username": "opcare", "password_ref": "vl-pass", "sender": "Opcare", "dlr_key_ref": "sms-dlr",
                       "api_base": prov.base + "/victorylink/SendSMS"}
                assert (await s.call("PUT", "/api/notify/channels/sms", token="t-admin", body=cfg))[0] == 200
                st, r = await s.call("POST", "/api/notify/test", body={"person": "mona", "channel": "sms"})
                q = urllib.parse.urlencode({"SMSID": r["provider_ref"], "Status": "UNDELIV", "ErrorCode": "Absent subscriber"})
                st, _ = await asyncio.to_thread(post, f"{s.base}/api/notify/inbound/sms-dlr/{key}?{q}", b"", method="GET")
                assert st == 200
                m = await status_of(r["provider_ref"])
                assert m["status"] == "undelivered" and "Absent subscriber" in (m.get("error") or "")
                # SMS Misr: a form receipt
                cfg = {"provider": "smsmisr", "username": "opcare", "password_ref": "misr-pass", "sender": "tok", "dlr_key_ref": "sms-dlr",
                       "api_base": prov.base + "/smsmisr"}
                assert (await s.call("PUT", "/api/notify/channels/sms", token="t-admin", body=cfg))[0] == 200
                st, r = await s.call("POST", "/api/notify/test", body={"person": "mona", "channel": "sms"})
                st, _ = await asyncio.to_thread(post, f"{s.base}/api/notify/inbound/sms-dlr/{key}",
                                                urllib.parse.urlencode({"SMSID": r["provider_ref"], "Status": "Delivered"}).encode(), "application/x-www-form-urlencoded")
                assert st == 200 and (await status_of(r["provider_ref"]))["status"] == "delivered"
                # a short key is refused even when it matches
                assert (await s.call("PUT", "/api/notify/channels/sms", token="t-admin", body={**cfg, "dlr_key_ref": "short-dlr"}))[0] == 200
                st, _ = await asyncio.to_thread(post, f"{s.base}/api/notify/inbound/sms-dlr/short", b"{}")
                assert st == 403
        finally:
            prov.close()
            for k in list(SECRETS) + list(env):
                os.environ.pop(k, None)
    asyncio.run(run())
