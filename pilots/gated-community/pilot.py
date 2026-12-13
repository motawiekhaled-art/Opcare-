"""The whole pilot in one process: the twin, the platform (API, screens, database), an edge agent running the connectors,
the 17 sources saved, and the community's asset model (ISA-95) with templates bound by auto-binding.

    async with Pilot() as p:           # p.base -> http://127.0.0.1:<port>, p.twin, p.platform, p.store
        ...
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import socket
import sys
import tempfile

import twin as T  # noqa: F401  (sets sys.path for platform, edge and connectors)
import community as C

from daq_platform.accounts import Accounts
from daq_platform.api import create_app
from daq_platform.assets import AssetService
from daq_platform.bus import InMemoryBus
from daq_platform.services import Platform
from daq_platform.store import Store
from edge_agent import LocalAgent
from edge_agent.bridge import load_connectors
from opcare_connector_sdk.runtime import SchemaValidator
from opcare_connector_sdk.testing import find_schemas

TYPES = ["mqtt", "opcua", "modbus", "iec104", "bacnet", "sunspec", "lorawan", "rest", "camera", "ocpp"]
def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


KIND_TEXT = {"large": "Large villa", "standard": "Standard villa", "townhouse": "Townhouse"}


def asset_model(twin: "T.Twin") -> tuple[list[dict], list[dict]]:
    """The hierarchy (site, areas, units) and the equipment, every piece from a template: (hierarchy, equipment) where
    equipment = [{template, parent, name, asset_id, prefix, attrs}] in creation order (narrow prefixes first, so a
    station-level asset only finds the tags left for it)."""
    H, E = [], []
    def node(aid, kind, name, parent=None, **attrs):
        H.append({"asset_id": aid, "kind": kind, "name": name, "parent_id": parent, "attrs": attrs})
    def eq(template, parent, name, aid, prefix, **attrs):
        E.append({"template": template, "parent": parent, "name": name, "asset_id": aid, "prefix": prefix, "attrs": attrs})
    node("gc", "site", C.NAME, None, Location="New Cairo (fictional)", Villas=len(twin.community.villas))
    for z in C.ZONES:
        node(f"zone-{z}", "area", f"Neighbourhood {z.upper()}", "gc")
        for vl in twin.community.zone(z):
            eq("villa", f"zone-{z}", vl.name, f"villa-{vl.id}", f"gc.zone-{z}.{vl.id}.",
               **{"Unit type": KIND_TEXT[vl.kind], "Plot number": f"{z.upper()}-{vl.plot:03d}", "Occupied": vl.occupied, "Pool": vl.pool})
    node("ps1", "area", "Pump station PS-1", "gc")
    node("ps1-booster-set", "unit", "Booster set", "ps1")
    node("ps1-tanks", "unit", "Ground tanks", "ps1")
    pump = {"Manufacturer": "Grundfos", "Model": "NB 100-250", "Rated power": 75, "Rated flow": 150, "Rated head": 52, "Drive": "VFD"}
    for i in range(1, C.PUMPS + 1):
        eq("centrifugal-pump", "ps1-booster-set", f"Booster pump P-{i}", f"ps1-p{i}", f"gc.ps1.p{i}.", **pump)
    for i in (1, 2):
        eq("water-tank", "ps1-tanks", f"Ground tank T-{i} (2,500 m³)", f"ps1-tank-{i}", f"gc.ps1.tank-{i}.", Capacity=2500, Height=4.5, Material="Concrete")
    eq("power-meter", "ps1", "Pump station main meter", "ps1-meter", "gc.ps1.meter.")
    eq("pumping-station", "ps1", "Station header and analysers", "ps1-station", "gc.ps1.", **{"Design flow": 420, "Design head": 52})
    node("water", "area", "Water and sewage network", "gc")
    eq("water-meter", "water", "Utility inlet bulk meter", "water-inlet", "gc.water.inlet.", Size=200)
    node("sl1", "unit", "Sewage lift station SL-1", "water")
    for i in (1, 2):
        eq("submersible-pump", "sl1", f"Sewage pump P-{i}", f"sl1-p{i}", f"gc.sl1.p{i}.", **{"Rated power": 15})
    eq("wet-well", "sl1", "Wet well", "sl1-well", "gc.sl1.", Area=30, Depth=3.5)
    node("mv", "area", "11 kV intake", "gc")
    eq("power-meter", "mv", "Intake feeder", "mv-intake", "gc.mv.intake.")
    tx = {"Rated power": 1500, "Primary voltage": 11, "Secondary voltage": 0.4, "Vector group": "Dyn11", "Cooling": "ONAN"}
    for ss, t, zs in (("ss1", "t1", C.T1_ZONES), ("ss2", "t2", C.T2_ZONES)):
        node(ss, "area", f"Substation {ss.upper().replace('SS', 'SS-')}", "gc")
        eq("power-transformer", ss, f"Transformer {t.upper()} (1,500 kVA)", f"{ss}-{t}", f"gc.{ss}.{t}.", **tx)
        eq("power-meter", ss, f"{t.upper()} LV main meter", f"{ss}-{t}-meter", f"gc.{ss}.{t}-meter.")
        for z in zs:
            eq("power-meter", ss, f"LV feeder to neighbourhood {z.upper()}", f"{ss}-feeder-{z}", f"gc.{ss}.feeder-{z}.")
    node("clubhouse", "area", "Clubhouse", "gc")
    node("clubhouse-plant", "unit", "Chiller plant", "clubhouse")
    node("clubhouse-hvac", "unit", "Air handling", "clubhouse")
    for i in (1, 2):
        eq("water-chiller", "clubhouse-plant", f"Chiller CH-{i}", f"club-ch{i}", f"gc.clubhouse.chiller-{i}.",
           **{"Cooling capacity": 350, "Refrigerant": "R134a", "Compressor type": "Screw"})
    for i in range(1, 5):
        eq("air-handling-unit", "clubhouse-hvac", f"AHU-{i}", f"club-ahu-{i}", f"gc.clubhouse.ahu-{i}.")
    eq("pool-plant", "clubhouse", "Swimming pool plant", "club-pool", "gc.clubhouse.pool.", Volume=600, Heated=True)
    for i in (1, 2):
        eq("lift", "clubhouse", f"Lift L-{i}", f"club-lift-{i}", f"gc.clubhouse.lift-{i}.", **{"Floors served": 3})
    eq("fire-alarm-panel", "clubhouse", "Fire alarm panel", "club-fire", "gc.clubhouse.fire-panel.")
    eq("pv-inverter", "clubhouse", "Roof PV 100 kWp", "club-pv", "gc.clubhouse.pv-club.", **{"Rated power": 100, "PV array": 100})
    eq("power-meter", "clubhouse", "Clubhouse main meter", "club-meter", "gc.clubhouse.meter.")
    eq("water-meter", "clubhouse", "Clubhouse water meter", "club-water", "gc.clubhouse.water-meter.", Size=50)
    for i in range(1, 5):
        eq("lighting-zone", "clubhouse", f"Lighting zone {i}", f"club-light-{i}", f"gc.clubhouse.lighting-zone-{i}.")
    for b, nm in (("mosque", "Mosque"), ("school", "School")):
        node(b, "area", nm, "gc")
        eq("power-meter", b, f"{nm} main meter", f"{b}-meter", f"gc.{b}.meter.")
        eq("water-meter", b, f"{nm} water meter", f"{b}-water", f"gc.{b}.water-meter.", Size=40)
        if b == "school":
            eq("pv-inverter", b, "Roof PV 60 kWp", "school-pv", "gc.school.pv-school.", **{"Rated power": 60, "PV array": 60})
        eq("building-hvac", b, f"{nm} HVAC", f"{b}-hvac", f"gc.{b}.", System="Split units")
    node("security", "area", "Gates and security", "gc")
    for g in ("gate-1", "gate-2"):
        eq("vehicle-gate", "security", "Main gate (gate 1)" if g == "gate-1" else "Service gate (gate 2)", g, f"gc.{g}.",
           **({"Lanes in": 2, "Lanes out": 2, "ANPR": True} if g == "gate-1" else {"Lanes in": 1, "Lanes out": 1, "ANPR": False}))
    node("perimeter", "unit", "Perimeter fence", "security")
    eq("intrusion-panel", "perimeter", "Intrusion panel", "perimeter-panel", "gc.perimeter.panel.")
    for i in range(1, C.PERIMETER_ZONES + 1):
        eq("intrusion-zone", "perimeter", f"Fence zone {i}", f"perimeter-zone-{i}", f"gc.perimeter.zone-{i}.", Detection="Fence sensor cable")
    if twin.with_cameras:
        node("cctv", "unit", "CCTV", "security")
        for cid, cname in C.CAMERAS:
            eq("cctv-camera", "cctv", cname, cid, f"gc.cctv.{cid}.", Type="Thermal" if "fence" in cid else "ANPR" if cid == "cam-gate-1" else "Fixed")
    node("lighting", "area", "Street lighting", "gc")
    eq("power-meter", "lighting", "Lighting main meter", "lighting-meter", "gc.lighting.meter.")
    for i in range(1, C.PILLARS + 1):
        eq("street-light-pillar", "lighting", f"Feeder pillar FP-{i:02d}", f"fp{i:02d}", f"gc.lighting.fp{i:02d}.", **{"Lamp type": "LED"})
    node("irrigation", "area", "Irrigation", "gc")
    eq("water-meter", "irrigation", "Irrigation main meter", "irr-main", "gc.irrigation.main-meter.", Size=100)
    for i in range(1, C.IRRIGATION_ZONES + 1):
        eq("irrigation-valve", "irrigation", f"Irrigation zone {i}", f"irr-zone-{i:02d}", f"gc.irrigation.zone-{i:02d}.")
    for i in range(1, C.SOIL_SENSORS + 1):
        eq("soil-moisture-sensor", "irrigation", f"Soil-moisture sensor {i}", f"soil-{i:02d}", f"gc.irrigation.soil-{i:02d}.", Zone=str((i - 1) % C.IRRIGATION_ZONES + 1))
    node("waste", "area", "Waste collection", "gc")
    for i in range(1, C.BINS + 1):
        eq("waste-bin", "waste", f"Waste bin {i}", f"bin-{i:02d}", f"gc.waste.bin-{i:02d}.", Volume=1100, Stream="General")
    node("ev", "area", "EV charging", "gc")
    eq("power-meter", "ev", "EV chargers meter", "ev-meter", "gc.ev.meter.")
    if twin.with_chargers:
        for did, _, _, kw in C.CHARGERS:
            eq("ev-charger", "ev", f"{'DC' if kw > 20 else 'AC'} charger {did.split('-')[-1]} ({kw:g} kW)", did, f"gc.ev.{did}.",
               **{"Rated power": kw, "Type": "DC" if kw > 20 else "AC", "Connectors": 1 if kw > 20 else 2})
    return H, E


def calculations(twin: "T.Twin") -> list[dict]:
    """The community's calculated tags (in dependency order). Neighbourhood totals first (50 villas each), then the
    community and the balances the operator watches: water loss, network loss, solar share, pump efficiency."""
    out = []
    def calc(tag, name, expr, unit=None, dt="float"):
        out.append({"tag_id": f"gc.{tag}", "name": name, "expression": expr, "unit": unit, "data_type": dt, "site": "gc"})
    for z in C.ZONES:
        vs = twin.community.zone(z)
        calc(f"zone-{z}.total.elec-kw", f"Neighbourhood {z.upper()} electricity demand", " + ".join(f"{{gc.zone-{z}.{v.id}.elec-kw}}" for v in vs), "kW")
        calc(f"zone-{z}.total.water-m3h", f"Neighbourhood {z.upper()} water use",
             "(" + " + ".join(f"{{gc.zone-{z}.{v.id}.water-lpm}}" for v in vs) + ") * 0.06", "m3/h")
        calc(f"zone-{z}.total.leaks", f"Neighbourhood {z.upper()} villas with a water leak", " + ".join(f"{{gc.zone-{z}.{v.id}.water-leak}}" for v in vs), None, "int")
    calc("community.villas-kw", "Villas electricity demand", " + ".join(f"{{gc.zone-{z}.total.elec-kw}}" for z in C.ZONES), "kW")
    calc("community.villas-water-m3h", "Villas water use", " + ".join(f"{{gc.zone-{z}.total.water-m3h}}" for z in C.ZONES), "m3/h")
    calc("community.leaking-villas", "Villas with a water leak", " + ".join(f"{{gc.zone-{z}.total.leaks}}" for z in C.ZONES), None, "int")
    calc("water.metered-m3h", "Metered water use",
         "{gc.community.villas-water-m3h} + {gc.clubhouse.water-meter.flow} + {gc.mosque.water-meter.flow} + {gc.school.water-meter.flow} + {gc.irrigation.main-meter.flow}", "m3/h")
    calc("water.loss-m3h", "Water loss (non-revenue water)", "{gc.ps1.outflow} - {gc.water.metered-m3h}", "m3/h")
    calc("water.loss-pct", "Water loss share", "{gc.water.loss-m3h} / {gc.ps1.outflow} * 100 if {gc.ps1.outflow} > 1 else 0", "%")
    calc("ps1.tank-volume", "Water stored in the tanks", "({gc.ps1.tank-1.level} + {gc.ps1.tank-2.level}) / 100 * 2500", "m3")
    calc("ps1.specific-energy", "Pumping energy per m³", "{gc.ps1.station-power} / {gc.ps1.outflow} if {gc.ps1.outflow} > 1 else 0", "kWh/m3")
    for i in range(1, C.PUMPS + 1):
        p = f"gc.ps1.p{i}"
        calc(f"ps1.p{i}.efficiency", f"Pump P-{i} wire-to-water efficiency",
             f"{{{p}.flow}} / 3600 * ({{{p}.discharge-pressure}} - {{{p}.suction-pressure}}) * 100000 / ({{{p}.power}} * 1000) * 100 if {{{p}.running}} and {{{p}.power}} > 0 else 0", "%")
    calc("power.network-loss-kw", "11 kV network and transformer losses", "{gc.mv.intake.p-total} - {gc.ss1.t1-meter.p-total} - {gc.ss2.t2-meter.p-total}", "kW")
    calc("power.solar-kw", "Solar generation", "({gc.clubhouse.pv-club.ac-power} + {gc.school.pv-school.ac-power}) / 1000", "kW")
    calc("power.solar-share", "Solar share of consumption", "{gc.power.solar-kw} / ({gc.mv.intake.p-total} + {gc.power.solar-kw}) * 100", "%")
    calc("power.villas-share", "Villas share of the intake", "{gc.community.villas-kw} / {gc.mv.intake.p-total} * 100 if {gc.mv.intake.p-total} > 1 else 0", "%")
    return out


def alarm_rules() -> list[dict]:
    """The community's alarm rules: most on template roles, so one rule covers every pump, tank, villa or bin."""
    R = []
    def rule(rid, name, target, cond, priority, message="", on=0, off=0):
        R.append({"rule_id": rid, "name": name, "target": target, "condition": cond, "priority": priority, "message": message, "on_delay_s": on, "off_delay_s": off})
    T = lambda tpl, role: {"template": tpl, "role": role}      # noqa: E731
    true = {"type": "equals", "value": True}
    rule("fire", "Fire alarm", T("fire-alarm-panel", "fire_alarm"), true, "critical", "FIRE ALARM: {asset}")
    rule("intruder", "Intrusion", T("intrusion-zone", "alarm"), true, "critical", "Intrusion at {asset}")
    rule("tank-very-low", "Tank level very low", T("water-tank", "level"), {"type": "low_low", "limit": 20, "deadband": 2}, "critical", "{asset}: level {value} % (below {limit} %)")
    rule("pump-trip", "Pump tripped", T("centrifugal-pump", "fault"), true, "high", "{asset} tripped")
    rule("tank-low", "Tank level low", T("water-tank", "level"), {"type": "low", "limit": 25, "deadband": 2}, "high", "{asset}: level {value} % (below {limit} %)")
    rule("gate-forced", "Gate forced open", T("vehicle-gate", "barrier"), {"type": "equals", "value": "forced"}, "high", "{asset}: barrier forced open")
    rule("fence-tamper", "Fence tamper", T("intrusion-zone", "tamper"), true, "high")
    rule("wet-well-high", "Wet well high level", T("wet-well", "high_level"), true, "high", "{asset}: high level, risk of overflow")
    rule("tx-winding-hot", "Transformer winding hot", T("power-transformer", "winding_temperature"), {"type": "high", "limit": 110, "deadband": 5}, "high", "{asset}: winding {value} °C")
    rule("bin-fire", "Bin temperature high (fire?)", T("waste-bin", "temperature"), {"type": "high", "limit": 60, "deadband": 5}, "high", "{asset}: {value} °C — possible fire")
    rule("mv-comm", "11 kV RTU communication lost", {"tag": "gc.mv.intake.p-total"}, {"type": "bad_quality"}, "high", on=30)
    rule("villa-leak", "Water leak", T("villa", "water_leak"), true, "medium", "{asset}: water running continuously (leak?)")
    rule("pump-bearing-hot", "Pump bearing hot", T("centrifugal-pump", "bearing_temperature"), {"type": "high", "limit": 80, "deadband": 3}, "medium", "{asset}: bearing {value} °C")
    rule("chiller-alarm", "Chiller alarm", T("water-chiller", "alarm"), true, "medium")
    rule("lift-fault", "Lift fault", T("lift", "fault"), true, "medium")
    rule("camera-offline", "Camera offline", T("cctv-camera", "online"), {"type": "equals", "value": False}, "medium", on=30)
    rule("water-loss-high", "Water loss high", {"tag": "gc.water.loss-pct"}, {"type": "high", "limit": 15, "deadband": 2}, "medium", "Water loss {value} % of the pumped water", on=300)
    rule("villa-power-off", "Villa without power", T("villa", "supply_on"), {"type": "equals", "value": False}, "low", "{asset}: no electricity", on=10)
    rule("bin-full", "Bin full", T("waste-bin", "fill_level"), {"type": "high", "limit": 90, "deadband": 10}, "low", "{asset}: {value} % full")
    rule("pool-chlorine-low", "Pool chlorine low", T("pool-plant", "free_chlorine"), {"type": "low", "limit": 1.0, "deadband": 0.1}, "low")
    arabic = {   # rule: (name, message) in Arabic, for the guards and technicians
        "fire": ("إنذار حريق", "إنذار حريق: {asset}"), "intruder": ("تسلل", "تسلل عند {asset}"),
        "tank-very-low": ("منسوب الخزان منخفض جدًا", "{asset}: المنسوب {value} % (أقل من {limit} %)"), "pump-trip": ("فصل المضخة", "فصل {asset}"),
        "tank-low": ("منسوب الخزان منخفض", "{asset}: المنسوب {value} % (أقل من {limit} %)"), "gate-forced": ("فتح البوابة بالقوة", "{asset}: فُتح الحاجز بالقوة"),
        "fence-tamper": ("عبث بالسور", "عبث بالسور: {asset}"), "wet-well-high": ("منسوب البئر الرطب مرتفع", "{asset}: منسوب مرتفع، خطر فيضان"),
        "tx-winding-hot": ("حرارة ملفات المحول مرتفعة", "{asset}: حرارة الملفات {value} °م"), "bin-fire": ("حرارة الحاوية مرتفعة (حريق؟)", "{asset}: {value} °م — حريق محتمل"),
        "mv-comm": ("انقطاع الاتصال بوحدة 11 ك.ف", "انقطاع الاتصال بوحدة 11 ك.ف"), "villa-leak": ("تسريب مياه", "{asset}: مياه مستمرة (تسريب؟)"),
        "pump-bearing-hot": ("حرارة كرسي المضخة مرتفعة", "{asset}: حرارة الكرسي {value} °م"), "chiller-alarm": ("إنذار المبرد", "إنذار المبرد: {asset}"),
        "lift-fault": ("عطل المصعد", "عطل المصعد: {asset}"), "camera-offline": ("الكاميرا غير متصلة", "الكاميرا غير متصلة: {asset}"),
        "water-loss-high": ("فاقد المياه مرتفع", "فاقد المياه {value} % من المياه المضخوخة"), "villa-power-off": ("فيلا بدون كهرباء", "{asset}: لا توجد كهرباء"),
        "bin-full": ("الحاوية ممتلئة", "{asset}: ممتلئة {value} %"), "pool-chlorine-low": ("الكلور في حمام السباحة منخفض", "حمام السباحة: الكلور {value} مجم/لتر"),
    }
    for r in R:
        r["name_ar"], r["message_ar"] = arabic[r["rule_id"]]
    return R


