"""Gate 9: Phase 9 done (roadmap). Seven criteria. Five are judged from a day of the platform's own records; two need
evidence, and the server checks that evidence against what it saw itself.

  A day of operation (the last 24 hours, or a chosen day)
    secrets     9.0  secrets sealed at rest: a data key is installed and every stored key (the support link, the desk's
                     site keys, the portfolio's members and links) is sealed with it
    portfolio   9.1  the portfolio kept up: a daily snapshot of every local compound for the day, and every outgoing
                     link reported within the day
    residents   9.2  residents served: residents used the app that day, and every request older than 4 hours was
                     picked up (no longer "requested"); the leak alerts and the passes checked at the gate are counted
    drafts      9.3  AI drafts under a person's control: every alarm burst of the day has a triage draft, no draft is
                     left waiting more than 2 hours, every decision was a named person's, a shift handover was approved

  Evidence (at most 30 days old, from the version running now)
    load        300 residents at once: tools/loadtest/residents_load.py signs in 300 residents and has them use the app
                together; no errors, 95 % of the app's answers within 1 s and of the sign-ins within 3 s. The server
                checks that it saw at least that many residents itself during the run.
    security    the security review of the new surfaces: security/pentest/run.py --phase9 (the residents' sign-in and
                sessions, one resident against another, visitor passes, invitations, the portfolio's signed reports,
                the drafts' roles) and the general route checks, every check passed

Once every criterion passes, Opcare's admin signs Gate 9. The report (PDF, English or Arabic) is the evidence for a
customer.
"""
from __future__ import annotations

import io
import time
from datetime import datetime, timedelta, timezone

from .services import ApiError
from .store import iso_to_ms
from .vault import Vault

HOUR, DAY = 3600_000, 86_400_000
FRESH_MS = 30 * DAY
LOAD_RESIDENTS, LOAD_P95_MS, SIGNIN_P95_MS = 300, 1000, 3000
REQUEST_PICKUP_MS = 4 * HOUR
DRAFT_WAIT_MS = 2 * HOUR
BURST_N, BURST_MS = 5, 15 * 60_000
# the security review: the Phase 9 checks, and the general route checks it rests on
SECURITY_CHECKS = {"PT-01": "routes without a token", "PT-02": "routes with a lower role",
                   "PT-40": "residents' phone codes limited", "PT-41": "residents' password guessing limited",
                   "PT-42": "residents' sessions apart from staff sessions", "PT-43": "one resident against another",
                   "PT-44": "visitor passes cannot be guessed or checked by residents", "PT-45": "invitations used once",
                   "PT-46": "portfolio reports signed, fresh and not replayed", "PT-47": "drafts approved only by the right role"}


