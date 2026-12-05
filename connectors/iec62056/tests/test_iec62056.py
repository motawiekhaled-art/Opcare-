"""IEC 62056-21 readout connector tests: data-line parsing, block check, the connector end to end against
tools/simulators/iec62056_meter.py (two meters on one line, by address), over TCP and a "serial" line
(pyserial's socket:// URL), errors, browse, read-only. Independent client, test-only: iec62056-21 (BSD) reads the
simulator.

Run from the repository root:  python -m pytest connectors/iec62056/tests -q
"""
import asyncio
import pathlib
import socket
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/iec62056", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import ALLOW  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from iec62056_connector import Iec62056Connector  # noqa: E402
from iec62056_connector import readout as R  # noqa: E402
from iec62056_meter import Iec62056Line  # noqa: E402

SITE = "hq-cairo"


def cfg(port, transport="tcp", points=None, devices=None, scan=2000):
    line = {"host": "127.0.0.1", "port": port} if transport == "tcp" else \
        {"transport": "serial", "serial": {"device": f"socket://127.0.0.1:{port}", "baud": 300, "data_bits": 7, "parity": "E"}}
    devices = devices or [{"id": "main", "name": "Incomer", "address": "418", **line}, {"id": "aux", "address": "4711", **line}]
    points = points if points is not None else [
        ("main", "energy", {"code": "1.8.0"}, "float"), ("main", "voltage", {"code": "1-0:32.7.0"}, "float"),
        ("main", "maxdemand", {"code": "1.6.0"}, "float"), ("main", "maxdemand-time", {"code": "1.6.0", "value_index": 1}, "string"),
        ("main", "failures", {"code": "C.7.0"}, "int"), ("main", "note", {"code": "99.1.0"}, "string"),
        ("main", "missing", {"code": "1.8.9"}, "float"), ("aux", "aux-number", {"code": "C.1.0"}, "string")]
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "iec62056", "name": "Optical readouts",
            "enabled": True, "connection": {"devices": devices},
            "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "default_scan_ms": scan, "request_timeout_ms": 3000},
            "points": [{"tag_id": f"{SITE}.iec.{n}", "address": {"device": d, **a}, "data_type": dt} for d, n, a, dt in points]}


def test_parsing():
    lines = R.parse_data("F.F(00000000)\r\n1.8.0(012345.678*kWh)\r\n1.6.0(02.345*kW)(26-12-01 10:15)\r\n"
                         "99.1.0(a long text that\r\ncontinues)\r\nnot a line\r\n!\r\n")
    assert lines == [("F.F", [("00000000", None)]), ("1.8.0", [("012345.678", "kWh")]),
                     ("1.6.0", [("02.345", "kW"), ("26-12-01 10:15", None)]), ("99.1.0", [("a long text thatcontinues", None)])]
    r = R.Readout(R.parse_identification(b"/ISk5MT174-0001\r\n"), lines)
    assert (r.identification.manufacturer, r.identification.baud_char, r.identification.mode, r.identification.max_baud) == ("ISk", "5", "C", 9600)
    assert R.parse_identification(b"/ABC0METER\r\n").max_baud == 300 and R.parse_identification(b"/ABCxMETER\r\n").mode == "A"
    assert r.find("1-0:1.8.0*255") == [("012345.678", "kWh")] and r.find("1.8.0") is not None and r.find("2.8.0") is None
    assert R.number("012345.678") == 12345.678 and R.number("0003") == 3 and R.number("26-12-01") is None
    assert R.bcc(b"\x01\x02\x04") == 0x07
    assert ALLOW["iec62056"] == frozenset({"SIGN_ON", "READOUT", "BREAK"})


