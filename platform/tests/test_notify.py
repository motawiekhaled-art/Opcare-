"""Notifications (roadmap step 2.2). Step test: delivery in less than 60 s; escalation when nobody acknowledges.

Runs the real platform (alarm engine -> notifier -> channels) against stand-ins for Twilio, the WhatsApp Cloud API, an SMS
gateway, a webhook and an SMTP server (fake_providers.py): every message goes over HTTP or SMTP as it would in production.

Run from the repository root:  python -m pytest platform/tests/test_notify.py -q
"""
import asyncio
import hashlib
import hmac
import json
import os
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from test_alarms import Stack  # noqa: E402  (puts platform/ on sys.path)
from fake_providers import Providers  # noqa: E402

from daq_platform import notify as N  # noqa: E402
from daq_platform.notify_channels import twilio_signature_ok  # noqa: E402
from daq_platform.services import ApiError  # noqa: E402

SECRETS = {"OPCARE_SECRET_WA_TOKEN": "meta-access-token", "OPCARE_SECRET_WA_APP": "meta-app-secret", "OPCARE_SECRET_WA_VERIFY": "verify-me",
           "OPCARE_SECRET_TW_TOKEN": "twilio-auth-token", "OPCARE_SECRET_SMTP_PASS": "mail-pass", "OPCARE_SECRET_HOOK_SECRET": "hook-key",
           "OPCARE_SECRET_GW_TOKEN": "gateway-key"}
TZ = ZoneInfo("Africa/Cairo")


def ms(y, mo, d, h=0, mi=0, tz=TZ):
    return int(datetime(y, mo, d, h, mi, tzinfo=tz).timestamp() * 1000)


# ------------------------------------------------------------------ on call
def test_rotas_shifts_rotation_overrides_and_dst():
    people = {"omar", "sara", "ali", "mona", "gm"}
    guards = N.clean_rota({"name": "Guards", "mode": "weekly", "shifts": [
        {"name": "Day", "days": N.DAYS, "from": "08:00", "to": "20:00", "people": ["omar", "ali"]},
        {"name": "Night", "days": ["sun", "mon", "tue", "wed", "thu"], "from": "20:00", "to": "08:00", "people": ["sara"]}],
        "fallback": ["mona"],
        "overrides": [{"from": "2026-12-17T10:00:00+02:00", "to": "2026-12-17T14:00:00+02:00", "people": ["gm"], "note": "Omar at the dentist"}]}, "guards", people)
    on = lambda t: N.on_call(guards, t, TZ)   # noqa: E731
    assert on(ms(2026, 12, 14, 9)) == ["omar", "ali"]                       # Monday day shift
    assert on(ms(2026, 12, 14, 23)) == ["sara"]                             # Monday night
    assert on(ms(2026, 12, 15, 3)) == ["sara"]                              # ... past midnight, Tuesday 03:00
    assert on(ms(2026, 12, 15, 8)) == ["omar", "ali"]                       # handover at 08:00 exactly
    assert on(ms(2026, 12, 18, 23)) == ["mona"]                             # Friday night: no night shift -> fallback
    assert on(ms(2026, 12, 19, 2)) == ["mona"]                              # Saturday 02:00 (Friday night has no shift)
    assert on(ms(2026, 12, 17, 11)) == ["gm"]                               # the override covers Thursday 10-14
    assert N.next_change(guards, ms(2026, 12, 14, 9), TZ) == ms(2026, 12, 14, 20)
    assert N.next_change(guards, ms(2026, 12, 17, 9), TZ) == ms(2026, 12, 17, 10)

    maint = N.clean_rota({"name": "Maintenance", "mode": "rotation", "members": ["omar", "sara", "ali"], "start": "2026-12-06",
                          "handover": "08:00", "length_days": 7}, "maint", people)
    assert N.on_call(maint, ms(2026, 12, 6, 7, 59), TZ) == ["omar"]          # before the first handover: the first member
    assert N.on_call(maint, ms(2026, 12, 6, 8), TZ) == ["omar"]
    assert N.on_call(maint, ms(2026, 12, 13, 7, 59), TZ) == ["omar"]
    assert N.on_call(maint, ms(2026, 12, 13, 8), TZ) == ["sara"]
    assert N.on_call(maint, ms(2026, 12, 27, 9), TZ) == ["omar"]             # wraps round
    # a week across a DST change: the handover stays at 08:00 local time
    berlin = ZoneInfo("Europe/Berlin")
    eu = N.clean_rota({"name": "EU", "mode": "rotation", "members": ["omar", "sara"], "start": "2026-03-23", "handover": "08:00",
                       "length_days": 7, "timezone": "Europe/Berlin"}, "eu", people)
    assert N.on_call(eu, ms(2026, 3, 30, 7, 59, berlin), TZ) == ["omar"]
    assert N.on_call(eu, ms(2026, 3, 30, 8, 0, berlin), TZ) == ["sara"]


