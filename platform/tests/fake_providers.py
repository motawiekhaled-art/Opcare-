"""Stand-ins for the notification providers, for tests: Twilio's Messages API, Meta's WhatsApp Cloud API, the Egyptian
SMS aggregators (CEQUENS, Victory Link, SMS Misr), an HTTP SMS gateway, a webhook receiver (one HTTP server) and a minimal SMTP server. They record what they receive, answer like the
real services, and can be told to fail. Nothing leaves the machine."""
from __future__ import annotations

import email
import email.policy
import json
import socket
import socketserver
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Providers:
    def __init__(self):
        self.received: list[dict] = []          # {"kind": twilio|meta|gateway|webhook|email, "at": s, ...}
        self.fail: dict[str, int] = {}          # kind -> answer HTTP 500 this many more times ("always" with a big number)
        self.lock = threading.Lock()
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.smtp = _SMTPServer(("127.0.0.1", 0), self)
        self.http_port, self.smtp_port = self.http.server_address[1], self.smtp.server_address[1]
        self.base = f"http://127.0.0.1:{self.http_port}"
        for srv in (self.http, self.smtp):
            threading.Thread(target=srv.serve_forever, daemon=True).start()

    def close(self):
        for srv in (self.http, self.smtp):
            srv.shutdown()
            srv.server_close()

    def add(self, item: dict) -> None:
        with self.lock:
            self.received.append({"at": time.time(), **item})

    def of(self, kind: str, to: str | None = None) -> list[dict]:
        with self.lock:
            return [r for r in self.received if r["kind"] == kind and (to is None or r.get("to") == to)]

    def wait(self, kind: str, count: int = 1, to: str | None = None, timeout: float = 60) -> list[dict]:
        end = time.time() + timeout
        while time.time() < end:
            got = self.of(kind, to)
            if len(got) >= count:
                return got
            time.sleep(0.05)
        raise AssertionError(f"{kind}{' to ' + to if to else ''}: {len(self.of(kind, to))} of {count} received in {timeout} s")

    def _failing(self, kind: str) -> bool:
        with self.lock:
            if self.fail.get(kind, 0) > 0:
                self.fail[kind] -= 1
                return True
            return False

    def _handler(self):
        prov = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _answer(self, status, obj):
                data = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                path = urllib.parse.urlsplit(self.path).path
                if path.startswith("/push/"):                            # a browser push service (Web Push, reports 2.4)
                    kind, item = "push", {"kind": "push", "to": path, "raw": raw, "headers": dict(self.headers)}
                    reply = {}
                elif path.startswith("/cequens/"):                       # CEQUENS SMS API
                    kind, j = "cequens", json.loads(raw or b"{}")
                    item = {"kind": kind, "to": j.get("recipients"), "body": j.get("messageText"), "json": j, "auth": self.headers.get("Authorization")}
                    reply = {"replyCode": 0, "replyMessage": "Message sent", "data": {"SentSMSIDs": [{"SMSId": f"cq{len(prov.received)}"}]}}
                elif path.startswith("/victorylink/"):                   # Victory Link SendSMS (form post, numeric answer)
                    kind, form = "victorylink", dict(urllib.parse.parse_qsl(raw.decode()))
                    item = {"kind": kind, "to": form.get("SMSReceiver"), "body": form.get("SMSText"), "form": form}
                    reply = 0 if form.get("Password") == "vl-pass" else -1
                elif path.startswith("/smsmisr/"):                       # SMS Misr (account and message in the query)
                    kind, q = "smsmisr", dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
                    item = {"kind": kind, "to": q.get("mobile"), "body": q.get("message"), "query": q}
                    reply = {"Code": "1901", "SMSID": 7000 + len(prov.received)} if q.get("password") == "misr-pass" else {"Code": "1903", "Message": "Invalid username or password"}
                elif "/Messages.json" in path:
                    kind, form = "twilio", dict(urllib.parse.parse_qsl(raw.decode()))
                    item = {"kind": kind, "to": form.get("To", "").removeprefix("whatsapp:"), "whatsapp": form.get("To", "").startswith("whatsapp:"),
                            "body": form.get("Body"), "form": form, "auth": self.headers.get("Authorization")}
                    reply = {"sid": f"SM{len(prov.received):030d}", "status": "queued"}
                elif path.endswith("/messages"):
                    kind, j = "meta", json.loads(raw or b"{}")
                    params = [p["text"] for c in (j.get("template") or {}).get("components", []) for p in c.get("parameters", [])]
                    item = {"kind": kind, "to": "+" + j.get("to", ""), "json": j, "params": params, "body": (j.get("text") or {}).get("body"),
                            "auth": self.headers.get("Authorization")}
                    reply = {"messaging_product": "whatsapp", "messages": [{"id": f"wamid.{len(prov.received):08d}"}]}
                elif path.startswith("/gateway"):
                    kind, j = "gateway", json.loads(raw or b"{}")
                    item = {"kind": kind, "to": j.get("to"), "body": j.get("text"), "json": j, "headers": dict(self.headers)}
                    reply = {"status": "accepted", "id": f"g{len(prov.received)}"}
                else:
                    kind, item = "webhook", {"kind": "webhook", "json": json.loads(raw or b"{}"), "headers": dict(self.headers), "to": path}
                    reply = {"ok": True}
                if prov._failing(kind):
                    self._answer(500, {"error": "temporarily unavailable"})
                    return
                if kind == "push" and path.endswith("/gone"):
                    self._answer(410, {"error": "subscription expired"})
                    return
                prov.add(item)
                self._answer(201 if kind in ("twilio", "push") else 200, reply)
        return H


