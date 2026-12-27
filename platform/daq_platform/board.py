"""The owners' association board's view of its compound: money, utilities and service, month by month, and the monthly
board pack (PDF, English or Arabic).

- Collections: what was issued and paid, the collection rate, what is owed by age (fees.py).
- Budget against actual: the association's yearly budget per category and month; actual income from paid charges
  (service charges and other fees; utility bills), actual expenses from the utility's bills for the compound's supply
  meters (energy.py) and from the expenses the association types in (maintenance, security, cleaning, …).
- Utility losses: for each utility the association resells, what the compound bought (the utility's bills for the
  supply meters, by the month their reading period ends in) against what it billed to the villas (the month's issued
  utility bill run); the difference is network loss, theft or meters not read.
- Residents' requests: how many came in, how many were done, the median time to close and the share within the
  association's service level (hours), and those open past it now.
"""
from __future__ import annotations

import io
import re
import secrets
import statistics
import time
from datetime import date, datetime

from .payments import egp, piastres
from .services import ApiError

INCOME = (("service", "Service charges and fees", "رسوم الخدمة والرسوم الأخرى"), ("utilities", "Utility bills to villas", "فواتير المرافق للفيلات"))
EXPENSE = (("electricity", "Electricity bought", "الكهرباء المشتراة"), ("water", "Water bought", "المياه المشتراة"), ("gas", "Gas bought", "الغاز المشترى"),
           ("maintenance", "Maintenance and repairs", "الصيانة والإصلاحات"), ("security", "Security", "الأمن"),
           ("cleaning", "Cleaning and landscaping", "النظافة وتنسيق الحدائق"), ("staff", "Staff and administration", "العاملون والإدارة"),
           ("other", "Other", "أخرى"))
CATS = {k: (en, ar, kind) for kind, rows in (("income", INCOME), ("expense", EXPENSE)) for k, en, ar in rows}
UTIL = ("electricity", "water", "gas")


def _month(s: str | None, today: date) -> str:
    if not s:
        return today.strftime("%Y-%m")
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", str(s)):
        raise ApiError(400, "BAD_REQUEST", "month: YYYY-MM")
    return str(s)


