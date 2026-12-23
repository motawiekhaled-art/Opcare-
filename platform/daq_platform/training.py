"""Training, the certification exam and certificates (roadmap step 7.3).

Courses and question banks are files (daq_platform/exams/<track>.json): the course's modules point at chapters of the
manuals, its labs run on the gated-community twin. A bank's answers never leave the server.

Exam:
    start      a random draw of `draw` questions, each with its options shuffled; the attempt keeps the mapping and an
               expiry (`minutes`, plus 60 s grace for the network). One open attempt per person and track; after a failed
               attempt the next one waits 24 hours.
    submit     graded on the server, once. A score of `pass_pct` % or more passes. The result gives the score and, per
               topic, the share right and the chapter to read again: never the right answers.
Certificate:
    issued on a pass, valid `valid_years`, signed with the installation's certificate key (Ed25519) over the canonical
    JSON of {cert_id, holder, name, organisation, track, title, issued, valid_until}. Anyone can check it without signing
    in: GET /api/certificates/{id}/verify (JSON) or /verify/{id} (a page), which also say when it was revoked. The PDF
    carries the verification address as text and as a QR code.
Key: OPCARE_CERT_SIGNING_KEY (a PEM file, for Opcare's own platform); otherwise one is made at first use and kept in
the secrets folder, or else in the database. Every public key used is kept, so older certificates stay verifiable.
"""
from __future__ import annotations

import base64
import datetime as dt
import io
import json
import os
import pathlib
import random
import secrets
import time

from .services import ApiError

BANKS = pathlib.Path(__file__).with_name("exams")
GRACE_MS = 60_000
RETRY_MS = 24 * 3600 * 1000


