"""Carbon (roadmap step 3.3): a greenhouse-gas inventory by the GHG Protocol Corporate Standard — Scope 1 (fuel burnt
on site, vehicles, refrigerant leaks), Scope 2 (purchased electricity, location-based and market-based) and, apart,
Scope 3 (here: what the residents use in their own homes) — with emission factors that carry their source and
version, and an audit trail from every tonne back to its meter readings or receipts and its factor.

Emission factors   {factor_id, valid_from, name, name_ar, unit (of the activity: kWh, L, m³, kg), co2, ch4, n2o (kg per
                    unit) | co2e (kg CO2e per unit, when only that is published) | refrigerant (a gas name: the activity
                    in kg × its GWP), source, year, derivation, notes}
                   A factor is changed by adding a version with a later valid_from: a month is calculated with the
                   version in force on its first day, so past months do not move when a factor is updated.
Emission sources   {source_id, name, name_ar, scope: 1|2|3, category: stationary|mobile|fugitive|electricity|gas,
                    activity: a source as in step 3.2 (meter, counter, integral, constant …) or {"kind": "entries"} (fuel
                    receipts, refrigerant top-ups typed in), factor_id, market_factor_id (Scope 2, market-based: a
                    supplier's or contract factor; without one the location factor is used, the GHG Protocol's fallback
                    where there is no residual mix), asset_id, quality: metered|receipts|estimated, notes}
Activity entries   {entry_id, source_id, date, quantity, document (receipt or job number), notes} — typed in.
Settings           {gwp: AR6|AR5, intensity: {label, label_ar, source}, memo: [{label, label_ar, source, factor_id}]
                    (e.g. on-site solar: its generation × the grid factor, shown as avoided, never subtracted), target}

CO2e = Σ gas × GWP (IPCC AR6 by default; AR5 selectable). Refrigerant blends: the mass-weighted GWPs of their
components. HCFC-22 is not a Kyoto gas: reported, but as a memo line outside the scopes.
"""
from __future__ import annotations

import uuid
from datetime import date

from .energy import _day, _id, _num, _text
from .performance import check_source
from .services import ApiError
from .store import ms_to_iso, now_ms

GWP = {  # 100-year global warming potentials
    "AR6": {"CO2": 1, "CH4": 29.8, "N2O": 273, "HFC-32": 771, "HFC-125": 3740, "HFC-134a": 1530, "HFC-143a": 5810, "HCFC-22": 1960},
    "AR5": {"CO2": 1, "CH4": 28, "N2O": 265, "HFC-32": 677, "HFC-125": 3170, "HFC-134a": 1300, "HFC-143a": 4800, "HCFC-22": 1760},
}
BLENDS = {"R-32": {"HFC-32": 1.0}, "R-134a": {"HFC-134a": 1.0}, "R-410A": {"HFC-32": 0.5, "HFC-125": 0.5},
          "R-407C": {"HFC-32": 0.23, "HFC-125": 0.25, "HFC-134a": 0.52}, "R-404A": {"HFC-125": 0.44, "HFC-143a": 0.52, "HFC-134a": 0.04},
          "R-22": {"HCFC-22": 1.0}}
NOT_KYOTO = {"R-22"}
SCOPES = (1, 2, 3)
CATEGORIES = ("stationary", "mobile", "fugitive", "electricity", "gas", "other")


def refrigerant_gwp(gas: str, gwp: str) -> float:
    return sum(share * GWP[gwp][comp] for comp, share in BLENDS[gas].items())


def _ipcc(co2_kg_gj: float, ch4_g_gj: float, n2o_g_gj: float, gj_per_unit: float, derivation: str) -> dict:
    return {"co2": round(co2_kg_gj * gj_per_unit, 6), "ch4": round(ch4_g_gj / 1000 * gj_per_unit, 9), "n2o": round(n2o_g_gj / 1000 * gj_per_unit, 9),
            "derivation": derivation}