class Board:
    def __init__(self, store, platform, clock=lambda: int(time.time() * 1000)):
        self.store, self.p, self.clock = store, platform, clock

    @property
    def tz(self):
        return self.p.performance.tz

    def today(self) -> date:
        return datetime.fromtimestamp(self.clock() / 1000, self.tz).date()

    def _ym(self, ms: int) -> str:
        return datetime.fromtimestamp(ms / 1000, self.tz).strftime("%Y-%m")

    # -- settings, budget, expenses
    async def settings(self, site: str) -> dict:
        doc = await self.store.run(self.store.get_record, "board_settings", site) or {}
        return {"site": site, "sla_hours": doc.get("sla_hours", 72), "supply_meters": doc.get("supply_meters") or {u: [] for u in UTIL}}

    async def save_settings(self, site: str, body: dict, user: str) -> dict:
        body = body if isinstance(body, dict) else {}
        sla = int(body.get("sla_hours") or 72)
        if not 1 <= sla <= 24 * 30:
            raise ApiError(400, "BAD_REQUEST", "sla_hours: 1 to 720")
        meters = body.get("supply_meters") or {}
        if not isinstance(meters, dict):
            raise ApiError(400, "BAD_REQUEST", "supply_meters: {electricity: [meter ids], water: [...], gas: [...]}")
        known = self.p.energy.meters
        out = {}
        for u in UTIL:
            ids = meters.get(u) or []
            ids = [i.strip() for i in (ids if isinstance(ids, list) else str(ids).split(",")) if str(i).strip()]
            bad = [i for i in ids if i not in known or known[i]["utility"] != u]
            if bad:
                raise ApiError(400, "BAD_REQUEST", f"supply_meters.{u}: not {u} meters: {', '.join(bad)}")
            out[u] = ids
        doc = {"site": site, "sla_hours": sla, "supply_meters": out}
        await self.store.run(self.store.save_record, "board_settings", site, site, doc)
        await self.store.run(self.store.audit, user, "board.settings", site, f"SLA {sla} h")
        return await self.settings(site)

    async def budget(self, site: str, year: int) -> dict:
        doc = await self.store.run(self.store.get_record, "board_budget", f"{site}-{year}")
        lines = {k: [0.0] * 12 for k in CATS}
        for k, v in ((doc or {}).get("lines") or {}).items():
            if k in lines:
                lines[k] = [float(x or 0) for x in v][:12] + [0.0] * (12 - len(v))
        return {"site": site, "year": year, "lines": lines}

    async def save_budget(self, site: str, year: int, body: dict, user: str) -> dict:
        body = body if isinstance(body, dict) else {}
        if not 2020 <= year <= 2100:
            raise ApiError(400, "BAD_REQUEST", "year")
        lines = {}
        for k, v in (body.get("lines") or {}).items():
            if k not in CATS:
                raise ApiError(400, "BAD_REQUEST", f"lines.{k}: one of {', '.join(CATS)}")
            if isinstance(v, (int, float, str)):                  # one yearly figure: spread evenly over the months
                total = float(v or 0)
                v = [round(total / 12, 2)] * 12
            if not isinstance(v, list) or len(v) != 12:
                raise ApiError(400, "BAD_REQUEST", f"lines.{k}: 12 monthly amounts (EGP) or one yearly amount")
            try:
                v = [round(float(x or 0), 2) for x in v]
            except (TypeError, ValueError):
                raise ApiError(400, "BAD_REQUEST", f"lines.{k}: amounts in EGP") from None
            if any(x < 0 or x > 1e9 for x in v):
                raise ApiError(400, "BAD_REQUEST", f"lines.{k}: 0 or more")
            lines[k] = v
        await self.store.run(self.store.save_record, "board_budget", f"{site}-{year}", site, {"site": site, "year": year, "lines": lines})
        await self.store.run(self.store.audit, user, "board.budget", f"{site}-{year}", f"{len(lines)} lines")
        return await self.budget(site, year)

    async def expenses(self, site: str, month: str | None = None) -> list[dict]:
        rows = await self.store.run(self.store.list_records, "board_expense", site, 20000)
        if month:
            rows = [x for x in rows if x["date"].startswith(month)]
        return sorted(rows, key=lambda x: x["date"], reverse=True)

    async def add_expense(self, site: str, body: dict, user: str) -> dict:
        body = body if isinstance(body, dict) else {}
        cat = body.get("category")
        if cat not in CATS or CATS[cat][2] != "expense" or cat in UTIL:
            raise ApiError(400, "BAD_REQUEST", "category: " + ", ".join(k for k, (_, _, kind) in CATS.items() if kind == "expense" and k not in UTIL)
                           + " (utilities come from the utility's bills)")
        try:
            d = date.fromisoformat(str(body.get("date"))).isoformat()
        except ValueError:
            raise ApiError(400, "BAD_REQUEST", "date: YYYY-MM-DD") from None
        doc = {"expense_id": f"ex-{secrets.token_hex(5)}", "site": site, "category": cat, "date": d, "amount_pt": piastres(body.get("amount")),
               "note": str(body.get("note") or "").strip()[:200], "document": str(body.get("document") or "").strip()[:80], "by": user, "at": self.clock()}
        await self.store.run(self.store.save_record, "board_expense", doc["expense_id"], site, doc)
        await self.store.run(self.store.audit, user, "board.expense", doc["expense_id"], f"{cat} {egp(doc['amount_pt'])} EGP {d}")
        return doc

    async def delete_expense(self, eid: str, user: str) -> str:
        doc = await self.store.run(self.store.get_record, "board_expense", eid)
        if not doc:
            raise ApiError(404, "NOT_FOUND", f"no expense {eid}")
        await self.store.run(self.store.delete_record, "board_expense", eid)
        await self.store.run(self.store.audit, user, "board.expense-delete", eid, "")
        return doc["site"]

    # -- the month
    async def month(self, site: str, month: str | None = None) -> dict:
        today = self.today()
        m = _month(month, today)
        year = int(m[:4])
        st = await self.settings(site)
        bud = await self.budget(site, year)
        charges = [c for c in await self.store.run(self.store.list_records, "resident_charge", None, 100_000) if c["site"] == site]
        actual = {ym: {k: 0 for k in CATS} for ym in (f"{year}-{i:02d}" for i in range(1, 13))}
        for c in charges:
            if c["state"] == "paid" and c.get("paid_at"):
                ym = self._ym(c["paid_at"])
                if ym in actual:
                    actual[ym]["utilities" if c.get("kind") == "utility" else "service"] += c["amount_pt"]
        for x in await self.expenses(site):
            if x["date"][:7] in actual:
                actual[x["date"][:7]][x["category"]] += x["amount_pt"]
        bought = {u: {} for u in UTIL}                              # month → (quantity, piastres)
        for u in UTIL:
            for mid in st["supply_meters"].get(u, []):
                for b in self.p.energy.bills.values():
                    if b["meter_id"] != mid:
                        continue
                    ym = str(b["to"])[:7]
                    q, a = bought[u].get(ym, (0.0, 0))
                    bought[u][ym] = (q + float(b.get("quantity") or 0), a + int(round(float(b.get("amount") or 0) * 100)))
                    if ym in actual:
                        actual[ym][u] += int(round(float(b.get("amount") or 0) * 100))
        mi = int(m[5:]) - 1
        rows = []
        for k, (en, ar, kind) in CATS.items():
            b_m, b_ytd = bud["lines"][k][mi], sum(bud["lines"][k][: mi + 1])
            a_m = actual[m][k] / 100
            a_ytd = sum(actual[f"{year}-{i:02d}"][k] for i in range(1, mi + 2)) / 100
            if b_m or b_ytd or a_m or a_ytd:
                rows.append({"category": k, "name": en, "name_ar": ar, "kind": kind, "budget": round(b_m, 2), "actual": round(a_m, 2),
                             "budget_ytd": round(b_ytd, 2), "actual_ytd": round(a_ytd, 2),
                             "variance_ytd": round((a_ytd - b_ytd) if kind == "income" else (b_ytd - a_ytd), 2)})     # + is good
        tot = lambda kind, key: round(sum(r[key] for r in rows if r["kind"] == kind), 2)       # noqa: E731
        totals = {f"{kind}_{key}": tot(kind, key) for kind in ("income", "expense") for key in ("budget", "actual", "budget_ytd", "actual_ytd")}
        totals["net_ytd"] = round(totals["income_actual_ytd"] - totals["expense_actual_ytd"], 2)
        totals["net_budget_ytd"] = round(totals["income_budget_ytd"] - totals["expense_budget_ytd"], 2)
        # losses: bought against billed to the villas in the month's issued bill run
        run = await self.store.run(self.store.get_record, "bill_run", f"{site}-{m}")
        losses = []
        for u in UTIL:
            q_bought = bought[u].get(m, (0.0, 0))[0]
            billed = None
            if run and run.get("state") == "issued":
                billed = sum((ln.get("override") if ln.get("override") is not None else ln.get("use")) or 0
                             for ln in run["lines"] if ln["utility"] == u and not ln.get("excluded"))
            if q_bought or billed:
                unit = "kWh" if u == "electricity" else "m³"
                losses.append({"utility": u, "unit": unit, "bought": round(q_bought, 1), "billed": None if billed is None else round(billed, 1),
                               "loss": None if billed is None or not q_bought else round(q_bought - billed, 1),
                               "loss_pct": None if billed is None or not q_bought else round(100 * (q_bought - billed) / q_bought, 1)})
        # residents' requests
        lo = int(datetime(int(m[:4]), int(m[5:]), 1, tzinfo=self.tz).timestamp() * 1000)
        nxt = date(int(m[:4]) + (1 if m[5:] == "12" else 0), 1 if m[5:] == "12" else int(m[5:]) + 1, 1)
        hi = int(datetime(nxt.year, nxt.month, 1, tzinfo=self.tz).timestamp() * 1000)
        site_villas = set(await self.p.payments.villas_of_site(site))
        wos = [w for w in await self.store.run(lambda: self.store.work_orders(limit=20000)) if w.get("resident") and w.get("asset_id") in site_villas]
        sla_ms = st["sla_hours"] * 3_600_000
        came = [w for w in wos if lo <= w["created_ms"] < hi]
        done = [w for w in came if w.get("closed_ms") and w.get("state") == "done"]            # cancelled requests are not "done"
        hours = [(w["closed_ms"] - w["created_ms"]) / 3_600_000 for w in done]
        now = self.clock()
        late_open = [w for w in wos if not w.get("closed_ms") and now - w["created_ms"] > sla_ms]
        requests = {"received": len(came), "done": len(done), "median_hours": round(statistics.median(hours), 1) if hours else None,
                    "within_sla_pct": round(100 * sum(1 for h in hours if h <= st["sla_hours"]) / len(hours), 1) if hours else None,
                    "sla_hours": st["sla_hours"], "open_past_sla": len(late_open),
                    "oldest_open": [{"wo_id": w["wo_id"], "title": w["title"], "villa": w.get("asset_id"), "days": round((now - w["created_ms"]) / 86_400_000, 1)}
                                    for w in sorted(late_open, key=lambda w: w["created_ms"])[:5]]}
        col = await self.p.fees.collections(site, f"{year}-01", m)
        col.pop("_charges", None)
        this = next((x for x in col["months"] if x["month"] == m), None)
        return {"site": site, "month": m, "year": year, "budget": rows, "totals": totals, "losses": losses, "requests": requests,
                "collections": {"month_issued": this["issued"] if this else "0.00", "month_paid": this["paid"] if this else "0.00",
                                "month_rate": this["rate"] if this else None, "ytd_rate": col["rate"], "outstanding": col["outstanding_total"],
                                "aging": col["aging"], "owing_villas": len(col["owing"])}}

    # -- the board pack
    def pack_pdf(self, rep: dict, site_name: str, lang: str = "en") -> bytes:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
        from .report_files import FONTS, logo_flowable, rtl_markup
        from .billing import AR_MONTHS
        if "Plex" not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont("Plex", str(FONTS / "IBMPlexSansArabic-Regular.ttf"), shapable=False))
            pdfmetrics.registerFont(TTFont("Plex-Bold", str(FONTS / "IBMPlexSansArabic-Bold.ttf"), shapable=False))
        ar = lang == "ar"
        T = PACK_AR if ar else PACK_EN
        al = 2 if ar else 0
        TEXT_W = 180 * mm

        def tx(s, style="p", width=TEXT_W):
            if ar:
                return rtl_markup(str(s), sty[style].fontName, sty[style].fontSize, width)
            return str(s).replace("&", "&amp;").replace("<", "&lt;")
        NAVY, BLUE, LIGHT = colors.HexColor("#0B1F4D"), colors.HexColor("#0A6FC2"), colors.HexColor("#EAF1FA")
        sty = {n: ParagraphStyle(n, fontName=f, fontSize=z, leading=z * 1.35, textColor=c, alignment=al)
               for n, f, z, c in (("h1", "Plex-Bold", 18, NAVY), ("h2", "Plex-Bold", 12.5, NAVY), ("p", "Plex", 9.5, colors.black),
                                  ("small", "Plex", 8, colors.HexColor("#4A5568")), ("cell", "Plex", 8.5, colors.black), ("head", "Plex-Bold", 8.5, colors.white))}
        def num(v):
            if v is None:
                return "—"
            if not isinstance(v, (int, float)):
                return str(v)
            t = f"{abs(v):,.0f}" if abs(v) >= 100 else f"{abs(v):,.1f}" if isinstance(v, float) else str(abs(v))
            return f"({t})" if v < 0 else t                  # accounting brackets: read the same in Arabic and English

        def table(head, rows, widths):
            data = [[Paragraph(tx(h, "head", w * mm - 8), sty["head"]) for h, w in zip(head, widths)]] + \
                [[Paragraph(tx(num(c) if not isinstance(c, str) else c, "cell", w * mm - 8), sty["cell"]) for c, w in zip(r, widths)] for r in rows]
            if ar:
                data = [r[::-1] for r in data]
                widths = widths[::-1]
            t = Table(data, colWidths=[w * mm for w in widths], repeatRows=1)
            t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), NAVY), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, LIGHT]),
                                   ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#c9d6e6")), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
            return t
        y, mo = int(rep["month"][:4]), int(rep["month"][5:])
        month_name = f"{AR_MONTHS[mo - 1]} {y}" if ar else date(y, mo, 1).strftime("%B %Y")
        tt, c, rq = rep["totals"], rep["collections"], rep["requests"]
        story = [logo_flowable(36, ar), Spacer(1, 4 * mm), Paragraph(tx(T["title"], "h1"), sty["h1"]), Paragraph(tx(f"{site_name} · {month_name}", "h2"), sty["h2"]), Spacer(1, 4 * mm)]
        key = [(T["k_rate"], f"{c['month_rate'] if c['month_rate'] is not None else '—'}%"), (T["k_ytd"], f"{c['ytd_rate'] if c['ytd_rate'] is not None else '—'}%"),
               (T["k_owed"], f"{float(c['outstanding']):,.0f} {T['egp']}"), (T["k_net"], f"{tt['net_ytd']:,.0f} {T['egp']}"),
               (T["k_sla"], f"{rq['within_sla_pct'] if rq['within_sla_pct'] is not None else '—'}%")]
        story += [table([k for k, _ in key], [[v for _, v in key]], [36] * 5), Spacer(1, 6 * mm)]
        story += [Paragraph(tx(T["s_budget"], "h2"), sty["h2"]),
                  table(T["h_budget"], [[r["name_ar"] if ar else r["name"], T[r["kind"]], r["budget"], r["actual"], r["budget_ytd"], r["actual_ytd"], r["variance_ytd"]]
                                        for r in rep["budget"]] + [[T["net"], "", tt["income_budget"] - tt["expense_budget"], tt["income_actual"] - tt["expense_actual"],
                                                                     tt["net_budget_ytd"], tt["net_ytd"], round(tt["net_ytd"] - tt["net_budget_ytd"], 2)]],
                        [40, 15, 22, 22, 26, 26, 29]),
                  Paragraph(tx(T["n_budget"], "small"), sty["small"]), Spacer(1, 6 * mm)]
        story += [Paragraph(tx(T["s_collect"], "h2"), sty["h2"]),
                  Paragraph(tx(T["p_collect"].format(issued=float(c["month_issued"]), paid=float(c["month_paid"]), owed=float(c["outstanding"]), villas=c["owing_villas"])), sty["p"]),
                  table([T["age_" + k.replace(" ", "_").replace("-", "_")] for k in c["aging"]], [[float(v) for v in c["aging"].values()]], [36] * 5), Spacer(1, 6 * mm)]
        if rep["losses"]:
            story += [Paragraph(tx(T["s_losses"], "h2"), sty["h2"]),
                      table(T["h_losses"], [[T["u_" + x["utility"]], f"{num(x['bought'])} {x['unit']}", "—" if x["billed"] is None else f"{num(x['billed'])} {x['unit']}",
                                             "—" if x["loss"] is None else f"{num(x['loss'])} {x['unit']}", "—" if x["loss_pct"] is None else f"{x['loss_pct']}%"]
                                            for x in rep["losses"]], [36, 36, 36, 36, 36]),
                      Paragraph(tx(T["n_losses"], "small"), sty["small"]), Spacer(1, 6 * mm)]
        story += [Paragraph(tx(T["s_requests"], "h2"), sty["h2"]),
                  Paragraph(tx(T["p_requests"].format(received=rq["received"], done=rq["done"], median="—" if rq["median_hours"] is None else rq["median_hours"],
                                                      sla=rq["sla_hours"], pct="—" if rq["within_sla_pct"] is None else rq["within_sla_pct"], late=rq["open_past_sla"])), sty["p"])]
        if rq["oldest_open"]:
            story.append(table(T["h_open"], [[f"#{w['wo_id']}", w["title"], w["villa"], w["days"]] for w in rq["oldest_open"]], [18, 90, 40, 32]))
        story += [Spacer(1, 8 * mm), Paragraph(tx(T["foot"].format(at=datetime.fromtimestamp(self.clock() / 1000, self.tz).strftime("%Y-%m-%d %H:%M")), "small"), sty["small"])]
        buf = io.BytesIO()
        SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=14 * mm, bottomMargin=14 * mm, title=T["title"], author=site_name).build(story)
        return buf.getvalue()


