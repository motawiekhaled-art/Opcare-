"""Energy model (roadmap step 3.1): meters on assets, virtual meters, tariffs, utility bills and how the platform's own
figures compare with them.

Meters

    {meter_id, name, name_ar, utility: electricity|water|gas, asset_id, kind: register|virtual, tariff_id, account,
     tag, export_tag, demand_tag, factor, terms, notes}

    register  a counter tag (kWh, m³) that only goes up: the consumption of a period is the increase of the counter, from
              its last value before the period to its last value in it (the hourly or daily history), times `factor`
              (a CT ratio, Wh → kWh …). A two-way electricity meter also has `export_tag` (energy sent to the network,
              e.g. from roof solar), and `demand_tag` (kW) when the tariff charges for the highest demand.
    virtual   a sum of other meters and counter tags, each with a factor:
                  [{"meter": "mv-intake"}, {"meter": "t1", "factor": -1}, {"meter": "t2", "factor": -1}]   losses
                  [{"meter": "water-inlet"}, {"tags": "gc.zone-*.*.water-m3", "factor": -1}]               water not billed
              `tags` is a pattern (* for any part) over the counters that have history, so "every villa's water meter"
              is one term. Virtual meters may use other virtual meters; loops are refused.

Tariffs (what a unit costs; editable; presets below carry their source and date)

    {tariff_id, name, name_ar, utility, currency, source, effective, notes,
     classes:   [{up_to, blocks: [{up_to, price}], fixed}]          the month's total picks the class (the first whose
                                                                    up_to it does not pass; null = no limit); inside it
                                                                    the blocks are charged progressively (up_to counts
                                                                    from zero); fixed = the class's monthly service charge
     tou:       {periods: [{name, name_ar, from: "17:00", to: "22:00", days: [0..6, Monday = 0], months: [1..12], price}],
                 default_name, default_price}                       time of use: each hour's consumption at its period's
                                                                    price (instead of the classes' blocks; a class still
                                                                    gives the service charge)
     demand:    {price, min_kw}                                     per kW of the period's highest demand
     export:    {mode: "net"} | {mode: "price", price}              solar: export first offsets import (net metering, the
                                                                    surplus carried as a credit in kWh) or is paid for
     fixed:     monthly fee;  fees: [{name, name_ar, amount}]       per bill
     surcharges:[{name, name_ar, percent, of: "energy"|"subtotal"}] e.g. sewage = 80 % of the water charge, VAT
     prorate:   false                                               scale block limits and monthly fees to the days of a
                                                                    period (a utility's monthly bill charges the month as
                                                                    it is; periods far from a month are always scaled)
    }

Bills (typed in from the paper bill, or made by the pilot's twin)

    {bill_id, meter_id, from: "YYYY-MM-DD", to: "YYYY-MM-DD" (the reading dates), quantity, export, max_kw, amount,
     estimated, reading_from, reading_to, number, notes, source: paper|twin}

    Reconciliation, for every bill: (1) metering — the platform's consumption between the two reading dates (local
    midnight) against the bill's quantity; (2) tariff — the tariff applied to the bill's own quantity against the bill's
    amount. Both within ±2 % (setting energy.tolerance) is a pass. A bill on an estimated reading is shown but not
    counted: the utility did not read the meter.
"""
from __future__ import annotations

import math
import re
import time
from datetime import date, datetime, timedelta

from .services import ApiError
from .store import ms_to_iso, now_ms

ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,99}$")
TAG_RE = re.compile(r"^[A-Za-z0-9_.:*-]{1,200}$")
UTILITIES = {"electricity": "kWh", "water": "m³", "gas": "m³"}
HOUR, DAY = 3_600_000, 86_400_000
MONTH_DAYS = 365.25 / 12
DEFAULT_TOLERANCE = 2.0

