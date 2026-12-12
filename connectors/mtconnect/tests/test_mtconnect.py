"""MTConnect connector tests with tools/simulators/mtconnect_agent.py: probe / current / sample streams (multipart, heartbeats),
sample polling, an agent restart, a buffer overrun, conditions with native codes, DATA_SET entries, TIME_SERIES, two
devices with one becoming UNAVAILABLE, the SHDR adapter mode, browse, test_connection and the read-only rule (GET only;
`* PING` only to adapters).

Interoperability (CI): the MTConnect C++ reference agent (cppagent, Apache-2.0, Docker image mtconnect/agent) is fed by
the simulator's SHDR adapter and read by the connector; set OPCARE_MTCONNECT_CPPAGENT=http://127.0.0.1:5000/ (the agent
is configured with tests/cppagent/, adapter on 127.0.0.1:7878).

Run from the repository root:  python -m pytest connectors/mtconnect/tests -q
"""
import asyncio
import functools
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/mtconnect", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from mtconnect_agent import MTConnectAgent, ShdrAdapter  # noqa: E402
from mtconnect_connector import MTConnectConnector  # noqa: E402
from mtconnect_connector import model as M  # noqa: E402
from opcare_connector_sdk import Q  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402

SITE = "plant-a"
VMC = "VMC-3Axis"


def sync(f):
    @functools.wraps(f)
    def run():
        asyncio.run(asyncio.wait_for(f(), 120))
    return run


def cfg(conn, points, rev=1, scan=500):
    return {"spec": "1.0", "revision": rev, "site": SITE, "source_id": "src-test", "type": "mtconnect", "name": "Machine shop", "enabled": True,
            "connection": conn, "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "default_scan_ms": scan},
            "points": [{"tag_id": f"{SITE}.cnc.{n.replace('_', '-')}", "address": a, "data_type": dt} for n, a, dt in points]}


def latest(h):
    return {k.split(".")[-1].replace("-", "_"): v for k, v in h.mq.latest().items()}


async def adm(h, op, args=None):
    r = await h.admin(op, args, 15000)
    return r.get("result", r)


POINTS = [
    ("avail", {"device": VMC, "data_item": "avail"}, "string"),
    ("execution", {"device": VMC, "data_item": "execution"}, "string"),
    ("parts", {"device": VMC, "data_item": "PartCount"}, "float"),                       # by name
    ("x", {"device": VMC, "data_item": "Xact"}, "float"),
    ("rpm", {"device": "opcare-vmc-01", "data_item": "Srpm"}, "float"),                  # device by uuid
    ("temp_cond", {"device": VMC, "data_item": "Stemp_cond"}, "string"),
    ("temp_level", {"device": VMC, "data_item": "Stemp_cond"}, "float"),
    ("temp_msg", {"device": VMC, "data_item": "Stemp_cond", "field": "message"}, "string"),
    ("macro500", {"device": VMC, "data_item": "macros", "entry": "#500"}, "float"),
    ("vib_max", {"device": VMC, "data_item": "Svib", "series": "max"}, "float"),
    ("power", {"device": VMC, "data_item": "power"}, "float"),
    ("lathe_avail", {"device": "Lathe-2", "data_item": "avail"}, "string"),
    ("lathe_parts", {"device": "Lathe-2", "data_item": "l_part_count"}, "float"),
    ("nothing", {"device": VMC, "data_item": "no_such_item"}, "float"),
]