def test_validation_explains_and_refuses_plain_secrets():
    with pytest.raises(ApiError, match="international format"):
        N.clean_person({"name": "Omar", "phone": "01001234567"}, "omar")
    with pytest.raises(ApiError, match="at least one of"):
        N.clean_person({"name": "Omar"}, "omar")
    assert N.clean_person({"name": "Omar", "phone": "+20 100 123 4567", "language": "ar"}, "omar")["phone"] == "+201001234567"
    with pytest.raises(ApiError, match="no person 'x'"):
        N.clean_rota({"mode": "weekly", "shifts": [{"days": ["mon"], "from": "08:00", "to": "16:00", "people": ["x"]}]}, "r", {"omar"})
    with pytest.raises(ApiError, match="each step later"):
        N.clean_policy({"steps": [{"after_min": 5, "targets": [{"person": "omar"}], "channels": ["sms"]},
                                  {"after_min": 5, "targets": [{"person": "omar"}], "channels": ["sms"]}]}, "p", {"omar"}, set())
    with pytest.raises(ApiError, match="store them as a secret"):
        N.clean_channel({"provider": "twilio", "account_sid": "AC1", "auth_token": "abc", "auth_token_ref": "x", "sender": "+1"}, "sms")
    with pytest.raises(ApiError, match="required for whatsapp by meta"):
        N.clean_channel({"provider": "meta"}, "whatsapp")


