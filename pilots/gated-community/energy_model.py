"""The compound's energy model (roadmap step 3.1): tariffs, meters on assets, virtual meters, and the utility bills the
twin makes for itself.

Utility accounts (each gets a monthly bill from the twin; the other meters are the compound's own sub-meters):

    mv-intake      11 kV intake, the compound's electricity account          EgyptERA medium voltage
    water-inlet    bulk water inlet, the compound's water account            a contract price (customer-defined)
    club-meter     clubhouse, two-way: the roof PV exports at times          commercial, net metering
    c012-*         one resident's own accounts (villa C-012): electricity, water and gas, on the household tariffs

The twin's "utility" reads its own meters on a reading day each month. Its meters are not ours: each account's meter
reads a little differently (well inside ±2 %), and one water bill is on an estimated reading (+6 %) — the platform
shows it but does not count it.
"""
from __future__ import annotations

import zlib
from datetime import date, datetime, timedelta

from daq_platform.energy import PRESETS, check_tariff, cost

PRESET = {t["tariff_id"]: t for t in PRESETS}


def tariffs() -> list[dict]:
    out = [dict(PRESET[i]) for i in ("eg-mv-2026-04", "eg-res-2026-08", "eg-water-res-2026", "eg-gas-res")]
    out.append({**PRESET["eg-com-2026-04"], "tariff_id": "eg-com-net", "name": "Commercial electricity with net metering (roof PV)",
                "name_ar": "كهرباء تجاري بصافي القياس (طاقة شمسية)", "export": {"mode": "net"},
                "notes": "The commercial preset with net metering: what the roof PV exports first offsets what is imported in the month."})
    out.append({**PRESET["tou-template"], "tariff_id": "ev-tou", "name": "EV charging recharge (time of use)", "name_ar": "إعادة تحميل شحن السيارات (تعريفة زمنية)",
                "source": "Compound's own price list for residents' EV charging (example)",
                "notes": "Internal recharge: what residents pay the compound for charging; dearer in the evening peak."})
    out.append({"tariff_id": "bulk-water", "name": "Bulk water supply contract (example)", "name_ar": "عقد توريد مياه بالجملة (مثال)",
                "utility": "water", "currency": "EGP", "effective": "2026-01-01",
                "source": "Example contract price, to be replaced by the compound's supply contract",
                "classes": [{"up_to": None, "blocks": [{"up_to": None, "price": 6.5}], "fixed": 250}],
                "surcharges": [{"name": "Sewage", "name_ar": "الصرف الصحي", "percent": 80, "of": "energy"}]})
    return out