# -------------------------------------------------------------------------------------------- presets
# Published Egyptian rates as the sources below give them, to copy and check against a real bill (the sources do not
# always agree; every preset says where its figures come from). A copy is a tariff of the site's own and can be edited.
_ERA = "EgyptERA consumer tariff schedule"
PRESETS: list[dict] = [
    {"tariff_id": "eg-res-2026-08", "name": "Egypt residential electricity (August 2026)", "name_ar": "كهرباء منزلي – مصر (أغسطس 2026)",
     "utility": "electricity", "currency": "EGP", "effective": "2026-08-01",
     "source": "Residential tiers applied from the August 2026 bill (egytric.com, quoting EgyptERA and the Ministry of Electricity)",
     "source_ar": "الشرائح المنزلية المطبقة من فاتورة أغسطس 2026 (egytric.com نقلًا عن جهاز تنظيم مرفق الكهرباء ووزارة الكهرباء)",
     "notes": "The month's total picks the class; above 650 kWh all of it is charged at one price. Monthly customer-service charge per class.",
     "classes": [
         {"up_to": 50, "blocks": [{"up_to": 50, "price": 0.68}], "fixed": 1},
         {"up_to": 100, "blocks": [{"up_to": 50, "price": 0.68}, {"up_to": 100, "price": 0.98}], "fixed": 2},
         {"up_to": 200, "blocks": [{"up_to": 200, "price": 1.15}], "fixed": 6},
         {"up_to": 350, "blocks": [{"up_to": 200, "price": 1.15}, {"up_to": 350, "price": 1.73}], "fixed": 11},
         {"up_to": 650, "blocks": [{"up_to": 200, "price": 1.15}, {"up_to": 350, "price": 1.73}, {"up_to": 650, "price": 2.14}], "fixed": 15},
         {"up_to": 1000, "blocks": [{"up_to": None, "price": 2.41}], "fixed": 25},
         {"up_to": None, "blocks": [{"up_to": None, "price": 2.74}], "fixed": 40}]},
    {"tariff_id": "eg-com-2026-04", "name": "Egypt commercial electricity (April 2026)", "name_ar": "كهرباء تجاري – مصر (أبريل 2026)",
     "utility": "electricity", "currency": "EGP", "effective": "2026-04-01",
     "source": f"{_ERA}, April 2026: commercial 162, 216, 264, 274 and 279 piastres/kWh",
     "source_ar": "جدول أسعار جهاز تنظيم مرفق الكهرباء، أبريل 2026: تجاري 162 و216 و264 و274 و279 قرشًا/ك.و.س",
     "notes": "Prices from the April 2026 schedule; the class limits (100, 250, 600, 1000 kWh) follow the earlier commercial schedule. "
              "Check both against a bill before relying on the cost.",
     "classes": [{"up_to": 100, "blocks": [{"up_to": None, "price": 1.62}], "fixed": 5},
                 {"up_to": 250, "blocks": [{"up_to": None, "price": 2.16}], "fixed": 15},
                 {"up_to": 600, "blocks": [{"up_to": None, "price": 2.64}], "fixed": 20},
                 {"up_to": 1000, "blocks": [{"up_to": None, "price": 2.74}], "fixed": 25},
                 {"up_to": None, "blocks": [{"up_to": None, "price": 2.79}], "fixed": 40}]},
    {"tariff_id": "eg-mv-2026-04", "name": "Egypt medium voltage 11/22 kV (April 2026)", "name_ar": "جهد متوسط 11/22 ك.ف – مصر (أبريل 2026)",
     "utility": "electricity", "currency": "EGP", "effective": "2026-04-01",
     "source": f"{_ERA}, April 2026: medium-voltage users 255 piastres/kWh",
     "source_ar": "جدول أسعار جهاز تنظيم مرفق الكهرباء، أبريل 2026: مشتركو الجهد المتوسط 255 قرشًا/ك.و.س",
     "classes": [{"up_to": None, "blocks": [{"up_to": None, "price": 2.55}], "fixed": 0}]},
    {"tariff_id": "tou-template", "name": "Time of use – peak 17:00–22:00 (template)", "name_ar": "تعريفة زمنية – ذروة 17:00–22:00 (نموذج)",
     "utility": "electricity", "currency": "EGP", "effective": None,
     "source": "Template: example prices, enter the prices of your contract",
     "source_ar": "نموذج: أسعار للتوضيح، أدخل أسعار عقدك",
     "notes": "Each hour's consumption at the price of its period. Peak on every day of the year; change the hours, days and months to the contract's.",
     "classes": [{"up_to": None, "blocks": [{"up_to": None, "price": 2.55}], "fixed": 0}],
     "tou": {"periods": [{"name": "Peak", "name_ar": "ذروة", "from": "17:00", "to": "22:00", "price": 3.45}],
             "default_name": "Off-peak", "default_name_ar": "خارج الذروة", "default_price": 2.30}},
    {"tariff_id": "eg-water-res-2026", "name": "Egypt household water (2026)", "name_ar": "مياه منزلي – مصر (2026)",
     "utility": "water", "currency": "EGP", "effective": "2026-06-01",
     "source": "Household drinking-water tiers as published in June 2026 (banker.news); the Holding Company for Water and Wastewater "
               "said in August 2026 that no increase had been applied",
     "source_ar": "شرائح مياه الشرب المنزلية كما نُشرت في يونيو 2026 (banker.news)؛ وأعلنت الشركة القابضة لمياه الشرب والصرف الصحي في أغسطس 2026 أنه لم تُطبق زيادة",
     "notes": "Progressive tiers; sewage 80 % of the water charge; a monthly customer-service fee of about EGP 15.",
     "classes": [{"up_to": None, "blocks": [{"up_to": 10, "price": 2.0}, {"up_to": 20, "price": 3.0}, {"up_to": 30, "price": 4.0},
                                            {"up_to": None, "price": 4.5}], "fixed": 15}],
     "surcharges": [{"name": "Sewage", "name_ar": "الصرف الصحي", "percent": 80, "of": "energy"}]},
    {"tariff_id": "eg-gas-res", "name": "Egypt household natural gas", "name_ar": "غاز طبيعي منزلي – مصر",
     "utility": "gas", "currency": "EGP", "effective": None,
     "source": "Household gas tiers 0–30, 31–60 and over 60 m³ at EGP 2.50, 3.25 and 3.75 (invest.albanknote.com, updated August 2025; "
               "no effective date given)",
     "source_ar": "شرائح الغاز المنزلي 0–30 و31–60 وأكثر من 60 م³ بأسعار 2.50 و3.25 و3.75 جنيه (invest.albanknote.com، تحديث أغسطس 2025؛ دون تاريخ سريان)",
     "notes": "The month's total picks the tier and all of it is charged at that price. Check against a Petrotrade or Town Gas bill.",
     "classes": [{"up_to": 30, "blocks": [{"up_to": None, "price": 2.50}], "fixed": 0},
                 {"up_to": 60, "blocks": [{"up_to": None, "price": 3.25}], "fixed": 0},
                 {"up_to": None, "blocks": [{"up_to": None, "price": 3.75}], "fixed": 0}]},
]


# -------------------------------------------------------------------------------------------- checks
def _num(v, what, lo=None, allow_none=False):
    if v is None or v == "":
        if allow_none:
            return None
        raise ApiError(400, "BAD_REQUEST", f"{what}: a number")
    if isinstance(v, bool):
        raise ApiError(400, "BAD_REQUEST", f"{what}: a number")
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ApiError(400, "BAD_REQUEST", f"{what}: a number") from None
    if not math.isfinite(x) or (lo is not None and x < lo):
        raise ApiError(400, "BAD_REQUEST", f"{what}: a number of at least {lo}" if lo is not None else f"{what}: a finite number")
    return x


def _text(v, what, n=200, required=False):
    if v is None or v == "":
        if required:
            raise ApiError(400, "BAD_REQUEST", f"{what} is required")
        return None
    if not isinstance(v, str) or len(v) > n:
        raise ApiError(400, "BAD_REQUEST", f"{what}: text of at most {n} characters")
    return v.strip()


def _id(v, what):
    if not isinstance(v, str) or not ID_RE.match(v):
        raise ApiError(400, "BAD_REQUEST", f"{what}: lower-case letters, digits, '.', '-' or '_' (at most 100)")
    return v