# ------------------------------------------------------------------ the platform
async def configure(s: Stack, prov: Providers, group_s: float = 30):
    os.environ.update(SECRETS)
    calls = [
        ("PUT", "/api/notify/settings", {"public_url": s.base, "group_window_s": group_s}),
        ("PUT", "/api/notify/channels/whatsapp", {"provider": "meta", "phone_number_id": "1055", "access_token_ref": "wa-token", "template": "opcare_alarm",
                                                  "api_base": prov.base, "app_secret_ref": "wa-app", "verify_token_ref": "wa-verify"}),
        ("PUT", "/api/notify/channels/sms", {"provider": "twilio", "account_sid": "AC123", "auth_token_ref": "tw-token", "sender": "+12025550100", "api_base": prov.base}),
        ("PUT", "/api/notify/channels/email", {"provider": "smtp", "host": "127.0.0.1", "port": prov.smtp_port, "security": "none",
                                               "username": "alarms", "password_ref": "smtp-pass", "sender": "alarms@opcare.test"}),
        ("PUT", "/api/notify/channels/webhook", {"url": prov.base + "/hook", "secret_ref": "hook-secret"}),
    ]
    for method, path, body in calls:
        st, r = await s.call(method, path, token="t-admin", body=body)
        assert st == 200, (path, r)
    people = [{"person_id": "omar", "name": "Omar Hassan", "whatsapp": "+201001110001", "phone": "+201001110001", "language": "ar", "role": "Guard"},
              {"person_id": "ali", "name": "Ali Mahmoud", "whatsapp": "+201001110002", "phone": "+201001110002", "role": "Guard"},
              {"person_id": "sara", "name": "Sara Adel", "whatsapp": "+201001110003", "phone": "+201001110003", "username": "op.sara", "role": "Guard"},
              {"person_id": "mona", "name": "Mona Fathy", "email": "mona@compound.test", "phone": "+201001110004", "role": "Facility manager"},
              {"person_id": "gm", "name": "Karim Saleh", "phone": "+201001110005", "email": "gm@compound.test", "role": "General manager"}]
    for p in people:
        st, r = await s.call("POST", "/api/notify/people", body=p)
        assert st == 201, r
    # the "Day" shift (Omar and Ali) is the 12 hours around the time the test runs, so Ali is on call at any hour
    import datetime as _dt
    h = _dt.datetime.now(s.store.tz).hour
    d_from, d_to = f"{(h - 6) % 24:02d}:00", f"{(h + 6) % 24:02d}:00"
    st, r = await s.call("POST", "/api/notify/rotas", body={"rota_id": "guards", "name": "Gate guards", "mode": "weekly", "shifts": [
        {"name": "Day", "days": N.DAYS, "from": d_from, "to": d_to, "people": ["omar", "ali"]},
        {"name": "Night", "days": N.DAYS, "from": d_to, "to": d_from, "people": ["omar", "sara"]}]})
    assert st == 201, r
    st, r = await s.call("POST", "/api/notify/policies", body={
        "policy_id": "urgent", "name": "Critical and high", "match": {"priorities": ["critical", "high"]}, "repeat_min": 10,
        "steps": [{"after_min": 0, "targets": [{"rota": "guards"}], "channels": ["whatsapp", "sms"]},
                  {"after_min": 5, "targets": [{"person": "mona"}], "channels": ["email", "sms"]},
                  {"after_min": 15, "targets": [{"person": "gm"}, {"webhook": True}], "channels": ["sms"]}]})
    assert st == 201, r
    st, _ = await s.call("POST", "/api/alarm-rules", body={"rule_id": "tank-lo", "name": "Tank level low", "target": {"tag": "ps.tank.level"},
                                                          "condition": {"type": "low", "limit": 25, "deadband": 2}, "priority": "high",
                                                          "message": "Ground tank: level {value} {unit} (below {limit} %)"})
    assert st == 201


def shift_clock(s: Stack, minutes: float):
    off = int(minutes * 60000)
    s.platform.notify.clock = lambda: int(time.time() * 1000) + off
    s.platform.notify._wake.set()


