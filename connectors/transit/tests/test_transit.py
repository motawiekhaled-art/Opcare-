"""Transit connector tests: tools/simulators/transit_operator.py over real HTTP — GTFS Realtime (vehicle positions,
trip updates, alerts) and SIRI (VM and ET by GET, SM by ServiceRequest, SX), vehicles, trips, routes, stops and
alert events — every published message checked against the schemas.

In CI (job transport-interop): Google's gtfs-realtime-bindings (Apache-2.0) decode the simulator's feeds and encode
feeds our decoder must read (OPCARE_GTFSRT_BINDINGS=1); the SIRI documents are validated against the SIRI 2.0 XSD
(OPCARE_SIRI_XSD); and live open feeds are read (OPCARE_TRANSIT_LIVE=1: MBTA GTFS Realtime).

Run from the repository root:  python -m pytest connectors/transit/tests -q
"""
import asyncio
import os
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/transit", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import ConnectorError  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from transit_connector import TransitConnector, gtfsrt, siri  # noqa: E402
from transit_connector import model as M  # noqa: E402
import transit_operator as T  # noqa: E402

SITE = "site-a"


def config(base: str, feeds: list, points: list, auth: dict | None = None, scan: int = 1000) -> dict:
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "transit", "name": "Transit", "enabled": True,
            "connection": {"feeds": [{"id": f[0], "url": base + f[1], **(f[2] if len(f) > 2 else {})} for f in feeds], **(auth or {}), "timeout_ms": 5000},
            "acquisition": {"default_scan_ms": scan, "batch_max_ms": 100, "integrity_s": 0},
            "points": [{"tag_id": f"{SITE}.{t}", "address": a, "data_type": dt} for t, a, dt in points]}


