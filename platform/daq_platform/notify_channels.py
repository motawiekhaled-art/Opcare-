"""Delivery channels for notifications (roadmap 2.2): e-mail (SMTP), SMS (Twilio; the Egyptian aggregators CEQUENS,
Victory Link and SMS Misr; or any other HTTP SMS gateway), WhatsApp (Meta WhatsApp Cloud API, or Twilio) and a webhook (Teams, Slack, a
ticketing system ...). Python standard library only: smtplib and urllib, run in a thread by the caller.

Every sender has send(msg) -> provider reference, and raises SendError with a readable reason. Passwords and tokens are
never in the configuration: it names a secret (`*_ref`), read when sending.

msg = {"to": address, "subject": str, "text": str, "html": str | None, "params": [str, ...] (WhatsApp template), "payload": dict (webhook),
       "attachments": [(file name, bytes, mime type)] (e-mail, reports), "template_key": the channel setting naming the template
       (WhatsApp; default "template", reports use "report_template")}
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import smtplib
import re
import socket
import ssl
import uuid
import urllib.error
import urllib.parse
import urllib.request
from .security import web_url
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

TIMEOUT_S = 15
CHANNELS = ("whatsapp", "sms", "email", "webhook", "push")
PROVIDERS = {"email": ("smtp",), "sms": ("twilio", "cequens", "victorylink", "smsmisr", "http"), "whatsapp": ("meta", "twilio"), "webhook": ("webhook",), "push": ("webpush",)}


class SendError(Exception):
    pass


def _http(method: str, url: str, data: bytes | None = None, headers: dict | None = None) -> tuple[int, bytes]:
    req = urllib.request.Request(web_url(url), data=data, method=method, headers={"User-Agent": "Opcare-DAQ/notify", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        body = e.read()[:400].decode("utf-8", "replace")
        raise SendError(f"HTTP {e.code} from {urllib.parse.urlsplit(url).netloc}: {body}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise SendError(f"cannot reach {urllib.parse.urlsplit(url).netloc}: {getattr(e, 'reason', e)}") from None


class Sender:
    def __init__(self, cfg: dict, secret, public_url: str | None = None):
        self.cfg, self._secret, self.public_url = cfg, secret, (public_url or "").rstrip("/") or None

    def secret(self, key: str) -> str:
        name = self.cfg.get(key)
        value = self._secret(name) if name else None
        if not value:
            raise SendError(f"secret '{name}' ({key}) is not stored" if name else f"{key} is not set")
        return value


class SmtpSender(Sender):
    def send(self, msg: dict) -> str:
        c = self.cfg
        m = EmailMessage()
        m["Subject"] = msg["subject"]
        m["From"] = formataddr((c.get("sender_name") or "Opcare alarms", c["sender"]))
        m["To"] = msg["to"]
        m["Message-ID"] = mid = make_msgid(domain=c["sender"].split("@")[-1])
        m.set_content(msg["text"])
        if msg.get("html"):
            m.add_alternative(msg["html"], subtype="html")
        for name, data, mime in msg.get("attachments") or []:
            main, _, sub = mime.partition("/")
            m.add_attachment(data, maintype=main, subtype=sub or "octet-stream", filename=name)
        security, port = c.get("security", "starttls"), int(c.get("port") or {"ssl": 465, "starttls": 587}.get(c.get("security", "starttls"), 25))
        ctx = ssl.create_default_context()
        helo = c.get("helo_name") or socket.gethostname() or "opcare"    # not getfqdn(): a slow DNS lookup must not delay alarms
        try:
            smtp = smtplib.SMTP_SSL(c["host"], port, local_hostname=helo, timeout=TIMEOUT_S, context=ctx) if security == "ssl" \
                else smtplib.SMTP(c["host"], port, local_hostname=helo, timeout=TIMEOUT_S)
            with smtp:
                if security == "starttls":
                    smtp.starttls(context=ctx)
                if c.get("username"):
                    smtp.login(c["username"], self.secret("password_ref"))
                smtp.send_message(m)
        except smtplib.SMTPAuthenticationError:
            raise SendError("the mail server refused the user name or password") from None
        except smtplib.SMTPRecipientsRefused:
            raise SendError(f"the mail server refused the address {msg['to']}") from None
        except (smtplib.SMTPException, OSError) as e:
            raise SendError(f"mail server {c['host']}:{port}: {e}") from None
        return mid


class TwilioSender(Sender):
    """SMS or WhatsApp through Twilio's Messages API."""
    def __init__(self, cfg, secret, public_url=None, whatsapp=False):
        super().__init__(cfg, secret, public_url)
        self.whatsapp = whatsapp

    def send(self, msg: dict) -> str:
        c = self.cfg
        to, sender = msg["to"], c["sender"]
        if self.whatsapp:
            to, sender = f"whatsapp:{to}", sender if sender.startswith(("whatsapp:", "MG")) else f"whatsapp:{sender}"
        form = {"To": to, "Body": msg["text"]}
        form["MessagingServiceSid" if sender.startswith("MG") else "From"] = sender
        if self.whatsapp and c.get("content_sid"):             # an approved template (business-initiated messages)
            form.pop("Body")
            form["ContentSid"] = c["content_sid"]
            form["ContentVariables"] = json.dumps({str(i + 1): p for i, p in enumerate(msg.get("params") or [])})
        if self.public_url:
            form["StatusCallback"] = f"{self.public_url}/api/notify/inbound/twilio"
        auth = base64.b64encode(f"{c['account_sid']}:{self.secret('auth_token_ref')}".encode()).decode()
        base = (c.get("api_base") or "https://api.twilio.com").rstrip("/")
        _, body = _http("POST", f"{base}/2010-04-01/Accounts/{c['account_sid']}/Messages.json", urllib.parse.urlencode(form).encode(),
                        {"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"})
        try:
            return json.loads(body)["sid"]
        except (ValueError, KeyError):
            raise SendError("Twilio answered without a message id") from None