def post_form(url: str, form: dict, headers: dict) -> int:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(form).encode(), method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded", **headers})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def get(url: str, method="GET") -> tuple[int, str]:
    req = urllib.request.Request(url, method=method, data=b"" if method == "POST" else None)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_delivery_escalation_and_acknowledge_by_link():
    async def run():
        prov = Providers()
        try:
            async with Stack() as s:
                await configure(s, prov)
                guards = N.on_call(s.platform.notify.rotas["guards"], int(time.time() * 1000), s.platform.notify.tz)
                guard_phones = {s.platform.notify.people[g]["phone"] for g in guards}
                assert "omar" in guards and len(guards) == 2
                # roles: operators see who is on call, not the contact details
                assert (await s.call("GET", "/api/notify/people", token="t-op"))[0] == 403
                st, r = await s.call("GET", "/api/notify", token="t-op")
                assert st == 200 and {p["person_id"] for p in r["on_call"][0]["people"]} == set(guards) and r["on_call"][0]["until"]
                assert (await s.call("PUT", "/api/notify/channels/sms", token="t-eng", body={}))[0] == 403

                await s.send([("ps.tank.level", 60.0, 192)])
                t0 = time.time()
                await s.send([("ps.tank.level", 21.0, 192)])                          # the alarm
                wa = await asyncio.to_thread(prov.wait, "meta", 2)
                sms = await asyncio.to_thread(prov.wait, "twilio", 2)
                took = max(x["at"] for x in wa + sms) - t0
                assert took < 60, took
                assert {x["to"] for x in wa} == {x["to"] for x in sms} == guard_phones
                omar_wa = next(x for x in wa if x["to"] == "+201001110001")
                assert omar_wa["json"]["template"] == {"name": "opcare_alarm", "language": {"code": "ar"}, "components": omar_wa["json"]["template"]["components"]}
                assert omar_wa["params"][0] == "عالٍ" and "Ground tank: level 21" in omar_wa["params"][1] and omar_wa["params"][3].startswith(s.base + "/a/")
                assert omar_wa["auth"] == "Bearer meta-access-token"
                ali_sms = next(x for x in sms if x["to"] != "+201001110001")
                assert ali_sms["body"].startswith("[HIGH] Ground tank: level 21") and "Acknowledge: " + s.base + "/a/" in ali_sms["body"]
                assert ali_sms["form"]["From"] == "+12025550100" and ali_sms["form"]["StatusCallback"] == s.base + "/api/notify/inbound/twilio"
                st, log = await s.call("GET", "/api/notify/log?hours=1", token="t-op")
                sent = [m for m in log if m["status"] == "sent"]
                assert len(sent) == 4 and all(m["latency_ms"] < 60000 for m in sent) and all("…" in m["address"] for m in sent)   # masked for operators
                print(f"\n  alarm -> 2 guards by WhatsApp + SMS in {took:.2f} s (slowest logged {max(m['latency_ms'] for m in sent)} ms)")

                # nobody acknowledges: at minute 5 the facility manager, by e-mail and SMS
                assert not prov.of("email")
                shift_clock(s, 5.05)
                mail = (await asyncio.to_thread(prov.wait, "email", 1, "mona@compound.test", 10))[0]
                assert mail["subject"].startswith("[HIGH] Ground tank") and "ESCALATION, not acknowledged for 5 min" in mail["body"] and mail["auth"]
                assert "Acknowledge" in mail["html"] and s.base + "/a/" in mail["html"]
                await asyncio.to_thread(prov.wait, "twilio", 1, "+201001110004", 10)
                # minute 15: the general manager and the webhook (signed)
                shift_clock(s, 15.05)
                await asyncio.to_thread(prov.wait, "twilio", 1, "+201001110005", 10)
                hook = (await asyncio.to_thread(prov.wait, "webhook", 1, None, 10))[0]
                raw = json.dumps(hook["json"]).encode()
                assert hook["json"]["kind"] == "escalation" and hook["json"]["alarms"][0]["alarm_id"] == "tank-lo|ps.tank.level"
                assert hook["headers"]["X-Opcare-Signature"] == "sha256=" + hmac.new(b"hook-key", raw, hashlib.sha256).hexdigest()
                # minute 25: repeat of the last step (every 10 min)
                shift_clock(s, 25.1)
                await asyncio.to_thread(prov.wait, "twilio", 2, "+201001110005", 10)

                # Ali opens the link in his SMS and acknowledges
                link = re.search(r"(https?://\S+/a/[\w-]+)", ali_sms["body"]).group(1)
                st, page = await asyncio.to_thread(get, link)
                assert st == 200 and "Ali Mahmoud" in page and "Ground tank" in page and "<form" in page
                st, page = await asyncio.to_thread(get, link, "POST")
                assert st == 200 and "1 alarm(s) acknowledged as Ali Mahmoud" in page
                al, _ = await s.alarms()
                a = al["tank-lo|ps.tank.level"]
                assert a["acked"] and a["acked_by"] == "Ali Mahmoud (link)"
                # everyone paged hears who acknowledged; Omar in Arabic
                for _ in range(100):
                    omar_ack = [x for x in prov.of("meta", "+201001110001") if x["params"][0] == "OK"]
                    if omar_ack:
                        break
                    await asyncio.sleep(0.1)
                assert omar_ack and "تم الإقرار بواسطة Ali Mahmoud (link)" in omar_ack[0]["params"][1]
                await asyncio.to_thread(prov.wait, "email", 2, "mona@compound.test", 10)
                n_before = len(prov.received)
                shift_clock(s, 90)                                              # an hour later: nothing more
                await asyncio.sleep(2.5)
                assert len(prov.received) == n_before
                st, page = await asyncio.to_thread(get, link)
                assert st == 404 and "no longer valid" in page
                st, r = await s.call("GET", "/api/notify/pages?hours=2", token="t-op")
                p = r["pages"][0]
                assert p["state"] == "closed" and p["close_reason"] == "acked" and p["closed_by"] == "Ali Mahmoud (link)"
                assert [x["kind"] for x in p["steps_sent"]] == ["alert", "escalation", "escalation", "repeat"]
                st, audit = await s.call("GET", "/api/audit", token="t-admin")
                assert any(e.get("action") == "alarms.ack" for e in (audit if isinstance(audit, list) else audit.get("entries", [])))
        finally:
            prov.close()
    asyncio.run(run())


