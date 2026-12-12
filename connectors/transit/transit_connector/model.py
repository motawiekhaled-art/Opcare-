"""One snapshot shape for GTFS Realtime and SIRI feeds, and the values points read from it.

    vehicles: id -> {route, trip, direction, lat, lon, bearing, speed (m/s), status, stop, occupancy, delay (s), label, ts}
    trips:    id -> {route, direction, vehicle, status, delay (s), stops: stop_id -> {arrival, departure (epoch s), delay, status}}
    alerts:   id -> {header, description, cause, effect, severity, periods [(start, end)], routes [], stops []}
"""
from __future__ import annotations

import statistics
import time

from . import gtfsrt, siri

EFFECT_SEVERITY = {"NO_SERVICE": "high", "SIGNIFICANT_DELAYS": "medium", "DETOUR": "medium", "REDUCED_SERVICE": "medium",
                   "STOP_MOVED": "low", "MODIFIED_SERVICE": "low", "ACCESSIBILITY_ISSUE": "low"}
LEVEL_SEVERITY = {"SEVERE": "high", "WARNING": "medium", "INFO": "info", "UNKNOWN_SEVERITY": None}
VEHICLE_FIELDS = ["lat", "lon", "bearing", "speed", "status", "stop", "route", "trip", "occupancy", "delay", "label", "age"]
TRIP_FIELDS = ["delay", "arrival", "departure", "status", "vehicle", "route"]
ROUTE_FIELDS = ["vehicles", "mean_delay", "max_delay", "alerts", "canceled_trips"]
STOP_FIELDS = ["next_arrival", "next_route", "next_trip", "arrivals_next_hour"]
SUMMARY_FIELDS = ["entities", "vehicles", "trips", "alerts", "age"]


def from_gtfsrt(data: bytes, lang: str | None = None) -> dict:
    msg = gtfsrt.decode(data)
    hdr = msg.get("header") or {}
    snap = {"format": "gtfs-rt", "time": hdr.get("timestamp"), "producer": None, "vehicles": {}, "trips": {}, "alerts": {},
            "incrementality": hdr.get("incrementality", "FULL_DATASET"), "entities": len(msg.get("entity", [])), "deleted": set()}
    for e in msg.get("entity", []):
        if e.get("is_deleted"):
            snap["deleted"].add(e.get("id"))
            continue
        if "vehicle" in e:
            vp = e["vehicle"]
            trip, pos, vd = vp.get("trip") or {}, vp.get("position") or {}, vp.get("vehicle") or {}
            vid = vd.get("id") or e.get("id")
            snap["vehicles"][vid] = {"id": vid, "route": trip.get("route_id"), "trip": trip.get("trip_id"), "direction": trip.get("direction_id"),
                                     "lat": pos.get("latitude"), "lon": pos.get("longitude"), "bearing": pos.get("bearing"), "speed": pos.get("speed"),
                                     "status": vp.get("current_status", "IN_TRANSIT_TO"),
                                     "stop": vp.get("stop_id"), "occupancy": vp.get("occupancy_status"), "delay": None,
                                     "label": vd.get("label"), "ts": vp.get("timestamp")}
        if "trip_update" in e:
            tu = e["trip_update"]
            trip = tu.get("trip") or {}
            tid = trip.get("trip_id") or e.get("id")
            stops = {}
            for st in tu.get("stop_time_update", []):
                arr, dep = st.get("arrival") or {}, st.get("departure") or {}
                d = arr.get("delay", dep.get("delay"))
                stops[st.get("stop_id") or str(st.get("stop_sequence"))] = {
                    "arrival": arr.get("time"), "departure": dep.get("time"), "delay": d, "status": st.get("schedule_relationship", "SCHEDULED")}
            first_delay = next((s["delay"] for s in stops.values() if s["delay"] is not None), None)
            snap["trips"][tid] = {"id": tid, "route": trip.get("route_id"), "direction": trip.get("direction_id"),
                                  "vehicle": (tu.get("vehicle") or {}).get("id"), "status": trip.get("schedule_relationship", "SCHEDULED"),
                                  "delay": tu.get("delay", first_delay), "stops": stops, "ts": tu.get("timestamp")}
        if "alert" in e:
            a = e["alert"]
            ents = a.get("informed_entity", [])
            snap["alerts"][e.get("id")] = {
                "id": e.get("id"), "version": None, "header": gtfsrt.text(a.get("header_text"), lang),
                "description": gtfsrt.text(a.get("description_text"), lang), "cause": a.get("cause"), "effect": a.get("effect"),
                "severity": LEVEL_SEVERITY.get(a.get("severity_level")) or EFFECT_SEVERITY.get(a.get("effect"), "low"),
                "periods": [(p.get("start"), p.get("end")) for p in a.get("active_period", [])],
                "routes": sorted({x["route_id"] for x in ents if x.get("route_id")} | {x["trip"]["route_id"] for x in ents if (x.get("trip") or {}).get("route_id")}),
                "stops": sorted({x["stop_id"] for x in ents if x.get("stop_id")})}
    for v in snap["vehicles"].values():                  # a vehicle's delay is its trip's (GTFS-RT puts it in the TripUpdate)
        t = snap["trips"].get(v["trip"]) or next((x for x in snap["trips"].values() if x.get("vehicle") == v["id"]), None)
        if t is not None:
            v["delay"] = t["delay"]
    return snap


