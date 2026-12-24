"""Industry packs (roadmap step 8.1): a whole kind of site set up in one step. The first pack, "buildings", covers gated
compounds, office and residential towers, malls and hospitals.

A pack is applied to a site from a few answers (how many villas, towers, floors, chillers, lifts …):

    preview(type, body)  ->  what would be made, nothing written
    apply(type, body)    ->  makes it; applying again makes only what is missing (idempotent)

What a site gets:
    the asset tree      site → areas → equipment, every piece from a built-in template. Each piece is bound to the tags
                        under its prefix, which follows the tag naming convention <site>.<area>.<equipment>.<value>
                        (for example gc.ps1.p1.running), so tags named that way bind by themselves; others are bound
                        later from Assets (auto-bind) as usual
    alarm rules         on template roles, so one rule covers every generator, UPS or isolation room of every site.
                        A rule is skipped when one already watches the same template role with the same condition
    maintenance plans   on templates (generator test runs, UPS batteries, cooling-tower cleaning, fire pumps …),
                        skipped the same way
    screens             template screens (one "generator" screen for every generator), and for the site an overview
                        and one screen per area, each piece of equipment a symbol that shows its own state and alarms
    reports             a daily and a monthly report for the site (its equipment, alarms, work orders, maintenance)
    energy indicators   with the site's main electricity meter tag: kWh per m² (towers, malls, hospitals), per villa
                        (compounds) and per bed (hospitals), monthly

Every name has an Arabic version. Nothing here writes to a device: the pack only configures the platform.
"""
from __future__ import annotations

import re
import time

from .services import ApiError

PACK = {"pack_id": "buildings", "name": "Buildings & compounds", "name_ar": "المباني والمجمعات السكنية", "version": 1,
        "description": "Gated compounds, office and residential towers, malls and hospitals: equipment, alarms, maintenance, "
                       "screens, reports and energy indicators, ready in one step."}
SITE_RE = re.compile(r"^[a-z][a-z0-9-]{0,23}$")
TAG_RE = re.compile(r"^[A-Za-z0-9_.:/-]{1,200}$")


def q(key, label, label_ar, default, lo=0, hi=1000):
    return {"key": key, "label": label, "label_ar": label_ar, "default": default, "min": lo, "max": hi}


TYPES = {
    "compound": {"name": "Gated compound", "name_ar": "مجمع سكني مسوّر", "questions": [
        q("neighbourhoods", "Neighbourhoods", "الأحياء", 6, 1, 12), q("villas_per_neighbourhood", "Villas per neighbourhood", "الفيلات في كل حي", 50, 0, 200),
        q("pump_stations", "Water pump stations", "محطات ضخ المياه", 1, 0, 3), q("booster_pumps", "Booster pumps per station", "مضخات الرفع لكل محطة", 3, 1, 8),
        q("ground_tanks", "Ground tanks per station", "الخزانات الأرضية لكل محطة", 2, 0, 6),
        q("sewage_stations", "Sewage lift stations", "محطات رفع الصرف", 1, 0, 3), q("sewage_pumps", "Pumps per sewage station", "مضخات كل محطة صرف", 2, 1, 4),
        q("substations", "Substations", "محطات المحولات", 2, 0, 8), q("clubhouse", "Clubhouse (0 or 1)", "النادي (0 أو 1)", 1, 0, 1),
        q("chillers", "Clubhouse chillers", "مبردات النادي", 2, 0, 6), q("ahus", "Clubhouse air handling units", "وحدات مناولة الهواء بالنادي", 4, 0, 20),
        q("lifts", "Clubhouse lifts", "مصاعد النادي", 2, 0, 10), q("gates", "Vehicle gates", "بوابات السيارات", 2, 0, 6),
        q("perimeter_zones", "Perimeter intrusion zones", "مناطق إنذار السور", 8, 0, 64), q("light_pillars", "Street-lighting feeder pillars", "أكشاك إنارة الشوارع", 12, 0, 200),
        q("ev_chargers", "EV chargers", "شواحن السيارات الكهربائية", 0, 0, 50)]},
    "tower": {"name": "Office or residential tower", "name_ar": "برج إداري أو سكني", "questions": [
        q("towers", "Towers", "الأبراج", 1, 1, 10), q("floors", "Floors per tower", "الأدوار لكل برج", 30, 1, 120),
        q("floor_area_m2", "Built-up area, m² (all towers)", "المساحة المبنية م² (كل الأبراج)", 40000, 0, 5_000_000),
        q("lifts", "Lifts per tower", "المصاعد لكل برج", 6, 0, 40), q("ahus", "Air handling units per tower", "وحدات مناولة الهواء لكل برج", 4, 0, 200),
        q("tenant_meters", "Tenant meters per tower", "عدادات المستأجرين لكل برج", 0, 0, 500),
        q("chillers", "Chillers", "المبردات", 3, 0, 12), q("cooling_towers", "Cooling towers", "أبراج التبريد", 3, 0, 12), q("chw_pumps", "Chilled-water pumps", "مضخات المياه المبردة", 4, 0, 16),
        q("transformers", "Transformers", "المحولات", 2, 0, 8), q("generators", "Generators", "المولدات", 2, 0, 8),
        q("booster_pumps", "Domestic water booster pumps", "مضخات رفع المياه", 2, 0, 8), q("water_tanks", "Water tanks", "خزانات المياه", 2, 0, 8),
        q("car_park_levels", "Car park levels", "أدوار الجراج", 2, 0, 10)]},
    "mall": {"name": "Mall or retail centre", "name_ar": "مول أو مركز تجاري", "questions": [
        q("floors", "Floors", "الأدوار", 3, 1, 10), q("floor_area_m2", "Gross leasable area, m²", "المساحة القابلة للتأجير م²", 60000, 0, 5_000_000),
        q("ahus", "Air handling units", "وحدات مناولة الهواء", 20, 0, 300), q("escalators", "Escalators and travelators", "السلالم والممرات المتحركة", 12, 0, 120),
        q("lifts", "Lifts", "المصاعد", 8, 0, 60), q("entrances", "Entrances with people counters", "المداخل بعدادات الزوار", 6, 0, 40),
        q("tenant_meters", "Tenant meters", "عدادات المستأجرين", 150, 0, 2000), q("chillers", "Chillers", "المبردات", 4, 0, 12),
        q("cooling_towers", "Cooling towers", "أبراج التبريد", 4, 0, 12), q("chw_pumps", "Chilled-water pumps", "مضخات المياه المبردة", 4, 0, 16),
        q("transformers", "Transformers", "المحولات", 3, 0, 8), q("generators", "Generators", "المولدات", 2, 0, 8),
        q("water_tanks", "Water tanks", "خزانات المياه", 2, 0, 8), q("car_park_levels", "Car park levels", "أدوار الجراج", 3, 0, 10)]},
    "hospital": {"name": "Hospital", "name_ar": "مستشفى", "questions": [
        q("floors", "Floors", "الأدوار", 6, 1, 40), q("beds", "Beds", "الأسرّة", 300, 0, 5000), q("floor_area_m2", "Built-up area, m²", "المساحة المبنية م²", 45000, 0, 5_000_000),
        q("ahus", "Air handling units", "وحدات مناولة الهواء", 30, 0, 300), q("isolation_rooms", "Isolation rooms", "غرف العزل", 10, 0, 300),
        q("medical_gas_panels", "Medical gas alarm panels", "لوحات إنذار الغازات الطبية", 6, 0, 80), q("lifts", "Lifts", "المصاعد", 8, 0, 40),
        q("chillers", "Chillers", "المبردات", 3, 0, 12), q("cooling_towers", "Cooling towers", "أبراج التبريد", 3, 0, 12),
        q("boilers", "Boilers", "الغلايات", 2, 0, 8), q("chw_pumps", "Chilled-water pumps", "مضخات المياه المبردة", 4, 0, 16),
        q("transformers", "Transformers", "المحولات", 2, 0, 8), q("generators", "Generators", "المولدات", 3, 1, 8), q("ups", "UPS units", "وحدات UPS", 4, 0, 40),
        q("water_tanks", "Water tanks", "خزانات المياه", 2, 0, 8)]},
}

