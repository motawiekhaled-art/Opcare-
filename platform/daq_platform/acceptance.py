"""Report acceptance (roadmap Gate 3: a customer accepts its monthly energy and carbon report).

A report sent can ask named people to accept it. Each person gets a link by e-mail or WhatsApp
(`/r/<token>`, the link is the key, no account needed) that shows the report, offers its PDF and Excel files, and asks
"Accept" or "Request corrections" with a comment. The decision is kept with the request (who, when, what they wrote,
from which address); a report corrected and sent again makes a new request. Only a hash of each token is stored.

Request  {request_id, run_id, report_id, report name, period label, created, due, origin: report|schedule|manual,
          people: {person_id: {name, language, token_hash, status: pending|accepted|rejected, comment, at, ip}},
          status: pending|accepted|rejected (rejected as soon as one person asks for corrections; accepted when all accept)}

Gate 3 is passed when a monthly report with energy and carbon figures has been accepted.
"""
from __future__ import annotations

import hashlib
import secrets
import uuid

from .services import ApiError
from .store import ms_to_iso, now_ms

DAY = 86_400_000


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class AcceptanceService:
    def __init__(self, store, platform, clock=now_ms):
        self.store, self.platform, self.clock = store, platform, clock
        self.requests: dict[str, dict] = {}
        self.by_hash: dict[str, tuple[str, str]] = {}

    async def load(self) -> None:
        self.requests = {d["request_id"]: d for d in await self.store.run(self.store.acceptances, 5000)}
        self.by_hash = {p["token_hash"]: (rid, pid) for rid, d in self.requests.items() for pid, p in d["people"].items()}

    @property
    def notify(self):
        return self.platform.notify

    async def request(self, run: dict, people: list[str], origin: str = "manual", due_days: int = 10) -> dict:
        """Ask these people to accept a report run; queue each one's link. Returns the request with each person's link
        path (shown to the engineer once, to pass on by hand where no message channel is set up)."""
        known = self.notify.people
        missing = [p for p in people if p not in known]
        if missing or not people:
            raise ApiError(400, "BAD_REQUEST", f"no person {', '.join(missing)}" if missing else "people: at least one")
        doc = run["doc"]
        rid = uuid.uuid4().hex[:16]
        now = self.clock()
        req = {"request_id": rid, "run_id": run["run_id"], "report_id": run["report_id"], "name": doc.get("name"), "name_ar": doc.get("name_ar"),
               "period": doc["period"].get("label"), "period_ar": doc["period"].get("label_ar"), "period_kind": doc["period"].get("kind"),
               "from": doc["period"].get("from"), "to": doc["period"].get("to"), "sections": [s["type"] for s in doc["sections"]],
               "created_ms": now, "created": ms_to_iso(now), "due": ms_to_iso(now + due_days * DAY), "origin": origin, "people": {}, "status": "pending"}
        links = []
        for pid in dict.fromkeys(people):
            person = known[pid]
            token = secrets.token_urlsafe(18)
            req["people"][pid] = {"name": person.get("name", pid), "language": person.get("language", "en"), "token_hash": _hash(token),
                                  "status": "pending", "comment": None, "at": None, "ip": None}
            self.by_hash[_hash(token)] = (rid, pid)
            path = f"/r/{token}"
            links.append({"person_id": pid, "name": person.get("name", pid), "path": path})
            url = f"{self.notify.public_url}{path}" if self.notify.public_url else None
            lang = person.get("language") if person.get("language") in ("en", "ar") else "en"
            name = (doc.get("name_ar") if lang == "ar" else None) or doc.get("name")
            period = (doc["period"].get("label_ar") if lang == "ar" else None) or doc["period"].get("label")
            subject = (f"مطلوب اعتماد التقرير: {name} · {period}" if lang == "ar" else f"Please review and accept: {name} · {period}")
            text = subject + "\n" + ((url or path) if url else ("افتح الرابط الذي ستصلك من فريق Opcare." if lang == "ar" else "Your Opcare contact will send you the link."))
            for ch, addr in (("email", person.get("email")), ("whatsapp", person.get("whatsapp"))):
                if addr and url:
                    self.notify.queue_report(pid, ch, addr, {"subject": subject, "text": text, "html": None, "params": [name, period, subject, url],
                                                            "payload": {"type": "acceptance", "request_id": rid}, "template_key": "report_template"})
        if self.notify.public_url:
            self.notify.wake()
        await self.store.run(self.store.save_acceptance, req)
        await self.store.run(self.store.audit, "platform", "report.acceptance.request", run["run_id"], ",".join(req["people"]))
        self.requests[rid] = req
        return {**self.view(req), "links": links}

    def view(self, req: dict) -> dict:
        return {**{k: v for k, v in req.items() if k != "people"},
                "people": [{"person_id": pid, **{k: v for k, v in p.items() if k not in ("token_hash", "ip")}} for pid, p in req["people"].items()]}

    def by_token(self, token: str) -> tuple[dict, str, dict] | None:
        hit = self.by_hash.get(_hash(token or ""))
        if not hit or hit[0] not in self.requests:
            return None
        req = self.requests[hit[0]]
        return req, hit[1], req["people"][hit[1]]

    async def decide(self, token: str, decision: str, comment: str | None, ip: str | None) -> dict:
        found = self.by_token(token)
        if not found:
            raise ApiError(404, "NOT_FOUND", "this link is not valid")
        req, pid, p = found
        if p["status"] != "pending":
            raise ApiError(409, "DECIDED", "already answered")
        if decision not in ("accept", "reject"):
            raise ApiError(400, "BAD_REQUEST", "accept or reject")
        comment = (comment or "").strip()[:2000] or None
        if decision == "reject" and not comment:
            raise ApiError(400, "BAD_REQUEST", "say what should be corrected")
        now = self.clock()
        p.update(status="accepted" if decision == "accept" else "rejected", comment=comment, at=ms_to_iso(now), ip=ip)
        sts = [x["status"] for x in req["people"].values()]
        req["status"] = "rejected" if "rejected" in sts else "accepted" if all(x == "accepted" for x in sts) else "pending"
        await self.store.run(self.store.save_acceptance, req)
        await self.store.run(self.store.audit, f"{p['name']} (link)", f"report.{p['status']}", req["run_id"], (comment or "")[:500])
        return self.view(req)

    def list(self) -> list[dict]:
        return [self.view(r) for r in sorted(self.requests.values(), key=lambda r: r["created_ms"], reverse=True)]

    def gate(self) -> dict:
        """Gate 3: a monthly report with energy and carbon figures accepted by the customer."""
        rel = [r for r in self.requests.values() if r.get("period_kind") == "month" and "carbon" in r.get("sections", [])]
        acc = sorted((r for r in rel if r["status"] == "accepted"), key=lambda r: r["created_ms"])
        rej = [r for r in rel if r["status"] == "rejected"]
        return {"passed": bool(acc), "accepted": [self.view(r) for r in acc], "rejected": len(rej), "pending": sum(r["status"] == "pending" for r in rel),
                "requests": len(rel), "first_accepted": self.view(acc[0]) if acc else None}
