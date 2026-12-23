"""Gate 7: product launch (roadmap). Four criteria, each judged from the platform's own records where it can be:

    release     v<version> released and installable: this installation runs that version, and Opcare's staff have
                recorded the GitHub release (its address, and that its signatures were checked with
                deploy/release_verify.py)
    audit       the IEC 62443 certification audit booked or passed: the certification body, the date, the reference,
                booked or passed (recorded by staff; the 4-1 / 4-2 pack is docs/security/certification-pack.md)
    customer    the first paying customer's licence issued: the licence file itself, which must verify against a
                production key (a development or evaluation licence does not count), and the invoice or order reference
    partners    two certified partners: active partners of tier certified or premier, each with at least two people
                holding a valid commissioning-engineer certificate (not expired, not revoked)

The record keeps the evidence (who recorded it, when) and the sign-offs; once every criterion passes, Opcare's
admin signs Gate 7 (name, role, comment).
"""
from __future__ import annotations

import datetime as dt
import re
import time

from .services import ApiError

KINDS = ("release", "audit", "customer")
RELEASE_URL = re.compile(r"^https://github\.com/motawiekhaled-art/Opcare-/releases/tag/v(\d+\.\d+\.\d+)$")
TARGET_VERSION = "1.0.0"


def _vt(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])