AREAS_AR = {"Plant room": "غرفة المعدات", "Power": "الكهرباء", "Water": "المياه", "Fire protection": "مكافحة الحريق", "Car park": "الجراج",
            "Entrances": "المداخل", "Medical gases": "الغازات الطبية", "Clubhouse": "النادي", "Gates and security": "البوابات والأمن",
            "Street lighting": "إنارة الشوارع", "EV charging": "شحن السيارات الكهربائية", "11 kV intake": "مدخل 11 ك.ف"}


class Site:
    """The asset tree being built: hierarchy rows and equipment rows (template, parent, name, asset_id, prefix)."""

    def __init__(self, site: str):
        self.site, self.H, self.E = site, [], []

    def area(self, key: str, name: str, name_ar: str | None = None, parent: str | None = None, kind: str = "area") -> str:
        aid = f"{self.site}-{key}"
        self.H.append({"asset_id": aid, "kind": kind, "name": name, "name_ar": name_ar or AREAS_AR.get(name), "parent_id": parent or self.site, "attrs": {}})
        return aid

    def eq(self, template: str, parent: str, name: str, name_ar: str, key: str, prefix: str, **attrs) -> None:
        self.E.append({"template": template, "parent": parent, "name": name, "name_ar": name_ar, "asset_id": f"{self.site}-{key}",
                       "prefix": f"{self.site}.{prefix}.", "attrs": {**attrs, "Tag prefix": f"{self.site}.{prefix}."}})   # kept for tag mapping (8.2)

    def many(self, n: int, template: str, parent: str, name: str, name_ar: str, key: str, prefix: str, **attrs) -> None:
        for i in range(1, n + 1):
            self.eq(template, parent, f"{name} {i}", f"{name_ar} {i}", f"{key}-{i}", f"{prefix}-{i}", **attrs)


def _plant(s: Site, a: dict, area_key="plant") -> None:
    if a.get("chillers") or a.get("cooling_towers") or a.get("chw_pumps") or a.get("boilers"):
        p = s.area(area_key, "Plant room")
        s.many(a.get("chillers", 0), "water-chiller", p, "Chiller", "مبرد", "chiller", "plant.chiller")
        s.many(a.get("cooling_towers", 0), "cooling-tower", p, "Cooling tower", "برج تبريد", "ct", "plant.ct")
        s.many(a.get("chw_pumps", 0), "centrifugal-pump", p, "Chilled-water pump", "مضخة مياه مبردة", "chwp", "plant.chwp")
        s.many(a.get("boilers", 0), "boiler", p, "Boiler", "غلاية", "boiler", "plant.boiler")


def _power(s: Site, a: dict) -> None:
    p = s.area("power", "Power")
    s.eq("power-meter", p, "Main electricity meter", "عداد الكهرباء الرئيسي", "main-meter", "power.main-meter")
    s.many(a.get("transformers", 0), "power-transformer", p, "Transformer", "محول", "tx", "power.tx")
    for i in range(1, a.get("generators", 0) + 1):
        s.eq("diesel-generator", p, f"Generator {i}", f"مولد {i}", f"gen-{i}", f"power.gen-{i}")
        s.eq("transfer-switch", p, f"Transfer switch {i}", f"مفتاح التحويل {i}", f"ats-{i}", f"power.ats-{i}")
    s.many(a.get("ups", 0), "ups", p, "UPS", "UPS", "ups", "power.ups")


def _water(s: Site, a: dict) -> None:
    if a.get("water_tanks") or a.get("booster_pumps"):
        w = s.area("water", "Water")
        s.many(a.get("water_tanks", 0), "water-tank", w, "Water tank", "خزان مياه", "tank", "water.tank")
        s.many(a.get("booster_pumps", 0), "centrifugal-pump", w, "Booster pump", "مضخة رفع", "booster", "water.booster")
        s.eq("water-meter", w, "Main water meter", "عداد المياه الرئيسي", "water-meter", "water.main-meter")


def _fire(s: Site, panels: int = 1) -> None:
    f = s.area("fire", "Fire protection")
    s.eq("fire-pump-set", f, "Fire pump set", "مجموعة مضخات الحريق", "fire-pumps", "fire.pumps")
    if panels == 1:
        s.eq("fire-alarm-panel", f, "Fire alarm panel", "لوحة إنذار الحريق", "fire-panel", "fire.panel")
    else:
        s.many(panels, "fire-alarm-panel", f, "Fire alarm panel", "لوحة إنذار الحريق", "fire-panel", "fire.panel")


def _car_park(s: Site, levels: int) -> None:
    if levels:
        c = s.area("car-park", "Car park")
        for i in range(1, levels + 1):
            s.eq("car-park-level", c, f"Car park level B{i}", f"الجراج B{i}", f"park-b{i}", f"car-park.b{i}", Level=f"B{i}")