def test_retries_failures_nobody_on_call_and_test_send(monkeypatch):
    monkeypatch.setattr(N, "RETRY_S", (0.3, 0.6))

    async def run():
        prov = Providers()
        try:
            async with Stack() as s:
                await configure(s, prov)
                prov.fail["meta"] = 4                      # WhatsApp down: both guards' messages fail twice, then go
                prov.fail["twilio"] = 100                  # SMS down
                await s.send([("ps.tank.level", 60.0, 192)])
                await s.send([("ps.tank.level", 20.5, 192)])
                await asyncio.to_thread(prov.wait, "meta", 2, None, 20)
                for _ in range(100):
                    st, log = await s.call("GET", "/api/notify/log?hours=1", token="t-eng")
                    if sum(1 for m in log if m["channel"] == "sms" and m["status"] == "failed") >= 2:
                        break
                    await asyncio.sleep(0.2)
                wa = [m for m in log if m["channel"] == "whatsapp"]
                assert all(m["status"] == "sent" for m in wa) and max(m["attempts"] for m in wa) == 3
                sms = [m for m in log if m["channel"] == "sms"]
                assert all(m["status"] == "failed" and m["attempts"] == 3 and "HTTP 500" in m["error"] for m in sms)
                assert "+20100111000" in sms[0]["address"]                         # engineers see the number
                # a test message
                prov.fail["twilio"] = 0
                st, r = await s.call("POST", "/api/notify/test", body={"person": "mona", "channel": "email"})
                assert st == 200 and r["status"] == "sent" and r["latency_ms"] < 5000, r
                assert "notifications to you by email work" in prov.wait("email", 1, "mona@compound.test")[0]["body"]
                st, r = await s.call("POST", "/api/notify/test", body={"person": "mona", "channel": "whatsapp"})
                assert st == 422 and "no whatsapp" in r["error"]["message"]
                # a channel whose secret is missing says so
                del os.environ["OPCARE_SECRET_GW_TOKEN"]
                await s.call("PUT", "/api/notify/channels/sms", token="t-admin", body={"provider": "http", "url": prov.base + "/gateway", "token_ref": "gw-token",
                                                                                      "headers": {"Authorization": "Bearer {secret}"}, "body": {"to": "{to}", "text": "{text}"}})
                st, r = await s.call("POST", "/api/notify/test", body={"person": "mona", "channel": "sms"})
                assert r["status"] == "failed" and "secret 'gw-token'" in r["error"]
                os.environ["OPCARE_SECRET_GW_TOKEN"] = "gateway-key"
                st, r = await s.call("POST", "/api/notify/test", body={"person": "mona", "channel": "sms"})
                assert r["status"] == "sent", r
                g = prov.wait("gateway", 1)[0]
                assert g["to"] == "+201001110004" and g["headers"]["Authorization"] == "Bearer gateway-key"
                # nobody on call: logged as a failure, visible
                await s.call("PUT", "/api/notify/rotas/guards", body={"name": "Gate guards", "mode": "weekly",
                                                                     "shifts": [{"days": ["mon"], "from": "03:00", "to": "03:01", "people": ["omar"]}]})
                await s.call("POST", "/api/alarm-rules", body={"rule_id": "gate", "name": "Gate forced", "target": {"tag": "gate.barrier"},
                                                              "condition": {"type": "equals", "value": "forced"}, "priority": "critical"})
                await s.send([("gate.barrier", "forced", 192)])
                for _ in range(50):
                    st, log = await s.call("GET", "/api/notify/log?hours=1&status=failed", token="t-eng")
                    if any(m["error"] == "nobody on call for this step" for m in log):
                        break
                    await asyncio.sleep(0.1)
                assert any(m["error"] == "nobody on call for this step" and m["alarm_id"] == "gate|gate.barrier" for m in log)
                # people in use cannot be deleted; unknown kinds are 404
                st, r = await s.call("DELETE", "/api/notify/people/omar")
                assert st == 409 and "rota guards" in r["error"]["message"]
                assert (await s.call("GET", "/api/notify/nope"))[0] == 404
        finally:
            prov.close()
            for k in SECRETS:
                os.environ.pop(k, None)
    asyncio.run(run())