class LaunchGate:
    def __init__(self, store, platform):
        self.store, self.p = store, platform

    async def record(self) -> dict:
        return await self.store.run(self.store.get_record, "gate7", "record") or {"evidence": {}, "signoffs": []}

    async def _save(self, rec: dict) -> None:
        await self.store.run(self.store.save_record, "gate7", "record", None, rec)

    async def add_evidence(self, body: dict, by: str) -> dict:
        kind = (body or {}).get("kind")
        if kind not in KINDS:
            raise ApiError(400, "BAD_REQUEST", f"kind: one of {', '.join(KINDS)}")
        now = int(time.time() * 1000)
        if kind == "release":
            m = RELEASE_URL.match(str(body.get("url") or ""))
            if not m:
                raise ApiError(400, "BAD_REQUEST", "url: https://github.com/motawiekhaled-art/Opcare-/releases/tag/v<version>")
            if body.get("signatures_checked") is not True:
                raise ApiError(400, "BAD_REQUEST", "signatures_checked: true, once deploy/release_verify.py passed for SHA256SUMS and the images")
            ev = {"version": m.group(1), "url": m.group(0), "signatures_checked": True}
        elif kind == "audit":
            status = body.get("status")
            if status not in ("booked", "passed"):
                raise ApiError(400, "BAD_REQUEST", "status: booked or passed")
            body_name, date = str(body.get("body") or "").strip(), str(body.get("date") or "")
            if len(body_name) < 3 or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
                raise ApiError(400, "BAD_REQUEST", "body (the certification body) and date (YYYY-MM-DD)")
            ev = {"status": status, "body": body_name[:120], "date": date, "reference": str(body.get("reference") or "")[:120],
                  "scope": str(body.get("scope") or "IEC 62443-4-1 and 4-2")[:120]}
        else:
            from .licensing import verify
            lic, key = verify(body.get("licence"))                    # 400 unless signed with a trusted key
            if key == "development":
                raise ApiError(400, "DEVELOPMENT_LICENCE", "a development licence is not a paying customer's licence")
            invoice = str(body.get("invoice") or "").strip()
            if len(invoice) < 3:
                raise ApiError(400, "BAD_REQUEST", "invoice: the invoice or purchase order reference")
            ev = {"licence_id": lic["licence_id"], "customer": lic["customer"], "issued": lic["issued"], "sites": lic["sites"],
                  "key_kind": key, "invoice": invoice[:120]}
        rec = await self.record()
        rec["evidence"][kind] = {**ev, "by": by, "at": now}
        await self._save(rec)
        await self.store.run(self.store.audit, by, "gate7.evidence", kind, str({k: v for k, v in ev.items() if k != "sites"})[:500])
        return await self.gate()

    async def _partners(self) -> list[dict]:
        today = dt.date.today().isoformat()
        out = []
        partners = getattr(self.p, "partners", None)
        if not partners:
            return out
        for p in await self.store.run(self.store.list_records, "partner", None):
            team = [u for u, a in self.p.tenancy.access.items() if a.get("tenant") == "partner:" + p["partner_id"]]
            engineers = []
            for u in team:
                for c in await self.store.run(self.store.list_records, "certificate", u):
                    if c["track"] == "engineer" and not c.get("revoked") and c["valid_until"] >= today:
                        engineers.append(u)
                        break
            ok = p.get("active", True) and p.get("tier") in ("certified", "premier") and len(engineers) >= 2
            out.append({"partner_id": p["partner_id"], "name": p["name"], "tier": p.get("tier"), "certified_engineers": len(engineers), "counts": ok})
        return out

    async def gate(self) -> dict:
        from . import __version__
        rec = await self.record()
        ev = rec["evidence"]
        rel = ev.get("release")
        running = __version__
        release_ok = bool(rel) and _vt(running) >= _vt(rel["version"]) >= _vt(TARGET_VERSION)
        partners = await self._partners()
        good = [p for p in partners if p["counts"]]
        criteria = [
            {"id": "release", "name": f"v{TARGET_VERSION} released and installable", "passed": release_ok,
             "detail": (f"this installation runs {running}; release v{rel['version']} recorded ({rel['url']}), signatures checked"
                        if rel else f"this installation runs {running}; the GitHub release is not recorded yet"), "evidence": rel},
            {"id": "audit", "name": "IEC 62443 certification audit booked or passed", "passed": bool(ev.get("audit")),
             "detail": (f"{ev['audit']['status']} with {ev['audit']['body']} on {ev['audit']['date']}" + (f" ({ev['audit']['reference']})" if ev['audit'].get('reference') else "")
                        if ev.get("audit") else "not recorded yet"), "evidence": ev.get("audit")},
            {"id": "customer", "name": "First paying customer's licence issued", "passed": bool(ev.get("customer")),
             "detail": (f"{ev['customer']['customer']}: licence {ev['customer']['licence_id']} issued {ev['customer']['issued']}, invoice {ev['customer']['invoice']}"
                        if ev.get("customer") else "not recorded yet (a production-signed licence and its invoice)"), "evidence": ev.get("customer")},
            {"id": "partners", "name": "Two certified partners", "passed": len(good) >= 2,
             "detail": f"{len(good)} of 2: " + (", ".join(f"{p['name']} ({p['tier']}, {p['certified_engineers']} certified engineers)" for p in partners) or "no partner yet"),
             "evidence": {"partners": partners}},
        ]
        passed = all(c["passed"] for c in criteria)
        return {"gate": "Gate 7: product launch", "criteria": criteria, "ready": passed,
                "signed": bool(rec["signoffs"]) and passed, "signoffs": rec["signoffs"], "version": running}

    async def sign(self, body: dict, who: dict) -> dict:
        g = await self.gate()
        if not g["ready"]:
            raise ApiError(409, "NOT_READY", "every criterion must pass before Gate 7 is signed: " +
                           ", ".join(c["name"] for c in g["criteria"] if not c["passed"]))
        name = str((body or {}).get("name") or "").strip()
        if len(name) < 2:
            raise ApiError(400, "BAD_REQUEST", "name")
        rec = await self.record()
        rec["signoffs"].append({"name": name[:80], "title": str(body.get("title") or "")[:80], "comment": str(body.get("comment") or "")[:500],
                                "user": who["user"], "at": int(time.time() * 1000)})
        await self._save(rec)
        await self.store.run(self.store.audit, who["user"], "gate7.sign", "gate7", name[:80])
        return await self.gate()