PACK_EN = {"egp": "EGP", "title": "Board pack", "k_rate": "Collected this month", "k_ytd": "Collected this year", "k_owed": "Owed today", "k_net": "Net this year",
           "k_sla": "Requests within service level", "s_budget": "Budget against actual (EGP)",
           "h_budget": ["Category", "Kind", "Budget, month", "Actual, month", "Budget, year to date", "Actual, year to date", "Better (+) / worse (−)"],
           "income": "Income", "expense": "Expense", "net": "Net (income − expenses)",
           "n_budget": "Income is what residents paid in the month; utilities bought are the utility's bills for the supply meters; other expenses are those the association recorded.",
           "s_collect": "Collections", "p_collect": "Issued this month: {issued:,.0f} EGP; paid: {paid:,.0f} EGP. Owed today across all months: {owed:,.0f} EGP by {villas} villas, by days past due:",
           "age_current": "Not yet due", "age_1_30": "1–30 days", "age_31_60": "31–60 days", "age_61_90": "61–90 days", "age_over_90": "Over 90 days",
           "s_losses": "Utility losses", "h_losses": ["Utility", "Bought", "Billed to villas", "Difference", "Loss"],
           "u_electricity": "Electricity", "u_water": "Water", "u_gas": "Gas",
           "n_losses": "Bought: the utility's bills for the supply meters whose reading period ends in the month. Billed: the month's issued utility bills. The difference is network loss, theft, common areas or meters not read.",
           "s_requests": "Residents' requests",
           "p_requests": "{received} requests came in this month and {done} of them are done; median time to close: {median} hours; within the {sla}-hour service level: {pct}%. Open past the service level now: {late}.",
           "h_open": ["Request", "Title", "Villa", "Days open"], "foot": "Made by the Opcare platform on {at} from the compound's own records."}