def test_flood_is_grouped_per_person():
    async def run():
        prov = Providers()
        try:
            async with Stack() as s:
                await configure(s, prov, group_s=3)
                tags = [f"ps.v{i:02d}.supply" for i in range(50)]
                for t in tags:
                    await s.store.run(s.store._x, "INSERT INTO tags (tag_id, source_id, site_id, data_type) VALUES (?, 'plc', 'ps', 'bool')", (t,))
                    await s.call("POST", "/api/alarm-rules", body={"rule_id": f"v{t[4:6]}", "name": f"Villa {t[4:6]} without power", "target": {"tag": t},
                                                                  "condition": {"type": "equals", "value": False}, "priority": "high"})
                await s.send([(tags[0], False, 192)])                       # the first villa
                await asyncio.sleep(0.5)
                t0 = time.time()
                await s.send([(t, False, 192) for t in tags[1:]])           # 49 more a moment later
                await asyncio.to_thread(prov.wait, "meta", 4, None, 20)     # 2 guards x (first + one group)
                await asyncio.sleep(4)
                wa = prov.of("meta")
                took = max(x["at"] for x in wa) - t0
                assert len(wa) == 4, [x["params"][1][:60] for x in wa]
                group = [x for x in wa if x["params"][1].startswith("49 ")]
                assert len(group) == 2, [x["params"][1][:40] for x in wa]
                ali = next(x for x in group if x["to"] == "+201001110002")
                omar = next(x for x in group if x["to"] == "+201001110001")
                assert ali["params"][1].startswith("49 alarms (HIGH ×49):") and "and 46 more" in ali["params"][1]
                assert omar["params"][1].startswith("49 إنذارات") and "و46 أخرى" in omar["params"][1]
                assert took < 60
                st, log = await s.call("GET", "/api/notify/log?hours=1&limit=5000", token="t-eng")
                assert sum(1 for m in log if m["status"] == "grouped") == 2 * 2 * 48       # 2 guards x 2 channels x 48
                # one link acknowledges the whole group
                st, page = await asyncio.to_thread(get, ali["params"][3], "POST")
                assert st == 200 and "49 alarm(s) acknowledged as Ali Mahmoud" in page
                al, _ = await s.alarms()
                assert sum(1 for a in al.values() if a["acked"]) == 49
                # the "acknowledged" notes are grouped too
                await asyncio.sleep(4)
                acks = [x for x in prov.of("meta") if x["params"][0] == "OK"]
                assert 2 <= len(acks) <= 4, len(acks)
                print(f"\n  50 alarms -> {len(wa)} WhatsApp messages (2 per guard), last after {took:.1f} s; one link acknowledged 49")
        finally:
            prov.close()
    asyncio.run(run())