class HttpSmsSender(Sender):
    """Any HTTP SMS gateway: url, method, JSON or form body with {to}, {to_digits} and {text} placeholders, headers (a value
    may be {secret} for the token named by token_ref). Covers operator and aggregator APIs without code per provider."""
    def send(self, msg: dict) -> str:
        c = self.cfg
        token = self.secret("token_ref") if c.get("token_ref") else ""
        subst = {"to": msg["to"], "to_digits": msg["to"].lstrip("+"), "text": msg["text"], "secret": token}

        def fill(v):
            if isinstance(v, str):
                for k, val in subst.items():
                    v = v.replace("{" + k + "}", val)
                return v
            if isinstance(v, dict):
                return {k: fill(x) for k, x in v.items()}
            if isinstance(v, list):
                return [fill(x) for x in v]
            return v
        body = fill(c.get("body") or {"to": "{to}", "text": "{text}"})
        headers = {k: fill(v) for k, v in (c.get("headers") or {}).items()}
        method, url = c.get("method", "POST"), fill(c["url"])
        data = None
        if method == "GET":
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(body)
        elif c.get("content_type", "json") == "form":
            data, headers["Content-Type"] = urllib.parse.urlencode(body).encode(), "application/x-www-form-urlencoded"
        else:
            data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
        status, resp = _http(method, url, data, headers)
        text = resp[:2000].decode("utf-8", "replace")
        if c.get("success_contains") and c["success_contains"] not in text:
            raise SendError(f"gateway did not confirm: {text[:200]}")
        try:
            j = json.loads(text)
            ref = j.get(c.get("ref_field", "id")) if isinstance(j, dict) else None
        except ValueError:
            ref = None
        return str(ref) if ref else f"http-{status}"


# ------------------------------------------------------------------ Egyptian SMS aggregators
# Each needs a sender name registered with the aggregator (and through it with the operators / NTRA) before messages
# are delivered. Arabic text goes as Unicode (70 characters a part instead of 160).
def _plain(text: str) -> bool:
    return all(ord(ch) < 128 for ch in text)


def _eg_number(to: str, fmt: str) -> str:
    """+201001234567 -> 201001234567 (international) or 01001234567 (local, Egyptian numbers only)."""
    digits = re.sub(r"\D", "", to)
    if fmt == "local" and digits.startswith("20"):
        return "0" + digits[2:]
    return digits


def _find_ref(obj, depth: int = 0):
    """The first message id in a JSON answer whose exact shape the provider does not fix."""
    if depth > 4:
        return None
    if isinstance(obj, dict):
        for k, v in obj.items():
            if re.fullmatch(r"(?i)(message_?id|msg_?id|sms_?id|id|sentsmsids?)", k) and isinstance(v, (str, int)) and str(v):
                return str(v)
        for v in obj.values():
            r = _find_ref(v, depth + 1)
            if r:
                return r
    if isinstance(obj, list):
        for v in obj:
            r = _find_ref(v, depth + 1)
            if r:
                return r
    return None


