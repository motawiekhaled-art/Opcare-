"""Measured benefit of the models in live use (roadmap Gate 6): water not lost to villa leaks found by the leak model,
and time saved by the operations assistant; month by month, against the targets, with the Gate 6 record.

Water (the 6.1 leak model)
    The old way, a villa leak is found when the monthly water bill shows it: the meters are read on the 1st, the bill
    reaches the resident `bill_delay_days` later and they call; the plumber fixes it `repair_days` after that. With the
    model, it is found at the end of the second night the water ran all night (the insight), and fixed `repair_days`
    later. Water lost = the leak's rate × the hours it ran. Live, a leak counts as saved water only when a work order
    on that villa was done (it was fixed): saved = rate × (when the old way would have fixed it − when it was fixed).
    Target: ≥ 50 % less water lost, ≥ 90 % of the leaks found within 48 hours of starting.

The operations assistant (6.3)
    The old way, a question is answered by finding it in the screens. Its time is estimated with the keystroke-level
    model (Card, Moran and Newell): for each kind of question, the clicks, the typing and the reading it takes
    (SCREEN_STEPS); on site it is replaced by the times people take. With the assistant: typing the question plus the
    measured answer time. The handover: typing it from the screens (looking up each fact, typing every character) against
    drafting it with the assistant and reading and correcting the draft.
    Targets: answers ≥ 3 × faster, ≥ 90 % right (GC.17), handover writing time halved.

Gate 6: one model in live use with a measured benefit. The record keeps the twin A/B results, the live months and
the sign-offs (name, role, comment, when).
"""
from __future__ import annotations

import io
import statistics
from datetime import date, datetime, timezone

from .services import ApiError
from .store import iso_to_ms, ms_to_iso, now_ms

H, D = 3_600_000, 86_400_000
CFG = {"bill_day": 1, "bill_delay_days": 5, "repair_days": 2, "water_price": None, "currency": "EGP",
       "screen_seconds_per_question": None}
TARGETS = {"water_reduction": 0.50, "found_within_48h": 0.90, "assistant_speedup": 3.0, "assistant_right": 0.90, "handover_ratio": 0.50}

# keystroke-level model operators (seconds): K a key (a 40-words-a-minute typist), P point with the mouse, B click,
# M think / find on the screen, R a page or query loading, READ a figure or a line
KLM = {"K": 0.28, "P": 1.1, "B": 0.2, "M": 1.35, "R": 1.0, "READ": 2.0}
# the screen path of each kind of question, as (operator, count)
SCREEN_STEPS = {
    "live": [("P", 2), ("B", 2), ("R", 1), ("M", 2), ("K", 8), ("R", 1), ("READ", 1)],                      # Live tab, search the tag, read
    "history": [("P", 5), ("B", 5), ("R", 3), ("M", 4), ("K", 18), ("READ", 3), ("M", 2)],                  # Trends: tag, the day, read min/max
    "alarms": [("P", 4), ("B", 4), ("R", 2), ("M", 4), ("K", 10), ("READ", 6), ("M", 2)],                  # Alarms or the journal, filter, count
    "maintenance": [("P", 4), ("B", 4), ("R", 2), ("M", 3), ("READ", 5), ("M", 2)],                        # Maintenance: work orders, due list
    "energy": [("P", 5), ("B", 5), ("R", 3), ("M", 4), ("K", 12), ("READ", 3), ("M", 2)],                  # Energy: meter, period, read
    "safety": [("P", 2), ("B", 2), ("M", 2), ("READ", 1)],
}
TYPE_QUESTION = lambda q: KLM["M"] + KLM["K"] * len(q)                                                      # noqa: E731


def screen_seconds(category: str) -> float:
    return round(sum(KLM[op] * n for op, n in SCREEN_STEPS.get(category, SCREEN_STEPS["live"])), 1)


def handover_manual_seconds(facts: int, chars: int) -> float:
    """Writing the handover from the screens: find each fact (a screen path of its own) and type every character."""
    return round(facts * (2 * KLM["P"] + 2 * KLM["B"] + KLM["R"] + KLM["M"] + KLM["READ"]) + chars * KLM["K"] + 3 * KLM["M"], 1)


