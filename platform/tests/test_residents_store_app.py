"""The residents' store apps (apps/residents, Capacitor): the app's own page, served from the phone (origin
https://localhost or capacitor://localhost), asks once for the compound's address, then signs in and works against
the compound's server across origins; the server answers only those origins and only on the residents' routes.
Push goes to the app through Firebase Cloud Messaging (HTTP v1, a service account's JWT), here a stand-in.

Run from the repository root:  python -m pytest platform/tests/test_residents_store_app.py -q
"""
import asyncio
import base64
import json
import os
import pathlib
import subprocess
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from test_screens import browser_or_skip  # noqa: E402  (puts platform/ on sys.path)
from test_industry_packs import Stack  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
APP = ROOT / "apps" / "residents"
SMALL = {"neighbourhoods": 1, "villas_per_neighbourhood": 4, "substations": 1, "perimeter_zones": 1, "light_pillars": 1}


def raw(method, url, headers=None, body=None):
    req = urllib.request.Request(url, method=method, data=body, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers)


def test_cors_only_for_the_apps_and_only_on_residents_routes():
    async def run():
        async with Stack() as s:
            for origin in ("capacitor://localhost", "https://localhost"):
                st, h = await asyncio.to_thread(raw, "OPTIONS", s.base + "/api/resident/login/code",
                                                {"Origin": origin, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"})
                assert st == 204 and h.get("access-control-allow-origin") == origin and "POST" in h.get("access-control-allow-methods", ""), (st, h)
                st, h = await asyncio.to_thread(raw, "GET", s.base + "/api/health", {"Origin": origin})
                assert st == 200 and h.get("access-control-allow-origin") == origin
            # another web site, or a staff route, gets nothing
            st, h = await asyncio.to_thread(raw, "GET", s.base + "/api/health", {"Origin": "https://evil.example"})
            assert "access-control-allow-origin" not in {k.lower() for k in h}
            st, h = await asyncio.to_thread(raw, "GET", s.base + "/api/assets", {"Origin": "https://localhost", "Authorization": "Bearer t-admin"})
            assert "access-control-allow-origin" not in {k.lower() for k in h}
            st, h = await asyncio.to_thread(raw, "OPTIONS", s.base + "/api/assets", {"Origin": "https://localhost", "Access-Control-Request-Method": "GET"})
            assert st != 204 and "access-control-allow-origin" not in {k.lower() for k in h}
    asyncio.run(run())


class Firebase:
    """Google's token endpoint and FCM's send endpoint: checks the service account's RS256 JWT and the bearer token."""
    def __init__(self, public_key):
        self.sent, self.pub = [], public_key
        fb = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, st, obj):
                data = json.dumps(obj).encode()
                self.send_response(st)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.path == "/token":
                    from cryptography.hazmat.primitives import hashes
                    from cryptography.hazmat.primitives.asymmetric import padding
                    jwt = dict(urllib.parse.parse_qsl(body.decode()))["assertion"]
                    head, claims, sig = jwt.split(".")
                    pad = lambda x: base64.urlsafe_b64decode(x + "=" * (-len(x) % 4))      # noqa: E731
                    fb.pub.verify(pad(sig), f"{head}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256())
                    c = json.loads(pad(claims))
                    assert c["scope"] == "https://www.googleapis.com/auth/firebase.messaging" and c["iss"] == "push@opcare-residents.iam.gserviceaccount.com"
                    return self._json(200, {"access_token": "ya29.test", "expires_in": 3600, "token_type": "Bearer"})
                if self.path == "/v1/projects/opcare-residents/messages:send":
                    if self.headers.get("Authorization") != "Bearer ya29.test":
                        return self._json(401, {"error": {"status": "UNAUTHENTICATED"}})
                    m = json.loads(body)["message"]
                    if m["token"].startswith("gone"):
                        return self._json(404, {"error": {"status": "NOT_FOUND", "details": [{"errorCode": "UNREGISTERED"}]}})
                    fb.sent.append(m)
                    return self._json(200, {"name": f"projects/opcare-residents/messages/{len(fb.sent)}"})
                self._json(404, {})
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()


FAKE_CAPACITOR = """
window.Capacitor = {getPlatform: () => "android", isNativePlatform: () => true, Plugins: {
  PushNotifications: {
    _l: {}, requestPermissions: async () => ({receive: "granted"}),
    addListener(ev, fn) { this._l[ev] = fn; return Promise.resolve({remove() {}}); },
    register() { setTimeout(() => this._l.registration && this._l.registration({value: "fcm-token-" + "x".repeat(40)}), 50); },
  },
  App: {addListener() { return Promise.resolve({remove() {}}); }},
  Browser: {_l: {}, addListener(ev, fn) { this._l[ev] = fn; return Promise.resolve({remove() {}}); },
            async open(o) { window.__opened = o.url; setTimeout(() => this._l.browserFinished && this._l.browserFinished(), 100); }},
  Filesystem: {async writeFile(o) { window.__file = {path: o.path, size: atob(o.data).length, head: atob(o.data).slice(0, 4)}; return {uri: "file:///cache/" + o.path}; }},
  Share: {async share(o) { window.__shared = o.url; }},
}};
"""


def test_store_app_against_the_compound_server():
    pw = browser_or_skip()
    if subprocess.run(["node", "--version"], capture_output=True).returncode:
        pytest.skip("node is needed to build the app's www/")
    subprocess.run(["node", str(APP / "scripts" / "build-www.mjs")], check=True, capture_output=True)
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    fb = Firebase(key.public_key())
    sa = {"type": "service_account", "project_id": "opcare-residents", "client_email": "push@opcare-residents.iam.gserviceaccount.com", "private_key_id": "k1",
          "private_key": key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode(),
          "token_uri": fb.base + "/token"}
    os.environ["OPCARE_SECRET_FCM_SA"] = json.dumps(sa)

    async def run():
        try:
            async with Stack() as s, pw.async_playwright() as p:
                rs = s.platform.residents
                await s.call("POST", "/api/industry-packs/buildings/compound/apply", body={"site_id": "c1", "name": "Palm Gardens", "answers": SMALL})
                villa = sorted(a["asset_id"] for a in await s.store.run(s.store.list_assets) if a.get("template") == "villa")[0]
                await s.call("POST", "/api/residents", "t-admin", {"villa": villa, "name": "Mona Adel", "phone": "+201001112233", "language": "ar"})
                st, r = await s.call("PUT", "/api/notify/channels/push", "t-admin", {"subject": "mailto:it@compound.test", "fcm_project": "opcare-residents",
                                                                                   "fcm_key_ref": "fcm-sa", "fcm_api_base": fb.base})
                assert st == 200, r
                # the stand-in app origin is routed by the test, so Chrome's local-network checks would see a public page calling 127.0.0.1
                browser = await p.chromium.launch(args=["--disable-features=LocalNetworkAccessChecks,PrivateNetworkAccessSendPreflights,BlockInsecurePrivateNetworkRequests"])
                ctx = await browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, locale="ar-EG")
                await ctx.add_init_script(FAKE_CAPACITOR)
                www = APP / "www"
                # the app's own files come from the phone: http://localhost/ here (Capacitor: https://localhost or capacitor://localhost)
                async def serve(route):
                    path = urllib.parse.urlsplit(route.request.url).path.lstrip("/") or "index.html"
                    f = www / path
                    if not f.is_file():
                        return await route.fulfill(status=404, body="")
                    ctype = {"html": "text/html", "js": "text/javascript", "css": "text/css", "png": "image/png"}[f.suffix[1:]]
                    await route.fulfill(status=200, body=f.read_bytes(), headers={"Content-Type": ctype})
                await ctx.route("http://localhost/**", serve)
                pg = await ctx.new_page()
                errors = []
                pg.on("pageerror", lambda e: errors.append(str(e)))
                logs = []
                pg.on("console", lambda m: logs.append(m.text))
                await pg.goto("http://localhost/index.html")
                # first start: the compound's address, checked before it is kept
                await pg.wait_for_selector("#r-server")
                await pg.fill("#r-server input[name=server]", "ftp://files.example")
                await pg.click("#r-server button[type=submit]")
                await pg.wait_for_selector("#r-server .error:not([hidden])")
                await pg.fill("#r-server input[name=server]", s.base + "/resident/")
                await pg.click("#r-server button[type=submit]")
                try:
                    await pg.wait_for_selector("#r-phone", timeout=15000)       # the residents' app, now talking to the server
                except Exception:
                    raise AssertionError((errors, logs, await pg.inner_text("#view")))
                assert await pg.evaluate("localStorage.getItem('opcare-resident-server')") == s.base
                await pg.fill("#r-phone input[name=phone]", "+201001112233")
                await pg.click("#r-phone button[type=submit]")
                await pg.wait_for_selector("#r-code:not([hidden])")
                await pg.fill("#r-code input[name=code]", rs.last_code)
                await pg.click("#r-verify")
                await pg.wait_for_selector("#r-pw")
                assert "Villa A-001" in await pg.inner_text("#title")
                # alerts on this phone: the app's FCM token goes to the server
                await pg.click("#r-alerts")
                try:
                    await pg.locator("#toast", has_text="التنبيهات مفعّلة.").wait_for(timeout=10000)
                except Exception:
                    raise AssertionError((await pg.inner_text("#toast"), logs))
                subs = await s.store.run(s.store.push_subscriptions, None)
                assert any(x.get("platform") == "android" and x["endpoint"].startswith("fcm:fcm-token-") for x in subs), subs
                # a notice reaches the app through FCM, in the resident's language
                await s.call("POST", "/api/resident-notices", "t-admin", {"site": "c1", "title": "Water cut on Friday", "title_ar": "انقطاع المياه الجمعة", "text": "9 to 12"})
                for _ in range(50):
                    if fb.sent:
                        break
                    await asyncio.sleep(0.1)
                m = fb.sent[-1]
                assert m["notification"]["title"] == "انقطاع المياه الجمعة" and m["token"].startswith("fcm-token-") and m["data"]["url"].endswith("#notices"), m
                # an app that was removed from the phone: its token is dropped
                await s.store.run(s.store.save_push_subscription, "fcm:gone-" + "y" * 30, f"resident:{(await rs.list())[0]['resident_id']}", {"fcm": "gone-" + "y" * 30, "platform": "ios"})
                await s.call("POST", "/api/resident-notices", "t-admin", {"site": "c1", "title": "Pool closed", "text": "Cleaning"})
                for _ in range(50):
                    if not any(x["endpoint"].startswith("fcm:gone-") for x in await s.store.run(s.store.push_subscriptions, None)):
                        break
                    await asyncio.sleep(0.1)
                else:
                    raise AssertionError("the gone token was kept")
                # a charge paid by card in the in-app browser, then the receipt to the share sheet
                from test_payments import ENV as PENV, Gateways, paymob_tx, post
                from daq_platform import payments as P
                os.environ.update(PENV)
                gw = Gateways()
                try:
                    await s.platform.payments.save_settings("c1", {"paymob": {"enabled": True, "public_key": "egy_pk_test_1", "secret_key_ref": "pm-secret",
                                                                              "hmac_secret_ref": "pm-hmac", "integration_ids": [4097558], "api_base": gw.base}}, "test")
                    st, r = await s.call("POST", "/api/residents/charges", "t-admin", {"site": "c1", "title": "Gate card", "amount": "150", "villas": [villa]})
                    assert st == 201, r
                    await pg.click("a[data-tab=charges]")
                    await pg.click("[data-charge] [data-pay=paymob]")
                    await pg.wait_for_function("window.__opened")
                    assert (await pg.evaluate("window.__opened")).startswith(gw.base + "/unifiedcheckout/?publicKey=egy_pk_test_1")
                    tx = paymob_tx(gw.got[-1]["json"]["special_reference"], 15000)
                    st, r = await asyncio.to_thread(post, s.base + "/api/payments/paymob/callback?hmac=" + P.paymob_hmac(tx, PENV["OPCARE_SECRET_PM_HMAC"]), {"type": "TRANSACTION", "obj": tx})
                    assert r["result"] == "paid", r
                    await pg.click("a[data-tab=home]")
                    await pg.click("a[data-tab=charges]")
                    await pg.click("[data-charge] [data-receipt]")
                    await pg.wait_for_function("window.__shared")
                    f = await pg.evaluate("window.__file")
                    assert f["head"] == "%PDF" and f["path"].startswith("receipt-ch-") and await pg.evaluate("window.__shared") == "file:///cache/" + f["path"]
                finally:
                    gw.close()
                    for k in PENV:
                        os.environ.pop(k, None)
                # change compound (on the villa page): back to the first screen
                await pg.click("a[data-tab=home]")
                await pg.click("#r-change-compound")
                await pg.wait_for_selector("#r-server")
                assert not errors, errors
                await browser.close()
        finally:
            fb.close()
            os.environ.pop("OPCARE_SECRET_FCM_SA", None)
    asyncio.run(run())