class CequensSender(Sender):
    """CEQUENS SMS API: POST /sms/v1/messages with the API token (Communication Platform > Developers) as Bearer."""
    def send(self, msg: dict) -> str:
        c = self.cfg
        text = msg["text"]
        body = {"senderName": c["sender"], "messageType": "text" if _plain(text) else "unicode",
                "recipients": _eg_number(msg["to"], c.get("number_format", "international")), "messageText": text}
        if self.public_url and c.get("dlr_key_ref"):
            body["dlrUrl"] = dlr_url(self.public_url, self.secret("dlr_key_ref"))
        base = (c.get("api_base") or "https://apis.cequens.com").rstrip("/")
        status, resp = _http("POST", f"{base}/sms/v1/messages", json.dumps(body).encode(),
                             {"Authorization": f"Bearer {self.secret('token_ref')}", "Content-Type": "application/json", "Accept": "application/json"})
        try:
            ref = _find_ref(json.loads(resp))
        except ValueError:
            ref = None
        return ref or f"cequens-{status}"


VICTORYLINK_CODES = {"-1": "user is not subscribed", "-5": "out of credit", "-11": "invalid language", "-12": "empty message",
                     "-13": "sender name not accepted (empty or longer than 12 characters)", "-25": "sending rate too high", "-100": "other error"}


class VictoryLinkSender(Sender):
    """Victory Link bulk SMS (SMSSender/SendSMS, form post). The answer is a number: 0 sent, -10 already queued."""
    URL = "https://smsvas.vlserv.com/VLSMSPlatformResellerAPI/NewSendingAPI/api/SMSSender/SendSMS"

    def send(self, msg: dict) -> str:
        c = self.cfg
        text, sms_id = msg["text"], str(uuid.uuid4())
        form = {"UserName": c["username"], "Password": self.secret("password_ref"), "SMSText": text, "SMSLang": "e" if _plain(text) else "a",
                "SMSSender": c["sender"], "SMSReceiver": _eg_number(msg["to"], c.get("number_format", "local")), "SMSID": sms_id}
        url = c.get("api_base") or self.URL
        _, resp = _http("POST", url, urllib.parse.urlencode(form).encode(), {"Content-Type": "application/x-www-form-urlencoded"})
        text = resp[:400].decode("utf-8", "replace")
        m = re.search(r"-?\d+", text)
        code = m.group(0) if m else None
        if code in ("0", "-10"):
            return sms_id
        raise SendError(f"Victory Link refused the message: {VICTORYLINK_CODES.get(code, text[:120] or 'no answer')}" + (f" (code {code})" if code else ""))


class SmsMisrSender(Sender):
    """SMS Misr (POST /api/SMS/ with the account in the query, as its API expects). Answer code 1901 means sent.
    sender is the sender token SMS Misr shows for the approved sender name; environment 1 sends for real, 2 is SMS
    Misr's test mode (nothing delivered)."""
    def send(self, msg: dict) -> str:
        c = self.cfg
        text = msg["text"]
        q = {"environment": str(c.get("environment", 1)), "username": c["username"], "password": self.secret("password_ref"), "sender": c["sender"],
             "mobile": _eg_number(msg["to"], c.get("number_format", "international")), "language": "1" if _plain(text) else "2", "message": text}
        base = (c.get("api_base") or "https://smsmisr.com").rstrip("/")
        _, resp = _http("POST", f"{base}/api/SMS/?" + urllib.parse.urlencode(q), b"", {"Accept": "application/json"})
        try:
            j = {k.lower(): v for k, v in json.loads(resp).items()}
        except (ValueError, AttributeError):
            raise SendError(f"SMS Misr answered: {resp[:120].decode('utf-8', 'replace')}") from None
        if str(j.get("code")) != "1901":
            raise SendError(f"SMS Misr refused the message: code {j.get('code')}" + (f" {j['message']}" if j.get("message") else ""))
        return str(j.get("smsid") or "smsmisr-1901")


# ------------------------------------------------------------------ delivery receipts from the Egyptian aggregators
# CEQUENS takes the receipt address with each message (dlrUrl); Victory Link and SMS Misr have it set on the account.
# These receipts are not signed, so the address carries a long random key (a stored secret) that the platform checks.
# Field names differ between providers and account types, so the common ones are all accepted.
DLR_ID_KEYS = ("messageid", "message_id", "msgid", "smsid", "sms_id", "smsguid", "id")
DLR_STATUS_KEYS = ("status", "dlrstatus", "dlr_status", "deliverystatus", "delivery_status", "state", "stat")
DLR_ERROR_KEYS = ("error", "errorcode", "error_code", "errormessage", "reason", "description", "err")
DLR_DELIVERED = {"delivered", "delivrd", "success", "successful", "delivered to handset"}
DLR_FAILED = {"failed", "failure", "undelivered", "undeliv", "undeliverable", "rejected", "rejectd", "expired", "expird", "deleted"}
# numeric codes mean different things at each provider, so they are not guessed


def dlr_url(public_url: str, key: str) -> str:
    return f"{public_url.rstrip('/')}/api/notify/inbound/sms-dlr/{urllib.parse.quote(key, safe='')}"