def build_compound(s: Site, a: dict) -> None:
    letters = "abcdefghijkl"
    for z in letters[:a["neighbourhoods"]]:
        zid = s.area(f"zone-{z}", f"Neighbourhood {z.upper()}", f"الحي {z.upper()}")
        for i in range(1, a["villas_per_neighbourhood"] + 1):
            s.eq("villa", zid, f"Villa {z.upper()}-{i:03d}", f"فيلا {z.upper()}-{i:03d}", f"villa-{z}{i:03d}", f"zone-{z}.{z}{i:03d}")
    for k in range(1, a["pump_stations"] + 1):
        ps = s.area(f"ps{k}", f"Pump station PS-{k}", f"محطة الضخ PS-{k}")
        for i in range(1, a["booster_pumps"] + 1):
            s.eq("centrifugal-pump", ps, f"Booster pump P-{i}", f"مضخة الرفع P-{i}", f"ps{k}-p{i}", f"ps{k}.p{i}")
        for i in range(1, a["ground_tanks"] + 1):
            s.eq("water-tank", ps, f"Ground tank T-{i}", f"الخزان الأرضي T-{i}", f"ps{k}-tank-{i}", f"ps{k}.tank-{i}")
        s.eq("pumping-station", ps, f"Station PS-{k} header and analysers", f"مجمّع ومحللات المحطة PS-{k}", f"ps{k}-station", f"ps{k}")
    if a["pump_stations"]:
        w = s.area("water", "Water")
        s.eq("water-meter", w, "Utility inlet bulk meter", "العداد الرئيسي لمدخل المرفق", "water-inlet", "water.inlet")
    for k in range(1, a["sewage_stations"] + 1):
        sl = s.area(f"sl{k}", f"Sewage lift station SL-{k}", f"محطة رفع الصرف SL-{k}")
        for i in range(1, a["sewage_pumps"] + 1):
            s.eq("submersible-pump", sl, f"Sewage pump P-{i}", f"مضخة الصرف P-{i}", f"sl{k}-p{i}", f"sl{k}.p{i}")
        s.eq("wet-well", sl, "Wet well", "البئر الرطب", f"sl{k}-well", f"sl{k}")
    if a["substations"]:
        mv = s.area("mv", "11 kV intake")
        s.eq("power-meter", mv, "Intake feeder", "مغذي المدخل", "mv-intake", "mv.intake")
    for k in range(1, a["substations"] + 1):
        ss = s.area(f"ss{k}", f"Substation SS-{k}", f"محطة المحولات SS-{k}")
        s.eq("power-transformer", ss, f"Transformer T{k}", f"المحول T{k}", f"ss{k}-t{k}", f"ss{k}.t{k}")
        s.eq("power-meter", ss, f"T{k} LV main meter", f"عداد الجهد المنخفض الرئيسي T{k}", f"ss{k}-t{k}-meter", f"ss{k}.t{k}-meter")
    if a["clubhouse"]:
        c = s.area("clubhouse", "Clubhouse")
        for i in range(1, a["chillers"] + 1):
            s.eq("water-chiller", c, f"Chiller CH-{i}", f"المبرد CH-{i}", f"club-ch{i}", f"clubhouse.chiller-{i}")
        for i in range(1, a["ahus"] + 1):
            s.eq("air-handling-unit", c, f"AHU-{i}", f"وحدة مناولة الهواء {i}", f"club-ahu-{i}", f"clubhouse.ahu-{i}")
        for i in range(1, a["lifts"] + 1):
            s.eq("lift", c, f"Lift L-{i}", f"المصعد L-{i}", f"club-lift-{i}", f"clubhouse.lift-{i}")
        s.eq("fire-alarm-panel", c, "Fire alarm panel", "لوحة إنذار الحريق", "club-fire", "clubhouse.fire-panel")
        s.eq("pool-plant", c, "Swimming pool plant", "معدات حمام السباحة", "club-pool", "clubhouse.pool")
        s.eq("power-meter", c, "Clubhouse main meter", "عداد النادي الرئيسي", "club-meter", "clubhouse.meter")
    if a["gates"] or a["perimeter_zones"]:
        sec = s.area("security", "Gates and security")
        for i in range(1, a["gates"] + 1):
            s.eq("vehicle-gate", sec, f"Gate {i}", f"البوابة {i}", f"gate-{i}", f"gate-{i}")
        if a["perimeter_zones"]:
            s.eq("intrusion-panel", sec, "Intrusion panel", "لوحة الإنذار ضد التسلل", "perimeter-panel", "perimeter.panel")
            for i in range(1, a["perimeter_zones"] + 1):
                s.eq("intrusion-zone", sec, f"Fence zone {i}", f"منطقة السور {i}", f"perimeter-zone-{i}", f"perimeter.zone-{i}")
    if a["light_pillars"]:
        li = s.area("lighting", "Street lighting")
        for i in range(1, a["light_pillars"] + 1):
            s.eq("street-light-pillar", li, f"Feeder pillar FP-{i:02d}", f"كشك الإنارة FP-{i:02d}", f"fp{i:02d}", f"lighting.fp{i:02d}")
    if a["ev_chargers"]:
        ev = s.area("ev", "EV charging")
        s.many(a["ev_chargers"], "ev-charger", ev, "EV charger", "شاحن سيارات", "ev", "ev.charger")


def build_tower(s: Site, a: dict) -> None:
    _plant(s, a)
    _power(s, a)
    _water(s, a)
    _fire(s, a["towers"])
    _car_park(s, a["car_park_levels"])
    for t in range(1, a["towers"] + 1):
        tw = s.area(f"tower-{t}", f"Tower {t}", f"البرج {t}")
        s.many(a["lifts"], "lift", tw, f"Tower {t} lift", f"مصعد البرج {t}", f"t{t}-lift", f"tower-{t}.lift", **{"Floors served": a["floors"]})
        s.many(a["ahus"], "air-handling-unit", tw, f"Tower {t} AHU", f"وحدة مناولة الهواء بالبرج {t}", f"t{t}-ahu", f"tower-{t}.ahu")
        s.many(a["tenant_meters"], "power-meter", tw, f"Tower {t} tenant meter", f"عداد مستأجر بالبرج {t}", f"t{t}-tenant", f"tower-{t}.tenant")


def build_mall(s: Site, a: dict) -> None:
    _plant(s, a)
    _power(s, a)
    _water(s, a)
    _fire(s)
    _car_park(s, a["car_park_levels"])
    if a["entrances"]:
        en = s.area("entrances", "Entrances")
        s.many(a["entrances"], "people-counter", en, "Entrance", "المدخل", "entrance", "entrances.entrance")
    floors = a["floors"]
    per = lambda n, f: n // floors + (1 if f <= n % floors else 0)      # noqa: E731   spread n over the floors
    for f in range(1, floors + 1):
        fl = s.area(f"floor-{f}", f"Floor {f}", f"الدور {f}")
        for tpl, key, name, name_ar, n in (("air-handling-unit", "ahu", "AHU", "وحدة مناولة الهواء", a["ahus"]), ("escalator", "esc", "Escalator", "سلم متحرك", a["escalators"]),
                                           ("lift", "lift", "Lift", "مصعد", a["lifts"]), ("power-meter", "tenant", "Tenant meter", "عداد مستأجر", a["tenant_meters"])):
            s.many(per(n, f), tpl, fl, f"Floor {f} {name}", f"{name_ar} الدور {f}", f"f{f}-{key}", f"floor-{f}.{key}")


def build_hospital(s: Site, a: dict) -> None:
    _plant(s, a)
    _power(s, a)
    _water(s, a)
    _fire(s)
    if a["medical_gas_panels"]:
        mg = s.area("medical-gas", "Medical gases")
        s.many(a["medical_gas_panels"], "medical-gas-alarm", mg, "Medical gas panel", "لوحة الغازات الطبية", "mgas", "medical-gas.panel")
    floors = a["floors"]
    per = lambda n, f: n // floors + (1 if f <= n % floors else 0)      # noqa: E731
    for f in range(1, floors + 1):
        fl = s.area(f"floor-{f}", f"Floor {f}", f"الدور {f}")
        s.many(per(a["ahus"], f), "air-handling-unit", fl, f"Floor {f} AHU", f"وحدة مناولة الهواء الدور {f}", f"f{f}-ahu", f"floor-{f}.ahu")
        s.many(per(a["lifts"], f), "lift", fl, f"Floor {f} lift", f"مصعد الدور {f}", f"f{f}-lift", f"floor-{f}.lift")
        for i in range(1, per(a["isolation_rooms"], f) + 1):
            s.eq("isolation-room", fl, f"Floor {f} isolation room {i}", f"غرفة العزل {i} الدور {f}", f"f{f}-iso-{i}", f"floor-{f}.iso-{i}",
                 **{"Pressure regime": "Negative"})


BUILDERS = {"compound": build_compound, "tower": build_tower, "mall": build_mall, "hospital": build_hospital}