def canonical(d: dict) -> bytes:
    return json.dumps(d, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def load_banks(folder: pathlib.Path = BANKS) -> dict[str, dict]:
    return {f.stem: json.loads(f.read_text(encoding="utf-8")) for f in sorted(folder.glob("*.json"))}


class Training:
    def __init__(self, store, platform=None, clock=None, banks: dict | None = None):
        self.store, self.p = store, platform
        self.clock = clock or (lambda: int(time.time() * 1000))
        self.banks = banks or load_banks()
        self._key = None
        self.rng = random.SystemRandom()

    # ------------------------------------------------------------------ courses
    def courses(self) -> list[dict]:
        return [{"track": t, "title": b["title"], "description": b["description"], "description_ar": b.get("description_ar"), "course": b.get("course"),
                 "exam": {"questions": b["draw"], "minutes": b["minutes"], "pass_pct": b["pass_pct"], "valid_years": b["valid_years"]}}
                for t, b in self.banks.items()]

    def bank(self, track: str) -> dict:
        if track not in self.banks:
            raise ApiError(404, "NOT_FOUND", f"no track {track}")
        return self.banks[track]

    # ------------------------------------------------------------------ the exam
    async def mine(self, user: str) -> dict:
        attempts = await self.store.run(self.store.list_records, "exam_attempt", user)
        certs = await self.store.run(self.store.list_records, "certificate", user)
        return {"attempts": [self._attempt_view(a) for a in attempts], "certificates": [self._cert_view(c) for c in certs]}

    async def start(self, track: str, who: dict) -> dict:
        b = self.bank(track)
        user = who["user"]
        now = self.clock()
        for a in await self.store.run(self.store.list_records, "exam_attempt", user):
            if a["track"] != track:
                continue
            if a["state"] == "open" and now <= a["expires_ms"] + GRACE_MS:
                raise ApiError(409, "OPEN_ATTEMPT", "an attempt at this exam is still open: submit it first")
            if a["state"] == "failed" and now < a["submitted_ms"] + RETRY_MS:
                wait = (a["submitted_ms"] + RETRY_MS - now) // 60_000 + 1
                raise ApiError(429, "WAIT", f"the next attempt is possible in {wait // 60} h {wait % 60} min")
        picks = self.rng.sample(b["questions"], min(b["draw"], len(b["questions"])))
        qs = []
        for q in picks:
            order = list(range(len(q["options"])))
            self.rng.shuffle(order)
            qs.append({"id": q["id"], "order": order})
        aid = secrets.token_urlsafe(12)
        a = {"attempt_id": aid, "track": track, "user": user, "name": who.get("name") or user, "partner": who.get("partner"),
             "state": "open", "started_ms": now, "expires_ms": now + b["minutes"] * 60_000, "questions": qs}
        await self.store.run(self.store.save_record, "exam_attempt", aid, user, a)
        await self.store.run(self.store.audit, user, "exam.start", aid, track)
        return self._paper(a)

    def _paper(self, a: dict) -> dict:
        by = {q["id"]: q for q in self.bank(a["track"])["questions"]}
        return {"attempt_id": a["attempt_id"], "track": a["track"], "expires_ms": a["expires_ms"],
                "questions": [{"id": x["id"], "q": by[x["id"]]["q"], "options": [by[x["id"]]["options"][i] for i in x["order"]]} for x in a["questions"]]}

    async def paper(self, aid: str, user: str) -> dict:
        a = await self._own_attempt(aid, user)
        if a["state"] != "open":
            raise ApiError(409, "CLOSED", "this attempt is closed")
        return self._paper(a)

    async def _own_attempt(self, aid: str, user: str) -> dict:
        a = await self.store.run(self.store.get_record, "exam_attempt", aid)
        if not a or a["user"] != user:
            raise ApiError(404, "NOT_FOUND", "no such attempt")
        return a

    async def submit(self, aid: str, answers, who: dict) -> dict:
        user = who["user"]
        a = await self._own_attempt(aid, user)
        if a["state"] != "open":
            raise ApiError(409, "CLOSED", "this attempt was already submitted")
        if not isinstance(answers, dict):
            raise ApiError(400, "BAD_REQUEST", "answers: {question id: the index of the chosen option as shown}")
        b = self.bank(a["track"])
        by = {q["id"]: q for q in b["questions"]}
        now = self.clock()
        late = now > a["expires_ms"] + GRACE_MS
        topics: dict[str, list[int]] = {}
        right = 0
        for x in a["questions"]:
            q = by[x["id"]]
            got = answers.get(x["id"])
            ok = (not late and isinstance(got, int) and not isinstance(got, bool) and 0 <= got < len(x["order"])
                  and x["order"][got] == q["answer"])
            right += ok
            t = topics.setdefault(q["topic"], [0, 0, q["ref"]])
            t[0] += ok
            t[1] += 1
        score = round(100 * right / len(a["questions"]))
        passed = not late and score >= b["pass_pct"]
        a.update(state="passed" if passed else "failed", submitted_ms=now, score=score, late=late,
                 topics={k: {"right": v[0], "of": v[1], "read": v[2]} for k, v in topics.items()})
        cert = None
        if passed:
            cert = await self._issue(a, who, b)
            a["cert_id"] = cert["cert_id"]
        await self.store.run(self.store.save_record, "exam_attempt", aid, user, a)
        await self.store.run(self.store.audit, user, "exam.submit", aid, f"{a['track']}: {score} % {'passed' if passed else 'failed'}{' (late)' if late else ''}")
        return {**self._attempt_view(a), "certificate": self._cert_view(cert) if cert else None}

    @staticmethod
    def _attempt_view(a: dict) -> dict:
        return {k: a.get(k) for k in ("attempt_id", "track", "state", "started_ms", "expires_ms", "submitted_ms", "score", "late", "topics", "cert_id")}

    # ------------------------------------------------------------------ certificates
    async def _signing_key(self):
        if self._key:
            return self._key
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        pem = None
        path = os.environ.get("OPCARE_CERT_SIGNING_KEY")
        folder = getattr(self.p, "secrets_dir", None) if self.p else None
        kf = pathlib.Path(folder) / "certificate-signing.key" if folder else None
        if path:
            pem = pathlib.Path(path).read_bytes()
        elif kf and kf.exists():
            pem = kf.read_bytes()
        else:
            rec = await self.store.run(self.store.get_record, "signing_key", "certificates")
            if rec:
                pem = rec["pem"].encode()
        if pem:
            key = serialization.load_pem_private_key(pem, None)
        else:
            key = Ed25519PrivateKey.generate()
            pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
            stored = False
            if kf:
                try:
                    kf.write_bytes(pem)
                    kf.chmod(0o600)
                    stored = True
                except OSError:
                    pass
            if not stored:
                await self.store.run(self.store.save_record, "signing_key", "certificates", None, {"pem": pem.decode()})
        pub = base64.b64encode(key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
        kid = "cert-" + base64.b32encode(base64.b64decode(pub)[:5]).decode().lower()
        if not await self.store.run(self.store.get_record, "certificate_key", kid):
            await self.store.run(self.store.save_record, "certificate_key", kid, None, {"key_id": kid, "public_key": pub})
        self._key = (key, kid)
        return self._key

    async def _issue(self, a: dict, who: dict, b: dict) -> dict:
        key, kid = await self._signing_key()
        issued = dt.datetime.fromtimestamp(self.clock() / 1000, dt.timezone.utc).date()
        until = issued.replace(year=issued.year + b["valid_years"]) if not (issued.month == 2 and issued.day == 29) else issued + dt.timedelta(days=365 * b["valid_years"])
        year = issued.year
        cid = f"OPC-{year}-{secrets.token_hex(4).upper()}"
        org = await self._organisation(who)
        body = {"cert_id": cid, "holder": a["user"], "name": a["name"], "organisation": org, "track": a["track"],
                "title": b["title"]["en"], "issued": issued.isoformat(), "valid_until": until.isoformat()}
        cert = {**body, "key_id": kid, "signature": base64.b64encode(key.sign(canonical(body))).decode(), "score": a["score"],
                "partner": who.get("partner"), "revoked": None}
        await self.store.run(self.store.save_record, "certificate", cid, a["user"], cert)
        await self.store.run(self.store.audit, a["user"], "certificate.issue", cid, f"{a['track']} until {body['valid_until']}")
        return cert

    async def _organisation(self, who: dict) -> str:
        if who.get("partner") and self.p is not None and getattr(self.p, "partners", None):
            p = await self.p.partners.get(who["partner"])
            if p:
                return p["name"]
        sc = who.get("scope")
        if sc is not None and not sc.everything and sc.tenant:
            return sc.tenant.get("name") or ""
        return "Opcare Smart Services"

    @staticmethod
    def _cert_view(c: dict | None) -> dict | None:
        if not c:
            return None
        return {k: c.get(k) for k in ("cert_id", "holder", "name", "organisation", "track", "title", "issued", "valid_until", "score", "revoked")}

    async def verify(self, cid: str) -> dict:
        """The public check: is this certificate genuine, in force, not revoked."""
        c = await self.store.run(self.store.get_record, "certificate", str(cid)[:40])
        if not c:
            return {"cert_id": cid, "valid": False, "reason": "no certificate with this number"}
        k = await self.store.run(self.store.get_record, "certificate_key", c["key_id"])
        genuine = False
        if k:
            from cryptography.exceptions import InvalidSignature
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
            body = {f: c[f] for f in ("cert_id", "holder", "name", "organisation", "track", "title", "issued", "valid_until")}
            try:
                Ed25519PublicKey.from_public_bytes(base64.b64decode(k["public_key"])).verify(base64.b64decode(c["signature"]), canonical(body))
                genuine = True
            except (InvalidSignature, ValueError):
                genuine = False
        today = dt.datetime.fromtimestamp(self.clock() / 1000, dt.timezone.utc).date().isoformat()
        expired = c["valid_until"] < today
        valid = genuine and not expired and not c.get("revoked")
        reason = ("the signature does not match: the record was altered" if not genuine else
                  f"revoked on {c['revoked']['date']}: {c['revoked']['reason']}" if c.get("revoked") else
                  f"expired on {c['valid_until']}" if expired else "genuine and in force")
        return {"cert_id": c["cert_id"], "valid": valid, "reason": reason, "name": c["name"], "organisation": c["organisation"],
                "title": c["title"], "track": c["track"], "issued": c["issued"], "valid_until": c["valid_until"], "key_id": c["key_id"]}

    async def revoke(self, cid: str, reason: str, by: str) -> dict:
        c = await self.store.run(self.store.get_record, "certificate", cid)
        if not c:
            raise ApiError(404, "NOT_FOUND", "no such certificate")
        reason = str(reason or "").strip()
        if len(reason) < 3:
            raise ApiError(400, "BAD_REQUEST", "reason: at least 3 characters")
        c["revoked"] = {"date": dt.datetime.fromtimestamp(self.clock() / 1000, dt.timezone.utc).date().isoformat(), "reason": reason[:300], "by": by}
        await self.store.run(self.store.save_record, "certificate", cid, c["holder"], c)
        await self.store.run(self.store.audit, by, "certificate.revoke", cid, reason[:300])
        return self._cert_view(c)

    async def all_certificates(self) -> list[dict]:
        return [self._cert_view(c) for c in await self.store.run(self.store.list_records, "certificate", None)]

    async def get_certificate(self, cid: str) -> dict | None:
        return await self.store.run(self.store.get_record, "certificate", cid)

    def pdf(self, c: dict, verify_url: str) -> bytes:
        """A one-page certificate with the verification address and its QR code."""
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.lib.units import mm
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.pdfgen import canvas

        from .report_files import FONTS
        try:
            pdfmetrics.getFont("Plex")
        except KeyError:
            pdfmetrics.registerFont(TTFont("Plex", str(FONTS / "IBMPlexSansArabic-Regular.ttf"), shapable=False))
            pdfmetrics.registerFont(TTFont("Plex-Bold", str(FONTS / "IBMPlexSansArabic-Bold.ttf"), shapable=False))
        buf = io.BytesIO()
        w, h = landscape(A4)
        cv = canvas.Canvas(buf, pagesize=(w, h))
        cv.setTitle(f"Opcare certificate {c['cert_id']}")
        cv.setAuthor("Opcare Smart Services")
        navy = colors.HexColor("#123a6b")
        cv.setStrokeColor(navy)
        cv.setLineWidth(3)
        cv.rect(12 * mm, 12 * mm, w - 24 * mm, h - 24 * mm)
        cv.setLineWidth(0.8)
        cv.rect(16 * mm, 16 * mm, w - 32 * mm, h - 32 * mm)
        cv.setFillColor(navy)
        cv.setFont("Plex-Bold", 14)
        cv.drawCentredString(w / 2, h - 38 * mm, "OPCARE SMART SERVICES")
        cv.setFont("Plex-Bold", 34)
        cv.drawCentredString(w / 2, h - 60 * mm, "Certificate")
        cv.setFillColor(colors.black)
        cv.setFont("Plex", 13)
        cv.drawCentredString(w / 2, h - 75 * mm, "This certifies that")
        cv.setFont("Plex-Bold", 26)
        cv.drawCentredString(w / 2, h - 92 * mm, c["name"])
        cv.setFont("Plex", 13)
        cv.drawCentredString(w / 2, h - 103 * mm, c["organisation"])
        cv.drawCentredString(w / 2, h - 118 * mm, "has passed the examination of the Opcare Data Acquisition Platform as")
        cv.setFont("Plex-Bold", 20)
        cv.setFillColor(navy)
        cv.drawCentredString(w / 2, h - 132 * mm, c["title"])
        cv.setFillColor(colors.black)
        cv.setFont("Plex", 11)
        cv.drawString(30 * mm, 40 * mm, f"Certificate {c['cert_id']}")
        cv.drawString(30 * mm, 33 * mm, f"Issued {c['issued']} · valid until {c['valid_until']}")
        cv.drawString(30 * mm, 26 * mm, f"Check it at {verify_url}")
        cv.setFont("Plex", 7)
        cv.setFillColor(colors.HexColor("#667085"))
        cv.drawString(30 * mm, 20 * mm, f"Signed {c['key_id']} · {c['signature'][:44]}…")
        try:
            import segno
            qr = segno.make(verify_url, error="m")
            m = qr.matrix
            size = 30 * mm
            cell = size / len(m)
            x0, y0 = w - 30 * mm - size, 22 * mm
            cv.setFillColor(colors.black)
            for r, row in enumerate(m):
                for col, v in enumerate(row):
                    if v:
                        cv.rect(x0 + col * cell, y0 + size - (r + 1) * cell, cell, cell, stroke=0, fill=1)
        except ImportError:
            pass
        cv.showPage()
        cv.save()
        return buf.getvalue()
