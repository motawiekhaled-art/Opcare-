"""The business-complex sample: "Delta Properties", a fictional client with three complexes, used for sales demos and
the user tutorial (screenshots of every module on a business site, not a residential one).

    Delta Towers         two 18-floor office towers, central chiller plant, two generators, two car-park levels
    Delta Business Park  three 6-floor office buildings around a shared plant, one generator, one car-park level
    Delta Mall           a three-floor mall: 12 AHUs, 8 escalators, 6 lifts, 4 entrances with people counters,
                         30 tenant meters, four chillers, three car-park levels

Each complex is made the way a real site is: the Buildings pack (daq_platform.industry) applied from a few answers
(its towers, floors, chillers, lifts …) gives the asset tree, alarm rules, maintenance plans, screens, reports and the
energy indicator. This module adds what the field would supply: the sources (BMS on BACnet/IP, power and water on
Modbus TCP, lifts and car park on REST, the fire panel on MQTT), one tag per template role, named so the pack binds
it by itself (<site>.<area>.<equipment>.<role phrase>), and a model that gives every tag a believable value at any
moment: office hours (Sunday to Thursday) and mall hours, the outdoor temperature over the day, the chiller plant
staging with the load, meters that count up, and a few faults so alarms have something to say.

Nothing here talks to a device; it is a model. The pilot (park_pilot.py) writes its history and feeds it live.
"""
from __future__ import annotations