# ---------------------------------------------------------------------------------------------------- rules and plans
def alarm_rules() -> list[dict]:
    """Rules on template roles: one rule covers that equipment on every site. Names and messages in English and Arabic."""
    T = lambda tpl, role: {"template": tpl, "role": role}           # noqa: E731
    true, false = {"type": "equals", "value": True}, {"type": "equals", "value": False}
    R = [
        ("bld-fire", "Fire alarm", "إنذار حريق", T("fire-alarm-panel", "fire_alarm"), true, "critical", "FIRE ALARM: {asset}", "إنذار حريق: {asset}", 0),
        ("bld-fire-pump-running", "Fire pump running", "مضخة الحريق تعمل", T("fire-pump-set", "main_running"), true, "critical", "{asset}: main fire pump running", "{asset}: مضخة الحريق الرئيسية تعمل", 0),
        ("bld-fire-pump-fault", "Fire pump fault", "عطل مضخات الحريق", T("fire-pump-set", "fault"), true, "high", "{asset}: fault", "{asset}: عطل", 0),
        ("bld-oxygen-low", "Medical oxygen pressure low", "ضغط الأكسجين الطبي منخفض", T("medical-gas-alarm", "oxygen_pressure"), {"type": "low", "limit": 3.8, "deadband": 0.1},
         "critical", "{asset}: oxygen {value} bar (below {limit})", "{asset}: الأكسجين {value} بار (أقل من {limit})", 5),
        ("bld-medgas-alarm", "Medical gas alarm", "إنذار الغازات الطبية", T("medical-gas-alarm", "alarm"), true, "critical", "{asset}: medical gas alarm", "{asset}: إنذار الغازات الطبية", 0),
        ("bld-vacuum-low", "Medical vacuum low", "التفريغ الطبي منخفض", T("medical-gas-alarm", "vacuum_low"), true, "high", "{asset}: vacuum low", "{asset}: التفريغ منخفض", 5),
        ("bld-isolation-pressure", "Isolation room pressure lost", "فقد ضغط غرفة العزل", T("isolation-room", "pressure_difference"), {"type": "high", "limit": -2.5, "deadband": 0.5},
         "high", "{asset}: {value} Pa, not negative enough (limit {limit} Pa)", "{asset}: {value} باسكال، الضغط السالب غير كافٍ (الحد {limit})", 60),
        ("bld-gen-fault", "Generator fault", "عطل المولد", T("diesel-generator", "fault"), true, "high", "{asset}: shutdown / fault", "{asset}: توقف / عطل", 0),
        ("bld-gen-fuel-low", "Generator fuel low", "وقود المولد منخفض", T("diesel-generator", "fuel_level"), {"type": "low", "limit": 25, "deadband": 3},
         "high", "{asset}: fuel {value} % (below {limit} %)", "{asset}: الوقود {value} % (أقل من {limit} %)", 60),
        ("bld-gen-not-auto", "Generator not in auto", "المولد ليس على الوضع الآلي", T("diesel-generator", "not_in_auto"), true, "medium",
         "{asset}: not in auto, it will not start on a mains failure", "{asset}: ليس على الوضع الآلي، لن يعمل عند انقطاع الكهرباء", 300),
        ("bld-mains-fail", "Mains failure, on generator", "انقطاع الكهرباء، التشغيل على المولد", T("transfer-switch", "on_generator"), true, "high",
         "{asset}: on generator (mains failed)", "{asset}: على المولد (انقطاع الكهرباء)", 0),
        ("bld-ups-battery", "UPS on battery", "UPS على البطارية", T("ups", "on_battery"), true, "high", "{asset}: on battery", "{asset}: يعمل على البطارية", 10),
        ("bld-ups-fault", "UPS fault", "عطل UPS", T("ups", "fault"), true, "high", "{asset}: fault", "{asset}: عطل", 0),
        ("bld-ups-charge-low", "UPS battery low", "بطارية UPS منخفضة", T("ups", "battery_charge"), {"type": "low", "limit": 30, "deadband": 5},
         "critical", "{asset}: battery {value} %", "{asset}: البطارية {value} %", 0),
        ("bld-chiller-alarm", "Chiller alarm", "إنذار المبرد", T("water-chiller", "alarm"), true, "medium", "{asset}: alarm", "{asset}: إنذار", 0),
        ("bld-ct-fault", "Cooling tower fault", "عطل برج التبريد", T("cooling-tower", "fault"), true, "medium", "{asset}: fault", "{asset}: عطل", 0),
        ("bld-ct-basin-low", "Cooling tower basin low", "منسوب حوض برج التبريد منخفض", T("cooling-tower", "basin_level_low"), true, "medium", "{asset}: basin level low", "{asset}: منسوب الحوض منخفض", 60),
        ("bld-boiler-lockout", "Boiler lockout", "توقف الغلاية", T("boiler", "lockout"), true, "high", "{asset}: burner lockout", "{asset}: توقف الحارق", 0),
        ("bld-boiler-hot", "Boiler flow temperature high", "حرارة خروج الغلاية مرتفعة", T("boiler", "flow_temperature"), {"type": "high", "limit": 95, "deadband": 3},
         "high", "{asset}: flow {value} °C", "{asset}: حرارة الخروج {value} °م", 30),
        ("bld-ahu-filter", "AHU filter dirty", "مرشح وحدة مناولة الهواء متسخ", T("air-handling-unit", "filter_dirty"), true, "low", "{asset}: filter dirty", "{asset}: المرشح متسخ", 600),
        ("bld-lift-fault", "Lift fault", "عطل المصعد", T("lift", "fault"), true, "medium", "{asset}: fault", "{asset}: عطل", 0),
        ("bld-escalator-fault", "Escalator fault", "عطل السلم المتحرك", T("escalator", "fault"), true, "medium", "{asset}: fault", "{asset}: عطل", 0),
        ("bld-escalator-estop", "Escalator emergency stop", "إيقاف طوارئ السلم المتحرك", T("escalator", "emergency_stop"), true, "medium", "{asset}: emergency stop pressed", "{asset}: ضُغط زر الطوارئ", 0),
        ("bld-car-park-co", "Car park CO high", "أول أكسيد الكربون مرتفع في الجراج", T("car-park-level", "co"), {"type": "high", "limit": 50, "deadband": 5},
         "high", "{asset}: CO {value} ppm", "{asset}: أول أكسيد الكربون {value} جزء في المليون", 60),
        ("bld-pump-trip", "Pump tripped", "فصل المضخة", T("centrifugal-pump", "fault"), true, "high", "{asset} tripped", "فصل {asset}", 0),
        ("bld-tank-low", "Water tank low", "منسوب خزان المياه منخفض", T("water-tank", "level"), {"type": "low", "limit": 25, "deadband": 2},
         "high", "{asset}: level {value} % (below {limit} %)", "{asset}: المنسوب {value} % (أقل من {limit} %)", 0),
        ("bld-tx-winding-hot", "Transformer winding hot", "حرارة ملفات المحول مرتفعة", T("power-transformer", "winding_temperature"), {"type": "high", "limit": 110, "deadband": 5},
         "high", "{asset}: winding {value} °C", "{asset}: حرارة الملفات {value} °م", 0),
        ("bld-villa-leak", "Water leak", "تسريب مياه", T("villa", "water_leak"), true, "medium", "{asset}: water running continuously (leak?)", "{asset}: مياه مستمرة (تسريب؟)", 0),
        ("bld-intruder", "Intrusion", "تسلل", T("intrusion-zone", "alarm"), true, "critical", "Intrusion at {asset}", "تسلل عند {asset}", 0),
        ("bld-gate-forced", "Gate forced open", "فتح البوابة بالقوة", T("vehicle-gate", "barrier"), {"type": "equals", "value": "forced"}, "high",
         "{asset}: barrier forced open", "{asset}: فُتح الحاجز بالقوة", 0),
        ("bld-wet-well-high", "Wet well high level", "منسوب البئر الرطب مرتفع", T("wet-well", "high_level"), true, "high", "{asset}: high level, risk of overflow", "{asset}: منسوب مرتفع، خطر فيضان", 0),
        ("bld-people-counter-offline", "People counter offline", "عداد الزوار غير متصل", T("people-counter", "online"), false, "low", "{asset}: offline", "{asset}: غير متصل", 300),
    ]
    return [{"rule_id": rid, "name": n, "name_ar": na, "target": tgt, "condition": cond, "priority": pr, "message": m, "message_ar": ma,
             "on_delay_s": on, "off_delay_s": 0} for rid, n, na, tgt, cond, pr, m, ma, on in R]