def notify_setup() -> dict:
    """Who is told (roadmap 2.2): guards in three 8-hour shifts, a security supervisor, maintenance technicians on a weekly
    rotation (handover Sunday 08:00), the facility manager and the general manager. Contact numbers are placeholders
    (+20 100 000 xxxx); the real site's go in its own configuration."""
    def person(pid, name, role, n, lang="ar", email=None, whatsapp=True):
        phone = f"+2010000{n:05d}"
        return {"person_id": pid, "name": name, "role": role, "phone": phone, "whatsapp": phone if whatsapp else None, "email": email, "language": lang}
    people = [person("g-omar", "Omar Hassan", "Gate guard", 1), person("g-ali", "Ali Mahmoud", "Gate guard", 2),
              person("g-yasser", "Yasser Said", "Gate guard", 3), person("g-hany", "Hany Adel", "Gate guard", 4),
              person("g-sameh", "Sameh Farouk", "Gate guard", 5), person("g-wael", "Wael Ibrahim", "Gate guard", 6),
              person("sec-sup", "Mostafa Kamal", "Security supervisor", 10),
              person("t-mahmoud", "Mahmoud Ezzat", "Maintenance technician", 21), person("t-ahmed", "Ahmed Sabry", "Maintenance technician", 22),
              person("t-karim", "Karim Lotfy", "Maintenance technician", 23),
              person("fm", "Nadia Samir", "Facility manager", 30, "en", "facility.manager@compound.example"),
              person("gm", "Hesham Tawfik", "General manager", 40, "en", "gm@compound.example", whatsapp=False)]
    every = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    rotas = [{"rota_id": "gate-guards", "name": "Gate guards", "mode": "weekly", "fallback": ["sec-sup"], "shifts": [
                {"name": "Morning", "days": every, "from": "06:00", "to": "14:00", "people": ["g-omar", "g-ali"]},
                {"name": "Evening", "days": every, "from": "14:00", "to": "22:00", "people": ["g-yasser", "g-hany"]},
                {"name": "Night", "days": every, "from": "22:00", "to": "06:00", "people": ["g-sameh", "g-wael"]}]},
             {"rota_id": "maintenance", "name": "Maintenance on call", "mode": "rotation", "members": ["t-mahmoud", "t-ahmed", "t-karim"],
              "start": "2026-12-06", "handover": "08:00", "length_days": 7, "fallback": ["fm"]}]
    guards = {"rota": "gate-guards"}
    maint = {"rota": "maintenance"}
    policies = [
        {"policy_id": "life-safety", "name": "Life safety and security", "match": {"rules": ["fire", "intruder", "gate-forced", "fence-tamper"]}, "repeat_min": 5,
         "steps": [{"after_min": 0, "targets": [guards, {"person": "sec-sup"}], "channels": ["whatsapp", "sms"]},
                   {"after_min": 2, "targets": [{"person": "fm"}], "channels": ["sms", "email"]},
                   {"after_min": 10, "targets": [{"person": "gm"}], "channels": ["sms"]}]},
        {"policy_id": "utilities-urgent", "name": "Water, power and waste: urgent",
         "match": {"rules": ["pump-trip", "tank-low", "tank-very-low", "wet-well-high", "tx-winding-hot", "mv-comm", "bin-fire"]},
         "steps": [{"after_min": 0, "targets": [maint], "channels": ["whatsapp", "sms"]},
                   {"after_min": 15, "targets": [{"person": "fm"}], "channels": ["sms", "email"]},
                   {"after_min": 30, "targets": [{"person": "gm"}], "channels": ["sms"]}]},
        {"policy_id": "resident-service", "name": "Resident service",
         "match": {"rules": ["villa-leak", "villa-power-off", "lift-fault", "chiller-alarm", "camera-offline", "water-loss-high", "pump-bearing-hot"]},
         "steps": [{"after_min": 0, "targets": [maint], "channels": ["whatsapp"]},
                   {"after_min": 60, "targets": [{"person": "fm"}], "channels": ["email"]}]},
        {"policy_id": "housekeeping", "name": "Housekeeping", "match": {"rules": ["bin-full", "pool-chlorine-low"]},
         "steps": [{"after_min": 0, "targets": [{"person": "fm"}], "channels": ["email"]}]},
    ]
    return {"people": people, "rotas": rotas, "policies": policies}


