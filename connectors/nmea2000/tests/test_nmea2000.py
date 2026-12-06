"""NMEA 2000 connector tests: PGN decoding (not-available values, lookups, text, units), the Actisense BST codec, and the
connector end to end against tools/simulators/marine_sim.py through a Yacht Devices RAW gateway (TCP and UDP) and an
Actisense NGT-1 (TCP): values by PGN, field and instance, fast packets, devices from address claims and product
information (ISO request only when allowed), browse, read_now, unreachable network, read-only.

Independent decoder, test-only: canboat's analyzer (Apache-2.0; CI builds it and sets CANBOAT_ANALYZER) decodes the
same messages and must agree.

Run from the repository root:  python -m pytest connectors/nmea2000/tests -q
"""
import asyncio
import json
import os
import pathlib
import socket
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/nmea2000", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import ALLOW, ConnectorError, ReadOnlyGuard  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from marine_sim import NmeaNetwork  # noqa: E402
from nmea2000_connector import Nmea2000Connector  # noqa: E402
from nmea2000_connector import pgns as P  # noqa: E402
from nmea2000_connector.link import BstParser, Message, bst_frame, bst_n2k  # noqa: E402

SITE = "hq-cairo"
POINTS = [("latitude", {"pgn": 129025, "field": "latitude"}, "float"), ("sog", {"pgn": 129026, "field": "sog"}, "float"),
          ("port-rpm", {"pgn": 127488, "field": "speed", "instance": 0}, "float"), ("stbd-rpm", {"pgn": 127488, "field": "speed", "instance": 1}, "float"),
          ("stbd-hours", {"pgn": 127489, "field": "total_hours", "instance": 1}, "float"),
          ("stbd-oil", {"pgn": 127489, "field": "oil_temperature", "instance": 1}, "float"),
          ("fuel-1", {"pgn": 127505, "field": "level", "instance": 1, "match": {"fluid_type": "fuel"}}, "float"),
          ("water-0", {"pgn": 127505, "field": "level", "instance": 0, "match": {"fluid_type": "fresh water"}}, "float"),
          ("house-volts", {"pgn": 127508, "field": "voltage", "instance": 0}, "float"), ("satellites", {"pgn": 129029, "field": "satellites"}, "int"),
          ("fix", {"pgn": 129029, "field": "method"}, "string"), ("depth", {"pgn": 128267, "field": "depth"}, "float"),
          ("wind", {"pgn": 130306, "field": "wind_speed"}, "float"), ("engine-room", {"pgn": 130312, "field": "temperature", "instance": 0}, "float"),
          ("heading-raw", {"pgn": 127250, "start_bit": 8, "length": 16, "factor": 0.0001, "offset": 0}, "float")]


def cfg(conn, points=POINTS, scan=300):
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "nmea2000", "name": "MV Opcare Pioneer", "enabled": True,
            "connection": conn, "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "default_scan_ms": scan},
            "points": [{"tag_id": f"{SITE}.n2k.{n}", "address": a, "data_type": dt} for n, a, dt in points]}


def test_pgn_decoding_and_bst():
    eng = P.decode(127489, P.encode(127489, {"instance": 1, "oil_pressure": 410, "oil_temperature": 96.5, "temperature": 82.3, "fuel_rate": 61.5,
                                             "total_hours": 8123.5, "load": 68}))
    assert eng["instance"] == 1 and eng["oil_pressure"] == 410 and abs(eng["oil_temperature"] - 96.5) < 0.06 and eng["total_hours"] == 8123.5
    assert eng["alternator_potential"] is None and eng["torque"] is None                       # not sent: not available
    tank = P.decode(127505, P.encode(127505, {"instance": 2, "fluid_type": "black water", "level": 33.3, "capacity": 900}))
    assert tank == {"instance": 2, "fluid_type": "black water", "level": 33.3, "capacity": 900.0}
    assert P.decode(129025, bytes.fromhex("FFFFFF7FFFFFFF7F")) == {"latitude": None, "longitude": None}
    wind = P.decode(130306, P.encode(130306, {"wind_speed": 20.0, "wind_angle": 270.0, "reference": "true (boat)"}))
    assert abs(wind["wind_speed"] - 20) < 0.02 and abs(wind["wind_angle"] - 270) < 0.01 and wind["reference"] == "true (boat)"
    info = P.decode(126996, P.encode(126996, {"nmea2000_version": 2.1, "product_code": 7, "model_id": "YDWG-02", "software_version": "1.70"}))
    assert info["model_id"] == "YDWG-02" and info["serial_code"] is None and info["nmea2000_version"] == 2.1
    assert P.decode(99999, b"\x00") is None
    m = Message(129029, 3, 255, 3, bytes(range(16)) + b"\x10\x10\x02", 1700000000.0)
    out = BstParser().feed(b"junk" + bst_n2k(m) + bst_frame(0xA1, b"\x11\x02\x00"))
    assert out[0][0] == 0x93 and out[0][1][11:] == m.data and out[1] == (0xA1, b"\x11\x02\x00")      # DLE stuffing round trip
    p = BstParser()
    bad = bytearray(bst_n2k(m))
    bad[6] ^= 0x01
    assert p.feed(bytes(bad)) == [] and p.bad == 1