def meters() -> list[dict]:
    e, w = "electricity", "water"
    return [
        # electricity: the utility account, the transformers, the villas (every LV feeder), and what the numbers leave
        {"meter_id": "mv-intake", "name": "11 kV intake (utility account)", "name_ar": "مغذي 11 ك.ف (حساب شركة الكهرباء)", "utility": e,
         "asset_id": "mv-intake", "tag": "gc.mv.intake.energy-import", "tariff_id": "eg-mv-2026-04", "account": "NCEDC 7731-0042"},
        {"meter_id": "t1", "name": "Transformer T1 LV", "name_ar": "المحول T1 جهد منخفض", "utility": e, "asset_id": "ss1-t1-meter", "tag": "gc.ss1.t1-meter.energy-import"},
        {"meter_id": "t2", "name": "Transformer T2 LV", "name_ar": "المحول T2 جهد منخفض", "utility": e, "asset_id": "ss2-t2-meter", "tag": "gc.ss2.t2-meter.energy-import"},
        {"meter_id": "villas-elec", "name": "All villas (LV feeders)", "name_ar": "كل الفيلات (مغذيات الجهد المنخفض)", "utility": e, "kind": "virtual",
         "terms": [{"tags": "gc.ss*.feeder-*.energy-import"}]},
        {"meter_id": "operator-elec", "name": "Operator's electricity (all but the villas)", "name_ar": "كهرباء المشغل (كل شيء عدا الفيلات)", "utility": e, "kind": "virtual",
         "terms": [{"meter": "mv-intake"}, {"meter": "villas-elec", "factor": -1}]},
        {"meter_id": "losses", "name": "11 kV and transformer losses", "name_ar": "فقد شبكة 11 ك.ف والمحولات", "utility": e, "kind": "virtual",
         "terms": [{"meter": "mv-intake"}, {"meter": "t1", "factor": -1}, {"meter": "t2", "factor": -1}]},
        {"meter_id": "common-elec", "name": "Common services (not villas)", "name_ar": "الخدمات المشتركة (غير الفيلات)", "utility": e, "kind": "virtual",
         "terms": [{"meter": "t1"}, {"meter": "t2"}, {"meter": "villas-elec", "factor": -1}]},
        {"meter_id": "club-meter", "name": "Clubhouse (two-way, utility account)", "name_ar": "النادي (عداد ثنائي الاتجاه)", "utility": e, "asset_id": "club-meter",
         "tag": "gc.clubhouse.meter.energy-import", "export_tag": "gc.clubhouse.meter.energy-export", "tariff_id": "eg-com-net", "account": "NCEDC 7731-0107"},
        {"meter_id": "club-pv", "name": "Clubhouse roof PV generation", "name_ar": "إنتاج الطاقة الشمسية – سطح النادي", "utility": e, "asset_id": "club-pv",
         "tag": "gc.clubhouse.pv-club.energy", "factor": 0.001},
        {"meter_id": "school-pv", "name": "School roof PV generation", "name_ar": "إنتاج الطاقة الشمسية – سطح المدرسة", "utility": e, "asset_id": "school-pv",
         "tag": "gc.school.pv-school.energy", "factor": 0.001},
        {"meter_id": "ev", "name": "EV chargers (residents' recharge)", "name_ar": "شواحن السيارات الكهربائية", "utility": e, "asset_id": "ev-meter",
         "tag": "gc.ev.meter.energy-import", "tariff_id": "ev-tou"},
        {"meter_id": "ps1", "name": "Pump station PS-1", "name_ar": "محطة الضخ PS-1", "utility": e, "asset_id": "ps1-meter", "tag": "gc.ps1.meter.energy-import"},
        {"meter_id": "street-lighting", "name": "Street lighting", "name_ar": "إنارة الشوارع", "utility": e, "tag": "gc.lighting.meter.energy-import", "tariff_id": "eg-mv-2026-04"},
        # water: the utility account, what the villas and the buildings use, and what is not billed to anyone (NRW)
        {"meter_id": "water-inlet", "name": "Bulk water inlet (utility account)", "name_ar": "عداد المياه الرئيسي (حساب شركة المياه)", "utility": w,
         "asset_id": "water-inlet", "tag": "gc.water.inlet.total", "tariff_id": "bulk-water", "account": "CWWC 55-21980"},
        {"meter_id": "villas-water", "name": "All villas' water meters", "name_ar": "عدادات مياه كل الفيلات", "utility": w, "kind": "virtual",
         "terms": [{"tags": "gc.zone-*.*.water-m3"}]},
        {"meter_id": "buildings-water", "name": "Clubhouse, mosque, school and irrigation", "name_ar": "النادي والمسجد والمدرسة والري", "utility": w, "kind": "virtual",
         "terms": [{"tags": "gc.clubhouse.water-meter.total"}, {"tags": "gc.mosque.water-meter.total"}, {"tags": "gc.school.water-meter.total"},
                   {"tags": "gc.irrigation.main-meter.total"}]},
        {"meter_id": "nrw", "name": "Water not billed (losses and leaks)", "name_ar": "مياه غير محاسب عليها (فواقد وتسربات)", "utility": w, "kind": "virtual",
         "terms": [{"meter": "water-inlet"}, {"meter": "villas-water", "factor": -1}, {"meter": "buildings-water", "factor": -1}]},
        {"meter_id": "villas-gas", "name": "All villas' gas meters", "name_ar": "عدادات غاز كل الفيلات", "utility": "gas", "kind": "virtual",
         "terms": [{"tags": "gc.zone-*.*.gas-m3"}]},
        # one resident's own accounts, on the household tariffs
        {"meter_id": "c012-elec", "name": "Villa C-012 electricity", "name_ar": "فيلا C-012 كهرباء", "utility": e, "asset_id": "villa-c012",
         "tag": "gc.zone-c.c012.elec-kwh", "tariff_id": "eg-res-2026-08", "account": "NCEDC 7731-5512"},
        {"meter_id": "c012-water", "name": "Villa C-012 water", "name_ar": "فيلا C-012 مياه", "utility": w, "asset_id": "villa-c012",
         "tag": "gc.zone-c.c012.water-m3", "tariff_id": "eg-water-res-2026", "account": "CWWC 55-30412"},
        {"meter_id": "c012-gas", "name": "Villa C-012 gas", "name_ar": "فيلا C-012 غاز", "utility": "gas", "asset_id": "villa-c012",
         "tag": "gc.zone-c.c012.gas-m3", "tariff_id": "eg-gas-res", "account": "TG 1029-884"},
    ]


