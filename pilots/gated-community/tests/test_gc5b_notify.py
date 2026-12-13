"""GC.5b — the right person, in time (roadmap step 2.2 on the Gated Community).

The compound's people, rotas and policies (notify_setup() in pilot.py) with SMS, WhatsApp and e-mail going to stand-ins
for Twilio, the WhatsApp Cloud API and a mail server (platform/tests/fake_providers.py). The incidents come from the twin
through the real protocols:

- a pump trips: the maintenance technician on call this week is told by WhatsApp and SMS, not the guards; he replies
  "تم" on WhatsApp and the alarm is acknowledged;
- neighbourhood C loses power (50 villas): the technician gets one WhatsApp, not 50;
- the clubhouse fire panel alarms: the guards on shift now and the security supervisor are told within a minute; nobody
  acknowledges, so at minute 2 the facility manager gets an SMS and an e-mail; a guard acknowledges from the link in
  his WhatsApp; the general manager is never disturbed, and everyone told hears who acknowledged.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import hashlib
import hmac
import json
import os
import pathlib
import sys
import time
import urllib.request

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "platform" / "tests"))

import pytest  # noqa: E402

TOKENS = {"gc-admin": {"user": "it.admin", "role": "admin"}, "gc-op": {"user": "control.room", "role": "operator"}}
SECRETS = {"OPCARE_SECRET_GC_WA_TOKEN": "wa-token", "OPCARE_SECRET_GC_WA_APP": "wa-app-secret", "OPCARE_SECRET_GC_TW_TOKEN": "tw-token",
           "OPCARE_SECRET_GC_SMTP": "smtp-pass"}


@pytest.fixture(scope="module")
def gc():
    from fake_providers import Providers
    from pilot import Pilot
    os.environ.update(SECRETS)
    prov = Providers()
    loop = asyncio.new_event_loop()
    p = loop.run_until_complete(Pilot(tokens=TOKENS, cameras=False, chargers=False).start())
    yield p, loop, prov
    loop.run_until_complete(p.stop())
    loop.close()
    prov.close()
    for k in SECRETS:
        os.environ.pop(k, None)


def call(p, path, method="GET", body=None, token="gc-admin"):
    req = urllib.request.Request(p.base + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


async def acall(p, *a, **kw):
    return await asyncio.to_thread(call, p, *a, **kw)


async def wait_for(check, what, seconds=60):
    end = time.time() + seconds
    while time.time() < end:
        got = await check() if asyncio.iscoroutinefunction(check) else check()
        if got:
            return got
        await asyncio.sleep(0.3)
    raise AssertionError(f"{what}: not within {seconds} s")


def alarm_wa(prov, phone):
    """WhatsApp alarm messages to a number (the alarm template's 4 parameters; a report is a plain text)."""
    return [x for x in prov.of("meta", phone) if len(x.get("params") or []) >= 4]


def run(loop, coro):
    return loop.run_until_complete(coro)


def test_channels_and_who_is_on_call(gc):
    p, loop, prov = gc

    async def go():
        for path, body in (("/api/notify/settings", {"public_url": p.base}),
                           ("/api/notify/channels/whatsapp", {"provider": "meta", "phone_number_id": "2020", "access_token_ref": "gc-wa-token",
                                                              "template": "opcare_alarm", "api_base": prov.base, "app_secret_ref": "gc-wa-app"}),
                           ("/api/notify/channels/sms", {"provider": "twilio", "account_sid": "ACgc", "auth_token_ref": "gc-tw-token", "sender": "+12025550111",
                                                         "api_base": prov.base}),
                           ("/api/notify/channels/email", {"provider": "smtp", "host": "127.0.0.1", "port": prov.smtp_port, "security": "none",
                                                           "username": "alarms", "password_ref": "gc-smtp", "sender": "alarms@compound.example"})):
            st, r = await acall(p, path, "PUT", body)
            assert st == 200, (path, r)
        st, r = await acall(p, "/api/notify", token="gc-op")
        assert st == 200 and r["people"] == 12 and r["rotas"] == 2 and r["policies"] == 4
        on = {x["rota_id"]: x for x in r["on_call"]}
        assert len(on["gate-guards"]["people"]) == 2 and len(on["maintenance"]["people"]) == 1 and on["gate-guards"]["until"]
        return on
    on = run(loop, go())
    print(f"\n  on call now: guards {', '.join(x['name'] for x in on['gate-guards']['people'])} (until {on['gate-guards']['until'][11:16]} UTC); "
          f"maintenance {on['maintenance']['people'][0]['name']}")


def _on_call(p):
    from daq_platform.notify import on_call
    n = p.platform.notify
    now = n.clock()
    guards = [n.people[i] for i in on_call(n.rotas["gate-guards"], now, n.tz)]
    tech = n.people[on_call(n.rotas["maintenance"], now, n.tz)[0]]
    return guards, tech


def test_pump_trip_reaches_the_technician_who_replies(gc):
    p, loop, prov = gc
    m = p.twin.model
    guards, tech = _on_call(p)

    async def go():
        running = next(i for i, x in enumerate(m.v["ps"]["pumps"]) if x["running"])
        before = len(prov.received)
        t0 = time.time()
        m.incident("pump_trip", pump=running)
        wa = await wait_for(lambda: [x for x in alarm_wa(prov, tech["whatsapp"]) if "فصل" in x["params"][1]], "technician's WhatsApp (in Arabic)")
        sms = await wait_for(lambda: [x for x in prov.of("twilio", tech["phone"]) if "فصل" in (x["body"] or "")], "technician's SMS (in Arabic)")
        took = max(x["at"] for x in wa + sms) - t0
        assert took < 60
        assert wa[0]["params"][0] == "عالٍ" and wa[0]["json"]["template"]["language"]["code"] == "ar"
        assert not any("فصل" in (x.get("body") or " ".join(x.get("params") or [])) for x in prov.received[before:]
                       if x.get("to") in {g["phone"] for g in guards})                        # not the guards' business
        # he replies "تم" on WhatsApp (a signed webhook from Meta)
        payload = {"entry": [{"changes": [{"value": {"messages": [{"from": tech["whatsapp"].lstrip("+"), "type": "text", "text": {"body": "تم"}}]}}]}]}
        raw = json.dumps(payload).encode()
        req = urllib.request.Request(p.base + "/api/notify/inbound/meta", data=raw, method="POST", headers={
            "Content-Type": "application/json", "X-Hub-Signature-256": "sha256=" + hmac.new(b"wa-app-secret", raw, hashlib.sha256).hexdigest()})
        assert await asyncio.to_thread(lambda: urllib.request.urlopen(req, timeout=10).status) == 200
        _, al = await acall(p, "/api/alarms?rule=pump-trip&limit=10&shelved=1")
        assert al["alarms"][0]["acked_by"] == (tech.get("username") or f"{tech['name']} (reply)")    # his app user since step 2.4
        m.clear()
        return took
    took = run(loop, go())
    print(f"\n  pump trip -> {tech['name']} (maintenance on call) by WhatsApp + SMS in {took:.1f} s; acknowledged by his reply")


def test_power_cut_is_one_message_not_fifty(gc):
    p, loop, prov = gc
    m = p.twin.model
    _, tech = _on_call(p)

    async def go():
        before = len(alarm_wa(prov, tech["whatsapp"]))
        t0 = time.time()
        m.incident("power_cut", zone="c")
        async def fifty():
            return len((await acall(p, "/api/alarms?rule=villa-power-off&limit=1000", token="gc-op"))[1]["alarms"]) >= 50
        await wait_for(fifty, "50 villa alarms", 60)
        alarmed = time.time() - t0
        msgs = await wait_for(lambda: [x for x in alarm_wa(prov, tech["whatsapp"])[before:] if "كهرباء" in x["params"][1] or "إنذارات" in x["params"][1]],
                              "the technician's WhatsApp", 60)
        await asyncio.sleep(p.platform.notify.group_s + 3)                  # anything held in the group window has gone by now
        msgs = [x for x in alarm_wa(prov, tech["whatsapp"])[before:] if "كهرباء" in x["params"][1] or "إنذارات" in x["params"][1]]
        assert 1 <= len(msgs) <= 2, [x["params"][1][:80] for x in msgs]
        assert any(x["params"][1].startswith("50 إنذارات") or x["params"][1].startswith("49 إنذارات") for x in msgs)
        took = max(x["at"] for x in msgs) - t0
        _, log = await acall(p, "/api/notify/log?hours=1&limit=5000")
        grouped = sum(1 for r in log if r["status"] == "grouped" and r["person_id"] == tech["person_id"])
        assert grouped >= 48
        st, r = await acall(p, "/api/alarms-ack", "POST", {"all": True, "rule": "villa-power-off"}, token="gc-op")
        assert r["acknowledged"] == 50
        m.clear()
        return alarmed, len(msgs), took
    alarmed, n, took = run(loop, go())
    print(f"\n  zone C power cut: 50 alarms after {alarmed:.0f} s (10 s on-delay) -> {n} WhatsApp to the technician, the last after {took:.0f} s")


def test_fire_guards_then_facility_manager_then_ack_by_link(gc):
    p, loop, prov = gc
    m = p.twin.model
    guards, _ = _on_call(p)
    people = p.platform.notify.people
    sup, fm, gm = people["sec-sup"], people["fm"], people["gm"]

    async def go():
        t0 = time.time()
        m.incident("fire_alarm")
        told = {}
        for who in guards + [sup]:
            wa = await wait_for(lambda: [x for x in alarm_wa(prov, who["whatsapp"]) if "إنذار حريق" in x["params"][1]], f"{who['name']} WhatsApp (in Arabic)")
            sms = await wait_for(lambda: [x for x in prov.of("twilio", who["phone"]) if "إنذار حريق" in (x["body"] or "")], f"{who['name']} SMS (in Arabic)")
            told[who["name"]] = max(x["at"] for x in wa + sms) - t0
        assert max(told.values()) < 60, told
        assert wa[0]["params"][0] == "حرج"                                   # critical, in Arabic
        assert not [x for x in prov.of("email", fm["email"]) if "FIRE" in x["subject"]]
        # nobody acknowledges: minute 2, the facility manager
        n = p.platform.notify
        n.clock = lambda: int(time.time() * 1000) + 125_000
        n._wake.set()
        mail = await wait_for(lambda: [x for x in prov.of("email", fm["email"]) if "FIRE" in x["subject"]], "facility manager's e-mail", 15)
        assert "ESCALATION, not acknowledged for 2 min" in mail[0]["body"] and "Acknowledge" in mail[0]["html"]
        await wait_for(lambda: [x for x in prov.of("twilio", fm["phone"]) if "ESCALATION" in (x["body"] or "")], "facility manager's SMS", 15)
        # the first guard acknowledges from the link in his WhatsApp
        g = guards[0]
        link = next(x for x in alarm_wa(prov, g["whatsapp"]) if "إنذار حريق" in x["params"][1])["params"][3]
        req = urllib.request.Request(link, data=b"", method="POST")
        page = await asyncio.to_thread(lambda: urllib.request.urlopen(req, timeout=10).read().decode())
        assert "تم الإقرار" in page and g["name"] in page
        _, al = await acall(p, "/api/alarms?rule=fire&limit=5&shelved=1")
        assert al["alarms"][0]["acked_by"] == f"{g['name']} (link)"
        # everyone told hears it; the general manager (minute 10) is never paged
        await wait_for(lambda: [x for x in prov.of("twilio", fm["phone"]) if f"Acknowledged by {g['name']}" in (x["body"] or "")], "the facility manager hears (SMS, her first channel)", 15)
        await wait_for(lambda: [x for x in alarm_wa(prov, sup["whatsapp"]) if x["params"][0] == "OK"], "the supervisor hears", 15)
        n.clock = lambda: int(time.time() * 1000) + 20 * 60_000
        n._wake.set()
        await asyncio.sleep(3)
        assert not [x for x in prov.of("twilio", gm["phone"]) if "FIRE" in (x["body"] or "")]
        _, pages = await acall(p, "/api/notify/pages?hours=1", token="gc-op")
        fire = next(x for x in pages["pages"] if x["alarm"]["message"].startswith("FIRE"))
        assert fire["close_reason"] == "acked" and [s["kind"] for s in fire["steps_sent"]] == ["alert", "escalation"]
        n.clock = lambda: int(time.time() * 1000)
        m.clear()
        return told
    told = run(loop, go())
    print("\n  fire -> " + ", ".join(f"{k} {v:.1f} s" for k, v in told.items()) + "; minute 2: facility manager (SMS + e-mail); acknowledged by link; GM not disturbed")
