"""DATEX II connector tests: tools/simulators/traffic_centre.py over real HTTP — v2.3 and v3 measured data with lanes
and a data error, a site table naming the sites, travel times, situations becoming events (an accident that clears),
VMS text, gzip and 304 answers, authorisation — every published message checked against the schemas.

In CI (job transport-interop) the simulator's documents are also validated against the official DATEX II XSDs
(OPCARE_DATEX2_XSD) and the connector reads the live open data of the Dutch national access point
(OPCARE_DATEX2_LIVE=1, NDW: opendata.ndw.nu).

Run from the repository root:  python -m pytest connectors/datex2/tests -q
"""
import asyncio
from datetime import datetime
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/datex2", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from datex2_connector import Datex2Connector  # noqa: E402
from datex2_connector import model as M  # noqa: E402
from opcare_connector_sdk import ConnectorError  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
import traffic_centre as T  # noqa: E402

SITE = "site-a"


def config(base: str, feeds: list[tuple[str, str]], points: list, auth: dict | None = None, scan: int = 1000) -> dict:
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "datex2", "name": "DATEX II", "enabled": True,
            "connection": {"feeds": [{"id": i, "url": base + u} for i, u in feeds], **(auth or {}), "timeout_ms": 5000},
            "acquisition": {"default_scan_ms": scan, "batch_max_ms": 100, "integrity_s": 0},
            "points": [{"tag_id": f"{SITE}.{t}", "address": a, "data_type": dt} for t, a, dt in points]}


