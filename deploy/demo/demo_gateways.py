"""Demo payment gateways for the public demo compound: they answer like Paymob's intention API and Fawry's charge API,
show a payment page that says plainly that no money moves, and send the platform the same signed callbacks the real
gateways send (Paymob's HMAC-SHA512, Fawry's SHA-256 signature). A Fawry reference is "paid at an outlet" by itself
after a few minutes. Standard library only; runs beside the platform in the demo container.
"""
from __future__ import annotations

import html
import json
import secrets
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def _post(url: str, body: dict) -> None:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=15).read()
    except Exception as e:                      # noqa: BLE001  (the demo carries on; the charge simply stays due)
        print(f"demo gateway: callback to {url} failed: {e}", flush=True)


class DemoGateways:
    def __init__(self, platform_url: str, hmac_secret: str, fawry_key: str, port: int = 0, fawry_after_s: float = 180):
        self.platform_url, self.hmac_secret, self.fawry_key, self.fawry_after_s = platform_url.rstrip("/"), hmac_secret, fawry_key, fawry_after_s
        self.intentions: dict[str, dict] = {}
        self.charges: list[dict] = []
        gw = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, st: int, body: bytes, ctype: str, extra: dict | None = None):
                self.send_response(st)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                u = urllib.parse.urlsplit(self.path)
                if u.path.rstrip("/").endswith("/unifiedcheckout"):
                    q = dict(urllib.parse.parse_qsl(u.query))
                    it = gw.intentions.get(q.get("clientSecret", ""))
                    if not it:
                        return self._send(404, b"Unknown or used payment", "text/plain; charset=utf-8")
                    return self._send(200, gw.page(it, q["clientSecret"]).encode(), "text/html; charset=utf-8")
                self._send(404, b"", "text/plain")

            def do_POST(self):
                u = urllib.parse.urlsplit(self.path)
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if u.path.endswith("/v1/intention/"):
                    body = json.loads(raw or b"{}")
                    cs = f"demo_csk_{secrets.token_hex(12)}"
                    gw.intentions[cs] = {**body, "id": f"pi_demo_{secrets.token_hex(4)}", "at": time.time()}
                    return self._send(201, json.dumps({"id": gw.intentions[cs]["id"], "client_secret": cs, "status": "intended"}).encode(), "application/json")
                if u.path.endswith("/payments/charge"):
                    body = json.loads(raw or b"{}")
                    ref = f"{secrets.randbelow(900000000) + 100000000}"
                    gw.charges.append({**body, "ref": ref})
                    threading.Timer(gw.fawry_after_s, gw.fawry_paid, args=(body, ref)).start()
                    return self._send(200, json.dumps({"type": "ChargeResponse", "referenceNumber": ref, "merchantRefNumber": body.get("merchantRefNum"),
                                                       "statusCode": 200, "statusDescription": "Operation done successfully"}).encode(), "application/json")
                if u.path.rstrip("/").endswith("/unifiedcheckout/pay"):
                    form = dict(urllib.parse.parse_qsl(raw.decode()))
                    it = gw.intentions.pop(form.get("cs", ""), None)
                    if not it:
                        return self._send(404, b"Unknown or used payment", "text/plain; charset=utf-8")
                    gw.paymob_result(it, form.get("result") == "pay")
                    back = it.get("redirection_url") or "/resident/#charges"
                    return self._send(303, b"", "text/plain", {"Location": back})
                self._send(404, b"", "text/plain")
        self.srv = ThreadingHTTPServer(("127.0.0.1" if port == 0 else "0.0.0.0", port), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.srv.shutdown()

    def page(self, it: dict, cs: str) -> str:
        amount = f"{it['amount'] / 100:,.2f}"
        what = html.escape(((it.get("items") or [{}])[0]).get("name") or "")
        return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Demo payment</title><style>body{{font-family:system-ui,sans-serif;max-width:420px;margin:0 auto;padding:24px;color:#1a202c}}
.box{{border:2px dashed #0A6FC2;border-radius:10px;padding:18px;margin:16px 0}}h1{{color:#0B1F4D;font-size:22px}}.amt{{font-size:30px;font-weight:700}}
button{{font-size:17px;padding:12px 18px;border-radius:8px;border:0;margin:6px 6px 0 0}}.pay{{background:#0B1F4D;color:#fff}}.no{{background:#e2e8f0}}
.warn{{background:#fff4e5;padding:10px;border-radius:8px}}</style></head><body>
<h1>Demo payment page · صفحة دفع تجريبية</h1>
<p class="warn">This is the Opcare demo compound: <b>no money moves and no card is asked for</b>. On a real compound this is Paymob's own page.<br>
هذا مجمع أوبكير التجريبي: <b>لا تنتقل أي أموال ولا تُطلب بطاقة</b>. في المجمع الحقيقي هذه صفحة Paymob نفسها.</p>
<div class="box"><div>{what}</div><div class="amt">{amount} EGP</div></div>
<form method="post" action="pay"><input type="hidden" name="cs" value="{html.escape(cs)}">
<button class="pay" name="result" value="pay">Pay (demo) · ادفع (تجريبي)</button><button class="no" name="result" value="decline">Decline · رفض</button></form>
</body></html>"""

    def paymob_result(self, it: dict, ok: bool) -> None:
        import hashlib
        import hmac
        data = "".join(_flat(tx := {
            "id": int(time.time() * 1000) % 10**9, "pending": False, "amount_cents": it["amount"], "success": ok, "is_auth": False, "is_capture": False,
            "is_standalone_payment": True, "is_voided": False, "is_refunded": False, "is_3d_secure": True, "integration_id": (it.get("payment_methods") or [0])[0],
            "has_parent_transaction": False, "order": {"id": int(time.time()) % 10**8, "merchant_order_id": it["special_reference"]},
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "currency": it.get("currency", "EGP"),
            "source_data": {"pan": "0000", "type": "card", "sub_type": "Demo"}, "error_occured": False, "owner": 1}, f) for f in FIELDS)
        sig = hmac.new(self.hmac_secret.encode(), data.encode(), hashlib.sha512).hexdigest()
        _post(f"{self.platform_url}/api/payments/paymob/callback?hmac={sig}", {"type": "TRANSACTION", "obj": tx})

    def fawry_paid(self, body: dict, ref: str) -> None:
        import hashlib
        n = {"fawryRefNumber": ref, "merchantRefNumber": body["merchantRefNum"], "paymentAmount": float(body["amount"]), "orderAmount": float(body["amount"]),
             "orderStatus": "PAID", "paymentMethod": "PAYATFAWRY", "paymentRefrenceNumber": f"demo{ref[-5:]}"}
        s = "".join([n["fawryRefNumber"], n["merchantRefNumber"], f"{n['paymentAmount']:.2f}", f"{n['orderAmount']:.2f}", n["orderStatus"], n["paymentMethod"],
                     n["paymentRefrenceNumber"], self.fawry_key])
        _post(f"{self.platform_url}/api/payments/fawry/callback", {**n, "messageSignature": hashlib.sha256(s.encode()).hexdigest()})


FIELDS = ("amount_cents", "created_at", "currency", "error_occured", "has_parent_transaction", "id", "integration_id", "is_3d_secure",
          "is_auth", "is_capture", "is_refunded", "is_standalone_payment", "is_voided", "order.id", "owner", "pending",
          "source_data.pan", "source_data.sub_type", "source_data.type", "success")


def _flat(obj: dict, path: str) -> str:
    v = obj
    for k in path.split("."):
        v = v.get(k) if isinstance(v, dict) else None
    return ("true" if v else "false") if isinstance(v, bool) else ("" if v is None else str(v))