import json
import math
import pathlib
import random
import re
import sys
import zlib
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
for _p in (HERE, HERE.parent / "common", ROOT / "platform", ROOT / "edge", ROOT / "connectors" / "sdk-python"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from daq_platform.industry import IndustryPacks  # noqa: E402

TZ = "Africa/Cairo"
CLIENT = "Delta Properties (sample client)"
CLIENT_AR = "دلتا للعقارات (عميل نموذجي)"
PACKS = pathlib.Path(ROOT / "platform" / "daq_platform" / "packs")

SITES = [
    {"kind": "tower", "site_id": "dlt", "name": "Delta Towers", "name_ar": "أبراج دلتا", "location": "New Cairo (fictional)",
     "answers": {"towers": 2, "floors": 18, "floor_area_m2": 52000, "lifts": 6, "ahus": 4, "tenant_meters": 10, "chillers": 3,
                 "cooling_towers": 3, "chw_pumps": 4, "transformers": 2, "generators": 2, "booster_pumps": 2, "water_tanks": 2,
                 "car_park_levels": 2}},
    {"kind": "tower", "site_id": "dbp", "name": "Delta Business Park", "name_ar": "مجمع دلتا للأعمال", "location": "Sheikh Zayed (fictional)",
     "answers": {"towers": 3, "floors": 6, "floor_area_m2": 36000, "lifts": 3, "ahus": 3, "tenant_meters": 6, "chillers": 2,
                 "cooling_towers": 2, "chw_pumps": 3, "transformers": 2, "generators": 1, "booster_pumps": 2, "water_tanks": 2,
                 "car_park_levels": 1}},
    {"kind": "mall", "site_id": "dml", "name": "Delta Mall", "name_ar": "دلتا مول", "location": "6th of October (fictional)",
     "answers": {"floors": 3, "floor_area_m2": 48000, "ahus": 12, "escalators": 8, "lifts": 6, "entrances": 4, "tenant_meters": 30,
                 "chillers": 4, "cooling_towers": 4, "chw_pumps": 4, "transformers": 3, "generators": 2, "water_tanks": 2,
                 "car_park_levels": 3}},
]

# the roles given a tag for each template (all of a template's required roles, and the useful others)
ROLES = {
    "water-chiller": ["running", "alarm", "chw_supply_temperature", "chw_return_temperature", "cw_supply_temperature", "cw_return_temperature",
                      "setpoint", "load", "power", "chw_flow", "energy"],
    "cooling-tower": ["fan_running", "fault", "fan_speed", "cw_supply_temperature", "cw_return_temperature", "basin_level", "basin_level_low", "run_hours"],
    "centrifugal-pump": ["running", "fault", "flow", "discharge_pressure", "suction_pressure", "motor_current", "power", "bearing_temperature",
                         "vibration", "run_hours", "energy"],
    "power-meter": ["active_power", "reactive_power", "power_factor", "frequency", "voltage_l1_l2", "current_l1", "energy_import"],
    "power-transformer": ["oil_temperature", "winding_temperature", "load", "load_current", "tap_position", "buchholz_alarm", "cooling_fans"],
    "diesel-generator": ["running", "fault", "fuel_level", "battery_voltage", "active_power", "coolant_temperature", "oil_pressure", "on_load",
                         "not_in_auto", "run_hours"],
    "transfer-switch": ["mains_available", "on_generator", "fault"],
    "water-tank": ["level", "low_level", "high_level"],
    "water-meter": ["flow", "total_volume", "pressure"],
    "fire-pump-set": ["main_running", "standby_running", "jockey_running", "fault", "header_pressure", "diesel_fuel_level"],
    "fire-alarm-panel": ["fire_alarm", "fault", "zones_in_alarm", "silenced"],
    "car-park-level": ["occupied_spaces", "free_spaces", "co", "no2", "fans_running"],
    "lift": ["in_service", "fault", "floor", "door_open", "trips"],
    "air-handling-unit": ["fan_running", "supply_air_temperature", "return_air_temperature", "co2", "filter_dirty"],
    "escalator": ["running", "fault", "emergency_stop", "run_hours"],
    "people-counter": ["entries_today", "exits_today", "inside", "online"],
    "weather-station": ["outdoor_temperature", "humidity"],
}
INT_ROLES = {"zones_in_alarm", "occupied_spaces", "free_spaces", "floor", "trips", "entries_today", "exits_today", "inside", "tap_position"}

# where each template's signals come from: (source key, source name, type)
SOURCE_OF = {
    "water-chiller": "bms", "cooling-tower": "bms", "air-handling-unit": "bms",
    "power-meter": "power", "power-transformer": "power", "diesel-generator": "power", "transfer-switch": "power",
    "water-tank": "water", "water-meter": "water", "fire-pump-set": "water",
    "lift": "lifts", "escalator": "lifts",
    "car-park-level": "parking", "people-counter": "parking",
    "fire-alarm-panel": "fire", "weather-station": "bms",
}
SOURCES = {
    "bms": ("Building management system (BACnet/IP)", "bacnet"),
    "power": ("Power monitoring: meters, transformers, generators (Modbus TCP)", "modbus"),
    "water": ("Water and fire-pump PLC (Modbus TCP)", "modbus"),
    "lifts": ("Lift and escalator monitoring (REST API)", "rest"),
    "parking": ("Car park guidance and people counting (REST API)", "rest"),
    "fire": ("Fire alarm panel gateway (MQTT)", "mqtt"),
}

# faults that are there now, so the alarm list, the portfolio and the reports have something to show
FAULTS = {
    "dlt-gen-2": {"fuel_level": 21.0},                       # Generator fuel low (high)
    "dlt-t2-lift-3": {"fault": True, "in_service": False},   # Lift fault (medium)
    "dlt-t1-ahu-2": {"filter_dirty": True},                  # AHU filter dirty (low)
    "dbp-tank-2": {"level": 22.0},                      # Water tank low (high)
    "dbp-park-b1": {"co": 58.0},                              # Car park CO high (high)
    "dbp-chwp-2": {"fault": True, "running": False},          # Pump tripped (high)
    "dml-f2-esc-2": {"fault": True, "running": False},        # Escalator fault (medium)
    "dml-entrance-3": {"online": False},                      # People counter offline (low)
    "dml-tx-2": {"winding_temperature": 114.0},               # Transformer winding hot (high)
    "dml-f2-ahu-3": {"filter_dirty": True},
}
LOW_COP = {"dml-chiller-3": 3.9}         # a chiller running poorly since 4 days ago (seen in energy and insights, no alarm)
# incidents that began some days ago, so insights and failure risk have something to find against the history before
WEAR = {"dlt-chwp-1": 12}                # a chilled-water pump's bearing wearing over the last 12 days (vibration rising)
LEAK = {"dbp-water-meter": 3}            # water running for the last 3 days (a leak in the business park)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


_TPL: dict[str, dict] = {}


def template(tid: str) -> dict:
    if tid not in _TPL:
        _TPL[tid] = json.loads((PACKS / f"{tid}.json").read_text(encoding="utf-8"))
    return _TPL[tid]


def role_suffix(tid: str, role: str) -> str:
    """The tag's last part for a role: its first matching phrase, so the pack's auto-binding finds it."""
    r = next(x for x in template(tid)["roles"] if x["role"] == role)
    return slug((r.get("match") or [r["label"]])[0])


def role_info(tid: str, role: str) -> dict:
    return next(x for x in template(tid)["roles"] if x["role"] == role)


@dataclass
class Tag:
    tag_id: str
    asset_id: str
    template: str
    role: str
    data_type: str
    unit: str | None
    source_key: str
    address: dict = field(default_factory=dict)


@dataclass
class Equip:
    asset_id: str
    template: str
    name: str
    prefix: str
    site: str
    index: int                     # 1-based within its template and site
    count: int                     # how many of its template the site has
    area: str


class Park:
    """The three complexes: plans, sources, tags, and the model that gives their values."""

    def __init__(self, seed: int = 11, now: float | None = None):
        import time as _time
        self.now = now or _time.time()           # the incidents (LOW_COP, WEAR, LEAK) are dated back from here
        self.tz = ZoneInfo(TZ)
        self.rng = random.Random(seed)
        packs = IndustryPacks.__new__(IndustryPacks)          # plan() needs no store: it only builds the documents
        self.plans: dict[str, dict] = {}
        self.equip: list[Equip] = []
        self.tags: list[Tag] = []
        self.sources: dict[str, dict] = {}
        for s in SITES:
            meter = f"{s['site_id']}.power.main-meter.{role_suffix('power-meter', 'energy_import')}"
            body = {"site_id": s["site_id"], "name": s["name"], "name_ar": s["name_ar"], "answers": s["answers"], "main_meter_tag": meter}
            pl = packs.plan(s["kind"], body)
            self.plans[s["site_id"]] = {"kind": s["kind"], "body": body, "plan": pl}
            counts: dict[str, int] = {}
            for e in pl["equipment"]:
                counts[e["template"]] = counts.get(e["template"], 0) + 1
            seen: dict[str, int] = {}
            for e in pl["equipment"]:
                seen[e["template"]] = seen.get(e["template"], 0) + 1
                self.equip.append(Equip(e["asset_id"], e["template"], e["name"], e["prefix"], s["site_id"], seen[e["template"]],
                                        counts[e["template"]], e["parent"]))
        for s in SITES:                                          # a weather station on each complex's roof (not in the pack)
            self.equip.append(Equip(f"{s['site_id']}-weather", "weather-station", "Weather station", f"{s['site_id']}.weather.", s["site_id"], 1, 1,
                                    s["site_id"]))
        self.by_asset = {e.asset_id: e for e in self.equip}
        self._make_tags()
        self.state: dict[str, float] = {}            # counters: energy, run hours, trips, volumes
        self.values: dict[str, object] = {}
        self.t: float | None = None

    # ------------------------------------------------------------ sources and tags
    def _make_tags(self) -> None:
        addr_next: dict[tuple, int] = {}
        for e in self.equip:
            if e.template not in ROLES:
                continue
            skey = ("water" if ".water." in e.prefix else "bms") if e.template == "centrifugal-pump" else SOURCE_OF[e.template]
            sid = f"{e.site}-{skey}"
            if sid not in self.sources:
                name, typ = SOURCES[skey]
                self.sources[sid] = {"site": e.site, "source_id": sid, "name": name, "type": typ, "enabled": True,
                                     "connection": self._connection(typ, e.site, skey), "acquisition": self._acquisition(typ, skey), "points": []}
            src = self.sources[sid]
            for role in ROLES[e.template]:
                info = role_info(e.template, role)
                dt = "bool" if info["data_type"] == "bool" else ("int" if role in INT_ROLES else "string" if info["data_type"] == "string" else "float")
                unit = (info.get("units") or [None])[0]
                tid = f"{e.prefix}{role_suffix(e.template, role)}"
                addr = self._address(src, e, role, dt, addr_next)
                self.tags.append(Tag(tid, e.asset_id, e.template, role, dt, unit, skey, addr))
                p = {"tag_id": tid, "address": addr, "data_type": dt}
                if unit:
                    p["unit"] = unit
                src["points"].append(p)
        self.tag_by_id = {t.tag_id: t for t in self.tags}
        self.tags_of: dict[str, list[Tag]] = {}
        for t in self.tags:
            self.tags_of.setdefault(t.asset_id, []).append(t)

    @staticmethod
    def _connection(typ: str, site: str, skey: str) -> dict:
        if typ == "bacnet":
            return {"devices": [{"id": "plant", "host": "10.20.1.10", "device_instance": 1001, "name": "Central plant controller"},
                                {"id": "ahus", "host": "10.20.1.11", "device_instance": 1002, "name": "Air-side controllers"}]}
        if typ == "modbus":
            return {"transport": "tcp", "host": "10.20.2.10" if skey == "power" else "10.20.3.10", "port": 502, "devices": []}
        if typ == "rest":
            return {"base_url": f"https://{skey}.{site}.local", "auth": "none", "timeout_ms": 5000}
        return {"broker_url": "mqtts://10.20.4.10:8883", "protocol_version": "5", "keepalive_s": 30,
                "subscriptions": [{"topic_filter": f"{site}/fire/#", "qos": 1}]}

    @staticmethod
    def _acquisition(typ: str, skey: str) -> dict:
        base = {"batch_max_ms": 500, "integrity_s": 900, "request_timeout_ms": 3000}
        if typ == "rest":
            return {**base, "default_scan_ms": 5000, "requests": [{"id": skey, "path": f"/api/v1/{skey}", "scan_ms": 5000}]}
        if typ == "bacnet":
            return {**base, "default_scan_ms": 5000, "cov": False}
        return {**base, "default_scan_ms": 2000}

    def _address(self, src: dict, e: Equip, role: str, dt: str, nxt: dict) -> dict:
        typ = src["type"]
        if typ == "bacnet":
            dev = "plant" if e.template in ("water-chiller", "cooling-tower", "centrifugal-pump") else "ahus"
            ot = "binary-input" if dt == "bool" else "analog-input"
            k = (src["source_id"], dev, ot)
            nxt[k] = nxt.get(k, 0) + 1
            return {"device": dev, "object_type": ot, "instance": nxt[k]}
        if typ == "modbus":
            dev = slug(e.asset_id.split("-", 1)[1])
            if not any(d["id"] == dev for d in src["connection"]["devices"]):
                src["connection"]["devices"].append({"id": dev, "unit_id": len(src["connection"]["devices"]) + 1})
            if dt == "bool":
                k = (src["source_id"], dev, "coil")
                nxt[k] = nxt.get(k, -1) + 1
                return {"device": dev, "table": "coil", "address": nxt[k], "encoding": "bool"}
            k = (src["source_id"], dev, "hr")
            nxt[k] = nxt.get(k, -2) + 2
            return {"device": dev, "table": "holding_register", "address": nxt[k], "encoding": "float32"}
        if typ == "rest":
            key = e.asset_id.split("-", 1)[1]
            req = src["acquisition"]["requests"][0]["id"]
            return {"request": req, "pointer": f"/items/[id={key}]/{role}", "time_pointer": "/ts"}
        return {"topic": f"{e.site}/fire/{e.asset_id.split('-', 1)[1]}", "format": "json", "value_pointer": f"/{role}"}

    def source_list(self) -> list[dict]:
        return list(self.sources.values())

    # ------------------------------------------------------------ the model
    def local(self, t: float) -> datetime:
        return datetime.fromtimestamp(t, self.tz)

    def occupancy(self, site_kind: str, t: float) -> float:
        """0..1: how busy the building is. Offices Sunday to Thursday 08:00-18:00; malls every day 10:00-23:00."""
        d = self.local(t)
        h = d.hour + d.minute / 60
        wd = d.weekday()                       # Monday 0 … Sunday 6; Egypt's weekend is Friday (4) and Saturday (5)
        if site_kind == "mall":
            busy = 1.15 if wd in (3, 4) else 1.0             # Thursday and Friday evenings are the busiest
            if 10 <= h < 23:
                return min(1.0, busy * (0.35 + 0.55 * math.exp(-((h - 19.5) / 3.2) ** 2) + 0.2 * math.exp(-((h - 14) / 2.5) ** 2)))
            return 0.03
        if wd in (4, 5):
            return 0.06
        if 8 <= h < 18:
            return 0.55 + 0.4 * math.exp(-((h - 12.5) / 3.0) ** 2)
        if 7 <= h < 8 or 18 <= h < 20:
            return 0.25
        return 0.05

    def outdoor(self, t: float) -> float:
        d = self.local(t)
        h = d.hour + d.minute / 60
        season = 21.0 + 8.0 * math.cos((d.timetuple().tm_yday - 200) / 365 * 2 * math.pi)     # warmest late July
        return season + 5.5 * math.sin((h - 9) / 24 * 2 * math.pi)

    def _wob(self, key: str, t: float, period: float = 900.0) -> float:
        h = (zlib.crc32(key.encode()) % 1000) / 1000 * 2 * math.pi
        return 0.6 * math.sin(t / period * 2 * math.pi + h) + 0.4 * math.sin(t / (period * 3.7) * 2 * math.pi + 2 * h)

    def step(self, t: float) -> dict:
        """Values of every tag at time t (counters move forward from the previous step)."""
        dt_h = 0.0 if self.t is None else max(0.0, (t - self.t) / 3600)
        self.t = t
        v: dict[str, object] = {}
        T = self.outdoor(t)
        for s in SITES:
            sid, kind = s["site_id"], s["kind"]
            occ = self.occupancy(kind, t)
            area = s["answers"]["floor_area_m2"]
            eqs = [e for e in self.equip if e.site == sid]
            load = max(0.12, min(1.0, 0.12 + 0.62 * occ + 0.035 * (T - 18)))          # cooling load, 0..1
            plant_kw = 0.0
            chillers = [e for e in eqs if e.template == "water-chiller"]
            n_on = max(1, min(len(chillers), math.ceil(load * len(chillers) / 0.85))) if chillers else 0
            for e in eqs:
                vals = self._equipment(e, t, occ, load, T, n_on, area, dt_h)
                if e.template in ("water-chiller", "centrifugal-pump", "cooling-tower"):
                    plant_kw += float(vals.get("power", 0) or 0) + (11.0 if vals.get("fan_running") else 0.0)
                vals.update(FAULTS.get(e.asset_id, {}))
                for role, val in vals.items():
                    tid = f"{e.prefix}{role_suffix(e.template, role)}"
                    if tid in self.tag_by_id:
                        v[tid] = val
            # the main meter: lighting, small power, lifts and the plant
            base_kw = area * (0.006 + 0.026 * occ) + plant_kw
            self._meter(sid, "main-meter", base_kw, t, dt_h, v)
            tx = [e for e in eqs if e.template == "power-transformer"]
            for e in tx:
                share = base_kw / max(1, len(tx))
                ld = 100 * share / 1600
                oil = 30 + 0.35 * ld + 0.25 * (T - 20) + self._wob(e.asset_id, t)
                vals = {"oil_temperature": round(oil, 1), "winding_temperature": round(oil + 9 + 0.12 * ld, 1), "load": round(ld, 1),
                        "load_current": round(share * 1000 / (1.732 * 400 * 0.95), 0), "tap_position": 3, "buchholz_alarm": False,
                        "cooling_fans": oil > 62}
                vals.update(FAULTS.get(e.asset_id, {}))
                for role, val in vals.items():
                    v[f"{e.prefix}{role_suffix(e.template, role)}"] = val
        self.values = v
        return v

    def _meter(self, site: str, key: str, kw: float, t: float, dt_h: float, v: dict) -> None:
        e = self.by_asset.get(f"{site}-{key}")
        if not e:
            return
        self._power_meter(e, kw, t, dt_h, v)

    def _power_meter(self, e: Equip, kw: float, t: float, dt_h: float, v: dict) -> None:
        kw = max(0.0, kw * (1 + 0.03 * self._wob(e.asset_id, t, 300)))
        pf = 0.93 + 0.03 * self._wob(e.asset_id + "pf", t, 1800)
        ek = f"{e.asset_id}.kwh"
        self.state[ek] = self.state.get(ek, 1000.0 * (40 + e.index * 7)) + kw * dt_h
        vals = {"active_power": round(kw, 1), "reactive_power": round(kw * math.tan(math.acos(pf)), 1), "power_factor": round(pf, 3),
                "frequency": round(50 + 0.03 * self._wob("hz", t, 120), 2), "voltage_l1_l2": round(400 + 4 * self._wob(e.site + "v", t, 600), 1),
                "current_l1": round(kw * 1000 / (1.732 * 400 * pf), 1), "energy_import": round(self.state[ek], 1)}
        for role, val in vals.items():
            v[f"{e.prefix}{role_suffix(e.template, role)}"] = val

    def _counter(self, key: str, start: float, add: float) -> float:
        self.state[key] = self.state.get(key, start) + add
        return self.state[key]

    def _equipment(self, e: Equip, t: float, occ: float, load: float, T: float, n_on: int, area: int, dt_h: float) -> dict:
        tp, i, w = e.template, e.index, self._wob(e.asset_id, t)
        d = self.local(t)
        h = d.hour + d.minute / 60
        kind = next(s["kind"] for s in SITES if s["site_id"] == e.site)
        if tp == "water-chiller":
            on = i <= n_on
            cap = 1400.0                                   # kW of cooling
            ld = (load * 0.85 * 100 * (1 + 0.05 * w)) if on else 0.0
            cop = LOW_COP[e.asset_id] if e.asset_id in LOW_COP and t > self.now - 4 * 86400 else 5.6 - 0.02 * abs(w)
            kw = cap * ld / 100 / cop if on else 0.0
            sup = 6.7 + 0.2 * w if on else 13 + 0.5 * w
            return {"running": on, "alarm": False, "chw_supply_temperature": round(sup, 2),
                    "chw_return_temperature": round(sup + (5.2 * ld / 85 if on else 0.4), 2), "cw_supply_temperature": round(27 + 0.3 * (T - 18) + 0.3 * w, 1),
                    "cw_return_temperature": round(27 + 0.3 * (T - 18) + (5 * ld / 85 if on else 0.3), 1), "setpoint": 6.7, "load": round(ld, 1),
                    "power": round(kw, 1), "chw_flow": round(210 * (ld / 85) if on else 0, 1),
                    "energy": round(self._counter(f"{e.asset_id}.kwh", 250000.0 * i, kw * dt_h), 1)}
        if tp == "cooling-tower":
            on = i <= n_on
            return {"fan_running": on, "fault": False, "fan_speed": round(45 + 40 * load + 3 * w, 1) if on else 0.0,
                    "cw_supply_temperature": round(27 + 0.3 * (T - 18) + 0.3 * w, 1), "cw_return_temperature": round(32 + 0.3 * (T - 18) + 0.4 * w, 1),
                    "basin_level": round(76 + 3 * w, 1), "basin_level_low": False,
                    "run_hours": round(self._counter(f"{e.asset_id}.h", 9000.0 + 700 * i, dt_h if on else 0), 1)}
        if tp == "centrifugal-pump":
            booster = ".water.booster" in e.prefix
            if booster:
                on = (i == 1) == (d.day % 2 == 0) or occ > 0.8          # duty/standby, swapped daily
                flow = (8 + 30 * occ) if on else 0.0
                dp, sp = 6.2 + 0.2 * w, 0.4
            else:
                on = i <= n_on + (1 if n_on < e.count else 0) - 1 or i == 1
                flow = (190 * load + 6 * w) if on else 0.0
                dp, sp = 4.1 + 0.15 * w, 1.8
            kw = (0.45 * flow / 10 + 3) if on else 0.0
            vib, warm = 2.1 + 0.4 * abs(w), 0.0
            if e.asset_id in WEAR and t > self.now - WEAR[e.asset_id] * 86400:      # wearing: +0.35 mm/s and +1.5 °C a day
                days_worn = (t - (self.now - WEAR[e.asset_id] * 86400)) / 86400
                vib += 0.35 * days_worn
                warm = 1.5 * days_worn
            return {"running": on, "fault": False, "flow": round(flow, 1), "discharge_pressure": round(dp if on else sp, 2),
                    "suction_pressure": round(sp, 2), "motor_current": round(kw * 1.65, 1), "power": round(kw, 1),
                    "bearing_temperature": round((48 + 6 * load + w + warm) if on else 28 + 0.3 * (T - 20), 1), "vibration": round(vib if on else 0.2, 2),
                    "run_hours": round(self._counter(f"{e.asset_id}.h", 14000.0 + 900 * i, dt_h if on else 0), 1),
                    "energy": round(self._counter(f"{e.asset_id}.kwh", 90000.0 * i, kw * dt_h), 1)}
        if tp == "power-meter" and ".tenant-" in e.prefix:
            size = 0.6 + (i * 37 % 11) / 10                      # tenants of different sizes
            kw = size * (6 + 95 * occ) if kind != "mall" else size * (3 + 42 * occ)
            v: dict = {}
            self._power_meter(e, kw, t, dt_h, v)
            return {tg.role: v[tg.tag_id] for tg in self.tags_of[e.asset_id]}
        if tp == "power-meter":
            return {}                                            # the main meter is set from the site's total (step)
        if tp == "diesel-generator":
            test = d.weekday() == 3 and 10 <= h < 10.5 and (d.day + i) % 2 == 0     # fortnightly test run on Thursday morning
            kw = 320.0 if test else 0.0
            return {"running": test, "fault": False, "fuel_level": round(86 - 9 * i - (0.5 if test else 0), 1),
                    "battery_voltage": round(27.1 + 0.1 * w if not test else 28.2, 2), "active_power": kw,
                    "coolant_temperature": round(82 + w if test else 41 + w, 1), "oil_pressure": 4.3 if test else 0.0, "on_load": False,
                    "not_in_auto": False, "run_hours": round(self._counter(f"{e.asset_id}.h", 412.0 + 37 * i, dt_h if test else 0), 1)}
        if tp == "transfer-switch":
            return {"mains_available": True, "on_generator": False, "fault": False}
        if tp == "water-tank":
            return {"level": round(70 + 15 * math.sin((h - 6) / 24 * 2 * math.pi + i) + 2 * w, 1), "low_level": False, "high_level": False}
        if tp == "water-meter":
            flow = 2 + 28 * occ + 1.5 * w
            if e.asset_id in LEAK and t > self.now - LEAK[e.asset_id] * 86400:
                flow += 7.0 + (3.0 if h < 5 else 0.0)                               # water running day and night (clearest at night)
            return {"flow": round(flow, 2), "total_volume": round(self._counter(f"{e.asset_id}.m3", 182000.0, flow * dt_h), 2),
                    "pressure": round(3.3 + 0.1 * w, 2)}
        if tp == "fire-pump-set":
            return {"main_running": False, "standby_running": False, "jockey_running": (int(t // 1800) % 9) == 0, "fault": False,
                    "header_pressure": round(9.6 + 0.1 * w, 2), "diesel_fuel_level": 94.0}
        if tp == "fire-alarm-panel":
            return {"fire_alarm": False, "fault": False, "zones_in_alarm": 0, "silenced": False}
        if tp == "car-park-level":
            cap = 240 if kind != "mall" else 320
            used = int(cap * min(0.97, 0.06 + 0.9 * occ) * (1 + 0.04 * w))
            co = 6 + 22 * occ + 3 * w
            return {"occupied_spaces": used, "free_spaces": max(0, cap - used), "co": round(co, 1), "no2": round(0.04 + 0.25 * occ, 3),
                    "fans_running": co > 20}
        if tp == "lift":
            floors = 18 if e.site == "dlt" else 6 if e.site == "dbp" else 3
            moving = occ > 0.1
            trips_per_h = 60 * occ
            return {"in_service": True, "fault": False, "floor": int(abs(math.sin(t / 37 + i)) * floors) if moving else 0,
                    "door_open": moving and int(t / 11 + i) % 4 == 0,
                    "trips": int(self._counter(f"{e.asset_id}.trips", 120000.0 + 9000 * i, trips_per_h * dt_h))}
        if tp == "air-handling-unit":
            on = (kind == "mall" and 9 <= h < 24) or (kind != "mall" and occ > 0.2)
            return {"fan_running": on, "supply_air_temperature": round((13.8 + 0.5 * w) if on else T + 1, 1),
                    "return_air_temperature": round((23.4 + 1.2 * occ + 0.3 * w) if on else T + 2, 1),
                    "co2": round(430 + 520 * occ + 25 * w, 0), "filter_dirty": False}
        if tp == "escalator":
            on = 9.5 <= h < 23.5
            return {"running": on, "fault": False, "emergency_stop": False,
                    "run_hours": round(self._counter(f"{e.asset_id}.h", 21000.0 + 800 * i, dt_h if on else 0), 1)}
        if tp == "weather-station":
            return {"outdoor_temperature": round(T + 0.4 * w, 1), "humidity": round(48 - 1.5 * (T - 20) + 4 * w, 0)}
        if tp == "people-counter":
            day = d.strftime("%Y-%m-%d")
            if self.state.get(f"{e.asset_id}.day") != d.toordinal():
                self.state[f"{e.asset_id}.day"] = d.toordinal()
                self.state[f"{e.asset_id}.in"] = 0.0
                self.state[f"{e.asset_id}.out"] = 0.0
            rate = 900 * occ * (1.3 if i == 1 else 1.0)           # people an hour through this entrance
            ins = self._counter(f"{e.asset_id}.in", 0.0, rate * dt_h)
            outs = self._counter(f"{e.asset_id}.out", 0.0, rate * dt_h * (0.85 if h < 21 else 1.25))
            outs = min(outs, ins)
            self.state[f"{e.asset_id}.out"] = outs
            return {"entries_today": int(ins), "exits_today": int(outs), "inside": int(ins - outs), "online": True}
        return {}