def test_values_devices_and_read_only_through_ydwg_and_actisense():
    async def run():
        net = await NmeaNetwork(period_s=0.1).start()
        try:
            for adapter in ("ydraw", "actisense"):
                conn = {"adapter": adapter, "transport": "tcp", "host": "127.0.0.1", "port": net.ports[adapter]}
                async with Harness(Nmea2000Connector(), site=SITE) as h:
                    res = (await h.admin("test_connection", {"config": cfg(conn)}, timeout_ms=15000))["result"]["devices"][0]
                    assert res["ok"] and res["info"]["devices"] == 5 and res["info"]["not_heard"] == [], res
                    pg = (await h.admin("browse", {"config": cfg(conn), "path": "pgns", "listen_s": 2}))["result"]["items"]
                    names = [i["name"] for i in pg]
                    assert "127505 · Fluid level · instance 1 (fuel)" in names and "127488 · Engine parameters, rapid update · instance 1" in names
                    eng = {i["address"]["field"]: i for i in (await h.admin("browse", {"config": cfg(conn), "path": "pgn:127489:1", "listen_s": 2}))["result"]["items"]}
                    assert eng["oil_pressure"]["info"]["unit"] == "kPa" and eng["oil_pressure"]["address"] == {"pgn": 127489, "instance": 1, "field": "oil_pressure"}
                    devs = (await h.admin("browse", {"config": cfg(conn), "path": "devices", "listen_s": 2}))["result"]["items"]
                    assert len(devs) == 5 and all("model" not in d["name"] for d in devs)
                    h.config(cfg(conn))
                    await h.wait_for(lambda: len(h.mq.latest()) == len(POINTS), 10, "values")
                    v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
                    assert 31.2 < v["latitude"]["v"] < 31.3 and 7.5 < v["sog"]["v"] < 9.5
                    assert 1600 < v["port-rpm"]["v"] < 1700 and v["stbd-rpm"]["v"] != v["port-rpm"]["v"]
                    assert 8135 < v["stbd-hours"]["v"] < 8137 and 70 < v["fuel-1"]["v"] < 75 and v["water-0"]["v"] == 63.0
                    assert 26 < v["house-volts"]["v"] < 27 and v["satellites"]["v"] == 12 and v["fix"]["v"] == "GNSS fix"
                    assert 15 < v["depth"]["v"] < 21 and 37 < v["engine-room"]["v"] < 40 and 0 <= v["heading-raw"]["v"] < 6.3
                    got = (await h.admin("read_now", {"addresses": [{"address": {"pgn": 127489, "field": "oil_pressure", "instance": 0}}]}))["result"]["values"]
                    assert got[0]["v"] == 410.0
                    assert h.schema_errors() == []
            assert net.requests == [] and net.refused == []                       # requests are off by default
            assert set(net.received) == {"actisense receive all"}                     # the gateway setup only
            # with allow_requests, browse "devices" asks for address claims and product information
            conn = {"adapter": "ydraw", "transport": "tcp", "host": "127.0.0.1", "port": net.ports["ydraw"], "allow_requests": True}
            async with Harness(Nmea2000Connector(), site=SITE) as h:
                devs = {d["path"]: d for d in (await h.admin("browse", {"config": cfg(conn), "path": "devices", "listen_s": 2}))["result"]["items"]}
                assert devs["devices/10"]["name"] == "Opcare twin engine gateway (sim) (address 10)" and devs["devices/10"]["info"]["serial"] == "OPC-010-2026"
            assert net.requests == [60928, 126996] and net.refused == []
        finally:
            net.stop()
    asyncio.run(run())