def from_siri(data: bytes, lang: str | None = None) -> dict:
    s = siri.parse(data, lang)
    return {"format": "siri", "time": siri.epoch(s["time"]), "producer": s["producer"], "vehicles": s["vehicles"], "trips": s["trips"],
            "alerts": s["alerts"], "incrementality": "FULL_DATASET", "entities": len(s["vehicles"]) + len(s["trips"]) + len(s["alerts"]),
            "deleted": set(), "kinds": s["kinds"]}


def merge(old: dict | None, new: dict) -> dict:
    """GTFS-RT DIFFERENTIAL feeds update the previous snapshot instead of replacing it."""
    if old is None or new.get("incrementality") != "DIFFERENTIAL":
        return new
    for k in ("vehicles", "trips", "alerts"):
        merged = {**old[k], **new[k]}
        for gone in new["deleted"]:
            merged.pop(gone, None)
        new[k] = merged
    return new


def alert_active(a: dict, now: float) -> bool:
    if a.get("progress") == "closed":
        return False
    if not a.get("periods"):
        return True
    return any((s or 0) <= now and (not e or e > now) for s, e in a["periods"])


def value(snap: dict | None, a: dict, now: float | None = None):
    """-> (value, error flag or None)"""
    if snap is None:
        return None, "NO_FEED"
    now = time.time() if now is None else now
    if "vehicle" in a:
        v = snap["vehicles"].get(a["vehicle"])
        if v is None:
            return None, "VEHICLE_NOT_IN_FEED"
        f = a.get("field", "delay")
        if f == "age":
            return (round(now - v["ts"]) if v.get("ts") else None), None if v.get("ts") else "NOT_REPORTED"
        x = v.get(f)
        return x, None if x is not None else "NOT_REPORTED"
    if "trip" in a:
        t = snap["trips"].get(a["trip"])
        if t is None:
            return None, "TRIP_NOT_IN_FEED"
        f = a.get("field", "delay")
        if a.get("stop"):
            st = t["stops"].get(a["stop"])
            if st is None:
                return None, "STOP_NOT_IN_TRIP"
            x = st.get(f) if f in ("arrival", "departure", "delay", "status") else t.get(f)
        else:
            x = t.get(f)
        return x, None if x is not None else "NOT_REPORTED"
    if "route" in a:
        f = a.get("field", "vehicles")
        r = a["route"]
        if f == "vehicles":
            return sum(1 for v in snap["vehicles"].values() if v.get("route") == r), None
        if f == "alerts":
            return sum(1 for x in snap["alerts"].values() if r in x["routes"] and alert_active(x, now)), None
        if f == "canceled_trips":
            return sum(1 for t in snap["trips"].values() if t.get("route") == r and t.get("status") == "CANCELED"), None
        ds = [t["delay"] for t in snap["trips"].values() if t.get("route") == r and t.get("delay") is not None]
        ds = ds or [v["delay"] for v in snap["vehicles"].values() if v.get("route") == r and v.get("delay") is not None]
        if not ds:
            return None, "NO_DELAYS"
        return (round(statistics.fmean(ds), 1) if f == "mean_delay" else max(ds)), None
    if "stop" in a:
        f = a.get("field", "next_arrival")
        calls = sorted((st.get("arrival") or st.get("departure"), t) for t in snap["trips"].values() for sid, st in t["stops"].items()
                       if sid == a["stop"] and (st.get("arrival") or st.get("departure")) and st.get("status") != "SKIPPED"
                       and t.get("status") != "CANCELED" and (st.get("arrival") or st.get("departure")) >= now - 30
                       and (not a.get("route") or t.get("route") == a["route"]))
        if f == "arrivals_next_hour":
            return sum(1 for at, _ in calls if at <= now + 3600), None
        if not calls:
            return None, "NO_ARRIVALS"
        at, t = calls[0]
        return {"next_arrival": max(0, int(at - now)), "next_route": t.get("route"), "next_trip": t.get("id")}[f], None
    if "alerts" in a:
        xs = [x for x in snap["alerts"].values() if (not a.get("route") or a["route"] in x["routes"])
              and (not a.get("at_stop") or a["at_stop"] in x["stops"])]
        return (sum(1 for x in xs if alert_active(x, now)) if a["alerts"] == "active" else len(xs)), None
    if "summary" in a:
        f = a["summary"]
        if f == "age":
            return (round(now - snap["time"]) if snap.get("time") else None), None if snap.get("time") else "NOT_REPORTED"
        return (snap["entities"] if f == "entities" else len(snap[f])), None
    return None, "ADDR_INVALID"