def _day(v, what):
    try:
        return date.fromisoformat(str(v)).isoformat()
    except ValueError:
        raise ApiError(400, "BAD_REQUEST", f"{what}: a date YYYY-MM-DD") from None


def _hhmm(v, what):
    m = re.match(r"^([01]\d|2[0-4]):([0-5]\d)$", str(v or ""))
    if not m or (m.group(1) == "24" and m.group(2) != "00"):
        raise ApiError(400, "BAD_REQUEST", f"{what}: a time HH:MM")
    return int(m.group(1)) * 60 + int(m.group(2))


def check_tariff(doc: dict) -> dict:
    if not isinstance(doc, dict):
        raise ApiError(400, "BAD_REQUEST", "a tariff is an object")
    t = {"tariff_id": _id(doc.get("tariff_id"), "tariff_id"), "name": _text(doc.get("name"), "name", required=True),
         "name_ar": _text(doc.get("name_ar"), "name_ar"), "currency": _text(doc.get("currency"), "currency", 8) or "EGP",
         "source": _text(doc.get("source"), "source", 500), "notes": _text(doc.get("notes"), "notes", 1000),
         "source_ar": _text(doc.get("source_ar"), "source_ar", 500), "notes_ar": _text(doc.get("notes_ar"), "notes_ar", 1000),
         "effective": _day(doc["effective"], "effective") if doc.get("effective") else None,
         "prorate": bool(doc.get("prorate", False))}
    if doc.get("utility") not in UTILITIES:
        raise ApiError(400, "BAD_REQUEST", f"utility: one of {', '.join(UTILITIES)}")
    t["utility"] = doc["utility"]
    classes = doc.get("classes")
    if not isinstance(classes, list) or not 1 <= len(classes) <= 20:
        raise ApiError(400, "BAD_REQUEST", "classes: from 1 to 20 (a flat price is one class with one block)")
    out, last = [], 0.0
    for i, c in enumerate(classes):
        w = f"class {i + 1}"
        if not isinstance(c, dict):
            raise ApiError(400, "BAD_REQUEST", f"{w}: an object")
        up = _num(c.get("up_to"), f"{w}: up_to", 0, allow_none=True)
        if up is None and i != len(classes) - 1:
            raise ApiError(400, "BAD_REQUEST", f"{w}: only the last class has no limit")
        if up is not None and up <= last:
            raise ApiError(400, "BAD_REQUEST", f"{w}: its limit must be above the class before")
        if i == len(classes) - 1 and up is not None:
            raise ApiError(400, "BAD_REQUEST", f"{w}: the last class has no limit (up_to null)")
        blocks = c.get("blocks")
        if not isinstance(blocks, list) or not 1 <= len(blocks) <= 20:
            raise ApiError(400, "BAD_REQUEST", f"{w}: blocks, from 1 to 20")
        bl, prev = [], 0.0
        for j, b in enumerate(blocks):
            bw = f"{w}, block {j + 1}"
            if not isinstance(b, dict):
                raise ApiError(400, "BAD_REQUEST", f"{bw}: an object")
            bu = _num(b.get("up_to"), f"{bw}: up_to", 0, allow_none=True)
            if bu is None and j != len(blocks) - 1:
                raise ApiError(400, "BAD_REQUEST", f"{bw}: only the last block has no limit")
            if bu is not None and bu <= prev:
                raise ApiError(400, "BAD_REQUEST", f"{bw}: its limit must be above the block before")
            bl.append({"up_to": bu, "price": _num(b.get("price"), f"{bw}: price", 0)})
            prev = bu or prev
        if bl[-1]["up_to"] is not None and (up is None or bl[-1]["up_to"] < up):
            raise ApiError(400, "BAD_REQUEST", f"{w}: the blocks must cover the class (the last block without a limit)")
        out.append({"up_to": up, "blocks": bl, "fixed": _num(c.get("fixed", 0), f"{w}: fixed", 0)})
        last = up or last
    t["classes"] = out
    if doc.get("tou"):
        tou = doc["tou"]
        periods = tou.get("periods") if isinstance(tou, dict) else None
        if not isinstance(periods, list) or not 1 <= len(periods) <= 12:
            raise ApiError(400, "BAD_REQUEST", "tou.periods: from 1 to 12")
        ps = []
        for i, p in enumerate(periods):
            w = f"tou period {i + 1}"
            if not isinstance(p, dict):
                raise ApiError(400, "BAD_REQUEST", f"{w}: an object")
            fm, to = _hhmm(p.get("from"), f"{w}: from"), _hhmm(p.get("to"), f"{w}: to")
            if fm == to:
                raise ApiError(400, "BAD_REQUEST", f"{w}: from and to must differ")
            days = p.get("days")
            if days is not None and (not isinstance(days, list) or not days or any(not isinstance(d, int) or isinstance(d, bool) or not 0 <= d <= 6 for d in days)):
                raise ApiError(400, "BAD_REQUEST", f"{w}: days, 0 (Monday) to 6 (Sunday)")
            months = p.get("months")
            if months is not None and (not isinstance(months, list) or not months or any(not isinstance(m, int) or isinstance(m, bool) or not 1 <= m <= 12 for m in months)):
                raise ApiError(400, "BAD_REQUEST", f"{w}: months, 1 to 12")
            ps.append({"name": _text(p.get("name"), f"{w}: name", 40, required=True), "name_ar": _text(p.get("name_ar"), f"{w}: name_ar", 40),
                       "from": p["from"], "to": p["to"], "days": days, "months": months, "price": _num(p.get("price"), f"{w}: price", 0)})
        t["tou"] = {"periods": ps, "default_name": _text(tou.get("default_name"), "tou.default_name", 40) or "Off-peak",
                    "default_name_ar": _text(tou.get("default_name_ar"), "tou.default_name_ar", 40),
                    "default_price": _num(tou.get("default_price"), "tou.default_price", 0)}
    if doc.get("demand"):
        d = doc["demand"]
        if not isinstance(d, dict):
            raise ApiError(400, "BAD_REQUEST", "demand: an object")
        t["demand"] = {"price": _num(d.get("price"), "demand.price", 0), "min_kw": _num(d.get("min_kw", 0), "demand.min_kw", 0)}
    if doc.get("export"):
        e = doc["export"]
        if not isinstance(e, dict) or e.get("mode") not in ("net", "price"):
            raise ApiError(400, "BAD_REQUEST", "export.mode: net or price")
        if t["utility"] != "electricity":
            raise ApiError(400, "BAD_REQUEST", "export: electricity tariffs only")
        t["export"] = {"mode": "net"} if e["mode"] == "net" else {"mode": "price", "price": _num(e.get("price"), "export.price", 0)}
    t["fixed"] = _num(doc.get("fixed", 0), "fixed", 0)
    fees = doc.get("fees") or []
    if not isinstance(fees, list) or len(fees) > 10:
        raise ApiError(400, "BAD_REQUEST", "fees: at most 10")
    t["fees"] = [{"name": _text(f.get("name"), "fee name", 60, required=True), "name_ar": _text(f.get("name_ar"), "fee name_ar", 60),
                  "amount": _num(f.get("amount"), "fee amount", 0)} for f in fees if isinstance(f, dict)]
    sur = doc.get("surcharges") or []
    if not isinstance(sur, list) or len(sur) > 10:
        raise ApiError(400, "BAD_REQUEST", "surcharges: at most 10")
    t["surcharges"] = []
    for s in sur:
        if not isinstance(s, dict) or s.get("of", "energy") not in ("energy", "subtotal"):
            raise ApiError(400, "BAD_REQUEST", "surcharges: {name, percent, of: energy|subtotal}")
        t["surcharges"].append({"name": _text(s.get("name"), "surcharge name", 60, required=True), "name_ar": _text(s.get("name_ar"), "surcharge name_ar", 60),
                                "percent": _num(s.get("percent"), "surcharge percent", 0), "of": s.get("of", "energy")})
    return t