def maintenance_plans() -> list[dict]:
    def plan(pid, name, name_ar, template, title, title_ar, priority, triggers, checklist=None):
        task = {"title": title, "title_ar": title_ar, "priority": priority}
        if checklist:
            task["checklist"] = checklist
        return {"plan_id": pid, "name": name, "name_ar": name_ar, "applies_to": {"template": template}, "task": task, "triggers": triggers}
    cal = lambda d: [{"kind": "calendar", "every_days": d}]       # noqa: E731
    return [
        plan("bld-gen-test", "Generator monthly test run", "تشغيل المولد الشهري التجريبي", "diesel-generator", "Monthly generator test run on load (30 min)",
             "تشغيل المولد التجريبي الشهري على الحمل (30 دقيقة)", "high", cal(30), ["Run on load 30 minutes", "Check fuel, oil and coolant", "Check the starter battery"]),
        plan("bld-gen-service", "Generator service", "صيانة المولد", "diesel-generator", "Generator service: oil, filters, belts", "صيانة المولد: الزيت والفلاتر والسيور",
             "medium", [{"kind": "run_hours", "role": "running", "every": 250}, {"kind": "calendar", "every_days": 365}]),
        plan("bld-ups-battery", "UPS battery check", "فحص بطاريات UPS", "ups", "UPS battery test and inspection", "اختبار وفحص بطاريات UPS", "medium", cal(182)),
        plan("bld-ct-clean", "Cooling tower cleaning", "تنظيف برج التبريد", "cooling-tower", "Clean and disinfect the cooling tower (Legionella control)",
             "تنظيف وتطهير برج التبريد (مكافحة الليجيونيلا)", "high", cal(90)),
        plan("bld-boiler-service", "Boiler annual service", "الصيانة السنوية للغلاية", "boiler", "Annual boiler and burner service, combustion test", "الصيانة السنوية للغلاية والحارق واختبار الاحتراق",
             "medium", cal(365)),
        plan("bld-escalator-monthly", "Escalator monthly service", "الصيانة الشهرية للسلم المتحرك", "escalator", "Monthly escalator service (contractor)", "الصيانة الشهرية للسلم المتحرك (المقاول)",
             "medium", cal(30)),
        plan("bld-fire-pump-weekly", "Fire pump weekly run", "التشغيل الأسبوعي لمضخات الحريق", "fire-pump-set", "Weekly fire pump churn test (NFPA 25)",
             "اختبار التشغيل الأسبوعي لمضخات الحريق (NFPA 25)", "high", cal(7)),
        plan("bld-medgas-quarterly", "Medical gas quarterly test", "الاختبار الربع سنوي للغازات الطبية", "medical-gas-alarm", "Quarterly test of medical gas alarms and pressures",
             "اختبار ربع سنوي لإنذارات وضغوط الغازات الطبية", "high", cal(91)),
        plan("bld-isolation-verify", "Isolation room verification", "التحقق من غرف العزل", "isolation-room", "Verify pressure difference and air changes; test the alarm",
             "التحقق من فرق الضغط وتغييرات الهواء واختبار الإنذار", "high", cal(30)),
        plan("bld-chiller-service", "Chiller service", "صيانة المبرد", "water-chiller", "Chiller service: refrigerant check, condenser tubes, oil", "صيانة المبرد: فحص وسيط التبريد وأنابيب المكثف والزيت",
             "medium", [{"kind": "run_hours", "role": "running", "every": 2000}]),
        plan("bld-ahu-filters", "AHU filter change", "تغيير مرشحات وحدة مناولة الهواء", "air-handling-unit", "Change the AHU filters", "تغيير مرشحات وحدة مناولة الهواء",
             "low", [{"kind": "run_hours", "role": "fan_running", "every": 1500}]),
        plan("bld-lift-half-yearly", "Lift inspection", "فحص المصعد", "lift", "Half-yearly lift inspection (contractor)", "الفحص النصف سنوي للمصعد (المقاول)", "medium", cal(182)),
        plan("bld-fire-panel-monthly", "Fire alarm panel monthly test", "الاختبار الشهري للوحة الحريق", "fire-alarm-panel", "Monthly fire alarm test (NFPA 72)",
             "اختبار إنذار الحريق الشهري", "high", cal(30)),
        plan("bld-pump-service", "Pump service", "صيانة المضخة", "centrifugal-pump", "Pump service: bearings, mechanical seal, coupling", "صيانة المضخة: رولمان البلي والحشو الميكانيكي والكوبلنج",
             "medium", [{"kind": "run_hours", "role": "running", "every": 4000}]),
    ]


# ---------------------------------------------------------------------------------------------------- screens
SYMBOL = {"water-chiller": "chiller", "cooling-tower": "cooling-tower", "centrifugal-pump": "pump", "submersible-pump": "pump", "boiler": "generator",
          "diesel-generator": "generator", "transfer-switch": "breaker", "ups": "battery", "power-transformer": "transformer", "power-meter": "meter",
          "water-meter": "meter", "water-tank": "tank", "wet-well": "basin", "pumping-station": "building", "air-handling-unit": "ahu", "lift": "lift",
          "escalator": "motor", "fire-alarm-panel": "fire-panel", "fire-pump-set": "pump", "car-park-level": "building", "people-counter": "sensor",
          "medical-gas-alarm": "sensor", "isolation-room": "door", "villa": "villa", "vehicle-gate": "gate", "intrusion-panel": "fire-panel",
          "intrusion-zone": "fence", "street-light-pillar": "light", "ev-charger": "ev-charger", "pool-plant": "pump", "pv-inverter": "inverter"}
W, H = 1920, 1080


def _screen(sid, name, name_ar, folder, folder_ar, template=None, home=False):
    return {"screen_id": sid, "name": name, "name_ar": name_ar, "folder": folder, "folder_ar": folder_ar, "size": {"w": W, "h": H},
            "home": home, "template": template, "elements": []}