class Gate9:
    def __init__(self, store, platform, clock=lambda: int(time.time() * 1000)):
        self.store, self.p, self.clock = store, platform, clock

    @property
    def tz(self):
        return self.p.performance.tz

    async def record(self) -> dict:
        return await self.store.run(self.store.get_record, "gate9", "record") or {"evidence": {}, "signoffs": []}

    async def _save(self, rec: dict) -> None:
        await self.store.run(self.store.save_record, "gate9", "record", None, rec)

    def window(self, date: str | None) -> tuple[int, int, str]:
        now = self.clock()
        if not date:
            return now - DAY, now, "last 24 hours"
        try:
            d = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=self.tz)
        except ValueError as e:
            raise ApiError(400, "BAD_REQUEST", "date: YYYY-MM-DD") from e
        f = int(d.timestamp() * 1000)
        t = int((d + timedelta(days=1)).timestamp() * 1000)
        if f > now:
            raise ApiError(400, "BAD_REQUEST", "date: a day that has begun")
        return f, min(t, now), date

    # ------------------------------------------------------------------------------------------ evidence
    async def add_evidence(self, body: dict, by: str) -> dict:
        from . import __version__
        body = body if isinstance(body, dict) else {}
        kind, now = body.get("kind"), self.clock()
        if kind == "load":
            ev = self._load_evidence(body)
            seen = self.p.residents.seen_between(ev["started_ms"], ev["ended_ms"])
            ev["server_seen"] = seen
        elif kind == "security":
            res = body.get("results")
            if not isinstance(res, list) or not all(isinstance(r, dict) and r.get("id") and r.get("status") in ("PASS", "FAIL", "SKIP") for r in res):
                raise ApiError(400, "BAD_REQUEST", "results: the pentest's JSON (a list of {id, name, sr, status, detail})")
            ev = {"results": [{k: str(r.get(k) or "")[:400] for k in ("id", "name", "sr", "status", "detail")} for r in res[:300]],
                  "passed": sum(r["status"] == "PASS" for r in res), "failed": [r["id"] for r in res if r["status"] == "FAIL"],
                  "skipped": [r["id"] for r in res if r["status"] == "SKIP"]}
        else:
            raise ApiError(400, "BAD_REQUEST", "kind: load or security")
        rec = await self.record()
        rec["evidence"][kind] = {**ev, "version": __version__, "by": by, "at": now}
        await self._save(rec)
        short = {k: v for k, v in ev.items() if k not in ("results",)}
        await self.store.run(self.store.audit, by, "gate9.evidence", kind, str(short)[:500])
        return await self.gate()

    @staticmethod
    def _load_evidence(b: dict) -> dict:
        def num(k, lo=0, hi=10**9, integer=True):
            v = b.get(k)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi or (integer and v != int(v)):
                raise ApiError(400, "BAD_REQUEST", f"{k}: a number from {lo} to {hi}")
            return int(v) if integer else round(float(v), 1)
        ev = {k: num(k) for k in ("residents", "concurrency", "requests", "errors", "signins")}
        ev.update({k: num(k, 0, 600_000, False) for k in ("p95_ms", "p99_ms", "signin_p95_ms")})
        ev["started_ms"], ev["ended_ms"] = num("started_ms", 1, 10**14), num("ended_ms", 1, 10**14)
        if ev["ended_ms"] <= ev["started_ms"] or ev["ended_ms"] - ev["started_ms"] > 6 * HOUR:
            raise ApiError(400, "BAD_REQUEST", "started_ms and ended_ms: a run of up to 6 hours")
        ev["tool"] = str(b.get("tool") or "")[:80]
        return ev

    # ------------------------------------------------------------------------------------------ the day
    async def _secrets(self) -> dict:
        sp, pf = self.p.support, self.p.portfolio
        plain = []
        if sp.vault.plain:
            return {"passed": False, "detail": "no data key is installed: stored keys are not sealed", "detail_ar": "لا يوجد مفتاح بيانات: المفاتيح المخزنة غير مختومة",
                    "facts": {"data_key": False}}
        link = await self.store.run(self.store.get_setting, "support.link") or {}
        if link.get("key") and not Vault.sealed(link["key"]):
            plain.append("support link")
        for d in await self.store.run(self.store.list_records, "support_site", None, 5000):
            for f in ("key", "old_key"):
                if d.get(f) and not Vault.sealed(d[f]):
                    plain.append(f"desk site {d.get('name') or d.get('key_id')}")
        for m in await self.store.run(self.store.list_records, "portfolio_member", None, 1000):
            if m.get("key") and not Vault.sealed(m["key"]):
                plain.append(f"portfolio member {m.get('name')}")
        for ln in pf.settings.get("links") or []:
            if ln.get("key") and not Vault.sealed(ln["key"]):
                plain.append(f"portfolio link {ln.get('name') or ln.get('link_id')}")
        n_desk = len(await self.store.run(self.store.list_records, "support_site", None, 5000))
        n_mem = len(await self.store.run(self.store.list_records, "portfolio_member", None, 1000))
        kept = (1 if link.get("key") else 0) + n_desk + n_mem + len(pf.settings.get("links") or [])
        return {"passed": not plain, "facts": {"data_key": True, "keys": kept, "in_plain": plain},
                "detail": f"data key installed; {kept} stored keys, " + (f"in plain: {', '.join(plain[:5])}" if plain else "all sealed"),
                "detail_ar": f"مفتاح البيانات مثبت؛ {kept} مفاتيح مخزنة، " + (f"غير مختومة: {len(plain)}" if plain else "كلها مختومة")}

    async def _portfolio(self, f: int, t: int) -> dict:
        pf = self.p.portfolio
        sites = [s["site"] for s in await pf.local_sites()]
        days = {datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d") for ms in (f, max(f, t - 1))}    # snapshots are by UTC day
        snaps = await self.store.run(self.store.list_records, "portfolio_day", None, 100_000)
        have = {(d.get("key"), d.get("day")) for d in snaps}
        missing = [s for s in sites if not any((s, day) in have for day in days)]
        links = pf.settings.get("links") or []
        late = [ln.get("name") or ln.get("link_id") for ln in links if not (ln.get("last_ok") and (ln.get("last_at") or 0) >= f)]
        ok = bool(sites) and not missing and not late
        return {"passed": ok, "facts": {"sites": len(sites), "missing_snapshot": missing, "links": len(links), "links_late": late},
                "detail": (f"{len(sites)} compounds, daily snapshot " + (f"missing for {', '.join(missing)}" if missing else "taken") +
                           (f"; {len(links)} links, not reported: {', '.join(late)}" if late else f"; {len(links)} links reported" if links else "; no outgoing link")) if sites else "no compound set up from a pack",
                "detail_ar": (f"{len(sites)} مجمعات، اللقطة اليومية " + ("ناقصة" if missing else "مأخوذة") +
                              (f"؛ {len(late)} روابط لم ترسل" if late else f"؛ {len(links)} روابط أرسلت" if links else "؛ لا روابط خارجية")) if sites else "لا مجمع من حزمة"}

    async def _residents(self, f: int, t: int) -> dict:
        rs = await self.store.run(self.store.list_records, "resident", None, 20000)
        active = [r for r in rs if f <= (r.get("last_seen") or 0) < t + HOUR]
        now = self.clock()
        wos = await self.store.run(self.store.work_orders, None, f, t + 1, None, 5000)
        reqs = [w for w in wos if w.get("resident") and f <= (w.get("created_ms") or 0) <= t]
        waiting = [w["wo_id"] for w in reqs if w["state"] == "requested" and now - w["created_ms"] > REQUEST_PICKUP_MS]
        alerts = [a for a in await self.store.run(self.store.list_records, "resident_alert", None, 20000) if f <= a.get("at", 0) <= t]
        passes = [p for p in await self.store.run(self.store.list_records, "resident_pass", None, 20000) if f <= (p.get("used_at") or 0) <= t]
        ok = bool(active) and not waiting
        return {"passed": ok, "facts": {"residents": len(rs), "active": len(active), "requests": len(reqs), "waiting_over_4h": waiting,
                                        "leak_alerts": len(alerts), "passes_used": len(passes)},
                "detail": f"{len(active)} of {len(rs)} residents used the app; {len(reqs)} requests, " +
                          (f"{len(waiting)} waiting more than 4 hours (#{', #'.join(map(str, waiting[:5]))})" if waiting else "all picked up in time") +
                          f"; {len(alerts)} leak alerts; {len(passes)} visitor passes used at the gate",
                "detail_ar": f"استخدم التطبيق {len(active)} من {len(rs)} من السكان؛ {len(reqs)} طلبات، " +
                             (f"{len(waiting)} تنتظر أكثر من 4 ساعات" if waiting else "كلها استُلمت في الوقت") +
                             f"؛ {len(alerts)} تنبيهات تسريب؛ {len(passes)} تصاريح زوار استُخدمت عند البوابة"}

    async def _bursts(self, f: int, t: int) -> list[tuple[int, int]]:
        rows = await self.store.run(lambda: self.store.alarm_events(f - BURST_MS, t + 1, event="active", limit=50000))   # the window includes its end
        ts = sorted(iso_to_ms(r["ts"]) if isinstance(r["ts"], str) else int(r["ts"]) for r in rows)
        out, i = [], 0
        while i < len(ts):
            j = i
            while j + 1 < len(ts) and ts[j + 1] - ts[i] <= BURST_MS:
                j += 1
            if j - i + 1 >= BURST_N and ts[j] >= f:
                k = j
                while k + 1 < len(ts) and ts[k + 1] - ts[k] <= BURST_MS:      # the storm goes on: one burst
                    k += 1
                out.append((ts[i], ts[k]))
                i = k + 1
            else:
                i += 1
        return out

    async def _drafts(self, f: int, t: int) -> dict:
        drafts = await self.store.run(self.store.list_records, "ai_draft", None, 5000)
        mine = [d for d in drafts if f <= d.get("created_ms", 0) <= t]
        tri = [d for d in drafts if d["kind"] == "triage" and d.get("window_ms")]
        bursts = await self._bursts(f, t)
        uncovered = [b for b in bursts if not any(d["window_ms"][0] <= b[1] and d["window_ms"][1] >= b[0] for d in tri)]
        now = self.clock()
        waiting = [d["draft_id"] for d in mine if d["status"] == "draft" and now - d["created_ms"] > DRAFT_WAIT_MS]
        unnamed = [d["draft_id"] for d in mine if d["status"] != "draft" and (not d.get("decided_by") or d["decided_by"] == "ai-operations")]
        handovers = [d for d in mine if d["kind"] == "handover" and d["status"] == "approved"]
        by = {}
        for d in mine:
            by[d["kind"]] = by.get(d["kind"], 0) + 1
        ok = not uncovered and not waiting and not unnamed and bool(handovers)
        loc = lambda ms: datetime.fromtimestamp(ms / 1000, self.tz).strftime("%H:%M")      # noqa: E731
        return {"passed": ok, "facts": {"drafts": len(mine), "by_kind": by, "bursts": len(bursts), "bursts_without_triage": [f"{loc(a)}-{loc(b)}" for a, b in uncovered],
                                        "waiting_over_2h": waiting, "decided_without_a_person": unnamed, "handovers_approved": len(handovers),
                                        "approved": sum(d["status"] == "approved" for d in mine), "rejected": sum(d["status"] == "rejected" for d in mine)},
                "detail": f"{len(mine)} drafts ({', '.join(f'{k} {v}' for k, v in sorted(by.items())) or 'none'}); " +
                          (f"{len(bursts)} alarm bursts, " + (f"{len(uncovered)} without a triage draft" if uncovered else "each triaged") if bursts else "no alarm burst") +
                          (f"; {len(waiting)} waiting more than 2 hours" if waiting else "") + (f"; {len(unnamed)} decided without a person" if unnamed else "") +
                          f"; {len(handovers)} shift handovers approved",
                "detail_ar": f"{len(mine)} مسودات؛ " + ((f"{len(bursts)} موجات إنذارات، " + (f"{len(uncovered)} بلا فرز" if uncovered else "كلها فُرزت")) if bursts else "لا موجة إنذارات") +
                             (f"؛ {len(waiting)} تنتظر أكثر من ساعتين" if waiting else "") + (f"؛ {len(unnamed)} بلا قرار شخص" if unnamed else "") +
                             f"؛ اعتُمد {len(handovers)} تسليم وردية"}

    # ------------------------------------------------------------------------------------------ evidence criteria
    def _fresh(self, ev: dict | None, version: str) -> str | None:
        if not ev:
            return "not recorded yet"
        if self.clock() - ev["at"] > FRESH_MS:
            return "older than 30 days: run it again"
        if ev.get("version") != version:
            return f"recorded on version {ev.get('version')}, this installation runs {version}: run it again"
        return None

    def _load(self, ev: dict | None, version: str) -> dict:
        why = self._fresh(ev, version)
        if why:
            return {"passed": False, "detail": why, "detail_ar": "لم يُسجّل بعد أو قديم: أعد التشغيل", "facts": ev}
        bad = []
        if ev["concurrency"] < LOAD_RESIDENTS or ev["residents"] < LOAD_RESIDENTS:
            bad.append(f"{ev['concurrency']} at once, not {LOAD_RESIDENTS}")
        if ev["errors"]:
            bad.append(f"{ev['errors']} errors")
        if ev["p95_ms"] > LOAD_P95_MS:
            bad.append(f"95 % within {ev['p95_ms']:g} ms, not {LOAD_P95_MS}")
        if ev["signin_p95_ms"] > SIGNIN_P95_MS:
            bad.append(f"sign-ins 95 % within {ev['signin_p95_ms']:g} ms, not {SIGNIN_P95_MS}")
        if ev["server_seen"] < LOAD_RESIDENTS:
            bad.append(f"the server saw {ev['server_seen']} residents during the run, not {LOAD_RESIDENTS}")
        when = datetime.fromtimestamp(ev["started_ms"] / 1000, self.tz).strftime("%Y-%m-%d %H:%M")
        base = (f"{ev['concurrency']} residents at once ({ev['server_seen']} seen by the server), {ev['requests']:,} requests, {ev['errors']} errors; "
                f"95 % within {ev['p95_ms']:g} ms (99 % {ev['p99_ms']:g} ms), sign-ins 95 % within {ev['signin_p95_ms']:g} ms; {when}")
        return {"passed": not bad, "facts": ev, "detail": base + (" · " + "; ".join(bad) if bad else ""),
                "detail_ar": f"{ev['concurrency']} من السكان في وقت واحد، {ev['requests']:,} طلبات، {ev['errors']} أخطاء؛ 95 % خلال {ev['p95_ms']:g} م.ث" + (" · لم يتحقق" if bad else "")}

    def _security(self, ev: dict | None, version: str) -> dict:
        why = self._fresh(ev, version)
        if why:
            return {"passed": False, "detail": why, "detail_ar": "لم تُسجّل بعد أو قديمة: أعد التشغيل", "facts": None}
        got = {r["id"]: r["status"] for r in ev["results"]}
        missing = [k for k in SECURITY_CHECKS if k not in got]
        not_passed = [k for k in SECURITY_CHECKS if k in got and got[k] != "PASS"]
        ok = not missing and not not_passed and not ev["failed"]
        return {"passed": ok, "facts": {k: v for k, v in ev.items() if k != "results"},
                "detail": f"{ev['passed']} checks passed, {len(ev['failed'])} failed" + (f" ({', '.join(ev['failed'][:8])})" if ev["failed"] else "") +
                          (f"; not run: {', '.join(missing)}" if missing else "") + (f"; not passed: {', '.join(not_passed)}" if not_passed else ""),
                "detail_ar": f"نجح {ev['passed']} فحصاً، وفشل {len(ev['failed'])}" + ("؛ فحوص ناقصة" if missing or not_passed else "")}

    # ------------------------------------------------------------------------------------------ the gate
    async def gate(self, date: str | None = None) -> dict:
        from . import __version__
        f, t, label = self.window(date)
        rec = await self.record()
        ev = rec["evidence"]
        parts = [("secrets", "9.0", "Secrets sealed at rest", "الأسرار مختومة في التخزين", await self._secrets()),
                 ("portfolio", "9.1", "The portfolio kept up", "متابعة المحفظة", await self._portfolio(f, t)),
                 ("residents", "9.2", "Residents served", "خدمة السكان", await self._residents(f, t)),
                 ("drafts", "9.3", "AI drafts under a person's control", "مسودات الذكاء الاصطناعي تحت سيطرة شخص", await self._drafts(f, t)),
                 ("load", "load", f"{LOAD_RESIDENTS} residents at once", f"{LOAD_RESIDENTS} من السكان في وقت واحد", self._load(ev.get("load"), __version__)),
                 ("security", "security", "Security review of the new surfaces", "المراجعة الأمنية للواجهات الجديدة", self._security(ev.get("security"), __version__))]
        criteria = [{"id": i, "step": s, "name": n, "name_ar": na, **c} for i, s, n, na, c in parts]
        ready = all(c["passed"] for c in criteria)
        loc = lambda ms: datetime.fromtimestamp(ms / 1000, self.tz).strftime("%Y-%m-%d %H:%M")      # noqa: E731
        return {"gate": "Gate 9: Phase 9 done", "window": {"from": loc(f), "to": loc(t), "label": label, "from_ms": f, "to_ms": t},
                "criteria": criteria, "ready": ready, "signed": ready and bool(rec["signoffs"]), "signoffs": rec["signoffs"], "version": __version__,
                "evidence": {k: {kk: vv for kk, vv in v.items() if kk != "results"} for k, v in ev.items()}}

    async def sign(self, body: dict, who: dict, date: str | None = None) -> dict:
        g = await self.gate(date)
        if not g["ready"]:
            raise ApiError(409, "NOT_READY", "every criterion must pass before Gate 9 is signed: " +
                           ", ".join(c["name"] for c in g["criteria"] if not c["passed"]))
        name = str((body or {}).get("name") or "").strip()
        if len(name) < 2:
            raise ApiError(400, "BAD_REQUEST", "name")
        rec = await self.record()
        rec["signoffs"].append({"name": name[:80], "title": str(body.get("title") or "")[:80], "comment": str(body.get("comment") or "")[:500],
                                "user": who["user"], "at": self.clock(), "window": g["window"]["label"]})
        await self._save(rec)
        await self.store.run(self.store.audit, who["user"], "gate9.sign", "gate9", name[:80])
        return await self.gate(date)


WORDS = {"en": {"title": "Gate 9: Phase 9 done", "sub": "Opcare Data Acquisition Platform · version", "window": "The day judged",
                "verdict": "Verdict", "passed": "Passed and signed", "ready": "Ready to sign", "not": "Not yet", "criterion": "Criterion",
                "step": "Step", "result": "Result", "detail": "Detail", "yes": "Passed", "no": "Not passed", "evidence": "Evidence",
                "security": "Security review: the checks", "signoffs": "Sign-offs", "unsigned": "Not signed yet.",
                "made": "Made by the platform on", "check": "Check", "what": "What was attacked", "load": "Load run",
                "note": "Judged from the platform's own records for the day; the load run and the security review are evidence the server checked."},
         "ar": {"title": "البوابة 9: اكتمال المرحلة 9", "sub": "منصة أوبكير لاكتساب البيانات · الإصدار", "window": "اليوم الذي جرى تقييمه",
                "verdict": "النتيجة", "passed": "اجتيزت ووُقّعت", "ready": "جاهزة للتوقيع", "not": "لم تكتمل بعد", "criterion": "المعيار",
                "step": "الخطوة", "result": "النتيجة", "detail": "التفاصيل", "yes": "ناجح", "no": "غير ناجح", "evidence": "الأدلة",
                "security": "المراجعة الأمنية: الفحوص", "signoffs": "التوقيعات", "unsigned": "لم توقّع بعد.",
                "made": "أعدّتها المنصة في", "check": "الفحص", "what": "ما جرى اختباره", "load": "اختبار التحميل",
                "note": "جرى التقييم من سجلات المنصة لليوم؛ اختبار التحميل والمراجعة الأمنية أدلة تحقق منها الخادم."}}


def gate9_pdf(g: dict, lang: str = "en") -> bytes:
    """The Gate 9 report (A4), in English or Arabic, with the platform's report fonts."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from .report_files import FONTS, visual
    if "Plex" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("Plex", str(FONTS / "IBMPlexSansArabic-Regular.ttf"), shapable=False))
        pdfmetrics.registerFont(TTFont("Plex-Bold", str(FONTS / "IBMPlexSansArabic-Bold.ttf"), shapable=False))
    rtl = lang == "ar"
    W = WORDS["ar" if rtl else "en"]
    tx = lambda s: visual(str(s), rtl) if rtl else str(s)                       # noqa: E731
    al = 2 if rtl else 0
    NAVY, LINE, HEAD = colors.HexColor("#1F3B5C"), colors.HexColor("#C9D3DE"), colors.HexColor("#E8EEF8")
    GREEN, RED = colors.HexColor("#067647"), colors.HexColor("#B42318")
    st = {n: ParagraphStyle(n, fontName=f, fontSize=z, leading=z * 1.35, textColor=c, alignment=al)
          for n, f, z, c in (("body", "Plex", 9, colors.black), ("note", "Plex", 8, colors.HexColor("#4A5568")), ("title", "Plex-Bold", 18, NAVY),
                             ("h2", "Plex-Bold", 12, NAVY), ("cell", "Plex", 8, colors.black), ("head", "Plex-Bold", 8, NAVY),
                             ("ok", "Plex-Bold", 8, GREEN), ("bad", "Plex-Bold", 8, RED), ("big", "Plex-Bold", 14, NAVY))}
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=15 * mm, bottomMargin=15 * mm,
                            title=W["title"], author="Opcare DAQ")

    def table(rows, widths, styles=None):
        data = [[c if not isinstance(c, str) else Paragraph(tx(c), st["head" if i == 0 else "cell"]) for c in (r[::-1] if rtl else r)] for i, r in enumerate(rows)]
        tb = Table(data, colWidths=widths[::-1] if rtl else widths, hAlign="RIGHT" if rtl else "LEFT", repeatRows=1)
        tb.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), HEAD), ("GRID", (0, 0), (-1, -1), 0.4, LINE), ("VALIGN", (0, 0), (-1, -1), "TOP")] + (styles or [])))
        return tb
    verdict = W["passed"] if g["signed"] else W["ready"] if g["ready"] else W["not"]
    from .report_files import logo_flowable
    story = [logo_flowable(38, rtl), Spacer(1, 4 * mm), Paragraph(tx(W["title"]), st["title"]), Spacer(1, 2 * mm), Paragraph(tx(f"{W['sub']} {g['version']}"), st["note"]), Spacer(1, 5 * mm),
             table([[W["verdict"], W["window"]], [Paragraph(tx(verdict), st["big"]), f"{g['window']['from']} – {g['window']['to']}"]], [70 * mm, 110 * mm]),
             Spacer(1, 6 * mm)]
    rows = [[W["step"], W["criterion"], W["result"], W["detail"]]]
    for c in g["criteria"]:
        rows.append([c["step"], c["name_ar"] if rtl else c["name"], Paragraph(tx(W["yes"] if c["passed"] else W["no"]), st["ok" if c["passed"] else "bad"]),
                     c.get("detail_ar") if rtl and c.get("detail_ar") else c["detail"]])
    story += [table(rows, [18 * mm, 45 * mm, 22 * mm, 95 * mm]), Spacer(1, 2 * mm), Paragraph(tx(W["note"]), st["note"])]
    sec = next((c for c in g["criteria"] if c["id"] == "security"), None)
    results = g.get("_security_results") or []
    if sec and results:
        rows = [[W["check"], W["what"], W["result"]]] + [[r["id"], r["name"], r["status"]] for r in results]
        story += [Spacer(1, 6 * mm), Paragraph(tx(W["security"]), st["h2"]), Spacer(1, 2 * mm), table(rows, [18 * mm, 140 * mm, 22 * mm])]
    story += [Spacer(1, 6 * mm), Paragraph(tx(W["signoffs"]), st["h2"]), Spacer(1, 2 * mm)]
    if g["signoffs"]:
        for s in g["signoffs"]:
            when = time.strftime("%Y-%m-%d %H:%M", time.gmtime(s["at"] / 1000))
            story.append(Paragraph(tx(f"{s['name']}{', ' + s['title'] if s.get('title') else ''} · {when} UTC{' · ' + s['comment'] if s.get('comment') else ''}"), st["body"]))
    else:
        story.append(Paragraph(tx(W["unsigned"]), st["body"]))
    story += [Spacer(1, 6 * mm), Paragraph(tx(f"{W['made']} {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}"), st["note"])]
    doc.build(story)
    return buf.getvalue()