# the utility's own meters: how far each reads from ours, and which bill is on an estimated reading
ACCOUNTS = {"mv-intake": 0.006, "water-inlet": -0.008, "club-meter": 0.003, "c012-elec": -0.004, "c012-water": 0.011, "c012-gas": 0.009}
ESTIMATED = {("water-inlet", 0): 0.06}            # the first water bill: the reader did not get in, +6 %


def reading_dates(start_s: float, end_s: float, tz) -> list[date]:
    """The utility's reading days inside the history: the day after it starts, then the same day each month (at most
    the 28th), up to today."""
    first = datetime.fromtimestamp(start_s, tz).date() + timedelta(days=1)
    if first.day > 28:
        first = (first.replace(day=1) + timedelta(days=32)).replace(day=1)
    day, d, out = first.day, first, []
    today = datetime.fromtimestamp(end_s, tz).date()
    while d <= today:
        out.append(d)
        d = (d.replace(day=1) + timedelta(days=32)).replace(day=day)
    return out


class BillMaker:
    """Collects the registers of the utility accounts at each reading day (local midnight) while history is generated,
    then writes the bills the utility would send."""

    def __init__(self, start_s: float, end_s: float, tz):
        self.tz = tz
        self.dates = reading_dates(start_s, end_s, tz)
        self.marks = [datetime(d.year, d.month, d.day, tzinfo=tz).timestamp() for d in self.dates]
        self.meters = {m["meter_id"]: m for m in meters()}
        self.watch = {self.meters[a][k] for a in ACCOUNTS for k in ("tag", "export_tag") if self.meters[a].get(k)}
        self.readings: list[dict] = []                     # one {tag: value} per reading day reached
        self._last: dict | None = None

    def on_step(self, t: float, values: dict) -> None:
        # the reading at midnight is the meter as it stood then: the last step before it (an hourly step can
        # straddle midnight, and a tank filling in that hour would put an hour's water on the wrong side)
        while len(self.readings) < len(self.marks) and t >= self.marks[len(self.readings)] and self._last is not None:
            self.readings.append(dict(self._last))
        self._last = dict(values)

    def bills(self) -> list[dict]:
        tariffs_ = {t["tariff_id"]: check_tariff(t) for t in tariffs()}
        out = []
        for acct, err in ACCOUNTS.items():
            m = self.meters[acct]
            for i in range(len(self.readings) - 1):
                a, b = self.readings[i], self.readings[i + 1]
                if m["tag"] not in a or m["tag"] not in b:
                    continue
                k = 1 + err + ESTIMATED.get((acct, i), 0.0)
                q = round((b[m["tag"]] - a[m["tag"]]) * m.get("factor", 1) * k, 1)
                ex = round((b[m["export_tag"]] - a[m["export_tag"]]) * k, 1) if m.get("export_tag") else None
                f, t = self.dates[i], self.dates[i + 1]
                amount = cost(tariffs_[m["tariff_id"]], q, export=ex or 0.0, days=(t - f).days)["total"]
                r0 = round(a[m["tag"]] * m.get("factor", 1))
                out.append({"meter_id": acct, "from": str(f), "to": str(t), "quantity": q, "export": ex, "amount": amount,
                            "estimated": (acct, i) in ESTIMATED, "reading_from": r0, "reading_to": round(r0 + q, 1),
                            "number": f"{m['account'].split()[0]}-{t:%Y%m}-{zlib.crc32(acct.encode()) % 9000 + 1000}", "source": "twin",
                            "notes": "Made by the twin's utility from its own meter" + (" (estimated reading)" if (acct, i) in ESTIMATED else "")})
        return out