def dlr_fields(data: dict) -> tuple[str | None, str | None, str | None]:
    """(message reference, delivered | undelivered | None, error text) from one receipt, whatever the provider calls them."""
    flat = {}

    def walk(d, depth=0):
        if isinstance(d, dict) and depth < 4:
            for k, v in d.items():
                if isinstance(v, (dict, list)):
                    walk(v, depth + 1)
                elif v is not None:
                    flat.setdefault(str(k).lower(), str(v))
        elif isinstance(d, list) and depth < 4:
            for x in d[:1]:
                walk(x, depth + 1)
    walk(data)
    ref = next((flat[k] for k in DLR_ID_KEYS if flat.get(k)), None)
    raw = next((flat[k] for k in DLR_STATUS_KEYS if flat.get(k)), "").strip().lower()
    status = "delivered" if raw in DLR_DELIVERED else "undelivered" if raw in DLR_FAILED or raw.startswith(("fail", "undeliv", "reject", "expir")) else None
    error = next((flat[k] for k in DLR_ERROR_KEYS if flat.get(k) and flat[k] not in ("0", "000")), None) if status == "undelivered" else None
    return ref, status, error


SMS_SENDERS = {"twilio": TwilioSender, "cequens": CequensSender, "victorylink": VictoryLinkSender, "smsmisr": SmsMisrSender, "http": HttpSmsSender}


class MetaWhatsAppSender(Sender):
    """WhatsApp Cloud API. Business-initiated messages need an approved template; its body takes 4 parameters:
    {{1}} priority, {{2}} alarm, {{3}} time, {{4}} acknowledge link. Without a template, plain text (only delivered inside
    the 24-hour window after the person last wrote to the number)."""
    def send(self, msg: dict) -> str:
        c = self.cfg
        to = msg["to"].lstrip("+")
        template = c.get(msg.get("template_key") or "template")
        if template:
            params = [{"type": "text", "text": (p or "-")[:1000]} for p in (msg.get("params") or [])]
            payload = {"messaging_product": "whatsapp", "to": to, "type": "template",
                       "template": {"name": template, "language": {"code": msg.get("language") or c.get("language") or "en"},
                                    "components": [{"type": "body", "parameters": params}]}}
        else:
            payload = {"messaging_product": "whatsapp", "to": to, "type": "text", "text": {"body": msg["text"][:4096], "preview_url": False}}
        base = (c.get("api_base") or "https://graph.facebook.com/v21.0").rstrip("/")
        _, body = _http("POST", f"{base}/{c['phone_number_id']}/messages", json.dumps(payload).encode(),
                        {"Authorization": f"Bearer {self.secret('access_token_ref')}", "Content-Type": "application/json"})
        try:
            return json.loads(body)["messages"][0]["id"]
        except (ValueError, KeyError, IndexError):
            raise SendError("WhatsApp answered without a message id") from None


class WebhookSender(Sender):
    def send(self, msg: dict) -> str:
        c = self.cfg
        data = json.dumps(msg.get("payload") or {"text": msg["text"]}).encode()
        headers = {"Content-Type": "application/json"}
        if c.get("secret_ref"):
            headers["X-Opcare-Signature"] = "sha256=" + hmac.new(self.secret("secret_ref").encode(), data, hashlib.sha256).hexdigest()
        status, _ = _http("POST", c["url"], data, headers)
        return f"webhook-{status}"


def make_sender(channel: str, cfg: dict, secret, public_url: str | None) -> Sender:
    p = cfg.get("provider")
    if channel == "email":
        return SmtpSender(cfg, secret, public_url)
    if channel == "sms":
        return SMS_SENDERS.get(p, HttpSmsSender)(cfg, secret, public_url)
    if channel == "whatsapp":
        return TwilioSender(cfg, secret, public_url, whatsapp=True) if p == "twilio" else MetaWhatsAppSender(cfg, secret, public_url)
    return WebhookSender(cfg, secret, public_url)


# ------------------------------------------------------------------ incoming: replies and delivery receipts
def twilio_signature_ok(url: str, params: dict, signature: str, auth_token: str) -> bool:
    """X-Twilio-Signature: base64 HMAC-SHA1 of the full URL followed by every POST parameter, sorted, name then value."""
    data = url + "".join(k + params[k] for k in sorted(params))
    expected = base64.b64encode(hmac.new(auth_token.encode(), data.encode(), hashlib.sha1).digest()).decode()
    return hmac.compare_digest(expected, signature or "")


def meta_signature_ok(raw: bytes, signature: str, app_secret: str) -> bool:
    expected = "sha256=" + hmac.new(app_secret.encode(), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature or "")
