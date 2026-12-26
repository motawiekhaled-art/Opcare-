"""Residents' fees, the routine part: recurring charges (the monthly service charge issued by itself), reminders
before and after the due date, and the collections report for the association's accountant (on screen and as an Excel
workbook). Charges themselves are payments.py's; utility bills are billing.py's.

- A recurring charge: a title (English and Arabic), an amount, the villas ("all" or a list), the day of the month it
  is issued on (1–28) and how many days later it is due. It is issued once a month, on that day or the first time the
  platform runs after it, never twice for the same month.
- Reminders, per compound: a push to the villa's residents (and an SMS if the compound wants it and the SMS channel
  is set up) 3 days before the due date, on the day, and 7 days after; each once per charge.
- Collections: per month issued, paid and outstanding (by kind: one-off, recurring, utilities), collection rate, the
  outstanding amount by age past due (0–30, 31–60, 61–90, over 90 days), and the villas that owe, largest first.
"""
from __future__ import annotations

import io
import logging
import re
import secrets
import time
from datetime import date, datetime, timedelta

from .payments import egp, piastres
from .services import ApiError

log = logging.getLogger("opcare.fees")
STAGES = (("before", -3), ("due", 0), ("overdue", 7))
WORDS = {"before": ("Reminder: due in 3 days", "تذكير: تستحق خلال 3 أيام"), "due": ("Due today", "تستحق اليوم"),
         "overdue": ("Overdue: please pay", "متأخرة: يرجى الدفع")}
KINDS = ("one-off", "recurring", "utility")


def kind_of(c: dict) -> str:
    return c.get("kind") if c.get("kind") in KINDS else "one-off"