# ---------------------------------------------------------------------------------------------- step 3.2: performance
TEMP = "gc.clubhouse.weather.outdoor-temp"
ROAD_KM = 14.2                                    # the compound's lit roads
CHILLER_TR = 350 / 3.517                          # each chiller: 350 kW of cooling = 99.5 TR


def performance(history_start_ms: int | None, ecm_at: float | None, tz) -> dict:
    """The compound's EnPIs and baselines. The base period: the days of history before the measures (or all the history
    when there are none), from the first whole day; baselines need 14 days at least."""
    base = None
    if history_start_ms:
        f = datetime.fromtimestamp(history_start_ms / 1000, tz).date() + timedelta(days=1)
        t = datetime.fromtimestamp(ecm_at, tz).date() if ecm_at else datetime.now(tz).date()
        if (t - f).days >= 14:
            base = {"from": str(f), "to": str(t)}
    meter = lambda m: {"kind": "meter", "meter": m}                                         # noqa: E731
    enpis = [
        {"enpi_id": "villa-kwh", "name": "Electricity per occupied villa", "name_ar": "كهرباء لكل فيلا مأهولة", "unit": "kWh/villa/day", "decimals": 1,
         "numerator": [meter("villas-elec")], "denominator": [{"kind": "asset_count", "template": "villa", "attr": "Occupied", "equals": True}],
         "per": [{"kind": "days"}], "base": base, "target_pct": 5},
        {"enpi_id": "pump-kwh-m3", "name": "Pumping energy per m³", "name_ar": "طاقة الضخ لكل م³", "unit": "kWh/m³", "decimals": 3,
         "numerator": [meter("ps1")], "denominator": [{"kind": "integral", "tag": "gc.ps1.outflow"}], "base": base, "target_pct": 5},
        {"enpi_id": "chiller-kw-tr", "name": "Clubhouse chillers kW/TR", "name_ar": "كفاءة مبردات النادي ك.و/طن تبريد", "unit": "kW/TR", "decimals": 3,
         "numerator": [{"kind": "integral", "tag": f"gc.clubhouse.chiller-{i}.power"} for i in (1, 2)],
         "denominator": [{"kind": "integral", "tag": f"gc.clubhouse.chiller-{i}.load-pct", "factor": CHILLER_TR / 100} for i in (1, 2)], "base": base},
        {"enpi_id": "lighting-kwh-km", "name": "Street lighting per km per night", "name_ar": "إنارة الشوارع لكل كم في الليلة", "unit": "kWh/km/night", "decimals": 2,
         "numerator": [meter("street-lighting")], "denominator": [{"kind": "constant", "value": ROAD_KM}], "per": [{"kind": "days"}], "base": base, "target_pct": 30},
        {"enpi_id": "solar-share", "name": "Solar share of electricity", "name_ar": "نسبة الطاقة الشمسية من الكهرباء", "unit": "%", "decimals": 2, "scale": 100,
         "lower_is_better": False, "numerator": [meter("club-pv"), meter("school-pv")], "denominator": [meter("mv-intake"), meter("club-pv"), meter("school-pv")], "base": base},
        {"enpi_id": "network-losses", "name": "11 kV network losses", "name_ar": "فقد شبكة 11 ك.ف", "unit": "%", "decimals": 2, "scale": 100,
         "numerator": [meter("losses")], "denominator": [meter("mv-intake")], "base": base},
    ]
    baselines = []
    if base:
        common = {"interval": "day", **base}
        baselines = [
            {"baseline_id": "pump-station", "name": "Pump station energy on water pumped", "name_ar": "طاقة محطة الضخ مقابل المياه المضخوخة", **common,
             "energy": [meter("ps1")], "variables": [{"name": "Water pumped", "name_ar": "المياه المضخوخة", "unit": "m³", "source": {"kind": "integral", "tag": "gc.ps1.outflow"}}],
             "notes": "Measure: the pressure set-point lowered (45 → 41 m of head)."},
            {"baseline_id": "street-lighting", "name": "Street lighting energy on dark hours", "name_ar": "طاقة إنارة الشوارع مقابل ساعات الظلام", **common,
             "energy": [meter("street-lighting")], "variables": [{"name": "Dark hours", "name_ar": "ساعات الظلام", "unit": "h", "source": {"kind": "hours", "tag": "gc.lighting.fp01.photocell"}}],
             "notes": "Measure: LED retrofit of the 12 pillars' lanterns."},
            {"baseline_id": "villas", "name": "Villas' electricity on the weather", "name_ar": "كهرباء الفيلات مقابل الطقس", **common,
             "energy": [meter("villas-elec")], "variables": [{"name": "Cooling degree days", "name_ar": "درجات أيام التبريد", "unit": "°C·d",
                                                                 "source": {"kind": "cdd", "tag": TEMP, "base": "auto"}}],
             "notes": "No measure: the savings should stay near zero (a check of the weather normalisation)."},
        ]
    return {"enpis": enpis, "baselines": baselines}