@pytest.mark.parametrize("transport", ["tcp", "serial"])
def test_two_meters_values_errors_and_read_only(transport):
    if transport == "serial":
        pytest.importorskip("serial")

    async def run():
        line = await Iec62056Line().start()
        try:
            async with Harness(Iec62056Connector(), site=SITE) as h:
                res = (await h.admin("test_connection", {"config": cfg(line.port, transport)}, timeout_ms=15000))["result"]["devices"]
                assert [r["ok"] for r in res] == [True, True], res
                assert res[0]["info"]["manufacturer"] == "OPC" and res[0]["info"]["max_baud"] == 9600
                assert res[0]["info"]["meter_number"] == "OPC2026000418" and res[1]["info"]["meter_number"] == "OPC2026004711"
                h.config(cfg(line.port, transport))
                await h.wait_for(lambda: len(h.mq.latest()) == 8, 10, "values")
                v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
                assert v["energy"]["v"] > 12345 and 227 < v["voltage"]["v"] < 233 and v["maxdemand"]["v"] == 2.345
                assert v["maxdemand-time"]["v"].endswith("10:15") and v["failures"]["v"] == 3
                assert v["note"]["v"] == "OPCARE DEMO METER"
                assert (v["missing"]["q"], v["missing"]["f"]) == (4, ["NOT_FOUND"]) and v["aux-number"]["v"] == "OPC2026004711"
                line.online = False
                await h.wait_for(lambda: any(m.get("type") == "conn.lost" for m in h.mq.msgs("event")), 15, "meter silent")
                line.online = True
                items = (await h.admin("browse", {"config": cfg(line.port, transport), "path": "main"}, timeout_ms=15000))["result"]["items"]
                by = {i["path"]: i for i in items}
                assert by["main/1.8.0/0"]["address"] == {"device": "main", "code": "1.8.0"} and by["main/1.8.0/0"]["info"]["unit"] == "kWh"
                assert by["main/1.6.0/1"]["address"]["value_index"] == 1 and by["main/1.8.0/0"]["data_type"] == "float"
                assert h.schema_errors() == []
            assert not line.refused and all(r.startswith(("SIGN_ON", "ACK option 0")) for r in line.requests)
        finally:
            line.stop()
    asyncio.run(run())


def test_unreachable_wrong_address_and_validation():
    async def run():
        line = await Iec62056Line().start()
        try:
            async with Harness(Iec62056Connector(), site=SITE) as h:
                with socket.socket() as s:
                    s.bind(("127.0.0.1", 0))
                    dead = s.getsockname()[1]
                r = (await h.admin("test_connection", {"config": cfg(dead, devices=[{"id": "x", "host": "127.0.0.1", "port": dead}], points=[])}))["result"]["devices"][0]
                assert r["error"]["code"] == "CONN_REFUSED"
                r = (await h.admin("test_connection", {"config": cfg(line.port, devices=[{"id": "x", "host": "127.0.0.1", "port": line.port, "address": "9999"}],
                                                                      points=[])}, timeout_ms=15000))["result"]["devices"][0]
                assert r["error"]["code"] == "TIMEOUT" and "identification" in r["error"]["message"]
            errs = await Iec62056Connector().validate(cfg(1, devices=[{"id": "a", "host": "h", "port": 1}, {"id": "b", "host": "h", "port": 1}],
                                                          points=[("zzz", "x", {"code": "1.8.0"}, "float")]))
            assert any("device address each" in e for e in errs) and any("unknown device" in e for e in errs)
        finally:
            line.stop()
    asyncio.run(run())


def test_interop_iec62056_21_client_reads_the_simulator():
    """iec62056-21 (BSD, test-only) as an independent client of the simulator."""
    pytest.importorskip("iec62056_21")
    import threading
    from iec62056_21.client import Iec6205621Client
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    line = asyncio.run_coroutine_threadsafe(Iec62056Line().start(), loop).result(5)
    try:
        client = Iec6205621Client.with_tcp_transport(("127.0.0.1", line.port), device_address="4711")
        client.connect()
        data = client.standard_readout()
        sets = {ds.address: ds for dl in data.data_block.data_lines for ds in dl.data_sets}
        assert sets["C.1.0"].value == "OPC2026004711" and sets["1.8.0"].unit == "kWh" and float(sets["1.8.0"].value) > 12345
        client.disconnect()
        assert not line.refused
    finally:
        loop.call_soon_threadsafe(line.stop)
        loop.call_soon_threadsafe(loop.stop)