class Pilot:
    def __init__(self, db: str = "sqlite://:memory:", port: int | None = None, cameras: bool = True, chargers: bool = True,
                 admin_password: str = "Opcare@2026", tokens: dict | None = None, history_days: float = 0, calcs: bool = True, alarms: bool = True, screens: bool = True, host: str = "127.0.0.1"):
        """history_days: run the model through that many past days (hourly) before going live, so there is history."""
        self.db, self.port, self.host = db, port or free_port(), host
        self.history_days, self.with_calcs, self.with_alarms, self.with_screens = history_days, calcs, alarms, screens
        self.cameras, self.chargers = cameras, chargers
        self.twin = T.Twin(cameras=cameras, chargers=chargers)
        self.admin_password = admin_password
        self.tokens = tokens or {}

    async def __aenter__(self):
        return await self.start()

    async def __aexit__(self, *exc):
        await self.stop()

    async def start(self) -> "Pilot":
        import time

        import uvicorn
        from model import Model
        os.environ.setdefault("OPCARE_TIMEZONE", C.TZ)
        if self.history_days:
            from backfill import backfill
            self.store = Store(self.db)
            model = Model(now=time.time() - self.history_days * 86400)
            self.history = await backfill(self.store, model, until=time.time())
            self.twin = T.Twin(cameras=self.cameras, chargers=self.chargers, model=model)
        await self.twin.start()
        self.secrets = pathlib.Path(tempfile.mkdtemp(prefix="gc-secrets-"))
        (self.secrets / "gc-camera-password").write_text("gc-view")
        validator = SchemaValidator(find_schemas())
        self.bus = InMemoryBus()
        if not self.history_days:
            self.store = Store(self.db)
        self.platform = Platform(self.store, self.bus, validator, available_types=set(TYPES), secrets_dir=self.secrets)
        await self.platform.start()
        self.agent = LocalAgent(self.bus, load_connectors(TYPES), validator, secrets_dir=self.secrets)
        await self.agent.start()
        self.accounts = Accounts(self.store)
        await self.accounts.ensure_admin("admin", self.admin_password, "Facility manager")
        app = create_app(self.platform, self.tokens, accounts=self.accounts, login_hint={"username": "admin", "password": self.admin_password})
        self.server = uvicorn.Server(uvicorn.Config(app, host=self.host, port=self.port, log_level="error"))
        self._srv = asyncio.create_task(self.server.serve())
        while not self.server.started:
            await asyncio.sleep(0.05)
        self.base = f"http://127.0.0.1:{self.port}"
        existing = {s["source_id"] for s in await self.store.run(self.store.list_sources)}
        for cfg in self.twin.sources():
            await self.platform.save_source(cfg, "pilot-setup", create=cfg["source_id"] not in existing,
                                            source_id=cfg["source_id"] if cfg["source_id"] in existing else None)
        await asyncio.sleep(0.5)
        self.twin.start_chargers()
        await self.load_assets()
        if self.with_calcs:
            await self.load_calcs()
        if self.with_alarms:
            await self.load_alarms()
            await self.load_notify()
        if self.with_screens:
            await self.load_screens()
        return self

    async def load_assets(self) -> None:
        """The hierarchy, then every piece of equipment from its template by auto-binding (in groups); tags of a device
        its template does not name (e.g. breaker status) stay with it as extra roles."""
        svc = AssetService(self.store)
        hierarchy, equipment = asset_model(self.twin)
        await svc.import_({"assets": hierarchy, "mode": "replace"}, "pilot-setup")
        i = 0
        while i < len(equipment):                       # consecutive items with the same template and parent go in one call
            j = i
            while j < len(equipment) and (equipment[j]["template"], equipment[j]["parent"]) == (equipment[i]["template"], equipment[i]["parent"]):
                j += 1
            group = equipment[i:j]
            await svc.instantiate(group[0]["template"], {"parent_id": group[0]["parent"], "items": [
                {"name": e["name"], "asset_id": e["asset_id"], "prefix": e["prefix"], "attrs": e["attrs"]} for e in group]}, "pilot-setup")
            i = j
        tags = sorted(c["tag_id"] for cfg in self.twin.sources() for c in cfg["points"])
        bound = await self.store.run(self.store.asset_tags, None)
        on_assets = {b["tag_id"] for lst in bound.values() for b in lst}
        for e in sorted(equipment, key=lambda e: -len(e["prefix"])):     # the most specific asset takes a leftover tag
            extra = [{"role": t[len(e["prefix"]):].replace("-", "_").replace(".", "_"), "tag_id": t}
                     for t in tags if t.startswith(e["prefix"]) and t not in on_assets]
            if extra:
                mine = [{"role": b["role"], "tag_id": b["tag_id"]} for b in bound.get(e["asset_id"], [])]
                await svc.set_tags(e["asset_id"], mine + extra, "pilot-setup")
                on_assets |= {x["tag_id"] for x in extra}

    async def load_calcs(self) -> None:
        engine = self.platform.calcs
        for doc in calculations(self.twin):
            create = doc["tag_id"] not in engine.calcs
            clean, calc = await engine.clean(doc, create, None if create else doc["tag_id"])
            await self.platform.publish_derived(await engine.save(clean, calc, "pilot-setup"))

    async def load_alarms(self) -> None:
        from daq_platform.templates import TemplateService
        templates = TemplateService(self.store)
        engine = self.platform.alarms
        calc_tags = {c["tag_id"] for c in calculations(self.twin)} if not self.with_calcs else set()
        for doc in alarm_rules():
            if doc["target"].get("tag") in calc_tags:          # a pilot started without calculated tags: skip their rules
                continue
            await engine.store.run(engine.store.save_alarm_rule, await engine.clean(doc, None, templates), "pilot-setup")
        await engine.rebuild()
        await engine.reevaluate(sorted(engine.index))

    async def load_notify(self) -> None:
        n, cfg = self.platform.notify, notify_setup()
        for kind, key in (("person", "people"), ("rota", "rotas"), ("policy", "policies")):
            for doc in cfg[key]:
                await n.save_doc(kind, doc[f"{kind}_id"], doc, "pilot-setup")

    async def load_screens(self) -> None:
        """The compound's operator screens (screens.py), built from the asset bindings the platform has."""
        from daq_platform.screens import clean_screen
        from daq_platform.templates import TemplateService
        import screens as S
        rows = await self.store.run(self.store._q, "SELECT asset_id, role, tag_id FROM asset_tags")
        bind: dict = {}
        for a, r, t in rows:
            bind.setdefault(a, {})[r] = t
        roles = {tid: [r["role"] for r in t["roles"]] for tid, t in (await TemplateService(self.store).all()).items()}
        for doc in S.screens(bind):
            clean, _ = clean_screen(doc, doc["screen_id"], roles)
            await self.store.run(self.store.save_screen, clean, "pilot-setup")

    async def stop(self) -> None:
        self.server.should_exit = True
        await asyncio.gather(self._srv, return_exceptions=True)
        await self.agent.stop()
        await self.platform.stop()
        await self.twin.stop()
        self.store.close()