def _el(scr, type_, x, y, w, h, label=None, label_ar=None, **kw):
    e = {"id": f"{type_}-{len(scr['elements']) + 1}", "type": type_, "x": x, "y": y, "w": w, "h": h}
    if label:
        e["label"] = label
    if label_ar:
        e["label_ar"] = label_ar
    for k in ("bind", "asset", "link", "props"):
        if kw.get(k):
            e[k] = kw[k]
    scr["elements"].append(e)
    return e


def template_screens() -> list[dict]:
    """One screen per kind of equipment, for every asset of that template (open it from the asset)."""
    R = lambda r: {"role": r}                        # noqa: E731
    out = []
    specs = [
        ("pack-generator", "Generator", "المولد", "diesel-generator", "generator", {"running": R("running"), "fault": R("fault"), "power": R("active_power")},
         [("Fuel level", "مستوى الوقود", "fuel_level", "%"), ("Active power", "القدرة الفعالة", "active_power", "kW"), ("Battery", "البطارية", "battery_voltage", "V"),
          ("Coolant", "حرارة سائل التبريد", "coolant_temperature", "°C"), ("Oil pressure", "ضغط الزيت", "oil_pressure", "bar"), ("Running hours", "ساعات التشغيل", "run_hours", "h")]),
        ("pack-chiller", "Chiller", "المبرد", "water-chiller", "chiller", {"running": R("running"), "fault": R("alarm")},
         [("Chilled water supply", "خروج المياه المبردة", "chw_supply_temperature", "°C"), ("Chilled water return", "رجوع المياه المبردة", "chw_return_temperature", "°C"),
          ("Load", "الحمل", "load", "%"), ("Power", "القدرة", "power", "kW"), ("Condenser water supply", "دخول مياه المكثف", "cw_supply_temperature", "°C"),
          ("Set-point", "نقطة الضبط", "setpoint", "°C")]),
        ("pack-ahu", "Air handling unit", "وحدة مناولة الهواء", "air-handling-unit", "ahu", {"running": R("fan_running")},
         [("Supply air", "هواء الإمداد", "supply_air_temperature", "°C"), ("Return air", "هواء الرجوع", "return_air_temperature", "°C"), ("CO₂", "ثاني أكسيد الكربون", "co2", "ppm")]),
        ("pack-isolation-room", "Isolation room", "غرفة العزل", "isolation-room", "door", {"open": R("door_open")},
         [("Pressure difference", "فرق الضغط", "pressure_difference", "Pa"), ("Air changes", "تغييرات الهواء", "air_changes", "/h")]),
        ("pack-ups", "UPS", "UPS", "ups", "battery", {"soc": R("battery_charge"), "fault": R("fault")},
         [("Battery charge", "شحن البطارية", "battery_charge", "%"), ("Runtime left", "زمن التشغيل المتبقي", "runtime", "min"), ("Load", "الحمل", "load", "%")]),
    ]
    for sid, name, name_ar, tpl, sym, bind, values in specs:
        s = _screen(sid, name, name_ar, "Equipment", "المعدات", template=tpl)
        _el(s, "text", 30, 26, 1100, 44, name, name_ar, props={"size": 28, "bold": True})
        _el(s, "clock", 1660, 24, 230, 46)
        _el(s, sym, 120, 220, 360, 360, name, name_ar, bind=bind)
        for i, (lab, lab_ar, role, unit) in enumerate(values):
            x, y = 620 + (i % 3) * 420, 200 + (i // 3) * 200
            _el(s, "kpi", x, y, 390, 160, lab, lab_ar, bind={"value": R(role)}, props={"unit": unit, "decimals": 1})
        _el(s, "trend", 620, 640, 1260, 380, values[0][0], values[0][1], bind={"value": R(values[0][2])})
        out.append(s)
    return out


def site_screens(site: str, name: str, name_ar: str | None, H_: list[dict], E_: list[dict]) -> list[dict]:
    """The site's overview (home) and one screen per area; every piece of equipment a symbol bound to its asset."""
    folder, folder_ar = name, name_ar or name
    areas = [h for h in H_ if h["parent_id"] == site]
    ov = _screen(f"{site}-overview", f"{name} — overview", f"{name_ar or name} — نظرة عامة", folder, folder_ar)
    _el(ov, "text", 30, 26, 1300, 44, f"{name} — overview", f"{name_ar or name} — نظرة عامة", props={"size": 28, "bold": True})
    _el(ov, "clock", 1660, 24, 230, 46)
    cols = 4
    for i, a in enumerate(areas[:24]):
        x, y = 30 + (i % cols) * 300, 100 + (i // cols) * 150
        n = sum(1 for e in E_ if e["parent"] == a["asset_id"])
        _el(ov, "building", x, y, 280, 90, a["name"], a.get("name_ar"), asset=a["asset_id"])
        _el(ov, "button", x, y + 96, 280, 40, f"{a['name']} ({n})", f"{a.get('name_ar') or a['name']} ({n})", link={"screen": f"{a['asset_id']}"})
    _el(ov, "alarms", 1240, 100, 650, 950, "Alarms", "الإنذارات")
    out = [ov]
    for a in areas:
        eqs = [e for e in E_ if e["parent"] == a["asset_id"]]
        if not eqs:
            continue
        s = _screen(a["asset_id"], f"{name} — {a['name']}", f"{name_ar or name} — {a.get('name_ar') or a['name']}", folder, folder_ar)
        _el(s, "button", 30, 24, 170, 46, "‹ Overview", "› نظرة عامة", link={"screen": f"{site}-overview"})
        _el(s, "text", 220, 26, 1100, 44, a["name"], a.get("name_ar"), props={"size": 28, "bold": True})
        _el(s, "clock", 1660, 24, 230, 46)
        big = len(eqs) <= 24
        cw, ch = (290, 200) if big else (120, 96)
        per_row = (1880 // cw)
        for i, e in enumerate(eqs[:300]):
            x, y = 30 + (i % per_row) * cw, 100 + (i // per_row) * ch
            sym = SYMBOL.get(e["template"], "sensor")
            _el(s, sym, x + 10, y, cw - 20, ch - (50 if big else 30), e["name"], e["name_ar"], asset=e["asset_id"])
        out.append(s)
    return out


# ---------------------------------------------------------------------------------------------------- reports
TABLES = [
    ("diesel-generator", "Generators", "المولدات", [("Running hours", "ساعات التشغيل", "running", "hours", "h", 1), ("Starts", "مرات التشغيل", "running", "starts", None, 0),
                                                   ("Lowest fuel level", "أدنى مستوى وقود", "fuel_level", "min", "%", 0)]),
    ("water-chiller", "Chillers", "المبردات", [("Running hours", "ساعات التشغيل", "running", "hours", "h", 1), ("Average load", "متوسط الحمل", "load", "avg", "%", 0),
                                              ("Energy", "الطاقة", "power", "energy", "kWh", 0)]),
    ("centrifugal-pump", "Pumps", "المضخات", [("Running hours", "ساعات التشغيل", "running", "hours", "h", 1), ("Starts", "مرات التشغيل", "running", "starts", None, 0)]),
    ("ups", "UPS", "وحدات UPS", [("Lowest battery charge", "أدنى شحن للبطارية", "battery_charge", "min", "%", 0), ("Highest load", "أعلى حمل", "load", "max", "%", 0)]),
    ("isolation-room", "Isolation rooms", "غرف العزل", [("Highest pressure difference", "أعلى فرق ضغط", "pressure_difference", "max", "Pa", 1),
                                                        ("Average pressure difference", "متوسط فرق الضغط", "pressure_difference", "avg", "Pa", 1)]),
    ("medical-gas-alarm", "Medical gases", "الغازات الطبية", [("Lowest oxygen pressure", "أدنى ضغط أكسجين", "oxygen_pressure", "min", "bar", 2)]),
    ("lift", "Lifts", "المصاعد", [("Trips", "الرحلات", "trips", "delta", None, 0)]),
    ("escalator", "Escalators", "السلالم المتحركة", [("Running hours", "ساعات التشغيل", "running", "hours", "h", 1)]),
    ("car-park-level", "Car park", "الجراج", [("Most cars at once", "أقصى عدد سيارات", "occupied_spaces", "max", None, 0), ("Highest CO", "أعلى أول أكسيد كربون", "co", "max", "ppm", 0)]),
    ("people-counter", "Footfall", "عدد الزوار", [("Entries", "الدخول", "entries_today", "max", None, 0)]),
    ("power-meter", "Electricity meters", "عدادات الكهرباء", [("Energy", "الطاقة", "energy", "delta", "kWh", 0), ("Peak demand", "أقصى طلب", "active_power", "max", "kW", 0)]),
    ("villa", "Villas, highest electricity", "الفيلات الأعلى استهلاكًا للكهرباء", [("Electricity", "الكهرباء", "electricity_energy", "delta", "kWh", 1),
                                                                               ("Water", "المياه", "water_volume", "delta", "m³", 2)]),
]


def site_reports(site: str, name: str, name_ar: str | None, templates_here: set[str]) -> list[dict]:
    tables = []
    for tpl, title, title_ar, cols in TABLES:
        if tpl in templates_here:
            tables.append({"type": "table", "title": title, "title_ar": title_ar, "template": tpl, "parent": site, "sort": 1, "desc": True,
                           **({"top": 20} if tpl in ("villa", "power-meter") else {}),
                           "columns": [{"label": l, "label_ar": la, "role": r, "agg": ag, "unit": u, "decimals": d} for l, la, r, ag, u, d in cols]})
    alarms = {"type": "alarms", "title": "Alarms", "title_ar": "الإنذارات"}
    work = {"type": "workorders", "title": "Work orders", "title_ar": "أوامر العمل"}
    nm_ar = name_ar or name
    return [
        {"report_id": f"{site}-daily", "name": f"{name} — daily report", "name_ar": f"{nm_ar} — التقرير اليومي", "period": "day", "send_at": "07:00",
         "sections": tables + [alarms, work], "delivery": {"people": [], "channels": ["email"], "formats": ["pdf", "xlsx"]}},
        {"report_id": f"{site}-monthly", "name": f"{name} — monthly report", "name_ar": f"{nm_ar} — التقرير الشهري", "period": "month", "send_at": "08:00",
         "sections": tables + [{"type": "maintenance", "asset": site, "title": "Maintenance", "title_ar": "الصيانة"}, alarms, work],
         "delivery": {"people": [], "channels": ["email"], "formats": ["pdf", "xlsx"]}},
    ]


def site_enpis(site: str, name: str, name_ar: str | None, kind: str, a: dict, meter_tag: str | None) -> list[dict]:
    """Monthly energy indicators from the site's main electricity meter (a kWh register)."""
    if not meter_tag:
        return []
    num = [{"kind": "counter", "tag": meter_tag}]
    nm_ar = name_ar or name
    out = []
    if kind == "compound":
        out.append({"enpi_id": f"{site}-kwh-per-villa", "name": f"{name}: electricity per villa", "name_ar": f"{nm_ar}: الكهرباء لكل فيلا", "unit": "kWh/villa",
                    "numerator": num, "denominator": [{"kind": "asset_count", "template": "villa", "parent": site}], "decimals": 1, "lower_is_better": True})
    if a.get("floor_area_m2"):
        out.append({"enpi_id": f"{site}-kwh-per-m2", "name": f"{name}: electricity per m²", "name_ar": f"{nm_ar}: الكهرباء لكل م²", "unit": "kWh/m²",
                    "numerator": num, "denominator": [{"kind": "constant", "value": a["floor_area_m2"]}], "decimals": 2, "lower_is_better": True})
    if kind == "hospital" and a.get("beds"):
        out.append({"enpi_id": f"{site}-kwh-per-bed", "name": f"{name}: electricity per bed", "name_ar": f"{nm_ar}: الكهرباء لكل سرير", "unit": "kWh/bed",
                    "numerator": num, "denominator": [{"kind": "constant", "value": a["beds"]}], "decimals": 1, "lower_is_better": True})
    return out


# ---------------------------------------------------------------------------------------------------- the service
class IndustryPacks:
    def __init__(self, store, platform):
        self.store, self.p = store, platform

    @staticmethod
    def catalogue() -> dict:
        return {**PACK, "types": [{"type": k, "name": v["name"], "name_ar": v["name_ar"], "questions": v["questions"]} for k, v in TYPES.items()]}

    @staticmethod
    def _input(kind: str, body: dict) -> tuple[str, str, str | None, dict, str | None]:
        if kind not in TYPES:
            raise ApiError(404, "NOT_FOUND", f"no building type '{kind}' (one of {', '.join(TYPES)})")
        body = body if isinstance(body, dict) else {}
        errs = []
        site = str(body.get("site_id") or "").strip().lower()
        if not SITE_RE.match(site):
            errs.append("site_id: 1-24 lower-case letters, digits or dashes, starting with a letter (it starts every tag name of the site)")
        name = str(body.get("name") or "").strip()[:120]
        if not name:
            errs.append("name: the site's name")
        name_ar = (str(body.get("name_ar") or "").strip()[:120]) or None
        answers, given = {}, body.get("answers") if isinstance(body.get("answers"), dict) else {}
        for qd in TYPES[kind]["questions"]:
            v = given.get(qd["key"], qd["default"])
            try:
                v = int(v)
            except (TypeError, ValueError):
                errs.append(f"answers/{qd['key']}: a whole number")
                continue
            if not qd["min"] <= v <= qd["max"]:
                errs.append(f"answers/{qd['key']}: {qd['min']} to {qd['max']}")
            answers[qd["key"]] = v
        meter = str(body.get("main_meter_tag") or "").strip() or None
        if meter and not TAG_RE.match(meter):
            errs.append("main_meter_tag: a tag id")
        if errs:
            raise ApiError(422, "PACK_INVALID", errs[0], details=errs)
        return site, name, name_ar, answers, meter

    def plan(self, kind: str, body: dict) -> dict:
        site, name, name_ar, a, meter = self._input(kind, body)
        s = Site(site)
        s.H.append({"asset_id": site, "kind": "site", "name": name, "name_ar": name_ar, "parent_id": None,
                    "attrs": {"Building type": TYPES[kind]["name"], **({"Floor area": a["floor_area_m2"]} if a.get("floor_area_m2") else {}),
                              **({"Beds": a["beds"]} if a.get("beds") else {})}})
        BUILDERS[kind](s, a)
        if len(s.E) > 5000:
            raise ApiError(413, "TOO_LARGE", f"{len(s.E)} pieces of equipment: at most 5,000 per site")
        templates_here = {e["template"] for e in s.E}
        return {"kind": kind, "site": site, "name": name, "name_ar": name_ar, "answers": a, "main_meter_tag": meter, "hierarchy": s.H, "equipment": s.E,
                "rules": [r for r in alarm_rules() if r["target"]["template"] in templates_here],
                "plans": [p for p in maintenance_plans() if p["applies_to"]["template"] in templates_here],
                "screens": [t for t in template_screens() if t["template"] in templates_here] + site_screens(site, name, name_ar, s.H, s.E),
                "reports": site_reports(site, name, name_ar, templates_here), "enpis": site_enpis(site, name, name_ar, kind, a, meter)}

    async def preview(self, kind: str, body: dict) -> dict:
        pl = self.plan(kind, body)
        return {**self._summary(pl), **(await self._existing(pl))}

    @staticmethod
    def _summary(pl: dict) -> dict:
        by_tpl: dict = {}
        for e in pl["equipment"]:
            by_tpl[e["template"]] = by_tpl.get(e["template"], 0) + 1
        return {"pack": PACK["pack_id"], "type": pl["kind"], "site": pl["site"], "name": pl["name"], "answers": pl["answers"],
                "areas": len(pl["hierarchy"]) - 1, "equipment": len(pl["equipment"]), "by_template": dict(sorted(by_tpl.items(), key=lambda x: -x[1])),
                "rules": [r["rule_id"] for r in pl["rules"]], "plans": [p["plan_id"] for p in pl["plans"]],
                "screens": [s["screen_id"] for s in pl["screens"]], "reports": [r["report_id"] for r in pl["reports"]], "enpis": [e["enpi_id"] for e in pl["enpis"]],
                "tag_prefix": f"{pl['site']}.", "example_tag": pl["equipment"][0]["prefix"] + "…" if pl["equipment"] else None}

    async def _existing(self, pl: dict) -> dict:
        assets = {a["asset_id"] for a in await self.store.run(self.store.list_assets)}
        return {"exists": pl["site"] in assets, "assets_existing": sum(1 for x in pl["hierarchy"] + pl["equipment"] if x["asset_id"] in assets)}

    @staticmethod
    def _same_rule(r: dict, rules: dict) -> str | None:
        """An existing rule that already watches the same template role with the same kind of condition."""
        for rid, x in rules.items():
            x = getattr(x, "doc", x)                         # the engine keeps Rule objects; their saved document is .doc
            t = x.get("target") or {}
            if (t.get("template"), t.get("role"), (x.get("condition") or {}).get("type")) == \
               (r["target"]["template"], r["target"]["role"], r["condition"]["type"]):
                return rid
        return None

    async def apply(self, kind: str, body: dict, user: str) -> dict:
        from .assets import AssetService
        from .screens import clean_screen
        from .templates import TemplateService
        pl = self.plan(kind, body)
        out = {**self._summary(pl), "made": {}, "kept": {}}
        made, kept = out["made"], out["kept"]
        templates = TemplateService(self.store)
        assets = AssetService(self.store)
        have = {a["asset_id"] for a in await self.store.run(self.store.list_assets)}
        # 1 · the asset tree, then the equipment from templates in groups (narrow prefixes first, as listed)
        new_h = [h for h in pl["hierarchy"] if h["asset_id"] not in have]
        if new_h:
            await assets.import_({"assets": new_h, "mode": "merge"}, user)
        made["areas"] = sum(1 for x in new_h if x["kind"] != "site")             # the site itself is not counted as an area
        kept["areas"] = len(pl["hierarchy"]) - 1 - made["areas"]
        eq = [e for e in pl["equipment"] if e["asset_id"] not in have]
        bound = 0
        i = 0
        while i < len(eq):
            j = i
            while j < len(eq) and (eq[j]["template"], eq[j]["parent"]) == (eq[i]["template"], eq[i]["parent"]) and j - i < 1000:
                j += 1
            r = await assets.instantiate(eq[i]["template"], {"parent_id": eq[i]["parent"], "items": [
                {"name": e["name"], "name_ar": e["name_ar"], "asset_id": e["asset_id"], "prefix": e["prefix"], "attrs": e["attrs"]} for e in eq[i:j]]}, user)
            bound += sum(x["bound"] for x in r["created"])
            i = j
        made["equipment"], kept["equipment"], made["tags_bound"] = len(eq), len(pl["equipment"]) - len(eq), bound
        # 2 · alarm rules on template roles
        eng = self.p.alarms
        made["rules"], kept["rules"] = [], []
        for doc in pl["rules"]:
            same = doc["rule_id"] if doc["rule_id"] in eng.rules else self._same_rule(doc, eng.rules)
            if same:
                kept["rules"].append(same)
                continue
            await eng.save_rule(await eng.clean(doc, None, templates), user)
            made["rules"].append(doc["rule_id"])
        # 3 · maintenance plans
        mnt = self.p.maintenance
        made["plans"], kept["plans"] = [], []
        for doc in pl["plans"]:
            tpl = doc["applies_to"]["template"]
            twin = next((pid for pid, x in mnt.plans.items() if (x.get("applies_to") or {}).get("template") == tpl
                         and [t["kind"] for t in x.get("triggers", [])][:1] == [doc["triggers"][0]["kind"]]), None)
            if doc["plan_id"] in mnt.plans or twin:
                kept["plans"].append(doc["plan_id"] if doc["plan_id"] in mnt.plans else twin)
                continue
            await mnt.save_plan(doc, user)
            made["plans"].append(doc["plan_id"])
        # 4 · screens
        roles = {tid: [r["role"] for r in t["roles"]] for tid, t in (await templates.all()).items()}
        made["screens"], kept["screens"] = [], []
        for doc in pl["screens"]:
            if await self.store.run(self.store.get_screen, doc["screen_id"]):
                kept["screens"].append(doc["screen_id"])
                continue
            clean, _ = clean_screen(doc, doc["screen_id"], roles)
            await self.store.run(self.store.save_screen, clean, user)
            made["screens"].append(doc["screen_id"])
        # 5 · reports
        rep = self.p.reports
        made["reports"], kept["reports"] = [], []
        for doc in pl["reports"]:
            if doc["report_id"] in rep.reports:
                kept["reports"].append(doc["report_id"])
                continue
            await rep.save(doc["report_id"], doc, user, create=True)
            made["reports"].append(doc["report_id"])
        # 6 · energy indicators
        perf = self.p.performance
        made["enpis"], kept["enpis"] = [], []
        for doc in pl["enpis"]:
            if doc["enpi_id"] in perf.enpis:
                kept["enpis"].append(doc["enpi_id"])
                continue
            await perf.save_enpi(doc, user)
            made["enpis"].append(doc["enpi_id"])
        # what the site was made from, for a rollout of the next compound like it (portfolio, step 9.1)
        await self.store.run(self.store.save_record, "pack_site", pl["site"], None,
                             {"pack": PACK["pack_id"], "kind": kind, "site": pl["site"], "name": pl["name"], "name_ar": pl["name_ar"],
                              "answers": pl["answers"], "main_meter_tag": pl.get("main_meter_tag"), "at": int(time.time() * 1000), "by": user})
        await self.store.run(self.store.audit, user, "pack.apply", pl["site"],
                             f"{PACK['pack_id']}/{kind}: {made['equipment']} equipment, {len(made['rules'])} rules, {len(made['plans'])} plans, "
                             f"{len(made['screens'])} screens, {len(made['reports'])} reports, {len(made['enpis'])} indicators")
        return out