class _SMTPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, addr, prov: Providers):
        self.prov = prov
        super().__init__(addr, _SMTPHandler)


class _SMTPHandler(socketserver.StreamRequestHandler):
    """Just enough SMTP for smtplib without TLS: EHLO, AUTH PLAIN/LOGIN (any password), MAIL, RCPT, DATA, QUIT."""
    def handle(self):
        def say(line):
            self.wfile.write((line + "\r\n").encode())
        say("220 fake-smtp ready")
        rcpt, mail_from, user = [], None, None
        while True:
            line = self.rfile.readline()
            if not line:
                return
            cmd = line.decode("utf-8", "replace").strip()
            up = cmd.upper()
            if up.startswith(("EHLO", "HELO")):
                self.wfile.write(b"250-fake-smtp\r\n250-AUTH PLAIN LOGIN\r\n250 OK\r\n")
            elif up.startswith("AUTH"):
                user = "authenticated"
                say("235 OK")
            elif up.startswith("MAIL FROM"):
                if self.server.prov._failing("email"):
                    say("451 try again later")
                    continue
                mail_from = cmd.split(":", 1)[1].strip(" <>")
                say("250 OK")
            elif up.startswith("RCPT TO"):
                rcpt.append(cmd.split(":", 1)[1].strip(" <>"))
                say("250 OK")
            elif up == "DATA":
                say("354 go ahead")
                buf = []
                while True:
                    l = self.rfile.readline()
                    if l in (b".\r\n", b".\n", b""):
                        break
                    buf.append(l[1:] if l.startswith(b"..") else l)
                msg = email.message_from_bytes(b"".join(buf), policy=email.policy.default)
                text = msg.get_body(("plain",))
                htmlpart = msg.get_body(("html",))
                atts = [(a.get_filename(), a.get_content_type(), a.get_payload(decode=True)) for a in msg.iter_attachments()]
                for r in rcpt:
                    self.server.prov.add({"kind": "email", "to": r, "from": mail_from, "subject": msg["Subject"], "body": text.get_content() if text else "",
                                          "html": htmlpart.get_content() if htmlpart else None, "auth": user, "attachments": atts})
                rcpt = []
                say("250 OK queued")
            elif up == "QUIT":
                say("221 bye")
                return
            elif up in ("RSET", "NOOP"):
                say("250 OK")
            else:
                say("502 not implemented")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