DIESEL_GJ_L = 43.0 * 0.84 / 1000           # NCV 43.0 TJ/Gg × density 0.84 kg/L
PETROL_GJ_L = 44.3 * 0.74 / 1000           # NCV 44.3 TJ/Gg × density 0.74 kg/L
GAS_GJ_M3 = 0.0365                         # NCV about 36.5 MJ per standard m³ (check the supplier's bill)
IPCC = "IPCC 2006 Guidelines, Vol. 2 Energy, default emission factors"
PRESET_FACTORS = [
    {"factor_id": "grid-eg", "valid_from": "2025-01-01", "name": "Egypt grid electricity (2025)", "name_ar": "كهرباء الشبكة المصرية (2025)", "unit": "kWh",
     "co2e": 0.438, "year": 2025, "source": "Ember (2026) via LowCarbonPower: Egypt's electricity carbon intensity in 2025, 438 gCO2e/kWh (life-cycle basis)",
     "notes": "The most recent published figure for Egypt's grid. It is a life-cycle intensity (a little above the combustion-only factor the "
              "GHG Protocol's location-based method asks for); replace it with the IEA's combustion factor where the client has the IEA data."},
    {"factor_id": "grid-eg-2021", "valid_from": "2021-01-01", "name": "Egypt grid electricity (2021, combustion)", "name_ar": "كهرباء الشبكة المصرية (2021، احتراق)",
     "unit": "kWh", "co2": 0.402, "year": 2021, "source": "Climate Analytics, 1.5°C national pathways: Egypt power-sector carbon intensity 402 gCO2/kWh in 2021"},
    {"factor_id": "grid-eg-ifi-cm", "valid_from": "2019-01-01", "name": "Egypt grid, IFI combined margin (projects only)", "name_ar": "الشبكة المصرية – الهامش المجمع (للمشروعات فقط)",
     "unit": "kWh", "co2": 0.411, "year": 2019, "source": "IFI harmonised dataset of default grid factors v2.0: Egypt combined margin 411 gCO2/kWh",
     "notes": "For estimating a project's avoided emissions (e.g. solar), not for a Scope 2 inventory."},
    {"factor_id": "diesel-stationary", "valid_from": "2006-01-01", "name": "Diesel oil, stationary (generators)", "name_ar": "سولار – احتراق ثابت (مولدات)", "unit": "L",
     **_ipcc(74.1, 3, 0.6, DIESEL_GJ_L, "74.1 kg CO2, 3 g CH4, 0.6 g N2O per GJ × 43.0 GJ/t × 0.84 kg/L"), "year": 2006, "source": f"{IPCC} (Tables 1.2, 1.4, 2.2)"},
    {"factor_id": "diesel-mobile", "valid_from": "2006-01-01", "name": "Diesel oil, vehicles", "name_ar": "سولار – مركبات", "unit": "L",
     **_ipcc(74.1, 3.9, 3.9, DIESEL_GJ_L, "74.1 kg CO2, 3.9 g CH4, 3.9 g N2O per GJ × 43.0 GJ/t × 0.84 kg/L"), "year": 2006, "source": f"{IPCC} (Table 3.2.1, 3.2.2)"},
    {"factor_id": "petrol-mobile", "valid_from": "2006-01-01", "name": "Motor gasoline, vehicles", "name_ar": "بنزين – مركبات", "unit": "L",
     **_ipcc(69.3, 33, 3.2, PETROL_GJ_L, "69.3 kg CO2, 33 g CH4, 3.2 g N2O per GJ × 44.3 GJ/t × 0.74 kg/L"), "year": 2006, "source": f"{IPCC} (Table 3.2.1, 3.2.2, uncontrolled)"},
    {"factor_id": "natural-gas-residential", "valid_from": "2006-01-01", "name": "Natural gas, homes", "name_ar": "غاز طبيعي – منازل", "unit": "m³",
     **_ipcc(56.1, 5, 0.1, GAS_GJ_M3, "56.1 kg CO2, 5 g CH4, 0.1 g N2O per GJ × 36.5 MJ/m³ (assumed NCV)"), "year": 2006, "source": f"{IPCC} (Table 2.5)"},
] + [{"factor_id": f"refrigerant-{g.lower()}", "valid_from": "2021-08-01", "name": f"Refrigerant {g} (leak or top-up)", "name_ar": f"وسيط التبريد {g} (تسرب أو إضافة)",
      "unit": "kg", "refrigerant": g, "year": 2021, "source": "IPCC AR6 / AR5 100-year GWPs of the components, mass-weighted (ASHRAE 34 blend composition)",
      "derivation": " + ".join(f"{int(s * 100)} % {c}" for c, s in BLENDS[g].items())} for g in BLENDS]