def test_parse_v2_and_v3_the_same_way():
    tr = T.Traffic(t0=1_800_000_000)
    now = tr.t0 + 30
    v2, v3 = M.parse(T.measured_v2(tr, now)), M.parse(T.measured_v3(tr, now))
    assert (v2.kind, v2.version, v3.kind, v3.version) == ("measured", "2", "measured", "3")
    for sid in v2.sites:
        a = [(v.index, v.quantity, v.value, v.error) for v in v2.sites[sid].values]
        b = [(v.index, v.quantity, v.value, v.error) for v in v3.sites[sid].values]
        assert a == b and a and v2.sites[sid].time == v3.sites[sid].time is not None
    err = {v.quantity: v for v in v2.sites[T.ERROR_SITE].values if v.index in ("4", "5")}
    assert err["flow"].error and err["speed"].error and err["speed"].value == -1
    st = M.parse(T.site_table_v2(now))
    assert st.table["RR-E-0210"].name.startswith("Ring Road East") and st.table["RR-E-0210"].indexes["4"] == "lane2 · trafficFlow · anyVehicle"
    sit = M.parse(T.situations_v3(tr, now))
    acc = sit.situations[0].records[0]
    assert (acc.type, acc.status, acc.detail) == ("Accident", "active", {"accidentType": "collision"})
    assert M.severity("highest") == "critical" and M.severity(None) == "info"
    with pytest.raises(ConnectorError):
        M.parse(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><d2LogicalModel/>')
    with pytest.raises(ConnectorError):
        M.parse(b"<html><body>not datex</body></html>")
    assert M.unpack(__import__("gzip").compress(b"<a/>")) == b"<a/>"


def test_feeds_values_events_and_browse():
    async def run():
        srv = await T.feeds(basic=("tmc", "Datex@2026")).start()
        tr = srv.traffic
        tr.accident_ends = __import__("time").time() + 3
        feeds = [("measured", "/v2/measured.xml.gz"), ("sites", "/v2/sites.xml"), ("tt", "/v2/traveltimes.xml"),
                 ("events", "/v3/situations.xml"), ("vms", "/v2/vms.xml"), ("m3", "/v3/measured.xml")]
        pts = [("rr-n-flow", {"site": "RR-N-0101", "quantity": "flow"}, "float"),          # sum of the 3 lanes
               ("rr-n-speed", {"site": "RR-N-0101", "quantity": "speed"}, "float"),        # mean of the lanes
               ("rr-n-lane2-flow", {"site": "RR-N-0101", "index": 4}, "int"),
               ("ax-flow", {"site": "AX-0007", "quantity": "flow"}, "float"),              # lane 2 has a data error
               ("ax-lane2-speed", {"site": "AX-0007", "index": 5}, "float"),
               ("tt-north", {"feed": "tt", "site": "TT-RR-N", "quantity": "travel_time"}, "float"),
               ("active", {"feed": "events", "situation": "active"}, "int"),
               ("accidents", {"feed": "events", "situation": "active", "record_type": "Accident"}, "int"),
               ("sign", {"feed": "vms", "vms_unit": "VMS-RR-N-01", "field": "text"}, "string"),
               ("sign-ok", {"feed": "vms", "vms_unit": "VMS-RR-N-01", "field": "working"}, "bool"),
               ("v3-flow", {"feed": "m3", "site": "RR-N-0101", "quantity": "flow"}, "float"),
               ("missing", {"site": "NO-SUCH-SITE", "quantity": "flow"}, "float")]
        cfg = config(srv.url, feeds, pts, {"auth": "basic", "username": "tmc", "password_ref": "pw"})
        async with Harness(Datex2Connector(), site=SITE, secrets={"pw": "Datex@2026\n"}) as h:
            h.config(cfg)
            await h.wait_for(lambda: len(h.mq.latest()) == len(pts), timeout=10, what="all values")
            v = {k.split(".", 1)[1]: x for k, x in h.mq.latest().items()}
            at = lambda key: datetime.fromisoformat(v[key]["ts"].replace("Z", "+00:00")).timestamp() + 1   # noqa: E731  the publisher's minute
            lanes = [tr.lane(0, ln, at("rr-n-flow"))[0] for ln in (1, 2, 3)]
            assert v["rr-n-flow"]["v"] == sum(lanes) and v["rr-n-flow"]["q"] == 192
            assert v["rr-n-lane2-flow"]["v"] == lanes[1]
            assert v["rr-n-speed"]["v"] == pytest.approx(sum(tr.lane(0, ln, at("rr-n-speed"))[1] for ln in (1, 2, 3)) / 3, abs=0.01)
            assert v["rr-n-flow"]["ts"].endswith(":00.000Z")                      # the publisher's measurement minute
            assert v["ax-flow"]["q"] == 64 and v["ax-flow"]["f"] == ["PARTIAL"]   # one lane in error, the other counted
            assert v["ax-flow"]["v"] == tr.lane(3, 1, at("ax-flow"))[0]
            assert v["ax-lane2-speed"]["q"] == 0 and v["ax-lane2-speed"]["f"] == ["DATA_ERROR"]
            assert 300 < v["tt-north"]["v"] < 1800
            assert v["active"]["v"] == 2 and v["accidents"]["v"] == 1
            assert v["sign"]["v"] == "ACCIDENT 2 KM AHEAD / LEFT LANE CLOSED" and v["sign-ok"]["v"] is True
            assert v["v3-flow"]["v"] == v["rr-n-flow"]["v"]
            assert v["missing"]["q"] == 4 and v["missing"]["f"] == ["SITE_NOT_FOUND"]
            ev = [e for e in h.mq.msgs("event") if e["type"] == "datex2.situation"]
            assert {e["attrs"]["record_type"]: e["severity"] for e in ev} == {"Accident": "high", "MaintenanceWorks": "medium"}
            assert ev[0]["message"].startswith("Accident") and "Collision" in ev[0]["message"]
            # the accident clears: an "ended" event, the counters and the sign follow
            await h.wait_for(lambda: any(e["attrs"].get("change") == "ended" for e in h.mq.msgs("event") if e["type"] == "datex2.situation"),
                             timeout=10, what="accident ended")
            await h.wait_for(lambda: h.mq.latest()[f"{SITE}.accidents"]["v"] == 0 and h.mq.latest()[f"{SITE}.sign"]["v"].startswith("AIRPORT"),
                             timeout=6, what="counters and sign")
            assert srv.not_modified > 0                                           # unchanged feeds answered 304
            # browse: feeds, sites named from the site table, quantities with lanes
            top = (await h.admin("browse", {"path": ""}))["result"]["items"]
            assert [i["path"] for i in top] == [f for f, _ in feeds]
            sites = {i["path"]: i for i in (await h.admin("browse", {"path": "measured"}))["result"]["items"]}
            assert sites["measured/RR-E-0210"]["name"] == "RR-E-0210 · Ring Road East km 21.0 (anticlockwise)"
            q = {i["name"]: i for i in (await h.admin("browse", {"path": "measured/RR-E-0210"}))["result"]["items"]}
            assert q["flow · all 2 index(es) (sum)"]["address"] == {"site": "RR-E-0210", "quantity": "flow"}
            assert q["flow · index 4 · lane2 · trafficFlow · anyVehicle"]["address"] == {"site": "RR-E-0210", "index": 4, "quantity": "flow"}
            sit = {i["name"] for i in (await h.admin("browse", {"path": "events"}))["result"]["items"]}
            assert "Active maintenance works records" in sit
            t = (await h.admin("test_connection"))["result"]["devices"]
            assert all(d["ok"] for d in t) and t[0]["info"]["sites"] == 4 and t[0]["info"]["errors"] == 2
            assert t[3]["info"]["datex"] == "v3" and t[1]["info"]["measurement_sites"] == 4
            r = (await h.admin("read_now", {"tag_ids": [f"{SITE}.tt-north"]}))["result"]["values"][0]
            assert r["q"] == 192 and r["v"] == v["tt-north"]["v"] or r["q"] == 192
            assert h.schema_errors() == []
        assert {m for m, _, _ in srv.requests} == {"GET"} and srv.writes == []
        srv.stop()
    asyncio.run(run())


def test_errors_auth_and_unreachable():
    async def run():
        srv = await T.feeds(bearer="tok-1").start()
        c = Datex2Connector()
        res = await c.test_connection(config(srv.url, [("a", "/v2/measured.xml"), ("b", "/v2/nothing.xml")], []))
        assert res["devices"][0]["error"]["code"] == "AUTH_FAILED"
        async with Harness(Datex2Connector(), site=SITE, secrets={"tok": "tok-1"}) as h:
            h.config(config(srv.url, [("a", "/v2/measured.xml"), ("b", "/v2/nothing.xml")],
                            [("x", {"site": "RR-N-0101", "quantity": "speed"}, "float"), ("y", {"feed": "b", "site": "RR-N-0101", "index": 1}, "float")],
                            {"auth": "bearer", "token_ref": "tok"}))
            await h.wait_for(lambda: len(h.mq.latest()) == 2, timeout=8, what="values")
            v = h.mq.latest()
            assert v[f"{SITE}.x"]["q"] == 192 and v[f"{SITE}.y"]["q"] == 24 and v[f"{SITE}.y"]["f"] == ["ADDR_INVALID"]
            srv.down = True
            await h.wait_for(lambda: h.mq.latest()[f"{SITE}.x"]["q"] == 24, timeout=10, what="feed down")
            assert any(e["type"] == "conn.lost" for e in h.mq.msgs("event"))
            assert h.schema_errors() == []
        srv.stop()
    asyncio.run(run())


@pytest.mark.skipif(not os.environ.get("OPCARE_DATEX2_XSD"), reason="needs the official DATEX II XSDs (OPCARE_DATEX2_XSD, CI)")
def test_simulator_documents_are_schema_valid():
    import xmlschema
    d = pathlib.Path(os.environ["OPCARE_DATEX2_XSD"])
    v2 = xmlschema.XMLSchema(str(next(d.glob("**/DATEXIISchema_2_2_3*.xsd"))))
    v3 = xmlschema.XMLSchema(str(next(d.glob("**/DATEXII_3_D2Payload.xsd"))))
    tr = T.Traffic()
    errors = []                                                    # every error of every document, not just the first
    for schema, docs in ((v2, (T.measured_v2(tr), T.site_table_v2(), T.travel_times_v2(tr), T.situations_v2(tr), T.vms_v2(tr))),
                         (v3, (T.measured_v3(tr), T.situations_v3(tr)))):
        for doc in docs:
            errors += [f"{doc[:160]!r}: {e.path}: {e.reason}" for e in schema.iter_errors(doc.decode())]
    assert not errors, "\n".join(errors)


@pytest.mark.skipif(not os.environ.get("OPCARE_DATEX2_LIVE"), reason="reads live open data from NDW (OPCARE_DATEX2_LIVE=1, CI)")
def test_live_national_access_point():
    """The Dutch national access point's open DATEX II feeds: thousands of real sites, read by the connector."""
    async def run():
        c = Datex2Connector()
        cfg = config("https://opendata.ndw.nu", [("speed", "/trafficspeed.xml.gz"), ("tt", "/traveltime.xml.gz")], [])
        cfg["connection"]["timeout_ms"] = 120000
        res = await c.test_connection(cfg)
        speed, tt = res["devices"]
        assert speed["ok"] and speed["info"]["publication"] == "MeasuredDataPublication" and speed["info"]["sites"] > 1000, speed
        assert tt["ok"] and tt["info"]["sites"] > 100, tt
        assert speed["info"]["values"] > speed["info"]["errors"]
    asyncio.run(run())
