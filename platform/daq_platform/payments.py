"""Residents' fees (after 9.2): the owners' association issues charges to villas (service charge, a water bill, a
gate card …); residents pay in the residents' app through an Egyptian gateway, and the charge is marked paid only when
the gateway's signed callback says so.

- Paymob (Unified Checkout): the platform creates a payment intention (POST /v1/intention/, Authorization: Token <secret
  key>) and sends the resident to Paymob's hosted page. Card numbers never reach the platform. The transaction
  callback carries ?hmac=, an HMAC-SHA512 (the account's HMAC secret) over 20 fields of the transaction in a fixed order.
- Fawry (Pay at Fawry): the platform asks Fawry for a reference number (POST …/payments/charge, signed with SHA-256 of
  merchantCode + merchantRefNum + customerProfileId + paymentMethod + amount + secure key); the resident pays it at
  any Fawry outlet, in a bank app or a wallet. Fawry's server notification (v2) carries messageSignature, SHA-256 of
  fawryRefNumber + merchantRefNumber + paymentAmount + orderAmount + orderStatus + paymentMethod + paymentRefrenceNumber
  + secure key.

Test mode only unless the server allows live payments (OPCARE_PAYMENTS_LIVE=1 in its environment, a server decision
like the update channel): Paymob then needs a test secret key (…_test_…), Fawry its staging server.

Amounts are kept in piastres (1/100 EGP). A callback whose amount or currency differs from the charge is recorded and
does not mark it paid. Refunds are done in the gateway's dashboard and recorded here by hand.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime

from .security import web_url
from .services import ApiError

log = logging.getLogger("opcare.payments")
GATEWAYS = ("paymob", "fawry")
PAYMOB_BASE = "https://accept.paymob.com"
FAWRY_BASE = {"staging": "https://atfawry.fawrystaging.com", "production": "https://www.atfawry.com"}
PAYMOB_HMAC_FIELDS = ("amount_cents", "created_at", "currency", "error_occured", "has_parent_transaction", "id", "integration_id", "is_3d_secure",
                      "is_auth", "is_capture", "is_refunded", "is_standalone_payment", "is_voided", "order.id", "owner", "pending",
                      "source_data.pan", "source_data.sub_type", "source_data.type", "success")
MAX_EGP = 1_000_000
TIMEOUT_S = 20
STATES = ("due", "paid", "cancelled")


class GatewayError(Exception):
    pass


def live_allowed() -> bool:
    return os.environ.get("OPCARE_PAYMENTS_LIVE") == "1"


def piastres(v) -> int:
    """'1500', 1500.5 or '1,500.50' EGP -> piastres; refuses nonsense and more than MAX_EGP."""
    s = str(v if v is not None else "").replace(",", "").strip()
    if not re.fullmatch(r"\d{1,7}(\.\d{1,2})?", s):
        raise ApiError(400, "BAD_REQUEST", "amount: EGP, e.g. 1500 or 1500.50")
    pt = int(round(float(s) * 100))
    if not 0 < pt <= MAX_EGP * 100:
        raise ApiError(400, "BAD_REQUEST", f"amount: more than 0 and at most {MAX_EGP:,} EGP")
    return pt


def egp(pt: int) -> str:
    return f"{pt / 100:.2f}"


def _http(method: str, url: str, body: dict, headers: dict) -> dict:
    req = urllib.request.Request(web_url(url), data=json.dumps(body).encode(), method=method,
                                 headers={"User-Agent": "Opcare-DAQ/payments", "Content-Type": "application/json", "Accept": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise GatewayError(f"HTTP {e.code} from {urllib.parse.urlsplit(url).netloc}: {e.read()[:300].decode('utf-8', 'replace')}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise GatewayError(f"cannot reach {urllib.parse.urlsplit(url).netloc}: {getattr(e, 'reason', e)}") from None
    except ValueError:
        raise GatewayError(f"{urllib.parse.urlsplit(url).netloc} did not answer in JSON") from None


# ------------------------------------------------------------------ signatures
def _flat(obj: dict, path: str):
    v = obj
    for k in path.split("."):
        v = v.get(k) if isinstance(v, dict) else None
    if isinstance(v, bool):
        return "true" if v else "false"
    return "" if v is None else str(v)


def paymob_hmac_string(obj: dict) -> str:
    return "".join(_flat(obj, f) for f in PAYMOB_HMAC_FIELDS)


def paymob_hmac(obj: dict, secret: str) -> str:
    """HMAC-SHA512 (hex) of the transaction's 20 fields in Paymob's order, booleans as true/false."""
    return hmac.new(secret.encode(), paymob_hmac_string(obj).encode(), hashlib.sha512).hexdigest()


def _amt(v) -> str:
    try:
        return f"{float(v):.2f}"
    except (TypeError, ValueError):
        return ""


def fawry_charge_signature(merchant_code: str, ref: str, profile: str, method: str, amount_pt: int, key: str) -> str:
    return hashlib.sha256(f"{merchant_code}{ref}{profile}{method}{egp(amount_pt)}{key}".encode()).hexdigest()


def fawry_notification_signature(n: dict, key: str) -> str:
    s = "".join([str(n.get("fawryRefNumber") or ""), str(n.get("merchantRefNumber") or ""), _amt(n.get("paymentAmount")), _amt(n.get("orderAmount")),
                 str(n.get("orderStatus") or ""), str(n.get("paymentMethod") or ""), str(n.get("paymentRefrenceNumber") or ""), key])
    return hashlib.sha256(s.encode()).hexdigest()


# ------------------------------------------------------------------ the service
class Payments:
    def __init__(self, store, platform, clock=lambda: int(time.time() * 1000)):
        self.store, self.p, self.clock = store, platform, clock

    # -- the association's settings, one per compound (site)
    async def settings(self, site: str) -> dict:
        doc = await self.store.run(self.store.get_record, "payment_settings", site) or {}
        return {"site": site, "paymob": doc.get("paymob") or {"enabled": False}, "fawry": doc.get("fawry") or {"enabled": False},
                "live_allowed": live_allowed(), "callbacks": self.callback_urls()}

    def callback_urls(self) -> dict:
        base = (self.p.notify.public_url or "").rstrip("/") or "<public address>"
        return {"paymob": f"{base}/api/payments/paymob/callback", "fawry": f"{base}/api/payments/fawry/callback"}

    async def save_settings(self, site: str, body: dict, user: str) -> dict:
        body = body if isinstance(body, dict) else {}
        out = {}
        for gw, need in (("paymob", ("public_key", "secret_key_ref", "hmac_secret_ref", "integration_ids")), ("fawry", ("merchant_code", "secure_key_ref"))):
            g = body.get(gw) or {}
            if not isinstance(g, dict):
                raise ApiError(400, "BAD_REQUEST", f"{gw}: an object")
            for k, v in g.items():
                if re.search(r"(password|secret|key|token)$", k) and not k.endswith("_ref") and k != "public_key" and v:
                    raise ApiError(400, "BAD_REQUEST", f"{gw}.{k}: store it as a secret and give its name in {k}_ref")
                if k.endswith("_ref") and v and not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", str(v)):
                    raise ApiError(400, "BAD_REQUEST", f"{gw}.{k}: the name of a stored secret")
            enabled = g.get("enabled") is True
            if enabled:
                missing = [k for k in need if not g.get(k)]
                if missing:
                    raise ApiError(400, "BAD_REQUEST", f"{gw}.{missing[0]}: required to turn {gw} on")
            clean = {"enabled": enabled}
            if gw == "paymob":
                ids = g.get("integration_ids") or []
                ids = [x for x in (ids if isinstance(ids, list) else str(ids).split(",")) if str(x).strip()]
                if any(not str(x).strip().isdigit() for x in ids):
                    raise ApiError(400, "BAD_REQUEST", "paymob.integration_ids: the integration ids (numbers) of card and wallet")
                clean |= {"public_key": str(g.get("public_key") or "")[:200], "secret_key_ref": g.get("secret_key_ref"), "hmac_secret_ref": g.get("hmac_secret_ref"),
                          "integration_ids": [int(str(x).strip()) for x in ids]}
            else:
                env = g.get("environment") or "staging"
                if env not in FAWRY_BASE:
                    raise ApiError(400, "BAD_REQUEST", "fawry.environment: staging or production")
                if env == "production" and not live_allowed():
                    raise ApiError(400, "BAD_REQUEST", "fawry.environment: live payments are not allowed on this server (OPCARE_PAYMENTS_LIVE)")
                hours = int(g.get("expiry_hours") or 72)
                if not 1 <= hours <= 24 * 30:
                    raise ApiError(400, "BAD_REQUEST", "fawry.expiry_hours: 1 to 720")
                clean |= {"merchant_code": str(g.get("merchant_code") or "")[:100], "secure_key_ref": g.get("secure_key_ref"), "environment": env, "expiry_hours": hours}
            for k in ("api_base", "checkout_base"):         # checkout_base: where residents' browsers open the payment page, if not api_base
                if g.get(k):
                    if not re.match(r"https?://", str(g[k])):
                        raise ApiError(400, "BAD_REQUEST", f"{gw}.{k}: an http:// or https:// address")
                    clean[k] = str(g[k]).rstrip("/")
            out[gw] = clean
        await self.store.run(self.store.save_record, "payment_settings", site, site, out)
        await self.store.run(self.store.audit, user, "payments.settings", site, ", ".join(g for g in GATEWAYS if out[g]["enabled"]) or "off")
        return await self.settings(site)

    # -- charges
    async def charges(self, site: str | None = None, villa: str | None = None) -> list[dict]:
        rows = await self.store.run(self.store.list_records, "resident_charge", villa, 50_000)
        if site:
            rows = [c for c in rows if c["site"] == site]
        return sorted(rows, key=lambda c: (c["state"] != "due", c.get("due") or "", -c["created"]))

    async def issue(self, body: dict, user: str, villas_of_site) -> dict:
        """One charge per villa: villas is a list of villa ids or "all" (every villa of the site)."""
        body = body if isinstance(body, dict) else {}
        site = str(body.get("site") or "").strip()
        title = str(body.get("title") or "").strip()[:120]
        if not site or len(title) < 2:
            raise ApiError(400, "BAD_REQUEST", "site and title: required")
        amount = piastres(body.get("amount"))
        try:
            due = date.fromisoformat(str(body.get("due"))).isoformat() if body.get("due") else None
        except ValueError as e:
            raise ApiError(400, "BAD_REQUEST", "due: YYYY-MM-DD") from e
        known = await villas_of_site(site)
        want = body.get("villas")
        villas = sorted(known) if want == "all" else [str(v) for v in (want or [])]
        bad = [v for v in villas if v not in known]
        if not villas or bad:
            raise ApiError(400, "BAD_REQUEST", f"villas: \"all\" or villa ids of site {site}" + (f"; not in it: {', '.join(bad[:5])}" if bad else ""))
        if len(villas) > 5000:
            raise ApiError(400, "BAD_REQUEST", "villas: at most 5,000 at once")
        batch = f"b-{secrets.token_hex(4)}"
        made = []
        for v in villas:
            made.append(await self.add_charge(site=site, villa=v, villa_name=known[v], title=title, title_ar=str(body.get("title_ar") or "").strip()[:120] or None,
                                              amount_pt=amount, due=due, user=user, extra={"batch": batch}))
        await self.store.run(self.store.audit, user, "payments.issue", site, f"{title}: {len(made)} villas × {egp(amount)} EGP ({batch})")
        return {"batch": batch, "issued": len(made), "amount": egp(amount), "charges": [c["charge_id"] for c in made]}

    async def add_charge(self, *, site: str, villa: str, villa_name: str | None, title: str, title_ar: str | None, amount_pt: int, due: str | None,
                         user: str, extra: dict | None = None, notify: bool = True) -> dict:
        """One charge on one villa (issued by hand, by a utility bill run or by a recurring charge)."""
        cid = f"ch-{datetime.now().strftime('%y%m')}-{secrets.token_hex(5)}"
        doc = {"charge_id": cid, "site": site, "villa": villa, "villa_name": villa_name, "title": title, "title_ar": title_ar, "amount_pt": int(amount_pt),
               "currency": "EGP", "due": due, "state": "due", "created": self.clock(), "by": user, "attempts": [], "paid_at": None, "paid_via": None,
               "paid_ref": None, **(extra or {})}
        await self.store.run(self.store.save_record, "resident_charge", cid, villa, doc)
        if notify:
            await self._tell(doc, "مطالبة جديدة", "New charge")
        return doc

    async def _tell(self, c: dict, title_ar: str, title_en: str) -> None:
        rs = self.p.residents
        for r in await self.store.run(self.store.list_records, "resident", None, 20000):
            if r.get("villa") == c["villa"] and r.get("active"):
                ar = r.get("language") == "ar"
                try:
                    await rs._push(r["resident_id"], title_ar if ar else title_en,
                                   f"{(c.get('title_ar') or c['title']) if ar else c['title']}: {egp(c['amount_pt'])} EGP", "#charges", f"charge-{c['charge_id']}")
                except Exception as e:      # noqa: BLE001  (a push failing must not stop the charge)
                    log.warning("payment push: %s", e)

    async def villas_of_site(self, site: str) -> dict[str, str]:
        await self.p.tenancy.tree.ready()
        return {vid: a.get("name") or vid for vid, a in (await self.p.residents._villas()).items() if self.p.tenancy.tree.root_of(vid) == site}

    async def get(self, cid: str) -> dict:
        c = await self.store.run(self.store.get_record, "resident_charge", cid)
        if not c:
            raise ApiError(404, "NOT_FOUND", f"no charge {cid}")
        return c

    async def _save(self, c: dict) -> None:
        await self.store.run(self.store.save_record, "resident_charge", c["charge_id"], c["villa"], c)

    async def change(self, cid: str, body: dict, user: str) -> dict:
        """The association: cancel a due charge, or record a payment made another way (cash, bank transfer)."""
        c = await self.get(cid)
        body = body if isinstance(body, dict) else {}
        action = body.get("action")
        if action == "cancel":
            if c["state"] != "due":
                raise ApiError(409, "CONFLICT", f"the charge is {c['state']}")
            c["state"], c["cancelled_by"], c["cancelled_at"] = "cancelled", user, self.clock()
        elif action == "paid":
            if c["state"] != "due":
                raise ApiError(409, "CONFLICT", f"the charge is {c['state']}")
            note = str(body.get("note") or "").strip()[:200]
            if len(note) < 3:
                raise ApiError(400, "BAD_REQUEST", "note: how it was paid (cash, bank transfer and its reference)")
            c.update(state="paid", paid_at=self.clock(), paid_via="office", paid_ref=note, recorded_by=user)
        else:
            raise ApiError(400, "BAD_REQUEST", "action: cancel or paid")
        await self._save(c)
        await self.store.run(self.store.audit, user, f"payments.{action}", cid, f"{c['villa']} {egp(c['amount_pt'])} EGP")
        return c

    def summary(self, rows: list[dict]) -> dict:
        s = {"due": 0, "paid": 0, "due_count": 0, "paid_count": 0}
        for c in rows:
            if c["state"] in ("due", "paid"):
                s[c["state"]] += c["amount_pt"]
                s[f"{c['state']}_count"] += 1
        return {"due": egp(s["due"]), "paid": egp(s["paid"]), "due_count": s["due_count"], "paid_count": s["paid_count"]}

    # -- the resident pays
    @staticmethod
    def resident_view(c: dict) -> dict:
        keep = ("charge_id", "title", "title_ar", "currency", "due", "state", "created", "paid_at", "paid_via", "paid_ref", "kind", "breakdown")
        open_fawry = next((a for a in reversed(c.get("attempts") or []) if a["gateway"] == "fawry" and a.get("status") == "pending"), None)
        return {k: c.get(k) for k in keep} | {"amount": egp(c["amount_pt"]),
                                              "fawry": {"reference": open_fawry["fawry_ref"], "expires": open_fawry.get("expires")} if open_fawry else None}

    async def pay(self, r: dict, cid: str, gateway: str) -> dict:
        c = await self.get(cid)
        if c["villa"] != r["villa"]:
            raise ApiError(404, "NOT_FOUND", "no such charge")
        if c["state"] != "due":
            raise ApiError(409, "CONFLICT", f"the charge is {c['state']}")
        if gateway not in GATEWAYS:
            raise ApiError(400, "BAD_REQUEST", "gateway: paymob or fawry")
        cfg = (await self.settings(c["site"]))[gateway]
        if not cfg.get("enabled"):
            raise ApiError(409, "NOT_AVAILABLE", f"{gateway} is not set up for this compound")
        if len(c["attempts"]) >= 20:
            raise ApiError(429, "TOO_MANY", "too many payment attempts for this charge: ask the management office")
        ref = f"{cid}.{len(c['attempts']) + 1}"
        try:
            out = await (self._paymob if gateway == "paymob" else self._fawry)(c, r, cfg, ref)
        except GatewayError as e:
            log.warning("payment %s %s: %s", gateway, ref, e)
            c["attempts"].append({"gateway": gateway, "ref": ref, "at": self.clock(), "status": "error", "error": str(e)[:300]})
            await self._save(c)
            raise ApiError(502, "GATEWAY", f"{gateway} could not start the payment: try again later") from None
        c["attempts"].append({"gateway": gateway, "ref": ref, "at": self.clock(), "status": "pending", **out.pop("_keep", {})})
        await self._save(c)
        await self.store.run(self.store.audit, f"resident:{r['resident_id']}", "payments.start", cid, f"{gateway} {ref}")
        return out

    def _secret(self, cfg: dict, key: str) -> str:
        v = self.p.read_secret(cfg.get(key))
        if not v:
            raise GatewayError(f"secret '{cfg.get(key)}' ({key}) is not stored")
        return v

    async def _paymob(self, c: dict, r: dict, cfg: dict, ref: str) -> dict:
        import asyncio
        sk = self._secret(cfg, "secret_key_ref")
        if "_test_" not in sk and not live_allowed():
            raise GatewayError("live Paymob keys are not allowed on this server (OPCARE_PAYMENTS_LIVE): use the test secret key")
        base = cfg.get("api_base") or PAYMOB_BASE
        public = (self.p.notify.public_url or "").rstrip("/")
        first, _, last = (r.get("name") or "Resident").partition(" ")
        body = {"amount": c["amount_pt"], "currency": "EGP", "payment_methods": cfg["integration_ids"],
                "items": [{"name": c["title"][:50], "amount": c["amount_pt"], "description": f"{c['villa_name'] or c['villa']} {c['charge_id']}", "quantity": 1}],
                "billing_data": {"first_name": first or "NA", "last_name": last or "NA", "phone_number": r.get("phone") or "NA",
                                 "email": r.get("email") or f"{c['villa']}@residents.invalid", "apartment": c["villa_name"] or c["villa"],
                                 "building": "NA", "floor": "NA", "street": "NA", "city": "NA", "country": "EG"},
                "special_reference": ref, "extras": {"charge_id": c["charge_id"], "villa": c["villa"]}}
        if public:
            body |= {"notification_url": f"{public}/api/payments/paymob/callback", "redirection_url": f"{public}/resident/#charges"}
        j = await asyncio.to_thread(_http, "POST", f"{base}/v1/intention/", body, {"Authorization": f"Token {sk}"})
        cs = j.get("client_secret")
        if not cs:
            raise GatewayError("Paymob answered without a client secret")
        url = f"{cfg.get('checkout_base') or base}/unifiedcheckout/?" + urllib.parse.urlencode({"publicKey": cfg["public_key"], "clientSecret": cs})
        return {"gateway": "paymob", "redirect": url, "_keep": {"intention": str(j.get("id") or "")}}

    async def _fawry(self, c: dict, r: dict, cfg: dict, ref: str) -> dict:
        import asyncio
        key = self._secret(cfg, "secure_key_ref")
        env = cfg.get("environment", "staging")
        if env == "production" and not live_allowed():
            raise GatewayError("live Fawry is not allowed on this server (OPCARE_PAYMENTS_LIVE)")
        base = cfg.get("api_base") or FAWRY_BASE[env]
        mobile = re.sub(r"\D", "", r.get("phone") or "")
        mobile = "0" + mobile[2:] if mobile.startswith("20") else mobile
        expires = self.clock() + int(cfg.get("expiry_hours", 72)) * 3_600_000
        body = {"merchantCode": cfg["merchant_code"], "merchantRefNum": ref, "customerMobile": mobile or "01000000000",
                "customerEmail": r.get("email") or f"{c['villa']}@residents.invalid", "customerName": r.get("name") or "",
                "customerProfileId": "", "paymentMethod": "PAYATFAWRY", "amount": egp(c["amount_pt"]), "currencyCode": "EGP",
                "language": "ar-eg" if r.get("language") == "ar" else "en-gb", "paymentExpiry": expires, "description": c["title"],
                "chargeItems": [{"itemId": c["charge_id"], "description": c["title"][:100], "price": egp(c["amount_pt"]), "quantity": 1}],
                "signature": fawry_charge_signature(cfg["merchant_code"], ref, "", "PAYATFAWRY", c["amount_pt"], key)}
        j = await asyncio.to_thread(_http, "POST", f"{base}/ECommerceWeb/Fawry/payments/charge", body, {})
        if str(j.get("statusCode")) != "200" or not j.get("referenceNumber"):
            raise GatewayError(f"Fawry refused: {j.get('statusCode')} {j.get('statusDescription') or ''}".strip())
        return {"gateway": "fawry", "reference": str(j["referenceNumber"]), "expires": expires, "amount": egp(c["amount_pt"]),
                "_keep": {"fawry_ref": str(j["referenceNumber"]), "expires": expires}}

    # -- the gateways' callbacks
    async def _by_ref(self, ref: str) -> tuple[dict, dict] | tuple[None, None]:
        cid = str(ref or "").rpartition(".")[0]
        if not re.fullmatch(r"ch-\d{4}-[0-9a-f]{10}", cid):
            return None, None
        c = await self.store.run(self.store.get_record, "resident_charge", cid)
        if not c:
            return None, None
        att = next((a for a in c["attempts"] if a["ref"] == ref), None)
        return (c, att) if att else (None, None)

    async def _settle(self, c: dict, att: dict, gateway: str, gateway_ref: str, ok: bool, amount_pt: int | None, currency: str, note: str = "") -> str:
        if att.get("status") in ("paid", "failed", "expired", "mismatch"):
            return "already recorded"
        if ok and (amount_pt != c["amount_pt"] or currency.upper() != "EGP"):
            att.update(status="mismatch", gateway_ref=gateway_ref, error=f"paid {amount_pt} {currency}, charge {c['amount_pt']} EGP", at_result=self.clock())
            await self._save(c)
            await self.store.run(self.store.audit, f"gateway:{gateway}", "payments.mismatch", c["charge_id"], att["error"])
            return "amount mismatch"
        if not ok:
            att.update(status=note or "failed", gateway_ref=gateway_ref, at_result=self.clock())
            await self._save(c)
            return att["status"]
        att.update(status="paid", gateway_ref=gateway_ref, at_result=self.clock())
        if c["state"] == "due":
            c.update(state="paid", paid_at=self.clock(), paid_via=gateway, paid_ref=gateway_ref)
        else:                                                   # paid twice, or after a cancel: recorded for the office to refund
            att["note"] = f"the charge was already {c['state']}: refund from the {gateway} dashboard"
        await self._save(c)
        await self.store.run(self.store.audit, f"gateway:{gateway}", "payments.paid", c["charge_id"], f"{c['villa']} {egp(c['amount_pt'])} EGP {gateway_ref}")
        await self._tell_paid(c)
        return "paid"

    async def _tell_paid(self, c: dict) -> None:
        await self._tell(c, "تم الدفع", "Payment received")

    async def paymob_callback(self, body: dict, hmac_given: str) -> dict:
        obj = (body or {}).get("obj") if isinstance(body, dict) else None
        if not isinstance(obj, dict) or not hmac_given:
            raise ApiError(403, "FORBIDDEN", "bad signature")
        ref = ((obj.get("order") or {}).get("merchant_order_id")) or obj.get("special_reference") or ""
        c, att = await self._by_ref(ref)
        if not c or att["gateway"] != "paymob":
            raise ApiError(403, "FORBIDDEN", "bad signature")          # unknown references look like forgeries: say nothing more
        cfg = (await self.settings(c["site"]))["paymob"]
        secret = self.p.read_secret(cfg.get("hmac_secret_ref"))
        if not secret or not hmac.compare_digest(paymob_hmac(obj, secret), str(hmac_given).lower()):
            raise ApiError(403, "FORBIDDEN", "bad signature")
        ok = obj.get("success") is True and not obj.get("pending") and not obj.get("is_voided") and not obj.get("is_refunded")
        status = await self._settle(c, att, "paymob", str(obj.get("id") or ""), ok, int(obj.get("amount_cents") or 0) if ok else None,
                                    str(obj.get("currency") or ""), "" if ok else "failed")
        return {"ok": True, "result": status}

    async def fawry_callback(self, body: dict) -> dict:
        if not isinstance(body, dict) or not body.get("messageSignature"):
            raise ApiError(403, "FORBIDDEN", "bad signature")
        c, att = await self._by_ref(body.get("merchantRefNumber"))
        if not c or att["gateway"] != "fawry":
            raise ApiError(403, "FORBIDDEN", "bad signature")
        cfg = (await self.settings(c["site"]))["fawry"]
        key = self.p.read_secret(cfg.get("secure_key_ref"))
        if not key or not hmac.compare_digest(fawry_notification_signature(body, key), str(body["messageSignature"]).lower()):
            raise ApiError(403, "FORBIDDEN", "bad signature")
        st = str(body.get("orderStatus") or "").upper()
        if st in ("NEW", "UNPAID"):
            return {"ok": True, "result": "waiting"}
        ok = st == "PAID"
        amount = int(round(float(body.get("orderAmount") or 0) * 100)) if ok else None
        status = await self._settle(c, att, "fawry", str(body.get("fawryRefNumber") or ""), ok, amount, "EGP",
                                    "" if ok else ("expired" if st == "EXPIRED" else "failed"))
        return {"ok": True, "result": status}


# ------------------------------------------------------------------ the receipt
RECEIPT = {"en": {"title": "Payment receipt", "villa": "Villa", "for": "For", "amount": "Amount", "paid": "Paid on", "via": "Paid by",
                  "ref": "Reference", "charge": "Charge number", "note": "Issued by the residents' app of {site}. Kept by the owners' association.",
                  "paymob": "card or wallet (Paymob)", "fawry": "Fawry", "office": "at the management office"},
           "ar": {"title": "إيصال دفع", "villa": "الفيلا", "for": "مقابل", "amount": "المبلغ", "paid": "تاريخ الدفع", "via": "طريقة الدفع",
                  "ref": "المرجع", "charge": "رقم المطالبة", "note": "صادر من تطبيق السكان في {site}، وتحتفظ به جمعية الملاك.",
                  "paymob": "بطاقة أو محفظة (Paymob)", "fawry": "فوري", "office": "في مكتب الإدارة"}}


def receipt_pdf(c: dict, site_name: str, tz, lang: str = "en") -> bytes:
    import io

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A5
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from .report_files import FONTS, logo_flowable, visual
    if "Plex" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("Plex", str(FONTS / "IBMPlexSansArabic-Regular.ttf"), shapable=False))
        pdfmetrics.registerFont(TTFont("Plex-Bold", str(FONTS / "IBMPlexSansArabic-Bold.ttf"), shapable=False))
    rtl = lang == "ar"
    W = RECEIPT["ar" if rtl else "en"]
    al = 2 if rtl else 0
    tx = (lambda s: visual(str(s), True).replace("&", "&amp;").replace("<", "&lt;")) if rtl else (lambda s: str(s).replace("&", "&amp;").replace("<", "&lt;"))
    NAVY, BLUE = colors.HexColor("#0B1F4D"), colors.HexColor("#0A6FC2")
    st = {n: ParagraphStyle(n, fontName=f, fontSize=z, leading=z * 1.4, textColor=col, alignment=al)
          for n, f, z, col in (("title", "Plex-Bold", 18, NAVY), ("site", "Plex-Bold", 11, BLUE), ("k", "Plex", 9.5, colors.HexColor("#4A5568")),
                               ("v", "Plex-Bold", 10.5, colors.black), ("note", "Plex", 8, colors.HexColor("#4A5568")))}
    paid = datetime.fromtimestamp((c.get("paid_at") or 0) / 1000, tz).strftime("%Y-%m-%d %H:%M")
    title = (c.get("title_ar") or c["title"]) if rtl else c["title"]
    rows = [(W["villa"], c.get("villa_name") or c["villa"]), (W["for"], title), (W["amount"], f"{egp(c['amount_pt'])} EGP"), (W["paid"], paid),
            (W["via"], W.get(c.get("paid_via") or "", c.get("paid_via") or "")), (W["ref"], c.get("paid_ref") or "—"), (W["charge"], c["charge_id"])]
    for b in c.get("breakdown") or []:                 # a utility bill: each meter's reading and use
        reading = f"{b['opening']:g} → {b['closing']:g}" if b.get("opening") is not None and b.get("closing") is not None else ""
        rows.insert(3, ((b.get("name_ar") or b["name"]) if rtl else b["name"], f"{b['use']:g} {b['unit']} {reading}  ·  {b['amount']} EGP".strip()))
    data = [[Paragraph(tx(k), st["k"]), Paragraph(tx(v), st["v"])] for k, v in rows]
    if rtl:
        data = [r[::-1] for r in data]
    tb = Table(data, colWidths=[85 * mm, 38 * mm] if rtl else [38 * mm, 85 * mm])
    tb.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -2), 0.4, colors.HexColor("#c9d6e6")), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                            ("BOX", (0, 0), (-1, -1), 0.8, BLUE), ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F4F8FC"))]))
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A5, leftMargin=12 * mm, rightMargin=12 * mm, topMargin=12 * mm, bottomMargin=12 * mm,
                            title=W["title"], author=site_name)
    doc.build([logo_flowable(34, rtl), Spacer(1, 5 * mm), Paragraph(tx(W["title"]), st["title"]), Paragraph(tx(site_name), st["site"]), Spacer(1, 5 * mm), tb,
               Spacer(1, 6 * mm), Paragraph(tx(W["note"].format(site=site_name)), st["note"])])
    return buf.getvalue()
