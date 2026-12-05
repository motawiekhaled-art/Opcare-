"""Wired M-Bus connector tests: the record decoder (DIF / VIF tables, BCD, dates, units), link frames, the connector
end to end against tools/simulators/mbus_meters.py (primary and secondary addressing, multi-telegram meters, bus
searches, errors, read-only), over TCP and a "serial" line (pyserial's socket:// URL). Independent peers, test-only:
libmbus (BSD) tools read the simulator when LIBMBUS_BIN points at them; pyMeterBus (BSD) decodes the same frames.

Run from the repository root:  python -m pytest connectors/mbus/tests -q
"""
import asyncio
import os
import pathlib
import socket
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/mbus", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import ALLOW  # noqa: E402
from opcare_connector_sdk import mbus as M  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from mbus_connector import MbusConnector  # noqa: E402
from mbus_connector import link as L  # noqa: E402
from mbus_meters import MbusSegment  # noqa: E402

SITE = "hq-cairo"
DEVICES = [{"id": "elec", "name": "Pump house meter", "primary_address": 1}, {"id": "heat", "primary_address": 2},
           {"id": "water", "secondary_address": "33333333"}, {"id": "gas", "primary_address": 5}]
POINTS = [("elec", "energy", {"quantity": "energy"}, "float"), ("elec", "voltage", {"quantity": "voltage"}, "float"),
          ("elec", "energy-t2", {"quantity": "energy", "tariff": 2}, "float"),
          ("heat", "heat-energy", {"quantity": "energy"}, "float"), ("heat", "flow-temp", {"quantity": "flow_temperature"}, "float"),
          ("heat", "delta-t", {"quantity": "temperature_difference"}, "float"),          # in the second telegram
          ("heat", "energy-last-month", {"quantity": "energy", "storage": 1}, "float"),
          ("heat", "serial", {"quantity": "fabrication_no"}, "string"), ("water", "water-volume", {"quantity": "volume"}, "float"),
          ("gas", "gas-volume", {"quantity": "volume"}, "float"), ("gas", "battery-days", {"record": 1}, "int"),
          ("gas", "missing", {"quantity": "pressure"}, "float")]


def cfg(port, transport="tcp", points=POINTS, devices=DEVICES, scan=2000):
    line = {"host": "127.0.0.1", "port": port} if transport == "tcp" else \
        {"transport": "serial", "serial": {"device": f"socket://127.0.0.1:{port}", "baud": 2400, "parity": "E"}}
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "mbus", "name": "Plant room M-Bus",
            "enabled": True, "connection": {**line, "answer_timeout_ms": 300, "devices": devices},
            "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "default_scan_ms": scan, "request_timeout_ms": 3000},
            "points": [{"tag_id": f"{SITE}.mbus.{n}", "address": {"device": d, **a}, "data_type": dt} for d, n, a, dt in points]}