# ---------------------------------------------------------------------------------------------- step 3.3: carbon
CARBON_FACTORS = ("grid-eg", "grid-eg-2021", "grid-eg-ifi-cm", "diesel-stationary", "diesel-mobile", "petrol-mobile", "natural-gas-residential",
                  "refrigerant-r-134a", "refrigerant-r-410a", "refrigerant-r-22")


def carbon_sources() -> list[dict]:
    ent = {"kind": "entries"}
    return [
        {"source_id": "genset", "name": "Standby generator (diesel)", "name_ar": "المولد الاحتياطي (سولار)", "scope": 1, "category": "stationary", "activity": ent,
         "factor_id": "diesel-stationary", "quality": "receipts", "asset_id": None, "notes": "Fuel receipts; the weekly round reads the hour meter."},
        {"source_id": "patrol-cars", "name": "Security patrol cars (petrol)", "name_ar": "سيارات دوريات الأمن (بنزين)", "scope": 1, "category": "mobile", "activity": ent,
         "factor_id": "petrol-mobile", "quality": "receipts"},
        {"source_id": "service-truck", "name": "Maintenance truck (diesel)", "name_ar": "سيارة الصيانة (سولار)", "scope": 1, "category": "mobile", "activity": ent,
         "factor_id": "diesel-mobile", "quality": "receipts"},
        {"source_id": "chillers-refrigerant", "name": "Clubhouse chillers (R-134a top-ups)", "name_ar": "مبردات النادي (إضافة R-134a)", "scope": 1, "category": "fugitive", "activity": ent,
         "factor_id": "refrigerant-r-134a", "quality": "receipts", "asset_id": "club-ch1"},
        {"source_id": "split-units", "name": "Mosque and school split units (R-410A top-ups)", "name_ar": "وحدات تكييف المسجد والمدرسة (إضافة R-410A)", "scope": 1,
         "category": "fugitive", "activity": ent, "factor_id": "refrigerant-r-410a", "quality": "receipts"},
        {"source_id": "old-units", "name": "Old guard-house units (R-22)", "name_ar": "وحدات غرف الأمن القديمة (R-22)", "scope": 1, "category": "fugitive", "activity": ent,
         "factor_id": "refrigerant-r-22", "quality": "receipts"},
        {"source_id": "electricity", "name": "Electricity for the compound's services", "name_ar": "كهرباء خدمات الكمبوند", "scope": 2, "category": "electricity",
         "activity": {"kind": "meter", "meter": "operator-elec"}, "factor_id": "grid-eg", "market_factor_id": None, "quality": "metered",
         "notes": "The 11 kV intake less the villas' feeders: common areas, pumps, lighting, clubhouse, mosque, school, losses."},
        {"source_id": "residents-electricity", "name": "Residents' electricity", "name_ar": "كهرباء السكان", "scope": 3, "category": "electricity",
         "activity": {"kind": "meter", "meter": "villas-elec"}, "factor_id": "grid-eg", "quality": "metered"},
        {"source_id": "residents-gas", "name": "Residents' natural gas", "name_ar": "غاز السكان الطبيعي", "scope": 3, "category": "gas",
         "activity": {"kind": "meter", "meter": "villas-gas"}, "factor_id": "natural-gas-residential", "quality": "metered"},
    ]