# -------------------------------------------------------------------------------------------- the cost of a quantity
def _in_period(p: dict, local: datetime) -> bool:
    if p.get("days") is not None and local.weekday() not in p["days"]:
        return False
    if p.get("months") is not None and local.month not in p["months"]:
        return False
    m = local.hour * 60 + local.minute
    fm, to = _hhmm(p["from"], "from"), _hhmm(p["to"], "to")
    return fm <= m < to if fm < to else (m >= fm or m < to)


def cost(t: dict, qty: float, *, export: float = 0.0, hourly: dict | None = None, max_kw: float | None = None,
         days: float | None = None, tz=None) -> dict:
    """What `qty` (the import of a period) costs under tariff `t`. hourly: {hour start ms: quantity} for a time-of-use
    tariff; days: the period's length (block limits and monthly charges are scaled to it when the tariff says so, or when
    the period is far from a month)."""
    unit = UTILITIES[t["utility"]]
    scale = 1.0
    if days is not None and (t.get("prorate") or not 27 <= days <= 32):
        scale = days / MONTH_DAYS
    lines: list[dict] = []

    def line(kind, label, label_ar, q, price, amount, u=unit):
        lines.append({"kind": kind, "label": label, "label_ar": label_ar, "qty": None if q is None else round(q, 3), "unit": u if q is not None else None,
                      "price": price, "amount": round(amount, 2)})

    qty = max(float(qty or 0), 0.0)
    export = max(float(export or 0), 0.0)
    ex = t.get("export") or {}
    billed, carried = qty, 0.0
    if ex.get("mode") == "net":
        billed, carried = max(qty - export, 0.0), max(export - qty, 0.0)
        if export:
            line("export", "Export offset (net metering)", "خصم المُصدَّر (صافي القياس)", -min(export, qty), None, 0.0)
    cls_i = next(i for i, c in enumerate(t["classes"]) if c["up_to"] is None or billed <= c["up_to"] * scale + 1e-9)
    cls = t["classes"][cls_i]
    if t.get("tou"):
        tou = t["tou"]
        sums: dict[str, list] = {}
        total_h = sum(hourly.values()) if hourly else 0.0
        k = billed / total_h if hourly and total_h > 0 else 0.0
        if hourly and total_h > 0:
            from zoneinfo import ZoneInfo
            zone = tz or ZoneInfo("UTC")
            for h, q in hourly.items():
                local = datetime.fromtimestamp(h / 1000, zone)
                p = next((p for p in tou["periods"] if _in_period(p, local)), None)
                key = p["name"] if p else tou["default_name"]
                s = sums.setdefault(key, [0.0, p["price"] if p else tou["default_price"], (p or {}).get("name_ar") if p else tou.get("default_name_ar")])
                s[0] += q * k
        else:                                      # no hourly figures: all at the default price
            sums[tou["default_name"]] = [billed, tou["default_price"], tou.get("default_name_ar")]
        for name, (q, price, name_ar) in sums.items():
            line("energy", name, name_ar or name, q, price, q * price)
    else:
        prev = 0.0
        for b in cls["blocks"]:
            hi = math.inf if b["up_to"] is None else b["up_to"] * scale
            q = min(billed, hi) - prev
            if q > 1e-9:
                label = f"{fmt_q(prev)}–{fmt_q(hi)} {unit}" if b["up_to"] is not None else (f"over {fmt_q(prev)} {unit}" if prev else f"all {unit}")
                label_ar = f"{fmt_q(prev)}–{fmt_q(hi)} {unit}" if b["up_to"] is not None else (f"أكثر من {fmt_q(prev)} {unit}" if prev else f"كل الاستهلاك")
                line("energy", label, label_ar, q, b["price"], q * b["price"])
            prev = hi
            if billed <= hi:
                break
        if not any(x["kind"] == "energy" for x in lines):
            line("energy", f"all {unit}", "كل الاستهلاك", 0.0, cls["blocks"][0]["price"], 0.0)
    energy = sum(x["amount"] for x in lines if x["kind"] == "energy")
    if cls["fixed"]:
        line("fixed", f"Customer service (class {cls_i + 1})" if len(t["classes"]) > 1 else "Customer service", f"خدمة العملاء (الشريحة {cls_i + 1})" if len(t["classes"]) > 1 else "خدمة العملاء",
             None, None, cls["fixed"] * scale)
    if t.get("fixed"):
        line("fixed", "Monthly fee", "رسم شهري", None, None, t["fixed"] * scale)
    for f in t.get("fees") or []:
        line("fee", f["name"], f.get("name_ar") or f["name"], None, None, f["amount"])
    if t.get("demand"):
        kw = max(max_kw or 0.0, t["demand"]["min_kw"])
        line("demand", "Demand charge", "قيمة الحمل الأقصى", kw, t["demand"]["price"], kw * t["demand"]["price"], "kW")
    if ex.get("mode") == "price" and export:
        line("export", "Export credit", "قيمة الطاقة المُصدَّرة", export, ex["price"], -export * ex["price"])
    subtotal = sum(x["amount"] for x in lines)
    for s in t.get("surcharges") or []:
        base = energy if s["of"] == "energy" else subtotal
        line("surcharge", f"{s['name']} ({fmt_q(s['percent'])} %)", f"{s.get('name_ar') or s['name']} ({fmt_q(s['percent'])} %)", None, None, base * s["percent"] / 100)
    total = round(sum(x["amount"] for x in lines), 2)
    return {"tariff_id": t["tariff_id"], "currency": t.get("currency", "EGP"), "quantity": round(qty, 3), "export": round(export, 3),
            "billed": round(billed, 3), "carried": round(carried, 3), "class": cls_i + 1, "unit": unit, "lines": lines,
            "energy": round(energy, 2), "total": total, "scaled": round(scale, 4) if scale != 1.0 else None}