def test_model():
    v13 = ('<MTConnectStreams xmlns="urn:mtconnect.org:MTConnectStreams:1.3"><Header instanceId="7" firstSequence="5" lastSequence="9" '
           'nextSequence="10"/><Streams><DeviceStream name="M" uuid="u"><ComponentStream component="Path" componentId="p">'
           '<Events><Execution dataItemId="e" timestamp="2024-05-01T10:00:00.123456Z" sequence="6">ACTIVE</Execution>'
           '<PartCount dataItemId="pc" timestamp="2024-05-01T10:00:01Z" sequence="7">UNAVAILABLE</PartCount></Events>'
           '<Condition><Fault dataItemId="c" timestamp="2024-05-01T10:00:02Z" sequence="8" type="SYSTEM" nativeCode="E42">Door open</Fault>'
           '<Warning dataItemId="c" timestamp="2024-05-01T10:00:03Z" sequence="9" type="SYSTEM" nativeCode="W1">Oil low</Warning></Condition>'
           '</ComponentStream></DeviceStream></Streams></MTConnectStreams>')
    s = M.parse_streams(v13)
    assert (s.instance_id, s.first, s.next) == ("7", 5, 10) and [o.value for o in s.observations[:2]] == ["ACTIVE", None]
    c = M.Conditions()
    for o in s.observations[2:]:
        c.update(o.level, o.native_code, o.value)
    assert c.worst() == ("FAULT", "E42", "Door open") and len(c.active) == 2
    c.update("NORMAL", "E42", "")
    assert c.worst() == ("WARNING", "W1", "Oil low")
    c.update("NORMAL", "", "")
    assert c.level() == "NORMAL"
    with pytest.raises(Exception) as e:
        M.parse_streams('<MTConnectError xmlns="urn:mtconnect.org:MTConnectError:2.0"><Header instanceId="1"/><Errors>'
                        '<Error errorCode="OUT_OF_RANGE">from too small</Error></Errors></MTConnectError>')
    assert e.value.mtc_code == "OUT_OF_RANGE"
    ts, e2 = M.parse_shdr("2024-01-01T00:00:00.000Z|Xact|1.5|execution|ACTIVE", {})
    assert e2 == [("Xact", "1.5", {}), ("execution", "ACTIVE", {})]
    _, e3 = M.parse_shdr("|htemp|FAULT|HTEMP|1|HIGH|Oil temperature high", {})
    assert e3[0][2]["level"] == "FAULT" and e3[0][1] == "Oil temperature high"
    _, e4 = M.parse_shdr("|vars|a=1 b={c=2 d=3} e='x y'", {"vars": "table"})
    assert e4[0][1] == {"a": "1", "b": {"c": "2", "d": "3"}, "e": "x y"}
    _, e5 = M.parse_shdr("|vib|3|100|1 2 3", {"vib": "time_series"})
    assert e5[0][1] == ["1", "2", "3"]