def handover_assisted_seconds(draft_seconds: float, words: int, chars: int, edit_share: float = 0.10) -> float:
    """Drafting with the assistant: wait for the draft, read it (230 words a minute), correct a tenth of it."""
    return round(draft_seconds + KLM["P"] + KLM["B"] + words / 230 * 60 + edit_share * chars * KLM["K"] + 2 * KLM["M"], 1)


# ---------------------------------------------------------------------------------------------- water
def old_way_found(start_ms: int, tz, cfg: dict) -> int:
    """When the bill shows a leak that started at start_ms: the first meter reading after it, plus the bill's delay."""
    d = datetime.fromtimestamp(start_ms / 1000, tz).date()
    nxt = date(d.year + (d.month == 12), d.month % 12 + 1, cfg["bill_day"]) if d.day >= cfg["bill_day"] else date(d.year, d.month, cfg["bill_day"])
    read = int(datetime.combine(nxt, datetime.min.time(), tzinfo=tz).timestamp() * 1000)
    return read + int(cfg["bill_delay_days"] * D)


def water_ab(leaks: list[dict], found: dict, tz, cfg: dict | None = None, period: tuple[int, int] | None = None) -> dict:
    """The same leaks, the old way and with the model.

    leaks: [{target, start_ms, end_ms, rate_lph}] (a leak stops by itself at end_ms if nobody fixes it before);
    found: {(target, start_ms): found_ms} from the model (a leak the model did not find runs as the old way).
    period: only the leaks running in it, counted from its start (go-live)."""
    cfg = {**CFG, **(cfg or {})}
    rows = []
    for lk in leaks:
        s, e, rate = lk["start_ms"], lk["end_ms"], lk.get("rate_lph") or 0.0
        if period:
            if e <= period[0] or s >= period[1]:
                continue
            s, e = max(s, period[0]), min(e, period[1])
        old_found = old_way_found(s, tz, cfg)
        old_stop = min(e, old_found + int(cfg["repair_days"] * D))
        f = found.get((lk["target"], lk["start_ms"]))
        new_stop = min(e, f + int(cfg["repair_days"] * D)) if f is not None else old_stop
        new_stop = min(new_stop, old_stop)
        rows.append({"target": lk["target"], "start": ms_to_iso(s), "rate_lph": rate, "found_hours": None if f is None else round((f - s) / H, 1),
                     "old_found_days": round((old_found - s) / D, 1), "lost_old_m3": round(rate * (old_stop - s) / H / 1000, 2),
                     "lost_new_m3": round(rate * (new_stop - s) / H / 1000, 2), "known_before": bool(lk.get("known"))})
    lo, ln = sum(r["lost_old_m3"] for r in rows), sum(r["lost_new_m3"] for r in rows)
    fh = [r["found_hours"] for r in rows if r["found_hours"] is not None]
    new = [r for r in rows if not r["known_before"]]           # leaks that started in the period (not there before go-live)
    within = [r for r in new if r["found_hours"] is not None and r["found_hours"] <= 48]
    price = cfg.get("water_price")
    out = {"leaks": len(rows), "found": len(fh), "lost_old_m3": round(lo, 1), "lost_new_m3": round(ln, 1), "saved_m3": round(lo - ln, 1),
           "reduction": round(1 - ln / lo, 3) if lo else None, "median_found_hours": round(statistics.median(fh), 1) if fh else None,
           "new_leaks": len(new), "found_within_48h": round(len(within) / len(new), 3) if new else None,
           "saved_money": round((lo - ln) * price, 0) if price else None, "currency": cfg["currency"], "rows": rows, "assumptions": {k: cfg[k] for k in ("bill_day", "bill_delay_days", "repair_days")}}
    out["passed"] = bool(out["reduction"] is not None and out["reduction"] >= TARGETS["water_reduction"] and (out["found_within_48h"] or 0) >= TARGETS["found_within_48h"])
    return out


