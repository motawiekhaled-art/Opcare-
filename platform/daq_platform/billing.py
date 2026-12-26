"""Utility bills from the villa meters: each month the platform prepares a draft bill for every villa from its
electricity, water and gas registers and the compound's tariff; the owners' association reviews the draft (meters
that went backwards, missing readings, use far above the compound's usual) and issues it. Issuing makes one charge per
villa (payments.py), which residents pay in the app by Paymob or Fawry like any other charge.

The tariff is the association's: per utility, a fixed monthly fee and price bands (kWh or m³), charged either
progressively (each band's units at its price, like the national residential tiers) or whole (all the month's use at
the price of the band it falls in). Readings come from the daily roll-ups: the month's use is the last reading of the
month minus the last reading before it (or the month's first reading when there is none before).
"""
from __future__ import annotations

import logging
import re
import statistics
import time
from datetime import date, datetime, timedelta

from .services import ApiError

log = logging.getLogger("opcare.billing")
UTILITIES = (("electricity", "electricity_energy", "kWh"), ("water", "water_volume", "m³"), ("gas", "gas_volume", "m³"))
NAMES = {"electricity": ("Electricity", "الكهرباء"), "water": ("Water", "المياه"), "gas": ("Gas", "الغاز")}
METHODS = ("progressive", "whole")
HIGH_FACTOR = 3.0              # a villa using more than 3 times the compound's median is checked before issuing


def _month(s: str | None, tz) -> date:
    if not s:
        return datetime.now(tz).date().replace(day=1)
    if not re.fullmatch(r"\d{4}-\d{2}", str(s)):
        raise ApiError(400, "BAD_REQUEST", "month: YYYY-MM")
    y, m = map(int, str(s).split("-"))
    if not 1 <= m <= 12 or not 2020 <= y <= 2100:
        raise ApiError(400, "BAD_REQUEST", "month: YYYY-MM")
    return date(y, m, 1)


def _next_month(d: date) -> date:
    return (d.replace(day=28) + timedelta(days=4)).replace(day=1)


def price(use: float, t: dict) -> tuple[int, list[dict]]:
    """Piastres for a month's use under one utility's tariff, with the lines that make it up."""
    bands = t.get("bands") or []
    lines, total = [], 0.0
    if t.get("method", "progressive") == "whole":
        band = next((b for b in bands if b.get("upto") is None or use <= b["upto"]), bands[-1] if bands else None)
        if band:
            amt = use * band["price"]
            lines.append({"from": 0, "upto": band.get("upto"), "units": round(use, 3), "price": band["price"], "amount": round(amt, 2)})
            total += amt
    else:
        low = 0.0
        for b in bands:
            hi = b.get("upto")
            units = max(0.0, min(use, hi if hi is not None else use) - low)
            if units > 0:
                amt = units * b["price"]
                lines.append({"from": low, "upto": hi, "units": round(units, 3), "price": b["price"], "amount": round(amt, 2)})
                total += amt
            if hi is None or use <= hi:
                break
            low = hi
    fee = float(t.get("fixed_fee") or 0)
    if fee:
        lines.append({"fixed_fee": fee, "amount": round(fee, 2)})
        total += fee
    return int(round(total * 100)), lines