@sync
async def test_agent_streaming():
    a = await MTConnectAgent(period_s=0.2).start()
    try:
        conn = MTConnectConnector()
        h = Harness(conn, site=SITE)
        async with h:
            h.config(cfg({"url": a.url, "interval_ms": 200, "heartbeat_ms": 1000}, POINTS))
            want = {n for n, _, _ in POINTS}
            await h.wait_for(lambda: want <= set(latest(h)), 10)
            v = latest(h)
            assert v["avail"]["v"] == "AVAILABLE" and v["execution"]["v"] in ("ACTIVE", "READY", "STOPPED") and v["parts"]["v"] >= 0
            assert -100 <= v["x"]["v"] <= 100 and v["macro500"]["v"] == 12.5 and v["vib_max"]["v"] <= 0.01 and v["lathe_avail"]["v"] == "AVAILABLE"
            assert v["temp_cond"]["v"] in ("NORMAL", "WARNING") and v["temp_level"]["v"] in (0, 1) and v["nothing"]["q"] == Q.BAD_CONFIG_ERROR
            assert v["x"]["ts"].startswith("20")                                                   # the agent's time stamp
            n0 = sum(1 for m in h.mq.values() if m["t"].endswith(".x"))
            await h.wait_for(lambda: sum(1 for m in h.mq.values() if m["t"].endswith(".x")) >= n0 + 5, 5)   # streamed changes
            assert sum(1 for m, _ in a.requests if m == "GET") <= 4                                 # probe, current, one stream
            # a lathe that becomes unavailable
            a.machine.unavailable_lathe = True
            await h.wait_for(lambda: latest(h)["lathe_parts"]["q"] == Q.BAD and "UNAVAILABLE" in latest(h)["lathe_parts"].get("f", []), 5)
            # the spindle condition goes to WARNING and back
            a.machine.t0 -= (31 - (__import__("time").time() - a.machine.t0) % 40) % 40
            await h.wait_for(lambda: latest(h)["temp_cond"]["v"] == "WARNING" and latest(h)["temp_msg"]["v"] == "Spindle temperature high", 10)
            # a restart: probe and current again
            a.restart()
            await h.wait_for(lambda: any(e["type"] == "mtconnect.agent_restarted" for e in h.mq.msgs("event")), 10)
            await h.wait_for(lambda: conn.instance == a.instance, 10)
            res = await adm(h, "test_connection", {"config": cfg({"url": a.url}, POINTS)})
            d = {x["id"]: x for x in res["devices"]}
            assert d[VMC]["ok"] and d[VMC]["info"]["version"] == "2.2" and d[VMC]["info"]["points_found"] == "10 of 11"
            assert d["opcare-vmc-01"]["ok"] and d["Lathe-2"]["info"]["availability"] == "UNAVAILABLE"
            top = await adm(h, "browse", {"path": ""})
            assert [i["name"] for i in top["items"]] == [VMC, "Lathe-2"]
            dev = await adm(h, "browse", {"path": VMC})
            assert {"avail", "Controller", "Axes", "Systems"} <= {i["name"] for i in dev["items"]}
            rot = await adm(h, "browse", {"path": f"{VMC}/Axes/Rotary[C]"})
            srpm = next(i for i in rot["items"] if i["name"] == "Srpm")
            assert srpm["address"] == {"device": VMC, "data_item": "Srpm"} and srpm["data_type"] == "float" and srpm["info"]["unit"] == "REVOLUTION/MINUTE"
            rn = await adm(h, "read_now", {"addresses": [{"address": {"device": VMC, "data_item": "program"}, "data_type": "string"}]})
            assert rn["values"][0]["v"] == "O1234-BRACKET"
            diag = (await adm(h, "get_diagnostics"))["connector"]
            assert diag["restarts"] >= 1 and diag["parts"] > 3
        assert a.writes == [] and h.schema_errors() == []
    finally:
        a.stop()


@sync
async def test_polling_and_buffer_overrun():
    a = await MTConnectAgent(version="1.3", buffer=40, period_s=0.1).start()
    try:
        h = Harness(MTConnectConnector(), site=SITE)
        async with h:
            pts = [("x", {"device": VMC, "data_item": "Xact"}, "float"), ("parts", {"device": VMC, "data_item": "part_count"}, "float")]
            h.config(cfg({"url": a.url, "streaming": False, "count": 5}, pts, scan=2500))       # 40 observations, 5 per poll: it falls behind
            await h.wait_for(lambda: {"x", "parts"} <= set(latest(h)), 10)
            await h.wait_for(lambda: any(e["type"] == "mtconnect.gap" for e in h.mq.msgs("event")), 15)
            assert latest(h)["x"]["q"] == Q.GOOD and not any("interval" in t for _, t in a.requests)
            bad = await adm(h, "test_connection", {"config": cfg({"url": a.url, "device": "Mill-9"}, [])})
            assert not bad["devices"][0]["ok"] and "NO_DEVICE" in bad["devices"][0]["error"]["message"]
        assert a.writes == [] and h.schema_errors() == []
    finally:
        a.stop()