def check_factor(doc: dict) -> dict:
    if not isinstance(doc, dict):
        raise ApiError(400, "BAD_REQUEST", "a factor is an object")
    f = {"factor_id": _id(doc.get("factor_id"), "factor_id"), "valid_from": _day(doc.get("valid_from"), "valid_from"),
         "name": _text(doc.get("name"), "name", required=True), "name_ar": _text(doc.get("name_ar"), "name_ar"),
         "unit": _text(doc.get("unit"), "unit", 20, required=True), "source": _text(doc.get("source"), "source", 500, required=True),
         "year": int(_num(doc.get("year"), "year", 1990, allow_none=True) or 0) or None,
         "derivation": _text(doc.get("derivation"), "derivation", 500), "notes": _text(doc.get("notes"), "notes", 1000)}
    if doc.get("refrigerant"):
        if doc["refrigerant"] not in BLENDS:
            raise ApiError(400, "BAD_REQUEST", f"refrigerant: one of {', '.join(BLENDS)}")
        f["refrigerant"] = doc["refrigerant"]
        if f["unit"] != "kg":
            raise ApiError(400, "BAD_REQUEST", "a refrigerant's activity is in kg")
    elif doc.get("co2e") is not None and all(doc.get(g) in (None, "") for g in ("co2", "ch4", "n2o")):
        f["co2e"] = _num(doc["co2e"], "co2e", 0)
    else:
        for g in ("co2", "ch4", "n2o"):
            f[g] = _num(doc.get(g, 0) or 0, g, 0)
        if not (f["co2"] or f["ch4"] or f["n2o"]):
            raise ApiError(400, "BAD_REQUEST", "give co2, ch4 and n2o (kg per unit), or co2e, or a refrigerant")
    return f


def factor_kg(f: dict, gwp: str) -> dict:
    """kg of each gas and of CO2e per unit of activity."""
    if f.get("refrigerant"):
        g = refrigerant_gwp(f["refrigerant"], gwp)
        return {"co2": 0.0, "ch4": 0.0, "n2o": 0.0, "hfc_kg": 1.0, "co2e": g, "gwp": round(g, 1)}
    if f.get("co2e") is not None:
        return {"co2": None, "ch4": None, "n2o": None, "co2e": f["co2e"]}
    G = GWP[gwp]
    return {"co2": f["co2"], "ch4": f["ch4"], "n2o": f["n2o"], "co2e": f["co2"] + f["ch4"] * G["CH4"] + f["n2o"] * G["N2O"]}