def test_protobuf_round_trip_and_siri_parsing():
    msg = {"header": {"gtfs_realtime_version": "2.0", "timestamp": 1_800_000_000}, "entity": [
        {"id": "1", "trip_update": {"trip": {"trip_id": "T1", "route_id": "R"}, "delay": -45,
                                    "stop_time_update": [{"stop_id": "A", "arrival": {"delay": -45, "time": 1_800_000_100}}]}}]}
    back = gtfsrt.decode(gtfsrt.encode(msg))
    assert back["entity"][0]["trip_update"]["delay"] == -45 and "incrementality" not in back["header"]
    assert back["entity"][0]["trip_update"]["stop_time_update"][0]["arrival"] == {"delay": -45, "time": 1_800_000_100}
    # unknown fields (agency extensions) are skipped
    assert gtfsrt.decode(gtfsrt.encode({"header": {"gtfs_realtime_version": "2.0"}}) + b"\xfa\x3e\x02hi")["header"]["gtfs_realtime_version"] == "2.0"
    with pytest.raises(ConnectorError):
        gtfsrt.decode(b"\x0a\x05abc")                        # truncated
    assert siri.duration("PT2M30S") == 150 and siri.duration("-PT45S") == -45 and siri.duration("P1DT1H") == 90000
    assert siri.duration("garbage") is None
    req = siri.service_request("sm", "opcare", stop="S105")
    assert b"<StopMonitoringRequest" in req and b"<MonitoringRef>S105</MonitoringRef>" in req and b"Subscription" not in req
    net = T.Network(t0=1_800_000_000)
    now = net.t0 + 100
    g, s = M.from_gtfsrt(T.gtfs_feed(net, "all", now)), M.from_siri(T.siri_vm(net, now))
    for vid in s["vehicles"]:                                 # the two encodings tell the same story
        assert (g["vehicles"][vid]["route"], g["vehicles"][vid]["trip"], g["vehicles"][vid]["delay"], g["vehicles"][vid]["stop"]) == \
               (s["vehicles"][vid]["route"], s["vehicles"][vid]["trip"], s["vehicles"][vid]["delay"], s["vehicles"][vid]["stop"])
        assert abs(g["vehicles"][vid]["lat"] - s["vehicles"][vid]["lat"]) < 1e-5
    e = M.from_siri(T.siri_et(net, now))
    assert M.value(g, {"stop": "S105", "field": "next_arrival"}, now) == M.value(e, {"stop": "S105", "field": "next_arrival"}, now)
    assert M.value(g, {"route": "R35", "field": "canceled_trips"}, now) == (1, None) == M.value(e, {"route": "R35", "field": "canceled_trips"}, now)
    with pytest.raises(ConnectorError):
        siri.parse(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><Siri/>')


def test_gtfsrt_and_siri_feeds_through_the_connector():
    async def run():
        srv = await T.feeds(api_key=("x-api-key", "bus-key")).start()
        net = srv.network
        net.detour_until = time.time() + 4
        feeds = [("gtfs", "/gtfs-rt/all.pb"), ("vm", "/siri/vm.xml"), ("et", "/siri/et.xml"),
                 ("sm", "/siri/service", {"siri_request": {"type": "sm", "requestor": "opcare", "stop": "S105"}}), ("sx", "/siri/sx.xml")]
        pts = [("bus-101-lat", {"vehicle": "BUS-101", "field": "lat"}, "float"),
               ("bus-101-status", {"vehicle": "BUS-101", "field": "status"}, "string"),
               ("bus-101-delay", {"vehicle": "BUS-101", "field": "delay"}, "int"),
               ("bus-221-occupancy", {"vehicle": "BUS-221", "field": "occupancy"}, "string"),
               ("trip-delay", {"trip": "T-R22-01", "field": "delay"}, "int"),
               ("r22-vehicles", {"route": "R22", "field": "vehicles"}, "int"),
               ("r22-mean-delay", {"route": "R22", "field": "mean_delay"}, "float"),
               ("r35-cancelled", {"route": "R35", "field": "canceled_trips"}, "int"),
               ("tahrir-next", {"stop": "S105", "field": "next_arrival"}, "int"),
               ("alerts", {"alerts": "active"}, "int"),
               ("r22-alerts", {"route": "R22", "field": "alerts"}, "int"),
               ("vehicles", {"summary": "vehicles"}, "int"),
               ("ghost", {"vehicle": "BUS-999", "field": "lat"}, "float"),
               ("siri-bus-101-delay", {"feed": "vm", "vehicle": "BUS-101", "field": "delay"}, "int"),
               ("siri-et-tahrir", {"feed": "et", "stop": "S105", "field": "next_arrival"}, "int"),
               ("siri-sm-tahrir", {"feed": "sm", "stop": "S105", "field": "next_arrival"}, "int"),
               ("siri-sx-active", {"feed": "sx", "alerts": "active"}, "int")]
        async with Harness(TransitConnector(), site=SITE, secrets={"key": "bus-key"}) as h:
            h.config(config(srv.url, feeds, pts, {"auth": "header", "header_name": "x-api-key", "header_value_ref": "key"}))
            await h.wait_for(lambda: len(h.mq.latest()) == len(pts), timeout=10, what="all values")
            v = {k.split(".", 1)[1]: x for k, x in h.mq.latest().items()}
            assert 29.9 < v["bus-101-lat"]["v"] < 30.1 and v["bus-101-status"]["v"] in ("IN_TRANSIT_TO", "STOPPED_AT")
            assert v["bus-101-delay"]["v"] == v["siri-bus-101-delay"]["v"]
            assert v["bus-221-occupancy"]["v"] == "STANDING_ROOM_ONLY"
            assert v["r22-vehicles"]["v"] == 2 and v["r35-cancelled"]["v"] == 1 and 100 < v["r22-mean-delay"]["v"] < 400
            assert 0 <= v["tahrir-next"]["v"] < 1200 and abs(v["tahrir-next"]["v"] - v["siri-et-tahrir"]["v"]) <= 3
            assert abs(v["siri-sm-tahrir"]["v"] - v["siri-et-tahrir"]["v"]) <= 3
            assert v["alerts"]["v"] == 1 and v["r22-alerts"]["v"] == 1 and v["siri-sx-active"]["v"] == 1
            assert v["vehicles"]["v"] == 6
            assert v["ghost"]["q"] == 0 and v["ghost"]["f"] == ["VEHICLE_NOT_IN_FEED"]
            ev = [e for e in h.mq.msgs("event") if e["type"] == "transit.alert"]
            assert {e["device"] for e in ev} == {"gtfs", "sx"} and all(e["severity"] == "medium" for e in ev)
            assert any(e["message"] == "Route 22 detour at Heliopolis (routes R22)" for e in ev)
            await h.wait_for(lambda: sum(1 for e in h.mq.msgs("event") if e["type"] == "transit.alert" and e["attrs"]["change"] == "ended") >= 2,
                             timeout=10, what="detour ended")
            # browse
            top = {i["name"]: i for i in (await h.admin("browse", {"path": "gtfs"}))["result"]["items"]}
            assert "Routes (3)" in top and "Vehicles (6)" in top and top["Active service alerts"]["address"] == {"alerts": "active"}
            r = {i["name"]: i for i in (await h.admin("browse", {"path": "gtfs/routes/R22"}))["result"]["items"]}
            assert r["mean delay"]["address"] == {"route": "R22", "field": "mean_delay"} and r["mean delay"]["info"]["unit"] == "s"
            st = {i["name"]: i for i in (await h.admin("browse", {"path": "sm/stops/S105"}))["result"]["items"]}
            assert st["next arrival"]["address"] == {"feed": "sm", "stop": "S105", "field": "next_arrival"}
            t = {d["id"]: d for d in (await h.admin("test_connection"))["result"]["devices"]}
            assert t["gtfs"]["info"]["format"] == "GTFS Realtime" and t["vm"]["info"]["format"] == "SIRI VM" and t["sm"]["info"]["format"] == "SIRI SM"
            assert h.schema_errors() == []
        methods = {(m, tg.split("?")[0]) for m, tg, _ in srv.requests}
        assert {m for m, _ in methods} <= {"GET", "POST"} and {tg for m, tg in methods if m == "POST"} == {"/siri/service"}
        assert srv.writes == []
        srv.stop()
    asyncio.run(run())


def test_errors():
    async def run():
        srv = await T.feeds(query_key=("key", "k1")).start()
        c = TransitConnector()
        bad = await c.test_connection(config(srv.url, [("a", "/gtfs-rt/all.pb")], []))
        assert bad["devices"][0]["error"]["code"] == "AUTH_FAILED"
        async with Harness(TransitConnector(), site=SITE, secrets={"k": "k1"}) as h:
            h.config(config(srv.url, [("a", "/gtfs-rt/all.pb"), ("b", "/gtfs-rt/missing.pb")],
                            [("x", {"summary": "entities"}, "int"), ("y", {"feed": "b", "summary": "entities"}, "int")],
                            {"auth": "query", "query_name": "key", "query_value_ref": "k"}))
            await h.wait_for(lambda: len(h.mq.latest()) == 2, timeout=8, what="values")
            v = h.mq.latest()
            assert v[f"{SITE}.x"]["v"] == 14 and v[f"{SITE}.y"]["q"] == 24 and v[f"{SITE}.y"]["f"] == ["ADDR_INVALID"]
            assert h.schema_errors() == []
        srv.stop()
    asyncio.run(run())


@pytest.mark.skipif(not os.environ.get("OPCARE_GTFSRT_BINDINGS"), reason="needs gtfs-realtime-bindings (OPCARE_GTFSRT_BINDINGS=1, CI)")
def test_against_google_gtfs_realtime_bindings():
    from google.transit import gtfs_realtime_pb2
    net = T.Network()
    ours = T.gtfs_feed(net, "all")
    fm = gtfs_realtime_pb2.FeedMessage()
    fm.ParseFromString(ours)                                       # Google's decoder reads our encoder's output
    assert len(fm.entity) == 14 and fm.header.gtfs_realtime_version == "2.0"
    vp = next(e.vehicle for e in fm.entity if e.HasField("vehicle"))
    assert vp.vehicle.id == "BUS-101" and vp.current_status in (1, 2)
    alert = next(e.alert for e in fm.entity if e.HasField("alert"))
    assert alert.effect == gtfs_realtime_pb2.Alert.DETOUR and alert.header_text.translation[0].text == "Route 22 detour at Heliopolis"
    # and our decoder reads Google's encoder's output, negative delays and all
    fm2 = gtfs_realtime_pb2.FeedMessage()
    fm2.header.gtfs_realtime_version = "2.0"
    fm2.header.incrementality = gtfs_realtime_pb2.FeedHeader.DIFFERENTIAL
    e = fm2.entity.add(id="x")
    e.trip_update.trip.trip_id = "T9"
    e.trip_update.trip.schedule_relationship = gtfs_realtime_pb2.TripDescriptor.CANCELED
    stu = e.trip_update.stop_time_update.add(stop_id="Z")
    stu.arrival.delay = -120
    e2 = fm2.entity.add(id="v")
    e2.vehicle.position.latitude, e2.vehicle.position.longitude, e2.vehicle.position.speed = 30.04442, 31.235712, 12.5
    e2.vehicle.occupancy_status = gtfs_realtime_pb2.VehiclePosition.FULL
    back = gtfsrt.decode(fm2.SerializeToString())
    assert back["header"]["incrementality"] == "DIFFERENTIAL"
    tu = back["entity"][0]["trip_update"]
    assert tu["trip"]["schedule_relationship"] == "CANCELED" and tu["stop_time_update"][0]["arrival"]["delay"] == -120
    pos = back["entity"][1]["vehicle"]["position"]
    assert (pos["latitude"], pos["longitude"], pos["speed"]) == (30.04442, 31.235712, 12.5)
    assert back["entity"][1]["vehicle"]["occupancy_status"] == "FULL"
    assert gtfsrt.encode(back) == fm2.SerializeToString()          # byte for byte, field order and all


@pytest.mark.skipif(not os.environ.get("OPCARE_SIRI_XSD"), reason="needs the SIRI 2.0 XSD (OPCARE_SIRI_XSD, CI)")
def test_siri_documents_are_schema_valid():
    import xmlschema
    schema = xmlschema.XMLSchema(str(next(pathlib.Path(os.environ["OPCARE_SIRI_XSD"]).glob("**/xsd/siri.xsd"))))
    net = T.Network()
    for doc in (T.siri_vm(net), T.siri_et(net), T.siri_sm(net, "S105"), T.siri_sx(net), siri.service_request("vm", "opcare", line="R10"),
                siri.service_request("sm", "opcare", stop="S105")):
        schema.validate(doc.decode())


@pytest.mark.skipif(not os.environ.get("OPCARE_TRANSIT_LIVE"), reason="reads live open feeds (OPCARE_TRANSIT_LIVE=1, CI)")
def test_live_open_feeds():
    async def run():
        c = TransitConnector()
        cfg = config("https://cdn.mbta.com", [("vp", "/realtime/VehiclePositions.pb"), ("tu", "/realtime/TripUpdates.pb"), ("al", "/realtime/Alerts.pb")], [])
        res = {d["id"]: d for d in (await c.test_connection(cfg))["devices"]}
        assert all(d["ok"] for d in res.values()), res
        assert res["vp"]["info"]["vehicles"] > 10 and res["tu"]["info"]["trips"] > 10
    asyncio.run(run())