class Fees:
    def __init__(self, store, platform, clock=lambda: int(time.time() * 1000)):
        self.store, self.p, self.clock = store, platform, clock

    @property
    def tz(self):
        return self.p.performance.tz

    def today(self) -> date:
        return datetime.fromtimestamp(self.clock() / 1000, self.tz).date()

    # -- recurring charges
    async def recurring(self, site: str | None = None) -> list[dict]:
        rows = await self.store.run(self.store.list_records, "recurring_charge", site, 500)
        return sorted(rows, key=lambda r: (not r.get("active"), r["title"]))

    async def save_recurring(self, rid: str | None, body: dict, user: str, villas_of_site) -> dict:
        body = body if isinstance(body, dict) else {}
        cur = await self.store.run(self.store.get_record, "recurring_charge", rid) if rid else None
        if rid and not cur:
            raise ApiError(404, "NOT_FOUND", f"no recurring charge {rid}")
        doc = dict(cur or {})
        site = str(body.get("site") or doc.get("site") or "").strip()
        if not site:
            raise ApiError(400, "BAD_REQUEST", "site: required")
        if "title" in body or not cur:
            title = str(body.get("title") or "").strip()[:120]
            if len(title) < 2:
                raise ApiError(400, "BAD_REQUEST", "title: required")
            doc["title"] = title
        if "title_ar" in body:
            doc["title_ar"] = str(body.get("title_ar") or "").strip()[:120] or None
        if "amount" in body or not cur:
            doc["amount_pt"] = piastres(body.get("amount"))
        if "day" in body or not cur:
            day = int(body.get("day") or 1)
            if not 1 <= day <= 28:
                raise ApiError(400, "BAD_REQUEST", "day: 1 to 28 (the day of the month it is issued)")
            doc["day"] = day
        if "due_days" in body or not cur:
            due = int(body.get("due_days") or 15)
            if not 1 <= due <= 60:
                raise ApiError(400, "BAD_REQUEST", "due_days: 1 to 60")
            doc["due_days"] = due
        if "villas" in body or not cur:
            want = body.get("villas") or "all"
            if want != "all":
                known = await villas_of_site(site)
                want = [str(v) for v in want] if isinstance(want, list) else [v.strip() for v in str(want).split(",") if v.strip()]
                bad = [v for v in want if v not in known]
                if not want or bad:
                    raise ApiError(400, "BAD_REQUEST", f"villas: \"all\" or villa ids of site {site}" + (f"; not in it: {', '.join(bad[:5])}" if bad else ""))
            doc["villas"] = want
        if "active" in body:
            doc["active"] = body["active"] is not False
        rid = rid or f"rc-{secrets.token_hex(4)}"
        doc.update(recurring_id=rid, site=site, active=doc.get("active", True), updated=self.clock(), updated_by=user)
        doc.setdefault("created", self.clock())
        doc.setdefault("last_month", None)
        if not cur and body.get("start") == "next":                      # first issue next month
            doc["last_month"] = self.today().strftime("%Y-%m")
        await self.store.run(self.store.save_record, "recurring_charge", rid, site, doc)
        await self.store.run(self.store.audit, user, "fees.recurring", rid, f"{doc['title']} {egp(doc['amount_pt'])} EGP, day {doc['day']}, "
                                                                          f"{'active' if doc['active'] else 'paused'}")
        return doc

    async def delete_recurring(self, rid: str, user: str) -> None:
        if not await self.store.run(self.store.get_record, "recurring_charge", rid):
            raise ApiError(404, "NOT_FOUND", f"no recurring charge {rid}")
        await self.store.run(self.store.delete_record, "recurring_charge", rid)
        await self.store.run(self.store.audit, user, "fees.recurring-delete", rid, "")

    async def issue_due(self, villas_of_site) -> int:
        """Issue this month's recurring charges whose day has come (once a month each)."""
        today = self.today()
        month = today.strftime("%Y-%m")
        made = 0
        for rc in await self.store.run(self.store.list_records, "recurring_charge", None, 500):
            if not rc.get("active") or rc.get("last_month") == month or today.day < rc["day"]:
                continue
            known = await villas_of_site(rc["site"])
            villas = sorted(known) if rc["villas"] == "all" else [v for v in rc["villas"] if v in known]
            due = (today + timedelta(days=rc["due_days"])).isoformat()
            en_month = today.strftime("%B %Y")
            from .billing import AR_MONTHS
            ar_month = f"{AR_MONTHS[today.month - 1]} {today.year}"
            rc["last_month"] = month                                     # first, so a crash midway does not issue twice
            await self.store.run(self.store.save_record, "recurring_charge", rc["recurring_id"], rc["site"], rc)
            for v in villas:
                await self.p.payments.add_charge(site=rc["site"], villa=v, villa_name=known[v], title=f"{rc['title']}, {en_month}",
                                                 title_ar=f"{rc.get('title_ar') or rc['title']}، {ar_month}", amount_pt=rc["amount_pt"], due=due,
                                                 user="system", extra={"kind": "recurring", "recurring_id": rc["recurring_id"], "month": month})
                made += 1
            await self.store.run(self.store.audit, "system", "fees.recurring-issue", rc["recurring_id"], f"{month}: {len(villas)} villas")
        return made

    # -- reminders
    async def settings(self, site: str) -> dict:
        doc = await self.store.run(self.store.get_record, "fees_settings", site) or {}
        return {"site": site, "reminders": doc.get("reminders", True) is not False, "sms": doc.get("sms") is True}

    async def save_settings(self, site: str, body: dict, user: str) -> dict:
        body = body if isinstance(body, dict) else {}
        doc = {"site": site, "reminders": body.get("reminders", True) is not False, "sms": body.get("sms") is True}
        await self.store.run(self.store.save_record, "fees_settings", site, site, doc)
        await self.store.run(self.store.audit, user, "fees.settings", site, f"reminders {'on' if doc['reminders'] else 'off'}, sms {'on' if doc['sms'] else 'off'}")
        return await self.settings(site)

    async def remind(self) -> int:
        """Send the reminders that are due (once a day is enough; each stage once per charge)."""
        today = self.today()
        sent = 0
        settings: dict[str, dict] = {}
        residents = None
        for c in await self.store.run(self.store.list_records, "resident_charge", None, 100_000):
            if c["state"] != "due" or not c.get("due"):
                continue
            try:
                due = date.fromisoformat(c["due"])
            except ValueError:
                continue
            stage = next((s for s, off in reversed(STAGES) if today >= due + timedelta(days=off) and s not in (c.get("reminded") or [])), None)
            if not stage:
                continue
            if c["site"] not in settings:
                settings[c["site"]] = await self.settings(c["site"])
            st = settings[c["site"]]
            c.setdefault("reminded", []).extend(s for s, off in STAGES if today >= due + timedelta(days=off) and s not in c["reminded"])
            await self.store.run(self.store.save_record, "resident_charge", c["charge_id"], c["villa"], c)   # marked first: never twice
            if not st["reminders"]:
                continue
            if residents is None:
                residents = await self.store.run(self.store.list_records, "resident", None, 20000)
            for r in residents:
                if r.get("villa") != c["villa"] or not r.get("active"):
                    continue
                ar = r.get("language") == "ar"
                head = WORDS[stage][1 if ar else 0]
                text = f"{(c.get('title_ar') or c['title']) if ar else c['title']}: {egp(c['amount_pt'])} {'ج.م' if ar else 'EGP'}"
                try:
                    await self.p.residents._push(r["resident_id"], head, text, "#charges", f"remind-{c['charge_id']}")
                except Exception as e:                         # noqa: BLE001
                    log.warning("reminder push: %s", e)
                n = self.p.notify
                if st["sms"] and r.get("phone") and (n.channels.get("sms") or {}).get("enabled"):
                    msg = f"{head} – {text}"
                    n.queue_report(None, "sms", r["phone"], {"subject": msg, "text": msg, "html": None, "params": [], "payload": {"type": "fee-reminder"}})
                    n.wake()
                sent += 1
        return sent

    async def tick(self, villas_of_site) -> None:
        now = datetime.fromtimestamp(self.clock() / 1000, self.tz)
        if now.hour >= 2:
            await self.issue_due(villas_of_site)
        if now.hour >= 9 and getattr(self, "_reminded", None) != now.date():
            self._reminded = now.date()
            await self.remind()

    # -- collections
    async def collections(self, site: str, frm: str | None, to: str | None) -> dict:
        def month(s, default):
            if not s:
                return default
            if not re.fullmatch(r"\d{4}-\d{2}", s):
                raise ApiError(400, "BAD_REQUEST", "from, to: YYYY-MM")
            return s
        today = self.today()
        to_m = month(to, today.strftime("%Y-%m"))
        y, m = map(int, to_m.split("-"))
        from_m = month(frm, f"{y - (1 if m <= 11 else 0)}-{(m - 11 - 1) % 12 + 1:02d}")
        rows = [c for c in await self.store.run(self.store.list_records, "resident_charge", None, 100_000)
                if c["site"] == site and c["state"] != "cancelled"]
        mon = lambda c: datetime.fromtimestamp(c["created"] / 1000, self.tz).strftime("%Y-%m")      # noqa: E731
        inrange = [c for c in rows if from_m <= mon(c) <= to_m]
        months: dict[str, dict] = {}
        for c in inrange:
            mm = months.setdefault(mon(c), {"month": mon(c), "issued": 0, "paid": 0, **{k: 0 for k in KINDS}})
            mm["issued"] += c["amount_pt"]
            mm[kind_of(c)] += c["amount_pt"]
            if c["state"] == "paid":
                mm["paid"] += c["amount_pt"]
        out_months = []
        for k in sorted(months):
            mm = months[k]
            out_months.append({"month": k, "issued": egp(mm["issued"]), "paid": egp(mm["paid"]), "outstanding": egp(mm["issued"] - mm["paid"]),
                               "rate": round(100 * mm["paid"] / mm["issued"], 1) if mm["issued"] else None, **{kk: egp(mm[kk]) for kk in KINDS}})
        aging = {"current": 0, "1-30": 0, "31-60": 0, "61-90": 0, "over 90": 0}
        owed: dict[str, dict] = {}
        for c in rows:                                        # everything still due, whatever month it was issued in
            if c["state"] != "due":
                continue
            late = (today - date.fromisoformat(c["due"])).days if c.get("due") else 0
            bucket = "current" if late <= 0 else "1-30" if late <= 30 else "31-60" if late <= 60 else "61-90" if late <= 90 else "over 90"
            aging[bucket] += c["amount_pt"]
            o = owed.setdefault(c["villa"], {"villa": c["villa"], "villa_name": c.get("villa_name"), "amount_pt": 0, "charges": 0, "oldest_due": None})
            o["amount_pt"] += c["amount_pt"]
            o["charges"] += 1
            if c.get("due") and (o["oldest_due"] is None or c["due"] < o["oldest_due"]):
                o["oldest_due"] = c["due"]
        issued = sum(c["amount_pt"] for c in inrange)
        paid = sum(c["amount_pt"] for c in inrange if c["state"] == "paid")
        via: dict[str, int] = {}
        for c in inrange:
            if c["state"] == "paid":
                via[c.get("paid_via") or "office"] = via.get(c.get("paid_via") or "office", 0) + c["amount_pt"]
        return {"site": site, "from": from_m, "to": to_m, "issued": egp(issued), "paid": egp(paid), "outstanding_in_period": egp(issued - paid),
                "rate": round(100 * paid / issued, 1) if issued else None, "paid_via": {k: egp(v) for k, v in sorted(via.items())},
                "months": out_months, "aging": {k: egp(v) for k, v in aging.items()}, "outstanding_total": egp(sum(aging.values())),
                "owing": [{**o, "amount": egp(o.pop("amount_pt"))} for o in sorted(owed.values(), key=lambda o: -o["amount_pt"])],
                "_charges": sorted(inrange, key=lambda c: (c["villa"], c["created"]))}

    @staticmethod
    def workbook(rep: dict, site_name: str, tz) -> bytes:
        import xlsxwriter
        buf = io.BytesIO()
        wb = xlsxwriter.Workbook(buf, {"in_memory": True})
        bold = wb.add_format({"bold": True})
        head = wb.add_format({"bold": True, "bg_color": "#0B1F4D", "font_color": "#FFFFFF", "border": 1})
        money = wb.add_format({"num_format": "#,##0.00", "border": 1})
        cell = wb.add_format({"border": 1})
        pct = wb.add_format({"num_format": "0.0\"%\"", "border": 1})
        ws = wb.add_worksheet("Summary")
        ws.write(0, 0, f"Collections – {site_name}", wb.add_format({"bold": True, "font_size": 14, "font_color": "#0B1F4D"}))
        ws.write(1, 0, f"{rep['from']} to {rep['to']} · amounts in EGP · made {datetime.now(tz).strftime('%Y-%m-%d %H:%M')}")
        for i, (k, v) in enumerate((("Issued", rep["issued"]), ("Paid", rep["paid"]), ("Outstanding (issued in the period)", rep["outstanding_in_period"]),
                                    ("Outstanding (all, today)", rep["outstanding_total"]))):
            ws.write(3 + i, 0, k, bold)
            ws.write_number(3 + i, 1, float(v), money)
        ws.write(7, 0, "Collection rate", bold)
        ws.write(7, 1, rep["rate"] if rep["rate"] is not None else "", pct)
        r = 9
        cols = ["Month", "Issued", "Paid", "Outstanding", "Rate", "One-off", "Recurring", "Utilities"]
        for j, h in enumerate(cols):
            ws.write(r, j, h, head)
        for i, mm in enumerate(rep["months"], 1):
            ws.write(r + i, 0, mm["month"], cell)
            for j, k in enumerate(("issued", "paid", "outstanding"), 1):
                ws.write_number(r + i, j, float(mm[k]), money)
            ws.write(r + i, 4, mm["rate"] if mm["rate"] is not None else "", pct)
            for j, k in enumerate(KINDS, 5):
                ws.write_number(r + i, j, float(mm[k]), money)
        r += len(rep["months"]) + 2
        ws.write(r, 0, "Outstanding by days past due", bold)
        for i, (k, v) in enumerate(rep["aging"].items(), 1):
            ws.write(r + i, 0, k, cell)
            ws.write_number(r + i, 1, float(v), money)
        r += len(rep["aging"]) + 2
        ws.write(r, 0, "Paid by", bold)
        for i, (k, v) in enumerate(rep["paid_via"].items(), 1):
            ws.write(r + i, 0, {"paymob": "Card / wallet (Paymob)", "fawry": "Fawry", "office": "Management office"}.get(k, k), cell)
            ws.write_number(r + i, 1, float(v), money)
        ws.set_column(0, 0, 34)
        ws.set_column(1, 7, 14)
        ws2 = wb.add_worksheet("Owing")
        for j, h in enumerate(["Villa", "Outstanding (EGP)", "Charges", "Oldest due"]):
            ws2.write(0, j, h, head)
        for i, o in enumerate(rep["owing"], 1):
            ws2.write(i, 0, o["villa_name"] or o["villa"], cell)
            ws2.write_number(i, 1, float(o["amount"]), money)
            ws2.write_number(i, 2, o["charges"], cell)
            ws2.write(i, 3, o["oldest_due"] or "", cell)
        ws2.set_column(0, 0, 18)
        ws2.set_column(1, 3, 16)
        ws2.autofilter(0, 0, max(1, len(rep["owing"])), 3)
        ws3 = wb.add_worksheet("Charges")
        cols = ["Charge", "Villa", "Title", "Kind", "Issued", "Due", "Amount (EGP)", "State", "Paid on", "Paid by", "Reference"]
        for j, h in enumerate(cols):
            ws3.write(0, j, h, head)
        for i, c in enumerate(rep["_charges"], 1):
            vals = [c["charge_id"], c.get("villa_name") or c["villa"], c["title"], kind_of(c), datetime.fromtimestamp(c["created"] / 1000, tz).strftime("%Y-%m-%d"),
                    c.get("due") or "", None, c["state"], datetime.fromtimestamp(c["paid_at"] / 1000, tz).strftime("%Y-%m-%d") if c.get("paid_at") else "",
                    c.get("paid_via") or "", c.get("paid_ref") or ""]
            for j, v in enumerate(vals):
                if j == 6:
                    ws3.write_number(i, j, c["amount_pt"] / 100, money)
                else:
                    ws3.write(i, j, v, cell)
        ws3.set_column(0, 0, 20)
        ws3.set_column(1, 1, 14)
        ws3.set_column(2, 2, 34)
        ws3.set_column(3, 10, 13)
        ws3.autofilter(0, 0, max(1, len(rep["_charges"])), len(cols) - 1)
        ws3.freeze_panes(1, 0)
        wb.close()
        return buf.getvalue()