def test_udp_gateway_silence_validation_and_guard():
    async def run():
        u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        u.bind(("127.0.0.1", 0))
        local = u.getsockname()[1]
        u.close()
        net = await NmeaNetwork(period_s=0.1).start(udp_to=("127.0.0.1", local))
        try:
            conn = {"adapter": "ydraw", "transport": "udp", "host": "127.0.0.1", "port": 1456, "local_port": local, "silence_s": 2}
            async with Harness(Nmea2000Connector(), site=SITE) as h:
                h.config(cfg(conn, POINTS[:3]))
                await h.wait_for(lambda: len(h.mq.latest()) == 3, 10, "values over UDP")
                net.task.cancel()                                                   # the network goes quiet
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.n2k.latitude"]["q"] == 24, 6, "network unreachable")
        finally:
            net.stop()
        errs = await Nmea2000Connector().validate(cfg({"adapter": "ydraw", "host": "x", "port": 1}, [
            ("a", {"pgn": 127488, "field": "rpm"}, "float"), ("b", {"pgn": 129025, "field": "latitude", "instance": 1}, "float"),
            ("c", {"pgn": 65280, "field": "x"}, "float"), ("d", {"pgn": 129029, "field": "method"}, "float")]))
        assert any("no field 'rpm'" in e for e in errs) and any("no instance field" in e for e in errs)
        assert any("no built-in fields" in e for e in errs) and any("is text" in e for e in errs)
        g = ReadOnlyGuard("nmea2000", ALLOW["nmea2000"])
        for req in ("COMMAND", "SEND_PGN", "WRITE_FIELDS"):
            with pytest.raises(ConnectorError, match="read-only"):
                g.check(req)
    asyncio.run(run())


@pytest.mark.skipif(not os.environ.get("CANBOAT_ANALYZER"), reason="canboat's analyzer (CI builds it and sets CANBOAT_ANALYZER)")
def test_canboat_analyzer_agrees():
    """Messages from the simulator, in canboat's plain format, decoded by canboat's analyzer and by us."""
    msgs = []

    async def collect():
        net = await NmeaNetwork(period_s=0.05).start()
        try:
            from nmea2000_connector.link import open_link
            link = await open_link({"adapter": "ydraw", "transport": "tcp", "host": "127.0.0.1", "port": net.ports["ydraw"]}, ReadOnlyGuard("nmea2000", ALLOW["nmea2000"]))
            end = time.monotonic() + 2
            while time.monotonic() < end:
                msgs.append(await asyncio.wait_for(link.recv(), 2))
            await link.close()
        finally:
            net.stop()
    asyncio.run(collect())
    lines = [f"2026-12-06-10:00:00.{i % 1000:03d},{m.priority},{m.pgn},{m.source},{m.dest},{len(m.data)}," + ",".join(f"{b:02x}" for b in m.data)
             for i, m in enumerate(msgs)]
    out = subprocess.run([os.environ["CANBOAT_ANALYZER"], "-json", "-nv"], input="\n".join(lines) + "\n", capture_output=True, text=True, timeout=60).stdout
    theirs = [json.loads(x) for x in out.splitlines() if x.startswith("{")]
    checks = {129025: {"latitude": "Latitude", "longitude": "Longitude"}, 127488: {"speed": "Speed"}, 128267: {"depth": "Depth"},
              127505: {"level": "Level"}, 129029: {"satellites": "Number of SVs", "latitude": "Latitude"}, 127489: {"fuel_rate": "Fuel Rate"}}
    compared = 0
    for m, t in zip([m for m in msgs if m.pgn in P.PGNS], [t for t in theirs if t.get("pgn") in P.PGNS]):
        assert m.pgn == t["pgn"]
        ours = P.decode(m.pgn, m.data)
        for k, name in checks.get(m.pgn, {}).items():
            tv = t["fields"].get(name)
            if isinstance(tv, (int, float)) and ours.get(k) is not None:
                assert abs(ours[k] - tv) <= max(1e-6, abs(tv) * 1e-3), (m.pgn, k, ours[k], tv)
                compared += 1
    assert compared > 50, compared