def fmt_q(v: float) -> str:
    if v == math.inf:
        return "∞"
    return f"{v:,.0f}" if abs(v - round(v)) < 1e-6 else f"{v:,.1f}"


# -------------------------------------------------------------------------------------------- the service
class EnergyService:
    def __init__(self, store, platform=None, clock=now_ms):
        self.store, self.platform, self.clock = store, platform, clock
        self.meters: dict[str, dict] = {}
        self.tariffs: dict[str, dict] = {}
        self.bills: dict[str, dict] = {}
        self.settings = {"tolerance": DEFAULT_TOLERANCE}
        self._patterns: dict[str, tuple[float, list[str]]] = {}

    @property
    def tz(self):
        return self.store.tz

    async def load(self) -> None:
        for kind, into in (("meter", self.meters), ("tariff", self.tariffs), ("bill", self.bills)):
            into.clear()
            for d in await self.store.run(self.store.energy_docs, kind):
                into[d["_id"]] = {k: v for k, v in d.items() if k != "_id"}
        self.settings = {"tolerance": DEFAULT_TOLERANCE, **(await self.store.run(self.store.get_setting, "energy") or {})}

    # ---------------------------------------------------------------- definitions
    def overview(self) -> dict:
        return {"meters": sorted(self.meters.values(), key=lambda m: (list(UTILITIES).index(m["utility"]), m["name"].lower())),
                "tariffs": sorted(self.tariffs.values(), key=lambda t: t["name"].lower()),
                "bills": sorted(self.bills.values(), key=lambda b: (b["meter_id"], b["from"]), reverse=False),
                "presets": PRESETS, "utilities": UTILITIES, "settings": self.settings, "timezone": self.store.tz_name}

    async def save_settings(self, doc: dict, user: str) -> dict:
        if not isinstance(doc, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        tol = _num(doc.get("tolerance", self.settings["tolerance"]), "tolerance", 0.1)
        if tol > 20:
            raise ApiError(400, "BAD_REQUEST", "tolerance: at most 20 %")
        self.settings = {**self.settings, "tolerance": tol}
        await self.store.run(self.store.set_setting, "energy", self.settings, user)
        return self.settings

    async def save_tariff(self, doc: dict, user: str, tariff_id: str | None = None) -> dict:
        if isinstance(doc, dict) and tariff_id:
            doc = {**doc, "tariff_id": tariff_id}
        t = check_tariff(doc)
        t["updated"], t["updated_by"] = ms_to_iso(self.clock()), user
        await self.store.run(lambda: self.store.save_energy_doc("tariff", t["tariff_id"], t, user))
        self.tariffs[t["tariff_id"]] = t
        return t

    async def delete_tariff(self, tariff_id: str) -> None:
        if tariff_id not in self.tariffs:
            raise ApiError(404, "NOT_FOUND", f"no tariff {tariff_id}")
        used = [m["meter_id"] for m in self.meters.values() if m.get("tariff_id") == tariff_id]
        if used:
            raise ApiError(409, "IN_USE", f"the tariff is used by {', '.join(used[:5])}")
        await self.store.run(self.store.delete_energy_doc, "tariff", tariff_id)
        del self.tariffs[tariff_id]

    def check_meter(self, doc: dict) -> dict:
        if not isinstance(doc, dict):
            raise ApiError(400, "BAD_REQUEST", "a meter is an object")
        m = {"meter_id": _id(doc.get("meter_id"), "meter_id"), "name": _text(doc.get("name"), "name", required=True),
             "name_ar": _text(doc.get("name_ar"), "name_ar"), "asset_id": _text(doc.get("asset_id"), "asset_id"),
             "account": _text(doc.get("account"), "account", 60), "notes": _text(doc.get("notes"), "notes", 1000),
             "tariff_id": doc.get("tariff_id") or None}
        if doc.get("utility") not in UTILITIES:
            raise ApiError(400, "BAD_REQUEST", f"utility: one of {', '.join(UTILITIES)}")
        m["utility"] = doc["utility"]
        if m["tariff_id"]:
            t = self.tariffs.get(m["tariff_id"])
            if not t:
                raise ApiError(400, "BAD_REQUEST", f"no tariff {m['tariff_id']}")
            if t["utility"] != m["utility"]:
                raise ApiError(400, "BAD_REQUEST", f"tariff {m['tariff_id']} is for {t['utility']}")
        kind = doc.get("kind", "register")
        if kind == "register":
            m["kind"] = "register"
            tag = doc.get("tag")
            if not isinstance(tag, str) or not TAG_RE.match(tag) or "*" in tag:
                raise ApiError(400, "BAD_REQUEST", "tag: the counter tag (kWh or m³ register)")
            m["tag"] = tag
            for k in ("export_tag", "demand_tag"):
                v = doc.get(k) or None
                if v is not None and (not isinstance(v, str) or not TAG_RE.match(v) or "*" in v):
                    raise ApiError(400, "BAD_REQUEST", f"{k}: a tag id")
                if v and m["utility"] != "electricity":
                    raise ApiError(400, "BAD_REQUEST", f"{k}: electricity meters only")
                m[k] = v
            m["factor"] = _num(doc.get("factor", 1), "factor")
            if m["factor"] == 0:
                raise ApiError(400, "BAD_REQUEST", "factor: not zero")
        elif kind == "virtual":
            m["kind"] = "virtual"
            terms = doc.get("terms")
            if not isinstance(terms, list) or not 1 <= len(terms) <= 50:
                raise ApiError(400, "BAD_REQUEST", "terms: from 1 to 50")
            m["terms"] = []
            for i, x in enumerate(terms):
                if not isinstance(x, dict) or bool(x.get("meter")) == bool(x.get("tags")):
                    raise ApiError(400, "BAD_REQUEST", f"term {i + 1}: either a meter or a tags pattern")
                f = _num(x.get("factor", 1), f"term {i + 1}: factor")
                if x.get("meter"):
                    other = self.meters.get(x["meter"])
                    if not other and x["meter"] != m["meter_id"]:
                        raise ApiError(400, "BAD_REQUEST", f"term {i + 1}: no meter {x['meter']}")
                    if other and other["utility"] != m["utility"]:
                        raise ApiError(400, "BAD_REQUEST", f"term {i + 1}: {x['meter']} measures {other['utility']}")
                    m["terms"].append({"meter": x["meter"], "factor": f})
                else:
                    if not isinstance(x["tags"], str) or not TAG_RE.match(x["tags"]):
                        raise ApiError(400, "BAD_REQUEST", f"term {i + 1}: tags, a tag id or pattern with *")
                    m["terms"].append({"tags": x["tags"], "factor": f})
            # loops
            graph = {**{k: v for k, v in self.meters.items()}, m["meter_id"]: m}

            def visit(mid, path):
                if mid in path:
                    raise ApiError(400, "BAD_REQUEST", f"a loop: {' → '.join(path + [mid])}")
                for x in graph.get(mid, {}).get("terms") or []:
                    if x.get("meter"):
                        visit(x["meter"], path + [mid])
            visit(m["meter_id"], [])
        else:
            raise ApiError(400, "BAD_REQUEST", "kind: register or virtual")
        return m

    async def save_meter(self, doc: dict, user: str, meter_id: str | None = None) -> dict:
        if isinstance(doc, dict) and meter_id:
            doc = {**doc, "meter_id": meter_id}
        m = self.check_meter(doc)
        if m.get("asset_id"):
            names = await self.store.run(self.store.asset_names)
            if m["asset_id"] not in names:
                raise ApiError(400, "BAD_REQUEST", f"no asset {m['asset_id']}")
        m["updated"], m["updated_by"] = ms_to_iso(self.clock()), user
        await self.store.run(lambda: self.store.save_energy_doc("meter", m["meter_id"], m, user))
        self.meters[m["meter_id"]] = m
        return m

    async def delete_meter(self, meter_id: str) -> None:
        if meter_id not in self.meters:
            raise ApiError(404, "NOT_FOUND", f"no meter {meter_id}")
        used = [x["meter_id"] for x in self.meters.values() if any(t.get("meter") == meter_id for t in x.get("terms") or [])]
        if used:
            raise ApiError(409, "IN_USE", f"the meter is part of {', '.join(used[:5])}")
        if any(b["meter_id"] == meter_id for b in self.bills.values()):
            raise ApiError(409, "IN_USE", "the meter has bills; delete them first")
        await self.store.run(self.store.delete_energy_doc, "meter", meter_id)
        del self.meters[meter_id]

    async def add_bill(self, doc: dict, user: str) -> dict:
        if not isinstance(doc, dict):
            raise ApiError(400, "BAD_REQUEST", "a bill is an object")
        m = self.meters.get(doc.get("meter_id"))
        if not m:
            raise ApiError(400, "BAD_REQUEST", f"no meter {doc.get('meter_id')}")
        f, t = _day(doc.get("from"), "from"), _day(doc.get("to"), "to")
        if t <= f:
            raise ApiError(400, "BAD_REQUEST", "to: after from (the two reading dates)")
        if (date.fromisoformat(t) - date.fromisoformat(f)).days > 100:
            raise ApiError(400, "BAD_REQUEST", "a bill covers at most 100 days")
        b = {"meter_id": m["meter_id"], "from": f, "to": t, "quantity": _num(doc.get("quantity"), "quantity", 0),
             "export": _num(doc.get("export"), "export", 0, allow_none=True), "max_kw": _num(doc.get("max_kw"), "max_kw", 0, allow_none=True),
             "amount": _num(doc.get("amount"), "amount", 0, allow_none=True), "estimated": bool(doc.get("estimated")),
             "reading_from": _num(doc.get("reading_from"), "reading_from", 0, allow_none=True),
             "reading_to": _num(doc.get("reading_to"), "reading_to", 0, allow_none=True),
             "number": _text(doc.get("number"), "number", 60), "notes": _text(doc.get("notes"), "notes", 1000),
             "source": doc.get("source") if doc.get("source") in ("paper", "twin") else "paper"}
        if b["reading_from"] is not None and b["reading_to"] is not None and b["reading_to"] < b["reading_from"]:
            raise ApiError(400, "BAD_REQUEST", "reading_to: not below reading_from")
        if b["export"] is not None and m["utility"] != "electricity":
            raise ApiError(400, "BAD_REQUEST", "export: electricity bills only")
        b["bill_id"] = f"{m['meter_id']}.{f}"
        b["entered"], b["entered_by"] = ms_to_iso(self.clock()), user
        await self.store.run(lambda: self.store.save_energy_doc("bill", b["bill_id"], b, user))
        self.bills[b["bill_id"]] = b
        return b

    async def delete_bill(self, bill_id: str) -> None:
        if bill_id not in self.bills:
            raise ApiError(404, "NOT_FOUND", f"no bill {bill_id}")
        await self.store.run(self.store.delete_energy_doc, "bill", bill_id)
        del self.bills[bill_id]

    # ---------------------------------------------------------------- figures
    def local(self, d: date) -> int:
        return int(datetime(d.year, d.month, d.day, tzinfo=self.tz).timestamp() * 1000)

    async def _expand(self, pattern: str) -> list[str]:
        if "*" not in pattern:
            return [pattern]
        hit = self._patterns.get(pattern)
        if hit and time.monotonic() - hit[0] < 600:
            return hit[1]
        tags = await self.store.run(self.store.counter_tags, pattern.replace("*", "%"))
        rx = re.compile("^" + re.escape(pattern).replace(r"\*", "[^.]*") + "$")
        tags = [x for x in tags if rx.match(x)]
        self._patterns[pattern] = (time.monotonic(), tags)
        return tags

    async def _plan(self, meter_ids) -> tuple[dict, set]:
        """{meter_id: meter} with every meter they need, and every tag to read."""
        need: dict[str, dict] = {}
        tags: set[str] = set()

        async def add(mid):
            if mid in need:
                return
            m = self.meters[mid]
            need[mid] = m
            if m["kind"] == "register":
                tags.update(x for x in (m["tag"], m.get("export_tag")) if x)
            else:
                for x in m["terms"]:
                    if x.get("meter"):
                        await add(x["meter"])
                    else:
                        tags.update(await self._expand(x["tags"]))
        for mid in meter_ids:
            await add(mid)
        return need, tags

    async def _hourly(self, tags: list[str], f: int, t: int) -> dict[str, dict[int, float]]:
        """Each hour's increase of each counter in [f, t), from the hourly history."""
        await self.store.run(self.store.flush_rollups)
        rows = await self.store.run(self.store.rollups, "rollup_1h", tags, f - 6 * HOUR, t)
        out: dict[str, dict[int, float]] = {}
        prev: dict[str, float] = {}
        for tag, b, n, s, mn, mx, fts, fv, lts, lv in rows:
            if b >= f and tag in prev:
                inc = lv - prev[tag]
                if inc >= 0:
                    out.setdefault(tag, {})[b] = inc
            elif b >= f:
                out.setdefault(tag, {})[b] = max(lv - fv, 0.0)
            prev[tag] = lv
        return out

    async def period(self, meter_ids: list[str], f: int, t: int) -> dict[str, dict]:
        """Per meter over [f, t): quantity (import), export, highest demand (kW), and hourly figures when its tariff is
        time-of-use. A meter without history in the period has quantity None."""
        need, tags = await self._plan(meter_ids)
        demand_tags = {m["demand_tag"] for m in need.values() if m.get("demand_tag")}
        agg = await self.platform.reports.aggregate(sorted(tags | demand_tags), f, t)
        from .reports import ReportService
        delta = {x: ReportService.value(agg.get(x), "delta", (t - f) / HOUR) for x in tags}
        tou = [mid for mid in meter_ids if (self.tariffs.get(need[mid].get("tariff_id") or "") or {}).get("tou")]
        hourly_tags: dict[str, dict[int, float]] = {}
        if tou:
            htags = set()
            sub, _ = await self._plan(tou)
            for m in sub.values():
                if m["kind"] == "register":
                    htags.add(m["tag"])
                else:
                    for x in m["terms"]:
                        if x.get("tags"):
                            htags.update(await self._expand(x["tags"]))
            hourly_tags = await self._hourly(sorted(htags), f, t)
        done: dict[str, dict] = {}

        def series(tag, factor):
            return {h: q * factor for h, q in (hourly_tags.get(tag) or {}).items()}

        def add_series(a, b, k=1.0):
            for h, q in b.items():
                a[h] = a.get(h, 0.0) + k * q

        async def calc(mid):
            if mid in done:
                return done[mid]
            m = need[mid]
            if m["kind"] == "register":
                q, e = delta.get(m["tag"]), delta.get(m.get("export_tag")) if m.get("export_tag") else None
                r = {"quantity": None if q is None else q * m["factor"], "export": None if e is None else e * m["factor"],
                     "hourly": series(m["tag"], m["factor"]), "missing": 0 if q is not None else 1, "counters": 1}
            else:
                r = {"quantity": 0.0, "export": None, "hourly": {}, "missing": 0, "counters": 0}
                for x in m["terms"]:
                    if x.get("meter"):
                        s = await calc(x["meter"])
                        r["missing"] += s["missing"]
                        r["counters"] += s["counters"]
                        if s["quantity"] is None:
                            r["quantity"] = None
                        elif r["quantity"] is not None:
                            r["quantity"] += x["factor"] * s["quantity"]
                        if s["export"] is not None:
                            r["export"] = (r["export"] or 0.0) + x["factor"] * s["export"]
                        add_series(r["hourly"], s["hourly"], x["factor"])
                    else:
                        for tag in await self._expand(x["tags"]):
                            r["counters"] += 1
                            d = delta.get(tag)
                            if d is None:
                                r["missing"] += 1
                            elif r["quantity"] is not None:
                                r["quantity"] += x["factor"] * d
                            add_series(r["hourly"], series(tag, 1.0), x["factor"])
                if r["counters"] and r["missing"] == r["counters"]:
                    r["quantity"] = None
            if m.get("demand_tag"):
                a = agg.get(m["demand_tag"]) or {}
                r["max_kw"] = a.get("max")
            done[mid] = r
            return r
        out = {}
        for mid in meter_ids:
            r = dict(await calc(mid))
            out[mid] = r
        return out

    def price(self, m: dict, r: dict, days: float, with_hourly: bool = True) -> dict | None:
        t = self.tariffs.get(m.get("tariff_id") or "")
        if not t or r.get("quantity") is None:
            return None
        return cost(t, max(r["quantity"], 0.0), export=r.get("export") or 0.0, hourly=r.get("hourly") if with_hourly else None,
                    max_kw=r.get("max_kw"), days=days, tz=self.tz)

    def _row(self, m: dict) -> dict:
        return {"meter_id": m["meter_id"], "name": m["name"], "name_ar": m.get("name_ar"), "utility": m["utility"], "unit": UTILITIES[m["utility"]],
                "kind": m["kind"], "asset_id": m.get("asset_id"), "tariff_id": m.get("tariff_id")}

    async def usage(self, f: int, t: int, meter_ids: list[str] | None = None) -> dict:
        ids = [x for x in (meter_ids or list(self.meters)) if x in self.meters]
        res = await self.period(ids, f, t)
        days = (t - f) / DAY
        rows = []
        for mid in ids:
            m, r = self.meters[mid], res[mid]
            c = self.price(m, r, days)
            rows.append({**self._row(m), "quantity": _r(r["quantity"]), "export": _r(r.get("export")), "max_kw": _r(r.get("max_kw")),
                         "missing": r["missing"], "counters": r["counters"], "cost": c})
        return {"from": ms_to_iso(f), "to": ms_to_iso(t), "days": round(days, 3), "meters": rows}

    def months(self, n: int, now: int | None = None) -> list[tuple[str, int, int, bool]]:
        now = now or self.clock()
        d = datetime.fromtimestamp(now / 1000, self.tz).date().replace(day=1)
        out = []
        for _ in range(n):
            nxt = (d + timedelta(days=32)).replace(day=1)
            f, t = self.local(d), self.local(nxt)
            out.append((d.strftime("%Y-%m"), f, min(t, now), t > now))
            d = (d - timedelta(days=1)).replace(day=1)
        return list(reversed(out))

    async def monthly(self, n: int = 12, meter_ids: list[str] | None = None) -> dict:
        if not 1 <= n <= 36:
            raise ApiError(400, "BAD_REQUEST", "months: from 1 to 36")
        ids = [x for x in (meter_ids or list(self.meters)) if x in self.meters]
        months = self.months(n)
        cols = []
        for key, f, t, partial in months:
            res = await self.period(ids, f, t) if t > f else {mid: {"quantity": None} for mid in ids}
            full_days = (date.fromisoformat(key + "-01") + timedelta(days=32)).replace(day=1) - date.fromisoformat(key + "-01")
            cols.append((res, full_days.days))
        rows = []
        for mid in ids:
            m = self.meters[mid]
            vals = []
            for (res, days), (key, f, t, partial) in zip(cols, months):
                r = res[mid]
                c = self.price(m, r, days) if r.get("quantity") is not None else None
                vals.append({"quantity": _r(r.get("quantity")), "export": _r(r.get("export")), "cost": c["total"] if c else None})
            rows.append({**self._row(m), "values": vals})
        return {"months": [{"month": k, "from": ms_to_iso(f), "to": ms_to_iso(t), "partial": p} for k, f, t, p in months], "meters": rows,
                "currency": "EGP"}

    async def reconcile(self) -> dict:
        tol = self.settings["tolerance"]
        out = []
        for b in sorted(self.bills.values(), key=lambda b: (b["meter_id"], b["from"])):
            m = self.meters.get(b["meter_id"])
            if not m:
                continue
            f, t = self.local(date.fromisoformat(b["from"])), self.local(date.fromisoformat(b["to"]))
            days = (date.fromisoformat(b["to"]) - date.fromisoformat(b["from"])).days
            r = (await self.period([m["meter_id"]], f, t))[m["meter_id"]] if f < self.clock() else {"quantity": None}
            q = r.get("quantity")
            row = {"bill_id": b["bill_id"], "meter_id": m["meter_id"], "meter": m["name"], "meter_ar": m.get("name_ar"), "utility": m["utility"],
                   "unit": UTILITIES[m["utility"]], "from": b["from"], "to": b["to"], "days": days, "source": b.get("source"), "estimated": b["estimated"],
                   "billed": b["quantity"], "measured": _r(q), "quantity_diff": _pct(q, b["quantity"]),
                   "billed_export": b.get("export"), "measured_export": _r(r.get("export")), "export_diff": _pct(r.get("export"), b.get("export")),
                   "amount": b.get("amount"), "tariff_id": m.get("tariff_id"), "tariff_amount": None, "amount_diff": None, "cost": None}
            t_ = self.tariffs.get(m.get("tariff_id") or "")
            if t_ and b.get("amount") is not None:
                hourly = None
                if t_.get("tou") and r.get("hourly") and q:
                    hourly = {h: v * b["quantity"] / q for h, v in r["hourly"].items()}
                c = cost(t_, b["quantity"], export=b.get("export") or 0.0, hourly=hourly, max_kw=b.get("max_kw") if b.get("max_kw") is not None else r.get("max_kw"),
                         days=days, tz=self.tz)
                row["cost"], row["tariff_amount"] = c, c["total"]
                row["amount_diff"] = _pct(c["total"], b["amount"])
            checks = [row["quantity_diff"]] + ([row["export_diff"]] if b.get("export") else []) + ([row["amount_diff"]] if row["amount"] is not None and t_ else [])
            if b["estimated"]:
                row["status"] = "estimated"
            elif q is None:
                row["status"] = "no_data"
            else:
                row["status"] = "pass" if all(x is not None and abs(x) <= tol for x in checks) else "fail"
            out.append(row)
        counted = [x for x in out if x["status"] in ("pass", "fail")]
        return {"tolerance": tol, "bills": out, "counted": len(counted), "passed": sum(x["status"] == "pass" for x in counted),
                "verdict": bool(counted) and all(x["status"] == "pass" for x in counted)}


def _r(v, n=3):
    return None if v is None else round(v, n)


def _pct(measured, billed):
    if measured is None or billed is None:
        return None
    if billed == 0:
        return 0.0 if abs(measured) < 1e-9 else None
    return round((measured - billed) / billed * 100, 2)
