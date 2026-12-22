"""The physics of Opcare Gardens: one model drives every simulated device, so the numbers agree with each other the way
they do on a real site.

    water   utility inlet -> two ground tanks -> booster pumps -> network -> villas, clubhouse, mosque, school,
            irrigation and network losses;  80 % of domestic use returns to the sewage lift station
    power   11 kV intake = T1 + T2 (+ 1.5 % losses);  T1 = zones A-C + pump station + sewage + pillars 1-6;
            T2 = zones D-F + clubhouse - clubhouse solar + mosque + school - school solar + pillars 7-12 + EV chargers
    time    Cairo local time drives sunrise and sunset, outdoor temperature, prayer times, school days, daily routines

step(now) advances the registers (energy, volumes, run hours) and fills `self.v`. Values are smooth and repeatable:
the "noise" is a fixed function of the device and the time, not a random draw, so tests can rely on them.
Incidents (pump trip, fire alarm, leak, power cut, intruder …) are switched on and off with incident() / clear().
"""
from __future__ import annotations

import math
import time
import zlib
from datetime import datetime
from zoneinfo import ZoneInfo

import community as C

TZ = ZoneInfo(C.TZ)
RHO_G = 1000 * 9.81
WATER_DUTY = 0.35                                              # share of 90-second slots in which a household draws water
PRAYERS = [(5, 15), (11, 55), (14, 40), (17, 0), (18, 25)]     # Cairo, winter (good enough for loads)


def wobble(key: str, t: float, period: float = 600.0, amp: float = 1.0) -> float:
    """Smooth, repeatable variation in [-amp, amp] for a device and a time."""
    h = zlib.crc32(key.encode())
    p1, p2 = (h & 0xFFFF) / 0xFFFF * 6.283, (h >> 16) / 0xFFFF * 6.283
    return amp * (0.6 * math.sin(t / period * 6.283 + p1) + 0.4 * math.sin(t / (period * 0.37) * 6.283 + p2))


def bump(h: float, centre: float, width: float) -> float:
    """A daily bell around `centre` hours (wraps at midnight)."""
    d = min(abs(h - centre), 24 - abs(h - centre))
    return math.exp(-(d / width) ** 2)