def test_replies_and_receipts_from_twilio_and_meta():
    async def run():
        prov = Providers()
        try:
            async with Stack() as s:
                await configure(s, prov)
                await s.send([("ps.tank.level", 60.0, 192)])
                await s.send([("ps.tank.level", 21.0, 192)])
                sms = await asyncio.to_thread(prov.wait, "twilio", 2)
                url = s.base + "/api/notify/inbound/twilio"
                # a delivery receipt, signed
                sid = (await s.call("GET", "/api/notify/log?hours=1", token="t-eng"))[1]
                ref = next(m["provider_ref"] for m in sid if m["channel"] == "sms")
                form = {"MessageSid": ref, "MessageStatus": "delivered"}
                sig = __import__("base64").b64encode(hmac.new(b"twilio-auth-token", (url + "".join(k + form[k] for k in sorted(form))).encode(), hashlib.sha1).digest()).decode()
                assert twilio_signature_ok(url, form, sig, "twilio-auth-token")
                assert await asyncio.to_thread(post_form, url, form, {"X-Twilio-Signature": "forged"}) == 403
                assert await asyncio.to_thread(post_form, url, form, {"X-Twilio-Signature": sig}) == 200
                log = (await s.call("GET", "/api/notify/log?hours=1", token="t-eng"))[1]
                assert next(m for m in log if m["provider_ref"] == ref)["status"] == "delivered"
                # Meta: webhook verification, then a "read" receipt and Omar's reply "تم" acknowledges
                st, body = await asyncio.to_thread(get, s.base + "/api/notify/inbound/meta?hub.mode=subscribe&hub.verify_token=verify-me&hub.challenge=42")
                assert st == 200 and body == "42"
                assert (await asyncio.to_thread(get, s.base + "/api/notify/inbound/meta?hub.mode=subscribe&hub.verify_token=no&hub.challenge=42"))[0] == 403
                wamid = next(m["provider_ref"] for m in log if m["channel"] == "whatsapp" and m["address"] == "+201001110001")
                payload = {"entry": [{"changes": [{"value": {"statuses": [{"id": wamid, "status": "read"}],
                                                             "messages": [{"from": "201001110001", "type": "text", "text": {"body": "تم"}}]}}]}]}
                raw = json.dumps(payload).encode()
                req = urllib.request.Request(s.base + "/api/notify/inbound/meta", data=raw, method="POST", headers={
                    "Content-Type": "application/json", "X-Hub-Signature-256": "sha256=" + hmac.new(b"meta-app-secret", raw, hashlib.sha256).hexdigest()})
                assert (await asyncio.to_thread(lambda: urllib.request.urlopen(req, timeout=10).status)) == 200
                al, _ = await s.alarms()
                assert al["tank-lo|ps.tank.level"]["acked_by"] == "Omar Hassan (reply)"
                log = (await s.call("GET", "/api/notify/log?hours=1", token="t-eng"))[1]
                assert next(m for m in log if m["provider_ref"] == wamid)["status"] == "read"
                assert len(sms) == 2
        finally:
            prov.close()
    asyncio.run(run())


def test_notifications_on_postgres():
    dsn = os.environ.get("OPCARE_TEST_PG_DSN")
    if not dsn:
        pytest.skip("set OPCARE_TEST_PG_DSN (CI runs this against PostgreSQL)")

    async def run():
        prov = Providers()
        try:
            async with Stack(dsn) as s:
                for t in ("notify_docs", "notify_pages", "notify_log", "alarm_rules", "alarm_state"):
                    await s.store.run(s.store._x, f"DELETE FROM {t}")
                await s.platform.notify.load()
                s.platform.notify.pages.clear()
                await s.platform.alarms.rebuild()
                await configure(s, prov)
                await s.send([("ps.tank.level", 60.0, 192)])
                await s.send([("ps.tank.level", 21.0, 192)])
                await asyncio.to_thread(prov.wait, "meta", 2)
                st, r = await s.call("GET", "/api/notify/pages?hours=1", token="t-op")
                assert r["pages"][0]["state"] == "open"
                assert (await s.call("POST", "/api/alarms-ack", token="t-op", body={"ids": ["tank-lo|ps.tank.level"]}))[0] == 200
                for _ in range(50):
                    st, r = await s.call("GET", "/api/notify/pages?hours=1", token="t-op")
                    if r["pages"][0]["state"] == "closed":
                        break
                    await asyncio.sleep(0.1)
                assert r["pages"][0]["closed_by"] == "op.sara"
                await asyncio.to_thread(prov.wait, "meta", 4)                  # "acknowledged by Sara Adel"
                assert any("Sara Adel" in x["params"][1] for x in prov.of("meta") if x["params"][0] == "OK")
        finally:
            prov.close()
    asyncio.run(run())