@sync
async def test_shdr_adapter():
    s = await ShdrAdapter(period_s=0.2, heartbeat_ms=1000).start()
    try:
        h = Harness(MTConnectConnector(), site=SITE)
        async with h:
            pts = [("x", {"key": "Xact"}, "float"), ("execution", {"key": "execution"}, "string"),
                   ("temp_cond", {"key": "Stemp_cond", "kind": "condition"}, "string"),
                   ("macro500", {"key": "macros", "kind": "data_set", "entry": "#500"}, "float"),
                   ("vib", {"key": "Svib", "kind": "time_series", "series": "mean"}, "float")]
            h.config(cfg({"mode": "adapter", "host": "127.0.0.1", "port": s.port, "heartbeat_ms": 1000}, pts))
            await h.wait_for(lambda: {"x", "execution", "temp_cond", "macro500", "vib"} <= set(latest(h)), 10)
            v = latest(h)
            assert v["temp_cond"]["v"] in ("NORMAL", "WARNING") and v["macro500"]["v"] == 12.5 and abs(v["vib"]["v"]) <= 0.01
            await asyncio.sleep(2.5)                                                              # heartbeats keep it alive
            assert latest(h)["x"]["q"] == Q.GOOD
            br = await adm(h, "browse", {"path": "", "listen_s": 1})
            keys = {i["name"]: i for i in br["items"]}
            assert keys["Stemp_cond"]["address"]["kind"] == "condition" and keys["Xact"]["data_type"] == "float"
            res = await adm(h, "test_connection", {"config": cfg({"mode": "adapter", "host": "127.0.0.1", "port": s.port}, pts)})
            assert res["devices"][0]["ok"] and res["devices"][0]["info"]["pong"] and res["devices"][0]["info"]["points_found"] == "5 of 5"
            diag = (await adm(h, "get_diagnostics"))["connector"]
            assert diag["adapter"]["shdrVersion"] == "2"
        assert set(s.received) == {"* PING"} and h.schema_errors() == []
    finally:
        s.stop()


@pytest.mark.skipif(not os.environ.get("OPCARE_MTCONNECT_CPPAGENT"), reason="the C++ reference agent runs in CI (docker image mtconnect/agent)")
@sync
async def test_interop_cppagent():
    """cppagent, fed by the simulator's SHDR adapter on 127.0.0.1:7878, read by the connector (stream and polling)."""
    url = os.environ["OPCARE_MTCONNECT_CPPAGENT"]
    s = await ShdrAdapter(period_s=0.2).start("127.0.0.1", 7878)
    try:
        h = Harness(MTConnectConnector(), site=SITE)
        async with h:
            pts = [("avail", {"device": VMC, "data_item": "avail"}, "string"), ("x", {"device": VMC, "data_item": "Xact"}, "float"),
                   ("execution", {"device": VMC, "data_item": "execution"}, "string"), ("temp_cond", {"device": VMC, "data_item": "Stemp_cond"}, "string"),
                   ("macro500", {"device": VMC, "data_item": "macros", "entry": "#500"}, "float"),
                   ("vib", {"device": VMC, "data_item": "Svib", "series": "max"}, "float")]
            h.config(cfg({"url": url, "interval_ms": 200}, pts))
            await h.wait_for(lambda: {"avail", "x", "execution", "temp_cond", "macro500", "vib"} <= set(latest(h))
                             and latest(h)["x"]["q"] == Q.GOOD and latest(h)["avail"]["v"] == "AVAILABLE", 60)
            assert latest(h)["macro500"]["v"] == 12.5 and latest(h)["temp_cond"]["v"] in ("NORMAL", "WARNING")
            n0 = sum(1 for m in h.mq.values() if m["t"].endswith(".x"))
            await h.wait_for(lambda: sum(1 for m in h.mq.values() if m["t"].endswith(".x")) >= n0 + 5, 10)
            res = await adm(h, "test_connection", {"config": cfg({"url": url}, pts)})
            assert res["devices"][0]["ok"], res
            rot = await adm(h, "browse", {"path": f"{VMC}/Axes/Rotary[C]"})
            assert "Srpm" in {i["name"] for i in rot["items"]}
            h.config(cfg({"url": url, "streaming": False}, pts, rev=2, scan=500))
            await asyncio.sleep(1.5)
            n1 = sum(1 for m in h.mq.values() if m["t"].endswith(".x"))
            await h.wait_for(lambda: sum(1 for m in h.mq.values() if m["t"].endswith(".x")) >= n1 + 3, 10)
        assert h.schema_errors() == []
    finally:
        s.stop()