# ---------------------------------------------------------------------------------------------- the live service
class BenefitService:
    def __init__(self, store, platform, clock=now_ms):
        self.store, self.platform, self.clock = store, platform, clock
        self.settings = dict(CFG)
        self.record: dict = {"ab": None, "signatures": []}

    async def load(self) -> None:
        self.settings = {**CFG, **(await self.store.run(self.store.get_setting, "benefit") or {})}
        self.record = {"ab": None, "signatures": [], **(await self.store.run(self.store.get_setting, "gate6") or {})}

    def tz(self):
        return self.store.tz or timezone.utc

    def water_price(self) -> float | None:
        if self.settings.get("water_price"):
            return float(self.settings["water_price"])
        e = getattr(self.platform, "energy", None)
        for t in (getattr(e, "tariffs", {}) or {}).values():
            if t.get("utility") == "water":
                for c in t.get("classes") or []:
                    for b in c.get("blocks") or []:
                        if b.get("price"):
                            return float(b["price"])
        return None

    async def save_settings(self, body: dict, user: str) -> dict:
        if not isinstance(body, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        s = dict(self.settings)
        for k, lo, hi in (("bill_day", 1, 28), ("bill_delay_days", 0, 30), ("repair_days", 0, 30), ("water_price", 0, 10000), ("screen_seconds_per_question", 1, 3600)):
            if k in body:
                v = body[k]
                if v is not None and (not isinstance(v, (int, float)) or not lo <= v <= hi):
                    raise ApiError(400, "BAD_REQUEST", f"{k}: {lo} to {hi}")
                s[k] = v
        if "currency" in body:
            s["currency"] = str(body["currency"])[:8]
        self.settings = s
        await self.store.run(self.store.set_setting, "benefit", s, user)
        return s

    def month_bounds(self, month: str | None) -> tuple[str, int, int]:
        tz = self.tz()
        if month:
            try:
                y, m = (int(x) for x in month.split("-"))
                first = date(y, m, 1)
            except ValueError:
                raise ApiError(400, "BAD_REQUEST", "month: YYYY-MM") from None
        else:
            d = datetime.fromtimestamp(self.clock() / 1000, tz).date()
            first = d.replace(day=1)
        nxt = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
        return first.strftime("%Y-%m"), int(datetime.combine(first, datetime.min.time(), tzinfo=tz).timestamp() * 1000), \
            int(datetime.combine(nxt, datetime.min.time(), tzinfo=tz).timestamp() * 1000)

    async def water_month(self, f: int, t: int) -> dict:
        """Leaks the model found that were fixed: water and money not lost against finding them by the bill."""
        a = getattr(self.platform, "analytics", None)
        cfg = {**self.settings, "water_price": self.water_price()}
        rows = []
        wos = await self.store.run(lambda: self.store.work_orders(state="done", from_ms=f - 45 * D, to_ms=t + 45 * D, limit=5000))
        for i in (a.insights.values() if a else []):
            if i.get("kind") != "leak" or i.get("verdict") == "dismissed":
                continue
            ex = i.get("extra") or {}
            start = int(i["first_ms"])
            found = int(ex.get("found_ms") or start + 30 * H)
            if not f <= found < t:
                continue
            villa = i["target"]
            fix = next((w for w in sorted(wos, key=lambda w: w.get("closed_ms") or 0) if w.get("closed_ms") and w["closed_ms"] >= found and
                        (villa.lower() in (w.get("asset_id") or "").lower() or villa.lower() in (w.get("title") or "").lower())), None)
            rate = float(ex.get("lph") or 0)
            old_fix = old_way_found(start, self.tz(), cfg) + int(cfg["repair_days"] * D)
            saved = rate * max(0, old_fix - fix["closed_ms"]) / H / 1000 if fix else 0.0
            rows.append({"villa": villa, "started": ms_to_iso(start), "found": ms_to_iso(found), "found_hours": round((found - start) / H, 1),
                         "fixed": ms_to_iso(fix["closed_ms"]) if fix else None, "work_order": fix["wo_id"] if fix else None, "rate_lph": rate,
                         "old_way_fixed": ms_to_iso(old_fix), "saved_m3": round(saved, 1), "verdict": i.get("verdict")})
        saved = sum(r["saved_m3"] for r in rows)
        fh = [r["found_hours"] for r in rows]
        price = cfg["water_price"]
        return {"leaks_found": len(rows), "fixed": sum(1 for r in rows if r["fixed"]), "saved_m3": round(saved, 1),
                "saved_money": round(saved * price) if price else None, "currency": cfg["currency"], "water_price": price,
                "median_found_hours": round(statistics.median(fh), 1) if fh else None,
                "found_within_48h": round(sum(1 for x in fh if x <= 48) / len(fh), 3) if fh else None, "leaks": rows}

    async def assistant_month(self, f: int, t: int) -> dict:
        docs = await self.store.run(self.store.analytics_docs, "assistant")
        turns = [x for d in docs for x in d.get("turns", []) if f <= iso_to_ms(x["at"]) < t]
        per_q = self.settings.get("screen_seconds_per_question") or (self.record.get("ab") or {}).get("assistant", {}).get("screen_seconds_median") \
            or round(statistics.median(screen_seconds(c) for c in SCREEN_STEPS if c != "safety"), 1)
        secs = [x["seconds"] for x in turns]
        marked = [x for x in turns if x.get("feedback")]
        right = sum(1 for x in marked if x["feedback"]["verdict"] == "right")
        saved = sum(max(0.0, per_q - TYPE_QUESTION(x["question"]) - x["seconds"]) for x in turns)
        # handovers: drafted vs written by hand; minutes from the end of the shift to the signature
        prod = getattr(self.platform, "production", None)
        drafted, plain = [], []
        if prod:
            for key, s in prod.signoffs.items():
                at = iso_to_ms(s["at"])
                if not f <= at < t:
                    continue
                area, day, shift = key.split("|")
                try:
                    sh = prod.shift_bounds(area, day, shift)
                except Exception:                           # noqa: BLE001 - an area that was removed since
                    continue
                mins = max(0.0, (at - sh["to_ms"]) / 60000)
                (drafted if s.get("handover") and prod.drafts.get(key, {}).get("generated") else plain).append(mins)
        return {"questions": len(turns), "marked": len(marked), "right_share": round(right / len(marked), 3) if marked else None,
                "median_answer_seconds": round(statistics.median(secs), 1) if secs else None, "screen_seconds_per_question": per_q,
                "hours_saved": round(saved / 3600, 2), "unverified_answers": sum(1 for x in turns if not x.get("verified", True)),
                "handovers_drafted": len(drafted), "handovers_by_hand": len(plain),
                "minutes_to_sign_drafted": round(statistics.median(drafted), 1) if drafted else None,
                "minutes_to_sign_by_hand": round(statistics.median(plain), 1) if plain else None}

    async def month(self, month: str | None = None) -> dict:
        m, f, t = self.month_bounds(month)
        return {"month": m, "from": ms_to_iso(f), "to": ms_to_iso(t), "water": await self.water_month(f, t), "assistant": await self.assistant_month(f, t),
                "targets": TARGETS, "settings": self.settings}

    # -- the Gate 6 record
    def gate(self) -> dict:
        ab = self.record.get("ab") or {}
        w, a = ab.get("water") or {}, ab.get("assistant") or {}
        checks = [
            {"id": "W1", "what": "Water lost to villa leaks, with the model against the old way (twin A/B)", "target": f"≥ {round(100 * TARGETS['water_reduction'])} % less",
             "value": None if w.get("reduction") is None else f"{round(100 * w['reduction'])} % less", "passed": None if not w else (w.get("reduction") or 0) >= TARGETS["water_reduction"]},
            {"id": "W2", "what": "New leaks found within 48 hours (twin)", "target": f"≥ {round(100 * TARGETS['found_within_48h'])} %",
             "value": None if w.get("found_within_48h") is None else f"{round(100 * w['found_within_48h'])} %", "passed": None if not w else (w.get("found_within_48h") or 0) >= TARGETS["found_within_48h"]},
            {"id": "A1", "what": "Answers against finding them in the screens (twin A/B)", "target": f"≥ {TARGETS['assistant_speedup']:g} × faster",
             "value": None if a.get("speedup") is None else f"{a['speedup']:g} × faster", "passed": None if a.get("speedup") is None else a["speedup"] >= TARGETS["assistant_speedup"]},
            {"id": "A2", "what": "Answers right (GC.17, 50 questions)", "target": f"≥ {round(100 * TARGETS['assistant_right'])} %",
             "value": None if a.get("right_share") is None else f"{round(100 * a['right_share'])} %", "passed": None if a.get("right_share") is None or not a.get("real_model") else a["right_share"] >= TARGETS["assistant_right"]},
            {"id": "A3", "what": "Handover writing time with the draft against by hand (twin)", "target": f"≤ {round(100 * TARGETS['handover_ratio'])} %",
             "value": None if a.get("handover_ratio") is None else f"{round(100 * a['handover_ratio'])} %", "passed": None if a.get("handover_ratio") is None else a["handover_ratio"] <= TARGETS["handover_ratio"]},
        ]
        water_ok = all(c["passed"] for c in checks if c["id"].startswith("W"))
        asst_ok = all(c["passed"] for c in checks if c["id"].startswith("A"))
        return {"checks": checks, "water_passed": water_ok, "assistant_passed": asst_ok, "passed": bool(water_ok or asst_ok),
                "rule": "Gate 6 passes when at least one model meets all its checks; the site's before/after confirms it",
                "ab": {k: v for k, v in ab.items() if k != "water_rows"}, "signatures": self.record.get("signatures", [])}

    async def save_ab(self, body: dict, user: str) -> dict:
        if not isinstance(body, dict) or not ({"water", "assistant"} & set(body)):
            raise ApiError(400, "BAD_REQUEST", "the twin A/B result (pilots/gated-community/gate6_ab.py writes one): water and/or assistant")
        ab = dict(self.record.get("ab") or {})
        for k in ("water", "assistant", "period", "history"):
            if k in body:
                v = body[k]
                ab[k] = {kk: vv for kk, vv in v.items() if kk != "rows"} if isinstance(v, dict) else v
        ab["saved"], ab["saved_by"] = ms_to_iso(self.clock()), user
        self.record["ab"] = ab
        self.record["signatures"] = []                     # new evidence: signed again
        await self.store.run(self.store.set_setting, "gate6", self.record, user)
        await self.store.run(self.store.audit, user, "gate6.ab", "gate6", f"water={bool(ab.get('water'))} assistant={bool(ab.get('assistant'))}")
        return self.gate()

    async def sign(self, body: dict, user: str, role: str) -> dict:
        if not self.record.get("ab"):
            raise ApiError(409, "NO_EVIDENCE", "no A/B result yet: save the twin A/B first")
        name = str((body or {}).get("name") or "").strip()
        title = str((body or {}).get("title") or "").strip()
        if len(name) < 3 or len(title) < 2:
            raise ApiError(400, "BAD_REQUEST", "name and title of the person signing")
        sig = {"name": name[:80], "title": title[:80], "user": user, "role": role, "comment": str((body or {}).get("comment") or "")[:500],
               "at": ms_to_iso(self.clock()), "passed": self.gate()["passed"]}
        self.record.setdefault("signatures", []).append(sig)
        await self.store.run(self.store.set_setting, "gate6", self.record, user)
        await self.store.run(self.store.audit, user, "gate6.sign", "gate6", f"{name} ({title})")
        return self.gate()

    async def pdf(self, month: str | None = None) -> bytes:
        """The month's benefit report with the Gate 6 record (A4, reportlab)."""
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
        from .report_files import FONTS
        if "Plex" not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont("Plex", str(FONTS / "IBMPlexSansArabic-Regular.ttf"), shapable=False))
            pdfmetrics.registerFont(TTFont("Plex-Bold", str(FONTS / "IBMPlexSansArabic-Bold.ttf"), shapable=False))
        NAVY, LINE, HEAD = colors.HexColor("#1F3B5C"), colors.HexColor("#C9D3DE"), colors.HexColor("#E8EEF8")
        st = {n: ParagraphStyle(n, fontName=f, fontSize=z, leading=z * 1.3, textColor=c, spaceAfter=a)
              for n, f, z, c, a in (("body", "Plex", 9, colors.black, 4), ("note", "Plex", 8, colors.HexColor("#4A5568"), 4), ("title", "Plex-Bold", 20, NAVY, 6),
                                     ("h2", "Plex-Bold", 12, NAVY, 4), ("h3", "Plex-Bold", 10, NAVY, 3), ("cell", "Plex", 8, colors.black, 0), ("head", "Plex-Bold", 8, NAVY, 0))}
        mo = await self.month(month)
        g = self.gate()
        buf = io.BytesIO()
        doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm, bottomMargin=16 * mm,
                                title=f"Benefit report {mo['month']}", author="Opcare DAQ")
        w, a = mo["water"], mo["assistant"]

        def table(rows, widths):
            data = [[Paragraph(str(c), st["head" if i == 0 else "cell"]) if not hasattr(c, "wrap") else c for c in r] for i, r in enumerate(rows)]
            tb = Table(data, colWidths=widths, hAlign="LEFT")
            tb.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), HEAD), ("GRID", (0, 0), (-1, -1), 0.4, LINE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                    ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
            return tb
        fmt = lambda v, u="": "—" if v is None else f"{v:,}{u}" if isinstance(v, (int, float)) else str(v)   # noqa: E731
        pct = lambda v: "—" if v is None else f"{round(100 * v)} %"                                          # noqa: E731
        story = [Paragraph(f"Measured benefit — {mo['month']}", st["title"]),
                 Paragraph("Models in live use and what they saved this month, against the targets of Gate 6.", st["body"]), Spacer(1, 4 * mm),
                 Paragraph("Water: villa leaks found by the leak model", st["h2"]),
                 table([["Leaks found", "Fixed", "Water saved", "Money saved", "Median time to find", "Found within 48 h"],
                        [fmt(w["leaks_found"]), fmt(w["fixed"]), fmt(w["saved_m3"], " m³"), fmt(w["saved_money"], f" {w['currency']}"),
                         fmt(w["median_found_hours"], " h"), pct(w["found_within_48h"])]], [29 * mm] * 6),
                 Spacer(1, 1.5 * mm),
                 Paragraph(f"Saved = the leak's night flow × the time between its repair and when the monthly bill would have shown it "
                           f"(meters read on day {self.settings['bill_day']}, the bill {self.settings['bill_delay_days']} days later, the repair {self.settings['repair_days']} days after). "
                           "Only leaks fixed by a work order count.", st["note"]),
                 Spacer(1, 3 * mm), Paragraph("Operations assistant", st["h2"]),
                 table([["Questions", "Marked right", "Median answer", "Hours saved", "Handovers drafted", "Minutes to sign: drafted / by hand"],
                        [fmt(a["questions"]), pct(a["right_share"]), fmt(a["median_answer_seconds"], " s"), fmt(a["hours_saved"]), fmt(a["handovers_drafted"]),
                         f"{fmt(a['minutes_to_sign_drafted'])} / {fmt(a['minutes_to_sign_by_hand'])}"]], [29 * mm] * 6),
                 Spacer(1, 1.5 * mm),
                 Paragraph(f"Hours saved: each answer against {a['screen_seconds_per_question']} s to find it in the screens, less the time to type the question and wait.", st["note"]),
                 Spacer(1, 4 * mm), Paragraph("Gate 6: one model in live use with a measured benefit", st["h2"]),
                 table([["Check", "Target", "Result", ""]] + [[c["what"], c["target"], c["value"] or "not measured yet",
                                                              "pass" if c["passed"] else "—" if c["passed"] is None else "fail"] for c in g["checks"]],
                       [88 * mm, 30 * mm, 38 * mm, 18 * mm]),
                 Spacer(1, 1.5 * mm), Paragraph(f"{g['rule']}. Overall: <b>{'PASSED' if g['passed'] else 'not passed'}</b> on the twin.", st["body"]),
                 Spacer(1, 3 * mm), Paragraph("Signed", st["h3"])]
        sigs = g["signatures"] or []
        story.append(table([["Name", "Title", "When", "Comment"]] + ([[s["name"], s["title"], s["at"][:16].replace("T", " "), s.get("comment") or ""] for s in sigs] or [["—", "", "", ""]]),
                           [40 * mm, 36 * mm, 30 * mm, 68 * mm]))
        doc.build(story)
        return buf.getvalue()