def clean_tariff(body: dict) -> dict:
    body = body if isinstance(body, dict) else {}
    out = {"auto_draft": body.get("auto_draft", True) is not False, "due_days": int(body.get("due_days") or 15)}
    if not 1 <= out["due_days"] <= 60:
        raise ApiError(400, "BAD_REQUEST", "due_days: 1 to 60")
    for key, _, unit in UTILITIES:
        t = body.get(key) or {}
        if not isinstance(t, dict):
            raise ApiError(400, "BAD_REQUEST", f"{key}: an object")
        enabled = t.get("enabled") is True
        method = t.get("method") or "progressive"
        if method not in METHODS:
            raise ApiError(400, "BAD_REQUEST", f"{key}.method: progressive or whole")
        try:
            fee = round(float(t.get("fixed_fee") or 0), 2)
        except (TypeError, ValueError):
            raise ApiError(400, "BAD_REQUEST", f"{key}.fixed_fee: EGP a month") from None
        bands, last = [], 0.0
        raw = t.get("bands") or []
        if isinstance(raw, str):             # "50:0.68, 100:0.78, *:2.23" from the form
            raw = [{"upto": None if a.strip() in ("*", "") else a, "price": p} for a, _, p in (x.partition(":") for x in raw.split(",") if x.strip())]
        for i, b in enumerate(raw):
            try:
                upto = None if b.get("upto") in (None, "", "*") else float(b["upto"])
                pr = float(b["price"])
            except (TypeError, ValueError, KeyError, AttributeError):
                raise ApiError(400, "BAD_REQUEST", f"{key}.bands[{i}]: upto ({unit}) and price (EGP per {unit})") from None
            if pr < 0 or pr > 1000 or (upto is not None and upto <= last):
                raise ApiError(400, "BAD_REQUEST", f"{key}.bands[{i}]: bands go up, prices between 0 and 1,000 EGP per {unit}")
            if bands and bands[-1]["upto"] is None:
                raise ApiError(400, "BAD_REQUEST", f"{key}.bands: only the last band may have no upper limit")
            bands.append({"upto": upto, "price": pr})
            last = upto if upto is not None else last
        if enabled and not bands:
            raise ApiError(400, "BAD_REQUEST", f"{key}.bands: at least one price band to bill {key}")
        if bands and bands[-1]["upto"] is not None:
            bands.append({"upto": None, "price": bands[-1]["price"]})       # above the last limit: the last price
        if not 0 <= fee <= 10_000:
            raise ApiError(400, "BAD_REQUEST", f"{key}.fixed_fee: 0 to 10,000 EGP")
        out[key] = {"enabled": enabled, "method": method, "fixed_fee": fee, "bands": bands, "unit": unit}
    return out