def test_records_and_frames():
    # energy 12345 Wh (int32), volume 0.123 m³ (BCD 4 digits, 10^-3 m³), flow temperature 70.25 °C, date 2026-12-05,
    # energy storage 1 tariff 1 in MWh (FB table), voltage 230.5 V (FD table), plain-text unit, manufacturer data
    data = (b"\x04\x03" + (12345).to_bytes(4, "little") + b"\x0A\x13\x23\x01" + b"\x02\x59" + (7025).to_bytes(2, "little")
            + b"\x02\x6C" + bytes([0x05 | (26 & 7) << 5, 12 | (26 & 0x78) << 1]) + b"\xC4\x10\xFB\x01" + (42).to_bytes(4, "little")
            + b"\x02\xFD\x48" + (2305).to_bytes(2, "little") + b"\x01\x7C\x03ZYX\x07" + b"\x0F\x01\x02")
    recs, more, mdata = M.parse_records(data)
    got = [(r.quantity, r.unit, r.value, r.storage, r.tariff) for r in recs]
    assert got == [("energy", "kWh", 12.345, 0, 0), ("volume", "m³", 0.123, 0, 0), ("flow_temperature", "°C", 70.25, 0, 0),
                   ("date", "", "2026-12-05", 0, 0), ("energy", "kWh", 42000, 1, 1), ("voltage", "V", 230.5, 0, 0),
                   ("text_unit", "XYZ", 7, 0, 0)]
    assert not more and mdata == b"\x01\x02" and recs[4].key == "energy/storage1/tariff1"
    assert M.find_record(recs, {"quantity": "energy", "storage": 1, "tariff": 1}) is recs[4]
    assert M.record_address(recs[4]) == {"quantity": "energy", "storage": 1, "tariff": 1}
    assert M.parse_records(b"\x04\x13\x01\x00\x00\x00\x1F")[1] is True
    assert L.short_frame(0x5B, 1) == bytes.fromhex("105B015C16")
    assert L.selection("3333FFFF") == bytes.fromhex("FFFF3333FFFFFFFF")
    assert M.manufacturer_text(M.manufacturer_code("KAM")) == "KAM" and M.bcd_id(M.id_bcd("12345678")) == "12345678"
    assert ALLOW["mbus"] == frozenset({"SND_NKE", "REQ_UD2", "SELECT", "DESELECT"})


def test_pymeterbus_agrees_on_a_simulator_telegram():
    """pyMeterBus (BSD, test-only) decodes a telegram of the simulator the same way."""
    meterbus = pytest.importorskip("meterbus")
    seg = MbusSegment()
    frame = seg.meters[1].rsp_ud(2)
    theirs = meterbus.load(frame)
    ours = M.parse_application(frame[6], frame[7:-2])
    tv = [float(r.value) for r in theirs.records if r.value is not None]          # pyMeterBus lists the 1F marker too
    assert len(tv) == len(ours.records) == 5 and ours.more
    assert tv[0] == ours.records[0].value * 1000                                   # energy: theirs in Wh, ours in kWh
    for r, v in zip(ours.records, tv):                                            # same numbers, units differ by powers of ten
        ratio = v / r.value
        assert any(abs(ratio - 10 ** k) < 1e-9 * 10 ** k for k in range(-6, 7)), (r.quantity, r.value, v)


@pytest.mark.parametrize("transport", ["tcp", "serial"])
def test_meters_multi_telegram_secondary_and_read_only(transport):
    if transport == "serial":
        pytest.importorskip("serial")

    async def run():
        seg = await MbusSegment().start()
        try:
            async with Harness(MbusConnector(), site=SITE) as h:
                res = (await h.admin("test_connection", {"config": cfg(seg.port, transport)}, timeout_ms=15000))["result"]["devices"]
                assert [r["ok"] for r in res] == [True] * 4, res
                assert res[1]["info"]["telegrams"] == 2 and res[2]["info"]["meter_id"] == "33333333" and res[3]["info"]["manufacturer"] == "ELS"
                h.config(cfg(seg.port, transport))
                await h.wait_for(lambda: len(h.mq.latest()) == len(POINTS), 10, "values")
                v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
                assert v["energy"]["v"] > 1000 and 229 < v["voltage"]["v"] < 233 and v["energy-t2"]["v"] == 630.0
                assert 60 < v["flow-temp"]["v"] < 80 and v["delta-t"]["v"] == 19.1 and v["energy-last-month"]["v"] == 47000
                assert v["serial"]["v"] == "87654321" and v["water-volume"]["v"] > 123 and v["gas-volume"]["v"] > 4567
                assert v["battery-days"]["v"] == 1460 and (v["missing"]["q"], v["missing"]["f"]) == (4, ["NOT_FOUND"])
                seg.online = False
                await h.wait_for(lambda: sum(m.get("type") == "conn.lost" for m in h.mq.msgs("event")) >= 4, 15, "meters silent")
                seg.online = True
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.mbus.energy"]["q"] == 192, 15, "back")
                items = (await h.admin("browse", {"config": cfg(seg.port, transport), "path": "heat"}, timeout_ms=15000))["result"]["items"]
                by = {i["name"]: i for i in items}
                assert by["energy"]["address"] == {"device": "heat", "quantity": "energy"} and by["energy"]["info"]["unit"] == "kWh"
                assert by["energy/storage1"]["address"] == {"device": "heat", "quantity": "energy", "storage": 1}
                assert by["temperature difference"]["info"]["sample"] == "19.1"
                assert h.schema_errors() == []
            assert not seg.refused
            assert {r.split()[0] for r in seg.requests} <= {"SND_NKE", "REQ_UD2", "SELECT"}
        finally:
            seg.stop()
    asyncio.run(run())