class CarbonService:
    def __init__(self, store, platform, clock=now_ms):
        self.store, self.platform, self.clock = store, platform, clock
        self.factors: dict[str, dict] = {}          # "factor_id@valid_from" -> version
        self.sources: dict[str, dict] = {}
        self.entries: dict[str, dict] = {}
        self.settings: dict = {"gwp": "AR6", "intensity": None, "memo": [], "target": None}

    @property
    def perf(self):
        return self.platform.performance

    async def load(self) -> None:
        for kind, into in (("ghg_factor", self.factors), ("ghg_source", self.sources), ("ghg_entry", self.entries)):
            into.clear()
            for d in await self.store.run(self.store.energy_docs, kind):
                into[d["_id"]] = {k: v for k, v in d.items() if k != "_id"}
        self.settings = {"gwp": "AR6", "intensity": None, "memo": [], "target": None, **(await self.store.run(self.store.get_setting, "carbon") or {})}

    # ---------------------------------------------------------------- definitions
    def versions(self, factor_id: str) -> list[dict]:
        return sorted((f for f in self.factors.values() if f["factor_id"] == factor_id), key=lambda f: f["valid_from"])

    def factor_at(self, factor_id: str, d: date) -> dict | None:
        vs = [f for f in self.versions(factor_id) if f["valid_from"] <= str(d)]
        return vs[-1] if vs else (self.versions(factor_id) or [None])[0]

    def overview(self) -> dict:
        return {"factors": sorted(self.factors.values(), key=lambda f: (f["factor_id"], f["valid_from"])),
                "sources": sorted(self.sources.values(), key=lambda s: (s["scope"], s["name"].lower())),
                "entries": sorted(self.entries.values(), key=lambda e: (e["date"], e["entry_id"]), reverse=True)[:500],
                "presets": PRESET_FACTORS, "settings": self.settings, "gwp_sets": list(GWP), "refrigerants": list(BLENDS),
                "scopes": list(SCOPES), "categories": list(CATEGORIES)}

    async def save_factor(self, doc: dict, user: str) -> dict:
        f = check_factor(doc)
        key = f"{f['factor_id']}@{f['valid_from']}"
        f["updated"], f["updated_by"] = ms_to_iso(self.clock()), user
        await self.store.run(lambda: self.store.save_energy_doc("ghg_factor", key, f, user))
        self.factors[key] = f
        return f

    async def delete_factor(self, factor_id: str, valid_from: str) -> None:
        key = f"{factor_id}@{valid_from}"
        if key not in self.factors:
            raise ApiError(404, "NOT_FOUND", f"no factor {key}")
        if len(self.versions(factor_id)) == 1 and any(factor_id in (s["factor_id"], s.get("market_factor_id")) for s in self.sources.values()):
            raise ApiError(409, "IN_USE", "the factor is used by a source; add another version or change the source first")
        await self.store.run(self.store.delete_energy_doc, "ghg_factor", key)
        del self.factors[key]

    def check_source(self, doc: dict) -> dict:
        if not isinstance(doc, dict):
            raise ApiError(400, "BAD_REQUEST", "a source is an object")
        s = {"source_id": _id(doc.get("source_id"), "source_id"), "name": _text(doc.get("name"), "name", required=True),
             "name_ar": _text(doc.get("name_ar"), "name_ar"), "asset_id": _text(doc.get("asset_id"), "asset_id"),
             "notes": _text(doc.get("notes"), "notes", 1000), "quality": doc.get("quality") or "metered"}
        if doc.get("scope") not in SCOPES:
            raise ApiError(400, "BAD_REQUEST", "scope: 1, 2 or 3")
        s["scope"] = doc["scope"]
        if doc.get("category") not in CATEGORIES:
            raise ApiError(400, "BAD_REQUEST", f"category: one of {', '.join(CATEGORIES)}")
        s["category"] = doc["category"]
        if s["quality"] not in ("metered", "receipts", "estimated"):
            raise ApiError(400, "BAD_REQUEST", "quality: metered, receipts or estimated")
        act = doc.get("activity")
        if isinstance(act, dict) and act.get("kind") == "entries":
            s["activity"] = {"kind": "entries"}
        else:
            s["activity"] = check_source(act, "activity", self.platform.energy.meters)
        for k in ("factor_id", "market_factor_id"):
            v = doc.get(k) or None
            if v is None and k == "market_factor_id":
                s[k] = None
                continue
            if not self.versions(v or ""):
                raise ApiError(400, "BAD_REQUEST", f"{k}: no factor {v}")
            s[k] = v
        if s["market_factor_id"] and s["scope"] != 2:
            raise ApiError(400, "BAD_REQUEST", "market_factor_id: Scope 2 only")
        return s

    async def save_source(self, doc: dict, user: str, source_id: str | None = None) -> dict:
        if isinstance(doc, dict) and source_id:
            doc = {**doc, "source_id": source_id}
        s = self.check_source(doc)
        s["updated"], s["updated_by"] = ms_to_iso(self.clock()), user
        await self.store.run(lambda: self.store.save_energy_doc("ghg_source", s["source_id"], s, user))
        self.sources[s["source_id"]] = s
        return s

    async def delete_source(self, source_id: str) -> None:
        if source_id not in self.sources:
            raise ApiError(404, "NOT_FOUND", f"no source {source_id}")
        if any(e["source_id"] == source_id for e in self.entries.values()):
            raise ApiError(409, "IN_USE", "the source has entries; delete them first")
        await self.store.run(self.store.delete_energy_doc, "ghg_source", source_id)
        del self.sources[source_id]

    async def add_entry(self, doc: dict, user: str) -> dict:
        if not isinstance(doc, dict):
            raise ApiError(400, "BAD_REQUEST", "an entry is an object")
        s = self.sources.get(doc.get("source_id"))
        if not s:
            raise ApiError(400, "BAD_REQUEST", f"no source {doc.get('source_id')}")
        if s["activity"]["kind"] != "entries":
            raise ApiError(400, "BAD_REQUEST", f"{s['source_id']} is measured, not typed in")
        e = {"entry_id": doc.get("entry_id") if isinstance(doc.get("entry_id"), str) and len(doc["entry_id"]) <= 60 else uuid.uuid4().hex[:12],
             "source_id": s["source_id"], "date": _day(doc.get("date"), "date"), "quantity": _num(doc.get("quantity"), "quantity", 0),
             "document": _text(doc.get("document"), "document", 80), "notes": _text(doc.get("notes"), "notes", 500),
             "entered": ms_to_iso(self.clock()), "entered_by": user}
        await self.store.run(lambda: self.store.save_energy_doc("ghg_entry", e["entry_id"], e, user))
        self.entries[e["entry_id"]] = e
        return e

    async def delete_entry(self, entry_id: str) -> None:
        if entry_id not in self.entries:
            raise ApiError(404, "NOT_FOUND", f"no entry {entry_id}")
        await self.store.run(self.store.delete_energy_doc, "ghg_entry", entry_id)
        del self.entries[entry_id]

    async def save_settings(self, doc: dict, user: str) -> dict:
        if not isinstance(doc, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        out = dict(self.settings)
        if "gwp" in doc:
            if doc["gwp"] not in GWP:
                raise ApiError(400, "BAD_REQUEST", "gwp: AR6 or AR5")
            out["gwp"] = doc["gwp"]
        if "intensity" in doc:
            i = doc["intensity"]
            out["intensity"] = None if not i else {"label": _text(i.get("label"), "intensity.label", 60, required=True), "label_ar": _text(i.get("label_ar"), "intensity.label_ar", 60),
                                                    "source": check_source(i.get("source"), "intensity", self.platform.energy.meters)}
        if "memo" in doc:
            if not isinstance(doc["memo"], list) or len(doc["memo"]) > 5:
                raise ApiError(400, "BAD_REQUEST", "memo: at most 5")
            out["memo"] = []
            for m in doc["memo"]:
                if not self.versions(m.get("factor_id") or ""):
                    raise ApiError(400, "BAD_REQUEST", f"memo: no factor {m.get('factor_id')}")
                out["memo"].append({"label": _text(m.get("label"), "memo.label", 80, required=True), "label_ar": _text(m.get("label_ar"), "memo.label_ar", 80),
                                    "source": check_source(m.get("source"), "memo", self.platform.energy.meters), "factor_id": m["factor_id"]})
        if "target" in doc:
            t = doc["target"]
            out["target"] = None if not t else {"base_year": int(_num(t.get("base_year"), "target.base_year", 2000)),
                                                "year": int(_num(t.get("year"), "target.year", 2000)), "reduction_pct": _num(t.get("reduction_pct"), "target.reduction_pct", 0)}
        self.settings = out
        await self.store.run(self.store.set_setting, "carbon", out, user)
        return out

    # ---------------------------------------------------------------- the inventory
    async def activity(self, s: dict, spans) -> list:
        if s["activity"]["kind"] == "entries":
            out = []
            for f, t in spans:
                es = [e for e in self.entries.values() if e["source_id"] == s["source_id"] and str(f) <= e["date"] < str(t)]
                out.append(sum(e["quantity"] for e in es))
            return out
        return (await self.perf.values([s["activity"]], spans))[0]

    def emissions(self, f: dict, qty: float | None, gwp: str) -> dict:
        if qty is None:
            return {"co2": None, "ch4": None, "n2o": None, "co2e_t": None}
        k = factor_kg(f, gwp)
        return {"co2": None if k["co2"] is None else round(qty * k["co2"], 6), "ch4": None if k["ch4"] is None else round(qty * k["ch4"], 9),
                "n2o": None if k["n2o"] is None else round(qty * k["n2o"], 9), "co2e_t": round(qty * k["co2e"] / 1000, 9),
                "kg_per_unit": round(k["co2e"], 9), "gwp": k.get("gwp")}

    async def inventory(self, f: date, t: date, interval: str = "month") -> dict:
        gwp = self.settings["gwp"]
        spans = self.perf.intervals(f, t, interval)
        rows = []
        tot = {k: [0.0] * len(spans) for k in ("s1", "s2_location", "s2_market", "s3", "memo_not_kyoto")}
        missing = {k: [False] * len(spans) for k in tot}
        for s in sorted(self.sources.values(), key=lambda s: (s["scope"], s["name"].lower())):
            qty = await self.activity(s, spans)
            vals = []
            for i, ((a, b), q) in enumerate(zip(spans, qty)):
                fac = self.factor_at(s["factor_id"], a)
                em = self.emissions(fac, q, gwp)
                v = {"from": str(a), "to": str(b), "activity": None if q is None else round(q, 6), **em,
                     "factor": {"factor_id": fac["factor_id"], "valid_from": fac["valid_from"], "source": fac["source"]}}
                not_kyoto = fac.get("refrigerant") in NOT_KYOTO
                key = "memo_not_kyoto" if not_kyoto else {1: "s1", 2: "s2_location", 3: "s3"}[s["scope"]]
                if em["co2e_t"] is None:
                    missing[key][i] = True
                else:
                    tot[key][i] += em["co2e_t"]
                if s["scope"] == 2:
                    mf = self.factor_at(s["market_factor_id"], a) if s.get("market_factor_id") else fac
                    mm = self.emissions(mf, q, gwp)
                    v["market"] = {"co2e_t": mm["co2e_t"], "factor_id": mf["factor_id"], "valid_from": mf["valid_from"], "fallback": not s.get("market_factor_id")}
                    if mm["co2e_t"] is None:
                        missing["s2_market"][i] = True
                    else:
                        tot["s2_market"][i] += mm["co2e_t"]
                vals.append(v)
            fac0 = self.factor_at(s["factor_id"], spans[0][0]) if spans else None
            rows.append({"source_id": s["source_id"], "name": s["name"], "name_ar": s.get("name_ar"), "scope": s["scope"], "category": s["category"],
                         "kyoto": not (fac0 and fac0.get("refrigerant") in NOT_KYOTO),
                         "quality": s["quality"], "unit": fac0["unit"] if fac0 else None, "values": vals,
                         "activity": _sum([v["activity"] for v in vals]), "co2e_t": _sum([v["co2e_t"] for v in vals]),
                         "market_co2e_t": _sum([v.get("market", {}).get("co2e_t") for v in vals]) if s["scope"] == 2 else None})
        intervals = []
        inten_vals = (await self.perf.values([self.settings["intensity"]["source"]], spans))[0] if self.settings.get("intensity") else [None] * len(spans)
        for i, (a, b) in enumerate(spans):
            s12 = tot["s1"][i] + tot["s2_location"][i]
            intervals.append({"from": str(a), "to": str(b), "scope1": round(tot["s1"][i], 6), "scope2_location": round(tot["s2_location"][i], 6),
                              "scope2_market": round(tot["s2_market"][i], 6), "scope3": round(tot["s3"][i], 6), "scope12": round(s12, 6),
                              "memo_not_kyoto": round(tot["memo_not_kyoto"][i], 6), "complete": not any(m[i] for m in missing.values()),
                              "intensity": round(s12 / inten_vals[i], 6) if inten_vals[i] else None, "intensity_denominator": inten_vals[i]})
        memo = []
        for m in self.settings.get("memo") or []:
            q = (await self.perf.values([m["source"]], spans))[0]
            t_ = 0.0
            for (a, b), x in zip(spans, q):
                if x is not None:
                    t_ += self.emissions(self.factor_at(m["factor_id"], a), x, gwp)["co2e_t"]
            memo.append({"label": m["label"], "label_ar": m.get("label_ar"), "activity": _sum(q), "co2e_t": round(t_, 6), "factor_id": m["factor_id"]})
        totals = {k: round(sum(x[k] for x in intervals), 6) for k in ("scope1", "scope2_location", "scope2_market", "scope3", "scope12", "memo_not_kyoto")}
        den = _sum([x["intensity_denominator"] for x in intervals]) if self.settings.get("intensity") else None
        if self.settings.get("intensity") and self.settings["intensity"]["source"]["kind"] in ("asset_count", "constant"):
            den = (intervals[-1]["intensity_denominator"] if intervals else None)          # a count, not a sum over months
        totals["intensity"] = round(totals["scope12"] / den, 6) if den else None
        return {"from": str(f), "to": str(t), "interval": interval, "gwp": gwp, "sources": rows, "intervals": intervals, "totals": totals,
                "memo": memo, "intensity": self.settings.get("intensity"), "target": self.settings.get("target"),
                "complete": all(x["complete"] for x in intervals)}

    async def audit(self, source_id: str, f: date, t: date) -> dict:
        """Where one source's figure comes from: the activity day by day (or the entries with their documents), the factor
        version and its source, the GWPs, and the formula."""
        s = self.sources.get(source_id)
        if not s:
            raise ApiError(404, "NOT_FOUND", f"no source {source_id}")
        gwp = self.settings["gwp"]
        fac = self.factor_at(s["factor_id"], f)
        out = {"source": s, "from": str(f), "to": str(t), "gwp": gwp, "gwp_values": GWP[gwp], "factor": fac, "factor_kg": factor_kg(fac, gwp),
               "versions": self.versions(s["factor_id"])}
        if s["activity"]["kind"] == "entries":
            out["entries"] = sorted((e for e in self.entries.values() if e["source_id"] == source_id and str(f) <= e["date"] < str(t)), key=lambda e: e["date"])
            q = sum(e["quantity"] for e in out["entries"])
        else:
            days = self.perf.intervals(f, t, "day")
            vals = (await self.perf.values([s["activity"]], days))[0]
            out["days"] = [{"date": str(a), "activity": None if v is None else round(v, 6)} for (a, _), v in zip(days, vals)]
            q = None if any(v is None for v in vals) else sum(vals)
        out["activity"] = q
        em = self.emissions(fac, q, gwp)
        out["emissions"] = em
        k = out["factor_kg"]
        out["formula"] = (f"{_fmt(q)} {fac['unit']} × {_fmt(k['co2e'])} kg CO2e/{fac['unit']} ÷ 1000 = {_fmt(em['co2e_t'])} t CO2e" if q is not None else "activity missing")
        changes = await self.store.run(self.store.audit_log, 5000)
        out["changes"] = [c for c in changes if str(c.get("target", "")) in (source_id, s["factor_id"]) or str(c.get("target", "")).startswith(s["factor_id"] + "@")][:50]
        return out


def _sum(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(xs), 6) if xs else None


def _fmt(v):
    return "—" if v is None else f"{v:,.6g}" if abs(v) < 1000 else f"{v:,.2f}"