class UtilityBills:
    def __init__(self, store, platform, clock=lambda: int(time.time() * 1000)):
        self.store, self.p, self.clock = store, platform, clock

    @property
    def tz(self):
        return self.p.performance.tz

    async def tariff(self, site: str) -> dict:
        doc = await self.store.run(self.store.get_record, "utility_tariff", site)
        return doc or {"site": site, "auto_draft": True, "due_days": 15, **{k: {"enabled": False, "method": "progressive", "fixed_fee": 0, "bands": [], "unit": u}
                                                                            for k, _, u in UTILITIES}}

    async def save_tariff(self, site: str, body: dict, user: str) -> dict:
        doc = {"site": site, **clean_tariff(body), "updated": self.clock(), "updated_by": user}
        await self.store.run(self.store.save_record, "utility_tariff", site, site, doc)
        on = [k for k, _, _ in UTILITIES if doc[k]["enabled"]]
        await self.store.run(self.store.audit, user, "billing.tariff", site, ", ".join(on) or "off")
        return doc

    # -- drafts
    async def runs(self, site: str | None = None) -> list[dict]:
        rows = await self.store.run(self.store.list_records, "bill_run", site, 500)
        return sorted(rows, key=lambda r: r["month"], reverse=True)

    async def get(self, run_id: str) -> dict:
        r = await self.store.run(self.store.get_record, "bill_run", run_id)
        if not r:
            raise ApiError(404, "NOT_FOUND", f"no bill run {run_id}")
        return r

    async def draft(self, site: str, month: str | None, user: str, villas_of_site) -> dict:
        tariff = await self.tariff(site)
        on = [(k, role, u) for k, role, u in UTILITIES if tariff.get(k, {}).get("enabled")]
        if not on:
            raise ApiError(409, "NOT_SET_UP", "set the compound's tariff first (at least one utility)")
        m0 = _month(month, self.tz)
        today = datetime.now(self.tz).date()
        if m0 > today:
            raise ApiError(400, "BAD_REQUEST", "month: this month or an earlier one")
        run_id = f"{site}-{m0.strftime('%Y-%m')}"
        old = await self.store.run(self.store.get_record, "bill_run", run_id)
        if old and old["state"] == "issued":
            raise ApiError(409, "CONFLICT", f"the bills for {m0.strftime('%Y-%m')} were already issued")
        m1 = _next_month(m0)
        loc = lambda d: int(datetime(d.year, d.month, d.day, tzinfo=self.tz).timestamp() * 1000)      # noqa: E731
        villas = await villas_of_site(site)
        binds = await self.store.run(self.store.asset_tags, list(villas))
        tags = {(v, b["role"]): b["tag_id"] for v, bs in binds.items() for b in bs}
        want = sorted({t for (v, role), t in tags.items() if any(role == r for _, r, _ in on)})
        rows = await self.store.run(self.store.rollups, "rollup_1d", want, loc(m0 - timedelta(days=35)), loc(m1)) if want else []
        by_tag: dict[str, list] = {}
        for x in rows:
            if x[7] is not None and x[9] is not None:
                by_tag.setdefault(x[0], []).append(x)
        overrides = {(ln["villa"], ln["utility"]): ln for ln in (old or {}).get("lines", []) if ln.get("override") is not None or ln.get("excluded")}
        lines = []
        for v in sorted(villas):
            for key, role, unit in on:
                tag = tags.get((v, role))
                ln = {"villa": v, "villa_name": villas[v], "utility": key, "unit": unit, "tag": tag, "flags": []}
                if not tag:
                    ln["flags"].append("no meter")
                else:
                    xs = by_tag.get(tag, [])
                    before = [x for x in xs if x[1] < loc(m0)]
                    inside = [x for x in xs if loc(m0) <= x[1] < loc(m1)]
                    if not inside:
                        ln["flags"].append("no readings")
                    else:
                        opening = max(before, key=lambda x: x[8])[9] if before else min(inside, key=lambda x: x[6])[7]
                        closing = max(inside, key=lambda x: x[8])[9]
                        ln.update(opening=round(opening, 3), closing=round(closing, 3), use=round(closing - opening, 3),
                                  read_to=datetime.fromtimestamp(max(inside, key=lambda x: x[8])[8] / 1000, self.tz).isoformat(timespec="minutes"))
                        if not before:
                            ln["flags"].append("first reading in the month")
                        if ln["use"] < 0:
                            ln["flags"].append("meter went backwards")
                ov = overrides.get((v, key))
                if ov:
                    ln.update({k: ov[k] for k in ("override", "excluded", "note") if k in ov})
                lines.append(ln)
        # far above the compound's usual
        for key, _, _ in on:
            uses = [ln["use"] for ln in lines if ln["utility"] == key and (ln.get("use") or 0) > 0]
            med = statistics.median(uses) if len(uses) >= 5 else None
            for ln in lines:
                if med and ln["utility"] == key and (ln.get("use") or 0) > HIGH_FACTOR * med:
                    ln["flags"].append(f"over {HIGH_FACTOR:g}× the compound's median ({med:g} {ln['unit']})")
        self._price(lines, tariff)
        doc = {"run_id": run_id, "site": site, "month": m0.strftime("%Y-%m"), "to_date": m1 > today, "state": "draft", "lines": lines,
               "created": (old or {}).get("created") or self.clock(), "updated": self.clock(), "by": user, "tariff": {k: tariff[k] for k, _, _ in on}}
        doc["totals"] = self._totals(lines)
        await self.store.run(self.store.save_record, "bill_run", run_id, site, doc)
        await self.store.run(self.store.audit, user, "billing.draft", run_id, f"{doc['totals']['villas']} villas, {doc['totals']['amount']} EGP, {doc['totals']['flagged']} to check")
        return doc

    def _price(self, lines: list[dict], tariff: dict) -> None:
        for ln in lines:
            use = ln.get("override") if ln.get("override") is not None else ln.get("use")
            if ln.get("excluded") or use is None or use < 0:
                ln["amount_pt"], ln["breakdown"] = 0, []
                continue
            ln["amount_pt"], ln["breakdown"] = price(float(use), tariff[ln["utility"]])

    @staticmethod
    def _totals(lines: list[dict]) -> dict:
        villas = {ln["villa"] for ln in lines if ln["amount_pt"] > 0}
        return {"villas": len(villas), "amount": f"{sum(ln['amount_pt'] for ln in lines) / 100:.2f}",
                "flagged": sum(1 for ln in lines if ln["flags"] and not ln.get("excluded") and ln.get("override") is None)}

    async def edit_line(self, run_id: str, body: dict, user: str) -> dict:
        r = await self.get(run_id)
        if r["state"] != "draft":
            raise ApiError(409, "CONFLICT", "only a draft can be changed")
        body = body if isinstance(body, dict) else {}
        ln = next((x for x in r["lines"] if x["villa"] == body.get("villa") and x["utility"] == body.get("utility")), None)
        if not ln:
            raise ApiError(404, "NOT_FOUND", "no such line: villa and utility")
        note = str(body.get("note") or "").strip()[:200]
        if len(note) < 3:
            raise ApiError(400, "BAD_REQUEST", "note: why (a meter replaced, a reading taken by hand …)")
        if body.get("exclude"):
            ln.update(excluded=True, override=None, note=note)
        elif body.get("use") is not None:
            try:
                use = float(body["use"])
            except (TypeError, ValueError):
                raise ApiError(400, "BAD_REQUEST", "use: the month's use") from None
            if not 0 <= use <= 1_000_000:
                raise ApiError(400, "BAD_REQUEST", "use: 0 or more")
            ln.update(override=round(use, 3), excluded=False, note=note)
        else:
            ln.update(override=None, excluded=False, note=note)            # back to the meter
        tariff = await self.tariff(r["site"])
        self._price([ln], tariff)
        r["totals"] = self._totals(r["lines"])
        await self.store.run(self.store.save_record, "bill_run", run_id, r["site"], r)
        await self.store.run(self.store.audit, user, "billing.line", run_id, f"{ln['villa']} {ln['utility']}: {note}")
        return r

    async def discard(self, run_id: str, user: str) -> None:
        r = await self.get(run_id)
        if r["state"] != "draft":
            raise ApiError(409, "CONFLICT", "issued bills are not discarded: cancel their charges instead")
        await self.store.run(self.store.delete_record, "bill_run", run_id)
        await self.store.run(self.store.audit, user, "billing.discard", run_id, "")

    async def issue(self, run_id: str, user: str) -> dict:
        r = await self.get(run_id)
        if r["state"] != "draft":
            raise ApiError(409, "CONFLICT", "already issued")
        if r.get("to_date"):
            raise ApiError(409, "CONFLICT", "the month is not over: issue its bills from the 1st of next month")
        unresolved = [f"{ln['villa_name'] or ln['villa']} {ln['utility']}" for ln in r["lines"]
                      if ln["flags"] and not ln.get("excluded") and ln.get("override") is None and ("meter went backwards" in ln["flags"])]
        if unresolved:
            raise ApiError(409, "CHECK_FIRST", f"meters that went backwards need a use typed in or the line left out: {', '.join(unresolved[:5])}")
        tariff_doc = await self.tariff(r["site"])
        due = (datetime.now(self.tz).date() + timedelta(days=int(tariff_doc.get("due_days") or 15))).isoformat()
        m = date.fromisoformat(r["month"] + "-01")
        en_month, ar_month = m.strftime("%B %Y"), f"{AR_MONTHS[m.month - 1]} {m.year}"
        by_villa: dict[str, list] = {}
        for ln in r["lines"]:
            if ln["amount_pt"] > 0:
                by_villa.setdefault(ln["villa"], []).append(ln)
        pay = self.p.payments
        made = []
        for v, lns in sorted(by_villa.items()):
            breakdown = [{"utility": ln["utility"], "name": NAMES[ln["utility"]][0], "name_ar": NAMES[ln["utility"]][1], "unit": ln["unit"],
                          "opening": ln.get("opening"), "closing": ln.get("closing"),
                          "use": ln["override"] if ln.get("override") is not None else ln.get("use"), "amount": f"{ln['amount_pt'] / 100:.2f}",
                          "note": ln.get("note")} for ln in lns]
            c = await pay.add_charge(site=r["site"], villa=v, villa_name=lns[0]["villa_name"], title=f"Utilities, {en_month}",
                                     title_ar=f"المرافق، {ar_month}", amount_pt=sum(ln["amount_pt"] for ln in lns), due=due, user=user,
                                     extra={"kind": "utility", "bill_run": run_id, "breakdown": breakdown})
            made.append(c["charge_id"])
        r.update(state="issued", issued_at=self.clock(), issued_by=user, charges=made)
        await self.store.run(self.store.save_record, "bill_run", run_id, r["site"], r)
        await self.store.run(self.store.audit, user, "billing.issue", run_id, f"{len(made)} villas, {r['totals']['amount']} EGP")
        return r

    # -- the monthly draft (called by the residents' loop every minute)
    async def tick(self, villas_of_site) -> int:
        now = datetime.now(self.tz)
        if now.day != 1 or now.hour < 2:
            return 0
        made = 0
        prev = (now.date().replace(day=1) - timedelta(days=1)).replace(day=1).strftime("%Y-%m")
        for t in await self.store.run(self.store.list_records, "utility_tariff", None, 1000):
            if not t.get("auto_draft") or not any(t.get(k, {}).get("enabled") for k, _, _ in UTILITIES):
                continue
            if await self.store.run(self.store.get_record, "bill_run", f"{t['site']}-{prev}"):
                continue
            try:
                await self.draft(t["site"], prev, "system", villas_of_site)
                made += 1
            except ApiError as e:
                log.warning("monthly bills for %s: %s", t["site"], e.message)
        return made


AR_MONTHS = ("يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر")