def test_bus_searches_errors_and_validation():
    async def run():
        seg = await MbusSegment().start()
        try:
            async with Harness(MbusConnector(), site=SITE) as h:
                c = cfg(seg.port)
                prim = (await h.admin("browse", {"config": c, "path": "scan:primary", "first": 0, "last": 8}, timeout_ms=60000))["result"]["items"]
                assert [i["device_entry"]["primary_address"] for i in prim] == [1, 2, 5]
                assert prim[0]["device_entry"]["id"] == "m-11111111" and prim[0]["info"]["known"] is True
                sec = (await h.admin("browse", {"config": c, "path": "scan:secondary"}, timeout_ms=120000))["result"]["items"]
                assert sorted(i["device_entry"]["secondary_address"] for i in sec) == ["11111111", "22222222", "33333333", "44444444"]
                bad = cfg(seg.port, devices=[{"id": "x", "primary_address": 77}, {"id": "y", "secondary_address": "12345670"}], points=[])
                res = (await h.admin("test_connection", {"config": bad}, timeout_ms=20000))["result"]["devices"]
                assert [r["error"]["code"] for r in res] == ["TIMEOUT", "TIMEOUT"]
                with socket.socket() as s:
                    s.bind(("127.0.0.1", 0))
                    dead = s.getsockname()[1]
                res = (await h.admin("test_connection", {"config": cfg(dead, points=[])}))["result"]["devices"]
                assert {r["error"]["code"] for r in res} == {"CONN_REFUSED"}
            errs = await MbusConnector().validate(cfg(1, devices=[{"id": "a", "primary_address": 1, "secondary_address": "12345678"},
                                                                  {"id": "b"}, {"id": "c", "primary_address": 1}],
                                                      points=[("a", "p", {}, "float"), ("zz", "q", {"quantity": "energy"}, "float")]))
            for want in ("either primary_address or secondary_address", "the same address", "either record", "unknown device"):
                assert any(want in e for e in errs), (want, errs)
            assert not seg.refused
        finally:
            seg.stop()
    asyncio.run(run())


@pytest.mark.skipif(not os.environ.get("LIBMBUS_BIN"), reason="libmbus tools not built (CI sets LIBMBUS_BIN)")
def test_interop_libmbus_reads_the_simulator():
    """libmbus (BSD, test-only): mbus-tcp-request-data by primary and secondary address, and multi-reply."""
    import threading
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    seg = asyncio.run_coroutine_threadsafe(MbusSegment().start(), loop).result(5)
    b = pathlib.Path(os.environ["LIBMBUS_BIN"])
    try:
        def run(tool, address):
            return subprocess.run([str(b / tool), "127.0.0.1", str(seg.port), address], capture_output=True, text=True, timeout=60).stdout
        one = run("mbus-tcp-request-data", "1")
        assert "<Id>11111111</Id>" in one and "<Unit>Energy (Wh)</Unit>" in one
        multi = run("mbus-tcp-request-data-multi-reply", "2")
        assert 'frame="1"' in multi and "<Id>22222222</Id>" in multi
        sec = run("mbus-tcp-request-data", "33333333FFFFFFFF")
        assert "<Id>33333333</Id>" in sec and "<Medium>Water</Medium>" in sec
        assert not seg.refused
    finally:
        loop.call_soon_threadsafe(seg.stop)
        loop.call_soon_threadsafe(loop.stop)