PACK_AR = {"egp": "جنيه", "title": "تقرير مجلس الإدارة", "k_rate": "المحصّل هذا الشهر", "k_ytd": "المحصّل هذا العام", "k_owed": "المستحق اليوم", "k_net": "الصافي هذا العام",
           "k_sla": "الطلبات ضمن مستوى الخدمة", "s_budget": "الموازنة مقابل الفعلي (جنيه)",
           "h_budget": ["البند", "النوع", "موازنة الشهر", "فعلي الشهر", "موازنة منذ بداية العام", "فعلي منذ بداية العام", "أفضل (+) / أسوأ (−)"],
           "income": "إيراد", "expense": "مصروف", "net": "الصافي (الإيرادات − المصروفات)",
           "n_budget": "الإيرادات هي ما دفعه السكان في الشهر؛ والمرافق المشتراة هي فواتير شركة المرافق لعدادات التغذية؛ والمصروفات الأخرى هي ما سجّلته الجمعية.",
           "s_collect": "التحصيل", "p_collect": "صدر هذا الشهر: {issued:,.0f} جنيه؛ دُفع: {paid:,.0f} جنيه. المستحق اليوم عن كل الأشهر: {owed:,.0f} جنيه على {villas} فيلا، حسب أيام التأخير:",
           "age_current": "غير مستحق بعد", "age_1_30": "1–30 يومًا", "age_31_60": "31–60 يومًا", "age_61_90": "61–90 يومًا", "age_over_90": "أكثر من 90 يومًا",
           "s_losses": "فاقد المرافق", "h_losses": ["المرفق", "المشترى", "المفوتر للفيلات", "الفرق", "الفاقد"],
           "u_electricity": "الكهرباء", "u_water": "المياه", "u_gas": "الغاز",
           "n_losses": "المشترى: فواتير شركة المرافق لعدادات التغذية التي تنتهي فترة قراءتها في الشهر. المفوتر: فواتير المرافق الصادرة للشهر. الفرق فاقد شبكة أو سرقة أو مناطق مشتركة أو عدادات لم تُقرأ.",
           "s_requests": "طلبات السكان",
           "p_requests": "وصل هذا الشهر {received} طلبًا أُنجز منها {done}؛ متوسط زمن الإغلاق (الوسيط): {median} ساعة؛ ضمن مستوى الخدمة ({sla} ساعة): {pct}% من المنجز. والمفتوحة بعد مستوى الخدمة الآن: {late}",
           "h_open": ["الطلب", "العنوان", "الفيلا", "أيام مفتوحة"], "foot": "أعدّته منصة أوبكير في {at} من سجلات المجمع نفسه."}