class Model:
    def __init__(self, community: C.Community | None = None, now: float | None = None):
        self.c = community or C.build()
        self.t = now or time.time()
        self.incidents: dict[str, dict] = {}
        # energy conservation measures (step 3.2): name -> the time (epoch s) they take effect
        #   lighting-led   street lighting retrofitted to LED: 38 % less power
        #   pump-pressure  the pump station's pressure set-point lowered: 41 m of head instead of 45
        self.ecm: dict[str, float] = {}
        # wear (step 4.1): pump index -> (since, mm/s per day): the bearing's vibration (and temperature) grow while it runs
        self.wear: dict[int, tuple[float, float]] = {}
        # degradation (step 6.2): equipment -> 0 (as new) .. 1 (about to fail), and the equipment that has failed and is
        # out until repaired. Keys: pump-0..2 (bearing), sewage-0..1 (impeller clogging), chiller-0..1 (condenser
        # fouling), ahu-0..3 (fan belt), tx-t1 / tx-t2 (transformer cooling), lift-0..1 (door operator),
        # barrier-gate-1 / barrier-gate-2 (barrier motor). Set by a fault plan (pilots/gated-community/wear.py).
        self.deg: dict[str, float] = {}
        self.failed: set[str] = set()
        # control (step 5.1): pillar index -> on / off set from the street-lighting gateway (a Modbus write to its coil)
        self.light_override: dict[int, bool] = {}
        rnd = lambda key, lo, hi: lo + (zlib.crc32(key.encode()) % 10000) / 10000 * (hi - lo)   # noqa: E731
        self.reg = {}                                        # registers that grow: energy, volume, hours
        for vl in self.c.villas:
            self.reg[f"{vl.id}.kwh"] = rnd(vl.id + "k", 4000, 30000)
            self.reg[f"{vl.id}.m3"] = rnd(vl.id + "w", 200, 1500)
            self.reg[f"{vl.id}.gas"] = rnd(vl.id + "g", 100, 900)
            self.reg[f"{vl.id}.flow_s"] = 0.0                  # how long water has flowed without a pause
        for k, v in (("club.water", 48_210.0), ("mosque.water", 9_120.0), ("school.water", 14_870.0), ("irr.m3", 166_400.0), ("bulk.m3", 812_400.0), ("sewage.m3", 402_100.0), ("ps.kwh", 1_204_000.0), ("mv.kwh", 21_480_000.0),
                     ("t1.kwh", 10_480_000.0), ("t2.kwh", 10_690_000.0), ("club.kwh", 2_310_000.0), ("mosque.kwh", 180_400.0),
                     ("school.kwh", 402_800.0), ("light.kwh", 0.0), ("ev.kwh", 61_200.0)):
            self.reg[k] = v
        for i in range(C.PUMPS):
            self.reg[f"p{i}.hours"] = 12_000 + 3_100 * i
            self.reg[f"p{i}.kwh"] = 410_000 + 50_000 * i
        for i in range(C.PILLARS):
            self.reg[f"pl{i}.kwh"] = 52_000 + 1_300 * i
        for z in C.ZONES:
            self.reg[f"feeder.{z}.kwh"] = 1_700_000 + 40_000 * C.ZONES.index(z)
        for sid, _, _ in C.SOLAR:
            self.reg[f"{sid}.wh"] = 310_000_000.0
        self.tank = [0.78, 0.74]                             # fraction full, 2 x 2,500 m3
        self.inflow_on = False
        self.wet_well = 1.2                                  # m
        self.sewage_pump = [False, False]
        self.soil = [0.32 + 0.01 * (i % 5) for i in range(C.SOIL_SENSORS)]
        self.bins = [0.15 + 0.025 * (i % 20) for i in range(C.BINS)]
        self.gate = {"gate-1": {"entries": 0, "exits": 0, "visitors": 0, "last_plate": "", "last_event": "", "barrier": "closed", "acc": 0.0},
                     "gate-2": {"entries": 0, "exits": 0, "visitors": 0, "last_plate": "", "last_event": "", "barrier": "closed", "acc": 0.0}}
        self.day = None
        self.v: dict = {}
        self.step(self.t)

    # ------------------------------------------------------------------ incidents
    def incident(self, name: str, **kw) -> None:
        """pump_trip(pump=0..2), fire_alarm, gate_forced(gate), tank_low, villa_leak(villa), power_cut(zone), intruder(zone),
        burst, chiller_trip, bin_fire(bin), supply_cut (the bulk supply stops: the tanks drain)."""
        self.incidents[name] = {"active": True, **kw}           # never an empty (false) dict
        if name == "tank_low":
            self.tank = [0.17, 0.16]
        if name == "villa_leak" and kw.get("villa"):                # a leak that has run for a while: the meter flags it
            self.reg[f"{kw['villa']}.flow_s"] = 2 * 3600 + 60

    def clear(self, name: str | None = None) -> None:
        if name:
            self.incidents.pop(name, None)
        else:
            self.incidents.clear()

    # ------------------------------------------------------------------ the clock and the weather
    def clock(self, now: float):
        lt = datetime.fromtimestamp(now, TZ)
        h = lt.hour + lt.minute / 60 + lt.second / 3600
        doy = lt.timetuple().tm_yday
        season = math.cos(2 * math.pi * (doy - 172) / 365)    # 1 in June, -1 in December
        rise, sets = 6.3 - 0.45 * season, 18.0 + 1.1 * season
        sun = max(0.0, math.sin(math.pi * (h - rise) / (sets - rise))) if rise < h < sets else 0.0
        mean = 22.5 + 6.5 * math.cos(2 * math.pi * (doy - 200) / 365)
        temp = mean + 6 * math.sin(2 * math.pi * (h - 9) / 24) + wobble("weather", now, 3600, 0.8)
        return lt, h, sun, temp, rise, sets

    # ------------------------------------------------------------------ one step
    def step(self, now: float, max_dt: float = 60.0) -> dict:
        """Advance to `now`. Live, steps are about a second (capped at a minute after a pause); generating history,
        max_dt is the history step (e.g. 3600 s)."""
        dt = max(0.0, min(now - self.t, max_dt))
        self.t = now
        lt, h, sun, temp, rise, sets = self.clock(now)
        weekday = lt.weekday()                                 # Mon 0 … Sun 6; Egypt: Friday (4) and Saturday (5) off
        if self.day != lt.date():
            self.day = lt.date()
            for g in self.gate.values():
                g.update(entries=0, exits=0)
        inc = self.incidents
        v: dict = {"temp": round(temp, 2), "sun": round(sun, 3), "local_hour": round(h, 3)}
        ecm = {k for k, at in self.ecm.items() if now >= at}
        hr = dt / 3600

        # --- villas: electricity, water, gas
        evening = bump(h, 20.5, 2.2) + 0.6 * bump(h, 7.5, 1.2)
        water_prof = 1.0 * bump(h, 7.2, 1.3) + 0.8 * bump(h, 20.0, 2.0) + 0.25 * bump(h, 13.5, 2.0)
        cool = max(0.0, (temp - 23.0) / 10.0)
        villas, zone_kw, domestic_lpm = {}, {z: 0.0 for z in C.ZONES}, 0.0
        cut = inc.get("power_cut", {}).get("zone")
        for vl in self.c.villas:
            k = vl.id
            on = cut != vl.zone
            if vl.occupied:
                kw = vl.base_kw + 0.35 * vl.people * evening + vl.ac_kw * cool * (0.55 + 0.45 * bump(h, 16, 6))
                kw += 1.1 if vl.pool and 8 <= h < 16 else 0.0
                kw += 7.0 if vl.ev and (h >= 22 or h < 2) and (lt.toordinal() + vl.plot) % 2 == 0 else 0.0
                kw *= 1 + wobble(k, now, 900, 0.12)
                # Households draw water in bursts (taps, showers, the tank's float valve), not a steady trickle, so the
                # meter sees the flow stop many times an hour. Same average: the burst rate is divided by the duty.
                burst = zlib.crc32(f"{k}:{int(now // 90)}".encode()) % 1000 < WATER_DUTY * 1000
                lpm = vl.people * water_prof * (2.2 + wobble(k + "w", now, 300, 0.8)) / WATER_DUTY if burst else 0.0
                lpm += 9.0 if vl.garden and 6.0 <= h < 6.5 else 0.0
                gas = 0.012 * vl.people * (bump(h, 13, 0.7) + bump(h, 19.5, 0.8)) + 0.01 * water_prof
            else:
                kw, lpm, gas = vl.base_kw * (1 + wobble(k, now, 900, 0.1)), 0.0, 0.0
            leak = vl.leak_lpm + (12.0 if inc.get("villa_leak", {}).get("villa") == k else 0.0)
            lpm = max(0.0, lpm) + leak
            if not on:
                kw = 0.0
            self.reg[f"{k}.kwh"] += kw * hr
            self.reg[f"{k}.m3"] += lpm * dt / 60000
            self.reg[f"{k}.gas"] += gas * hr
            # an hour-long history step cannot see the pauses between bursts: there, only a leak keeps water running
            running = lpm > 0.05 if dt <= 90 else leak > 0
            self.reg[f"{k}.flow_s"] = self.reg[f"{k}.flow_s"] + dt if running else 0.0
            zone_kw[vl.zone] += kw
            domestic_lpm += lpm
            villas[k] = {"kw": round(kw, 3), "kwh": round(self.reg[f"{k}.kwh"], 2), "v": round(231.0 - 0.004 * zone_kw[vl.zone] + wobble(k + "v", now, 120, 1.2), 1) if on else 0.0,
                         "pf": round(0.93 + wobble(k + "pf", now, 1800, 0.03), 3), "supply": on,
                         "water_lpm": round(lpm, 2), "water_m3": round(self.reg[f"{k}.m3"], 3),
                         "leak": self.reg[f"{k}.flow_s"] > 2 * 3600, "battery": round(97 - (zlib.crc32(k.encode()) % 300) / 10, 1),
                         "gas_m3": round(self.reg[f"{k}.gas"], 3)}
        v["villas"] = villas

        # --- shared buildings
        open_club = 6 <= h < 23
        club_cool = (90 + 18 * max(0.0, temp - 20)) * (1.0 if open_club else 0.35)        # kW of cooling
        chillers = []
        down = [bool(inc.get("chiller_trip")) and i == 0 or f"chiller-{i}" in self.failed for i in range(2)]
        for i in range(2):
            need = club_cool if (i == 0 or down[0]) and not down[i] else max(0.0, club_cool - 300)
            if down[i]:
                need = 0.0
            elif i == 1 and down[0]:
                need = club_cool
            elif i == 0 and down[1]:
                need = club_cool
            run = need > 0 and not down[i]
            load = min(1.0, need / 350) if run else 0.0
            foul = self.deg.get(f"chiller-{i}", 0.0)       # a fouled condenser: more power for the same cooling, warmer water
            chillers.append({"running": run, "chws": round(7.0 + (0.4 if load > 0.9 else 0) + 1.8 * foul * load + wobble(f"ch{i}", now, 900, 0.15), 2),
                             "chwr": round(7.0 + 5.0 * load + 1.8 * foul * load + wobble(f"ch{i}r", now, 900, 0.2), 2) if run else round(temp - 2, 2),
                             "kw": round(load * 350 / 4.6 * (1 + 0.5 * foul), 2), "load_pct": round(load * 100, 1), "alarm": down[i]})
        occ = (0.3 + 0.7 * bump(h, 18.5, 2.5)) if open_club else 0.0
        ahus = []
        for i in range(4):                                  # a slipping fan belt: less air, so the room gets warmer and staler
            belt, out = self.deg.get(f"ahu-{i}", 0.0), f"ahu-{i}" in self.failed
            ahus.append({"fan": open_club and not out, "sat": round(13.5 + 2.0 * belt * open_club + wobble(f"ahu{i}", now, 600, 0.4), 2),
                         "rat": round(23.5 + 1.5 * occ + (2.5 * belt + 4.0 * out) * occ + wobble(f"ahu{i}r", now, 600, 0.3), 2),
                         "co2": round(430 + 600 * occ * (0.8 + 0.1 * i) * (1 + 0.8 * belt + 1.5 * out) + wobble(f"ahu{i}c", now, 300, 25))})
        pool = {"pump": True, "temp": round(27.6 + wobble("pool", now, 3600, 0.4), 2), "cl": round(1.6 + wobble("poolcl", now, 1800, 0.25), 2),
                "ph": round(7.4 + wobble("poolph", now, 2400, 0.08), 2)}
        lifts = []
        for i in range(2):                                  # a worn door operator: door faults more and more often
            d, out = self.deg.get(f"lift-{i}", 0.0), f"lift-{i}" in self.failed
            p = (0.015 + 0.35 * d * d) * (1 if open_club else 0.3)
            fault = out or zlib.crc32(f"lift{i}|{int(now // 3600)}".encode()) % 10000 < p * 10000
            lifts.append({"in_service": not out, "fault": fault, "floor": int(abs(wobble(f"lift{i}", now, 40, 1.99))) if open_club and not out else 0})
        fire = bool(inc.get("fire_alarm"))
        club_light = [open_club and (i < 2 or sun < 0.15) for i in range(4)]
        club_kw = sum(c["kw"] for c in chillers) + 4 * 5.5 * open_club + 7.5 + 3.2 * sum(club_light) + 18 * occ + 6
        pv = {}
        for sid, _, kwp in C.SOLAR:
            tcell = temp + 28 * sun
            w = kwp * 1000 * sun * 0.82 * (1 - 0.004 * (tcell - 25)) * (1 + wobble(sid, now, 120, 0.03))
            w = max(0.0, w)
            self.reg[f"{sid}.wh"] += w * hr
            pv[sid] = {"w": round(w), "wh": round(self.reg[f"{sid}.wh"]), "state": "MPPT" if w > 50 else "SLEEPING", "tcab": round(temp + 12 * sun, 1)}
        v["solar"] = pv
        # the clubhouse's main meter is two-way (step 3.1): it sees the load less the roof PV, and on a mild noon with the
        # clubhouse quiet the PV sends power back to the compound's network (export register)
        club_net = club_kw - pv["pv-club"]["w"] / 1000
        self.reg["club.kwh"] += max(club_net, 0.0) * hr
        self.reg["club.kwh_exp"] = self.reg.get("club.kwh_exp", 1_850.0) + max(-club_net, 0.0) * hr
        v["club"] = {"chillers": chillers, "ahus": ahus, "pool": pool, "lifts": lifts,
                     "fire": {"alarm": fire, "fault": False, "zones_in_alarm": 1 if fire else 0}, "lighting": club_light,
                     "meter": {"kw": round(club_net, 2), "kwh": round(self.reg["club.kwh"], 1), "kwh_export": round(self.reg["club.kwh_exp"], 1),
                               "load_kw": round(club_kw, 2)}}
        prayer = max(bump(h, a + b / 60 + 0.2, 0.45) for a, b in PRAYERS) * (1.6 if weekday == 4 and abs(h - 12.1) < 1 else 1)
        mosque_kw = 2.5 + 38 * prayer * (0.4 + cool)
        school_open = weekday not in (4, 5) and 7.0 <= h < 14.5
        school_kw = 6 + (55 + 60 * cool) * school_open
        for k, kw in (("mosque", mosque_kw), ("school", school_kw)):
            self.reg[f"{k}.kwh"] += kw * hr
        v["mosque"] = {"ac_on": prayer > 0.3, "kw": round(mosque_kw, 2), "kwh": round(self.reg["mosque.kwh"], 1), "temp": round(24 + 2.5 * prayer * cool + wobble("mq", now, 900, 0.3), 2)}
        v["school"] = {"occupied": school_open, "ac_on": school_open and cool > 0, "kw": round(school_kw, 2), "kwh": round(self.reg["school.kwh"], 1),
                       "temp": round(23.5 + (1.5 if school_open else 0) + wobble("sc", now, 900, 0.3), 2)}

        # --- irrigation (night schedule), soil, bins
        irr = []
        night = h >= 22 or h < 4
        slot = int(((h - 22) % 24) * 2) if night else -1           # 30-minute slots from 22:00
        for i in range(C.IRRIGATION_ZONES):
            on = slot == i
            irr.append({"open": on, "flow": round(18.0 + wobble(f"irr{i}", now, 300, 0.6), 2) if on else 0.0})
        irr_m3h = sum(z["flow"] for z in irr)
        et = 0.000012 * max(0.0, temp - 10) * (0.3 + sun)
        for i in range(C.SOIL_SENSORS):
            wet = irr[i % C.IRRIGATION_ZONES]["open"]
            self.soil[i] = min(0.48, max(0.12, self.soil[i] + (0.0003 if wet else 0) * dt - et * dt))
        v["irrigation"] = irr
        v["soil"] = [{"moisture": round(self.soil[i] * 100, 1), "temp": round(temp - 3 + 2 * sun + wobble(f"s{i}", now, 1800, 0.5), 1),
                      "battery": round(3.55 - 0.01 * (i % 7), 2)} for i in range(C.SOIL_SENSORS)]
        for i in range(C.BINS):
            self.bins[i] = min(1.0, self.bins[i] + dt * (0.6 + bump(h, 20, 3)) / (2.2 * 86400) * (1 + (i % 3) * 0.3))
        if 7.0 <= h < 7.0 + dt / 3600 + 1e-9:                    # collection round at 07:00
            self.bins = [0.04] * C.BINS
        fire_bin = inc.get("bin_fire", {}).get("bin")
        v["bins"] = [{"fill": round(self.bins[i] * 100, 1), "temp": round((68.0 if fire_bin == i else temp + 2 * sun) + wobble(f"b{i}", now, 900, 0.4), 1),
                      "battery": round(3.6 - 0.008 * (i % 9), 2)} for i in range(C.BINS)]

        # --- water network, tanks, pump station
        club_lpm = 40 + 120 * occ + 25
        mosque_lpm = 10 + 160 * prayer
        school_lpm = 5 + 90 * school_open
        demand_m3h = (domestic_lpm + club_lpm + mosque_lpm + school_lpm) * 0.06 + irr_m3h
        for k, lpm in (("club", club_lpm), ("mosque", mosque_lpm), ("school", school_lpm)):
            self.reg[f"{k}.water"] += lpm * dt / 60000
        self.reg["irr.m3"] += irr_m3h * hr
        v["water_meters"] = {"club": {"flow": round(club_lpm * 0.06, 3), "total": round(self.reg["club.water"], 2)},
                             "mosque": {"flow": round(mosque_lpm * 0.06, 3), "total": round(self.reg["mosque.water"], 2)},
                             "school": {"flow": round(school_lpm * 0.06, 3), "total": round(self.reg["school.water"], 2)},
                             "irrigation": {"flow": round(irr_m3h, 3), "total": round(self.reg["irr.m3"], 2)}}
        loss_m3h = 0.055 * demand_m3h + 1.8 + (60.0 if inc.get("burst") else 0.0)
        out_m3h = demand_m3h + loss_m3h
        level = sum(self.tank) / 2
        if level < 0.80:
            self.inflow_on = True
        elif level > 0.95:
            self.inflow_on = False
        in_m3h = (420.0 + wobble("inlet", now, 900, 12)) if self.inflow_on and not inc.get("supply_cut") else 0.0
        for i in range(2):
            self.tank[i] = min(1.0, max(0.02, self.tank[i] + (in_m3h - out_m3h) / 2 * hr / 2500))
        self.reg["bulk.m3"] += in_m3h * hr
        trip = inc.get("pump_trip", {}).get("pump")
        avail = [i for i in range(C.PUMPS) if i != trip and f"pump-{i}" not in self.failed]
        lead = lt.toordinal() % C.PUMPS
        order = sorted(avail, key=lambda i: (i - lead) % C.PUMPS)
        n = min(len(order), max(1, math.ceil(out_m3h / 140)))
        running = set(order[:n])
        q_each = out_m3h / n if n else 0.0
        suction = round(0.0981 * 4.5 * level + 0.05, 3)                  # bar: 4.5 m tanks
        pumps, station_kw = [], 3.5
        for i in range(C.PUMPS):
            run = i in running
            if run:
                q = q_each
                head = (41.0 if "pump-pressure" in ecm else 45.0) + 0.0004 * q * q
                eta = max(0.35, 0.78 - 0.9 * (q / 150 - 1) ** 2)
                hyd = RHO_G * (q / 3600) * head / 1000
                kw = hyd / eta / 0.94
                hz = max(30.0, min(50.0, 50 * math.sqrt(head / 52)))
                self.reg[f"p{i}.hours"] += hr
                self.reg[f"p{i}.kwh"] += kw * hr
            else:
                q = head = kw = hz = 0.0
            station_kw += kw
            w0, rate = self.wear.get(i, (now, 0.0))
            worn = (rate * max(0.0, now - w0) / 86400 + 7.0 * self.deg.get(f"pump-{i}", 0.0)) if run else 0.0
            pumps.append({"running": run, "fault": trip == i or f"pump-{i}" in self.failed, "flow": round(q, 2), "discharge_p": round(suction + head * 0.0981 + wobble(f"pd{i}", now, 120, 0.03), 3) if run else round(suction, 3),
                          "suction_p": round(suction, 3), "current": round(kw * 1000 / (1.732 * 400 * 0.88), 1), "power": round(kw, 2), "speed_hz": round(hz, 2),
                          "bearing_t": round(temp + 8 + 25 * (kw / 75) + 2.5 * worn + wobble(f"bt{i}", now, 1800, 0.6), 1), "vibration": round((1.6 + 1.2 * (kw / 75) + worn + wobble(f"vb{i}", now, 300, 0.15)) if run else 0.05, 2),
                          "hours": round(self.reg[f"p{i}.hours"], 2), "kwh": round(self.reg[f"p{i}.kwh"], 1)})
        self.reg["ps.kwh"] += station_kw * hr
        v["ps"] = {"tank1": round(self.tank[0] * 100, 2), "tank2": round(self.tank[1] * 100, 2), "inflow": round(in_m3h, 2), "outflow": round(out_m3h, 2),
                   "header_p": round(max((p["discharge_p"] for p in pumps if p["running"]), default=suction), 3), "cl": round(0.72 + wobble("cl", now, 1800, 0.12), 3),
                   "turbidity": round(0.32 + wobble("turb", now, 2400, 0.08), 3), "kw": round(station_kw, 2), "kwh": round(self.reg["ps.kwh"], 1), "pumps": pumps,
                   "tank_low": level < 0.2, "demand": round(demand_m3h, 2), "loss": round(loss_m3h, 2)}
        v["bulk"] = {"flow": round(in_m3h, 2), "total": round(self.reg["bulk.m3"], 2), "pressure": round(2.8 + wobble("bp", now, 600, 0.1), 3) if self.inflow_on else round(3.1 + wobble("bp", now, 600, 0.05), 3)}

        # --- sewage lift station
        sew_in = 0.8 * (domestic_lpm + club_lpm + mosque_lpm + school_lpm) * 0.06      # m3/h
        pumping = 0.0
        sdown = [f"sewage-{i}" in self.failed for i in range(2)]
        self.sewage_pump = [on and not sdown[i] for i, on in enumerate(self.sewage_pump)]
        if self.wet_well > 2.2 and not any(self.sewage_pump):
            duty = lt.toordinal() % 2
            if sdown[duty]:
                duty = 1 - duty
            if not sdown[duty]:
                self.sewage_pump[duty] = True
        if self.wet_well < 0.8:
            self.sewage_pump = [False, False]
        clog = [self.deg.get(f"sewage-{i}", 0.0) for i in range(2)]     # a clogging impeller: less flow, more current
        if any(self.sewage_pump):
            pumping = sum(120.0 * (1 - 0.35 * clog[i]) for i in range(2) if self.sewage_pump[i])
        self.wet_well = max(0.3, min(3.2, self.wet_well + (sew_in - pumping) * hr / 30))       # 30 m2 well
        self.reg["sewage.m3"] += pumping * hr
        sew_kw = 15.0 * any(self.sewage_pump)
        v["sewage"] = {"level": round(self.wet_well, 3), "p1": self.sewage_pump[0], "p2": self.sewage_pump[1],
                       "i1": round(28.0 * (1 + 0.4 * clog[0]) + wobble("s1", now, 60, 0.8), 1) if self.sewage_pump[0] else 0.0,
                       "i2": round(28.0 * (1 + 0.4 * clog[1]) + wobble("s2", now, 60, 0.8), 1) if self.sewage_pump[1] else 0.0,
                       "f1": sdown[0], "f2": sdown[1],
                       "high": self.wet_well > 2.7, "total": round(self.reg["sewage.m3"], 2)}

        # --- street lighting
        dark = not (rise + 0.25 < h < sets - 0.25)
        lights, light_kw = [], 0.0
        for i in range(C.PILLARS):
            on = self.light_override.get(i, dark) and cut != C.ZONES[i // 2]
            kw = (7.5 + 0.2 * (i % 4)) * (0.5 if 0 <= h < 5 else 1.0) * (0.62 if "lighting-led" in ecm else 1.0) if on else 0.0
            self.reg[f"pl{i}.kwh"] += kw * hr
            light_kw += kw
            lights.append({"on": on, "kw": round(kw, 2), "kwh": round(self.reg[f"pl{i}.kwh"], 1), "photocell": dark, "door": False})
        v["lighting"] = lights

        # --- EV chargers (their own simulator meters them; the model carries their load for the balance)
        ev_kw = 22.0 * bump(h, 20.5, 2.5) + 40 * bump(h, 13, 1.5)
        self.reg["ev.kwh"] += ev_kw * hr

        # --- electricity network
        lp = lambda i: sum(lights[j]["kw"] for j in range(C.PILLARS) if (j < 6) == i)   # noqa: E731
        t1_kw = sum(zone_kw[z] for z in C.T1_ZONES) + station_kw + sew_kw + lp(True)
        t2_kw = sum(zone_kw[z] for z in C.T2_ZONES) + club_kw - pv["pv-club"]["w"] / 1000 + mosque_kw + school_kw - pv["pv-school"]["w"] / 1000 + lp(False) + ev_kw
        tx = {}
        for name, kw in (("t1", t1_kw), ("t2", t2_kw)):
            pf = 0.94 + wobble(name + "pf", now, 1800, 0.015)
            kva = abs(kw) / pf
            self.reg[f"{name}.kwh"] += kw * hr
            load = kva / 1500
            tx[name] = {"p": round(kw, 2), "q": round(kw * math.tan(math.acos(pf)), 2), "v": round(400.5 - 6 * load + wobble(name + "v", now, 200, 0.8), 1),
                        "i": round(kva * 1000 / (1.732 * 400), 1), "pf": round(pf, 3), "kwh": round(self.reg[f"{name}.kwh"], 1),
                        "hz": round(50.0 + wobble("hz", now, 60, 0.03), 3), "oil": round(temp + 8 + 42 * load ** 1.6 + 0.5 * self._hot(name, load), 1), "wdg": round(temp + 12 + 55 * load ** 1.6 + self._hot(name, load), 1),
                        "load_pct": round(load * 100, 1)}
        v["tx"] = tx
        mv_kw = (t1_kw + t2_kw) * 1.015
        self.reg["mv.kwh"] += mv_kw * hr
        for z in C.ZONES:
            self.reg[f"feeder.{z}.kwh"] += zone_kw[z] * hr
        v["feeders"] = {z: {"p": round(zone_kw[z], 2), "kwh": round(self.reg[f"feeder.{z}.kwh"], 1)} for z in C.ZONES}
        v["mv"] = {"breaker": True, "p": round(mv_kw, 2), "q": round(mv_kw * 0.36, 2), "v": round(11.02 + wobble("mvv", now, 600, 0.05), 3),
                   "f": tx["t1"]["hz"], "kwh": round(self.reg["mv.kwh"], 1)}
        self.reg["light.kwh"] = sum(self.reg[f"pl{i}.kwh"] for i in range(C.PILLARS))
        v["loads"] = {"pump_station": {"kw": round(station_kw, 2), "kwh": round(self.reg["ps.kwh"], 1)},
                      "clubhouse": v["club"]["meter"], "mosque": {"kw": v["mosque"]["kw"], "kwh": v["mosque"]["kwh"]},
                      "school": {"kw": v["school"]["kw"], "kwh": v["school"]["kwh"]},
                      "lighting": {"kw": round(light_kw, 2), "kwh": round(self.reg["light.kwh"], 1)}, "ev": {"kw": round(ev_kw, 2), "kwh": round(self.reg["ev.kwh"], 1)}}

        # --- gates and perimeter
        traffic = 4 + 55 * bump(h, 7.8, 1.0) + 45 * bump(h, 16.5, 2.0) + 20 * bump(h, 21, 1.5)    # vehicles per hour, gate 1
        gates = {}
        for gid, share in (("gate-1", 1.0), ("gate-2", 0.18)):
            g = self.gate[gid]
            g["acc"] += traffic * share * hr
            g["barrier"] = "closed"
            while g["acc"] >= 1:
                g["acc"] -= 1
                n_ev = g["entries"] + g["exits"]
                if n_ev % 2 == 0:
                    g["entries"] += 1
                    visitor = zlib.crc32(f"{gid}{n_ev}{lt.date()}".encode()) % 5 == 0
                    g["visitors"] += 1 if visitor else 0
                    g["last_event"] = "visitor_entry" if visitor else "resident_entry"
                else:
                    g["exits"] += 1
                    if g["visitors"] > 0 and zlib.crc32(f"x{gid}{n_ev}".encode()) % 4 == 0:
                        g["visitors"] -= 1
                    g["last_event"] = "exit"
                code = zlib.crc32(f"plate{gid}{n_ev}{lt.date()}".encode())
                g["last_plate"] = f"{'ABDEHKMNRSTY'[code % 12]}{'ABDEHKMNRSTY'[(code >> 4) % 12]}{'ABDEHKMNRSTY'[(code >> 8) % 12]} {code % 9000 + 1000}"
                g["barrier"] = "open"
            forced = inc.get("gate_forced", {}).get("gate") == gid
            wear_b, out = self.deg.get(f"barrier-{gid}", 0.0), f"barrier-{gid}" in self.failed     # a tiring barrier motor: slower, faults
            bfault = out or zlib.crc32(f"{gid}|{int(now // 3600)}".encode()) % 10000 < (0.01 + 0.3 * wear_b * wear_b) * 10000
            if out:
                g["barrier"] = "fault"
            gates[gid] = {"barrier": "forced" if forced else g["barrier"], "barrier_fault": bfault,
                          "cycle_time": round(4.2 + 5.0 * wear_b ** 1.5 + wobble(f"bct{gid}", now, 900, 0.25), 2), "entries_today": g["entries"], "exits_today": g["exits"],
                          "visitors_inside": g["visitors"], "last_plate": g["last_plate"], "last_event": "forced_open" if forced else g["last_event"],
                          "online": True}
        v["gates"] = gates
        intr = inc.get("intruder", {}).get("zone")
        v["perimeter"] = [{"alarm": intr == i, "tamper": False} for i in range(C.PERIMETER_ZONES)]
        v["perimeter_panel"] = {"armed": True, "mains": True, "battery_v": 13.6}
        self.v = v
        return v

    def _hot(self, name: str, load: float) -> float:
        """Transformer cooling going (fans, radiators): the windings run hotter for the same load (°C)."""
        d = self.deg.get(f"tx-{name}", 0.0)
        return (5 + 25 * load ** 1.6) * d + ((8 + 30 * load ** 1.6) if f"tx-{name}" in self.failed else 0.0)

    # ------------------------------------------------------------------ checks
    def balances(self) -> dict:
        """The balances the twin is built to satisfy (used by tests and, later, by calculated-tag scenarios)."""
        v = self.v
        villa_m3h = sum(x["water_lpm"] for x in v["villas"].values()) * 0.06
        return {"water_out_m3h": v["ps"]["outflow"], "water_demand_m3h": v["ps"]["demand"], "water_loss_m3h": v["ps"]["loss"], "villa_m3h": villa_m3h,
                "mv_kw": v["mv"]["p"], "t1_kw": v["tx"]["t1"]["p"], "t2_kw": v["tx"]["t2"]["p"],
                "zones_kw": sum(f["p"] for f in v["feeders"].values()), "villas_kw": sum(x["kw"] for x in v["villas"].values())}


if __name__ == "__main__":
    import sys
    sys.path.insert(0, ".")
    m = Model()
    t = m.t
    for _ in range(24 * 12):
        t += 300
        m.step(t)
        if int((t / 3600) % 3) == 0 and int(t % 3600) < 300:
            b = m.balances()
            print(f"{datetime.fromtimestamp(t, TZ):%H:%M} {m.v['temp']:5.1f}°C sun {m.v['sun']:.2f} | MV {b['mv_kw']:7.1f} kW (villas {b['villas_kw']:6.1f}) | "
                  f"water out {b['water_out_m3h']:6.1f} m3/h, loss {b['water_loss_m3h']:4.1f} | tanks {m.v['ps']['tank1']:.1f}% | pumps {sum(p['running'] for p in m.v['ps']['pumps'])}")