def carbon_settings() -> dict:
    return {"gwp": "AR6",
            "intensity": {"label": "t CO2e per occupied villa", "label_ar": "طن مكافئ لكل فيلا مأهولة",
                          "source": {"kind": "asset_count", "template": "villa", "attr": "Occupied", "equals": True}},
            "memo": [{"label": "Rooftop solar generation, emissions avoided", "label_ar": "إنتاج الطاقة الشمسية على الأسطح، انبعاثات متجنبة",
                      "source": {"kind": "meter", "meter": "club-pv"}, "factor_id": "grid-eg"},
                     {"label": "School rooftop solar, emissions avoided", "label_ar": "الطاقة الشمسية على سطح المدرسة، انبعاثات متجنبة",
                      "source": {"kind": "meter", "meter": "school-pv"}, "factor_id": "grid-eg"}],
            "target": {"base_year": 2026, "year": 2030, "reduction_pct": 30}}


def carbon_entries(start_day, end_day) -> list[dict]:
    """The receipts and job sheets the operator would type in, between two dates: the generator's monthly test run and a
    refill now and then, the patrol cars' weekly fuel, the truck's fortnightly fuel, refrigerant top-ups."""
    out = []
    d = start_day
    while d < end_day:
        k = d.toordinal()
        if d.day == 5:
            out.append(("genset", d, 120.0, f"GEN-{d:%y%m}"))                               # monthly test run under load
        if d.weekday() == 6:
            out.append(("patrol-cars", d, 140.0 + (k % 5) * 6, f"FUEL-{d:%y%m%d}"))
        if d.day in (1, 15):
            out.append(("service-truck", d, 90.0 + (k % 3) * 5, f"FUEL-T-{d:%y%m%d}"))
        if d.day == 20 and d.month % 2 == 0:
            out.append(("split-units", d, 2.5, f"WO-AC-{d:%y%m}"))
        if d.day == 12 and d.month in (5, 8, 11):
            out.append(("chillers-refrigerant", d, 8.0, f"WO-CH-{d:%y%m}"))
        if d.day == 25 and d.month in (6, 12):
            out.append(("old-units", d, 1.2, f"WO-R22-{d:%y%m}"))
        d += timedelta(days=1)
    return [{"entry_id": f"gc-{sid}-{day}", "source_id": sid, "date": str(day), "quantity": q, "document": doc, "notes": "typed in from the receipt (twin)"}
            for sid, day, q, doc in out]
