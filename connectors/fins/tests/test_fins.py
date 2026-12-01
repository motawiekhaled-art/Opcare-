"""FINS connector tests: unit tests of addresses, frames and decoding; end-to-end over UDP and TCP against
tools/simulators/fins_plc.py; the fins package (GPLv2, test-only) as an independent FINS client of the simulator.

Run from the repository root:  python -m pytest connectors/fins/tests -q
"""
import asyncio
import pathlib
import struct
import sys
import threading

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/fins", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import ALLOW, ConnectorError, ReadOnlyGuard  # noqa: E402
from opcare_connector_sdk.areas import AreaError  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from fins_connector import FinsConnector  # noqa: E402
from fins_connector import fins as F  # noqa: E402
from fins_plc import FinsPlc  # noqa: E402

SITE = "hq-cairo"
POINTS = [("level", {"address": "D100", "type": "REAL"}, "float"), ("speed", {"address": "DM102"}, "int"), ("bottles", {"address": "D104", "type": "DINT"}, "int"),
          ("product", {"address": "D110", "type": "STRING", "length": 16}, "string"), ("shift", {"address": "D120", "type": "BCD"}, "int"),
          ("conveyor", {"address": "CIO0.00"}, "bool"), ("cio100", {"address": "CIO100", "type": "WORD"}, "int"), ("w10", {"address": "W10"}, "int"),
          ("h20-15", {"address": "H20.15"}, "bool"), ("cycle", {"address": "A262"}, "int"), ("em", {"address": "E0_0"}, "int"),
          ("no-bank", {"address": "E1_0"}, "int"), ("beyond", {"address": "W600"}, "int"), ("mode", {"status": "run_mode"}, "string")]


def cfg(port, points=POINTS, **dev):
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "fins", "name": "Bottling line", "enabled": True,
            "connection": {"devices": [{"id": "plc", "host": "127.0.0.1", "port": port, "name": "CJ2M", **dev}]},
            "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "default_scan_ms": 500, "request_timeout_ms": 1500},
            "points": [{"tag_id": f"{SITE}.fins.{n}", "address": {"device": "plc", **a}, "data_type": dt} for n, a, dt in points]}


def test_addresses_frames_and_decoding():
    assert F.parse_address("D100") == F.FinsAddress("D", 100, None) == F.parse_address("dm100")
    assert F.parse_address("CIO0.05") == F.FinsAddress("CIO", 0, 5) and F.parse_address("HR20.1") == F.FinsAddress("H", 20, 1)
    assert F.parse_address("E0_100") == F.FinsAddress("E0", 100, None) and F.parse_address("EC_5") == F.FinsAddress("EC", 5, None)
    for bad in ("D100.16", "X10", "CIO", "E10_0", "100"):
        with pytest.raises(AreaError):
            F.parse_address(bad)
    with pytest.raises(AreaError):
        F.words_for(F.parse_address("D0"), "BOOL", None)
    assert F.words_for(F.parse_address("D0"), "LREAL", None) == 4 and F.words_for(F.parse_address("D0"), "STRING", 7) == 4
    assert F.header(0, 10, 0, 0, 1, 0, 7) + F.memory_area_read(0x82, 100, 3) == bytes.fromhex("800002000a0000010007" "0101820064000003")
    assert F.tcp_frame(0, b"\x00\x00\x00\x00") == b"FINS" + bytes.fromhex("0000000c" "00000000" "00000000" "00000000")
    lo, hi = struct.unpack(">HH", struct.pack(">f", 1.5))
    assert F.decode("REAL", struct.pack(">HH", hi, lo), None) == 1.5                # lowest word first
    assert F.decode("DINT", struct.pack(">HH", 0x1170, 0x0001), None) == 0x00011170 and F.decode("INT", b"\xff\xfe", None) == -2
    assert F.decode("BCD", b"\x43\x21", None) == 4321 and F.decode("UDINT_BCD", b"\x56\x78\x00\x12", None) == 125678
    assert F.decode("BOOL", b"\x80\x00", 15) is True and F.decode("STRING", b"AB\x00\x00", None) == "AB"
    sid, cmd, end, data = F.parse_response(bytes.fromhex("c0000200010000000a07 0101 0040 1234".replace(" ", "")))
    assert (sid, cmd, end, data) == (7, 0x0101, 0, b"\x12\x34")                    # a non-fatal CPU error bit is not a failure
    g = ReadOnlyGuard("fins", ALLOW["fins"])
    for request in ("MEMORY_AREA_WRITE", "MEMORY_AREA_FILL", "RUN", "STOP", "CLOCK_WRITE", "FORCED_SET_RESET", "FILE_WRITE"):
        with pytest.raises(ConnectorError):
            g.check(request)


@pytest.mark.parametrize("transport", ["udp", "tcp"])
def test_values_quality_run_mode_and_read_only(transport):
    async def run():
        plc = await FinsPlc().start()
        try:
            async with Harness(FinsConnector(), site=SITE) as h:
                res = (await h.admin("test_connection", {"config": cfg(plc.port, transport=transport)}))["result"]["devices"][0]
                assert res["ok"] and res["info"]["model"] == "CJ2M-CPU33" and res["info"]["version"] == "02.10" and res["info"]["run_mode"] == "RUN"
                assert res["info"]["transport"] == f"FINS/{transport.upper()}"
                if transport == "tcp":
                    assert res["info"]["nodes"] == "0.34 → 0.10.0"                  # node numbers from the handshake
                h.config(cfg(plc.port, transport=transport))
                await h.wait_for(lambda: len(h.mq.latest()) == len(POINTS), 5, "every point")
                v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
                assert 55 <= v["level"]["v"] <= 70 and 400 <= v["speed"]["v"] <= 440 and v["bottles"]["v"] >= 48000
                assert v["product"]["v"] == "FILLER 2" and v["shift"]["v"] == 4321 and v["conveyor"]["v"] is True
                assert v["cio100"]["v"] == 255 and v["w10"]["v"] == 55 and v["h20-15"]["v"] is True and v["cycle"]["v"] == 35 and v["em"]["v"] == 2468
                assert (v["no-bank"]["q"], v["no-bank"]["f"]) == (4, ["NOT_SUPPORTED"]) and (v["beyond"]["q"], v["beyond"]["f"]) == (4, ["OUT_OF_RANGE"])
                assert v["mode"]["v"] == "RUN"
                plc.mode = 0
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.fins.mode"]["v"] == "PROGRAM", 3, "PROGRAM mode")
                assert h.schema_errors() == []
            assert set(plc.commands) <= {(1, 1), (5, 1), (6, 1)}
        finally:
            plc.stop()
    asyncio.run(run())


def test_browse_unreachable_and_validation():
    async def run():
        plc = await FinsPlc().start()
        try:
            async with Harness(FinsConnector(), site=SITE) as h:
                conf = cfg(plc.port)
                top = (await h.admin("browse", {"config": conf, "path": "plc"}))["result"]["items"]
                assert top[0]["name"] == "Operating mode" and top[0]["info"]["sample"] == "RUN" and top[1]["name"] == "D · data memory (DM)"
                cio = {i["name"]: i["info"]["sample"] for i in (await h.admin("browse", {"config": conf, "path": "plc/CIO"}))["result"]["items"]}
                assert len(cio) == 16 and cio["CIO0"] in ("1", "33")
                a = (await h.admin("browse", {"config": conf, "path": "plc/A"}))["result"]["items"]
                assert any(i["name"] == "A262" and "cycle time" in i["info"]["description"] for i in a)
                dead = (await h.admin("test_connection", {"config": cfg(1, transport="tcp")}))["result"]["devices"][0]
                assert not dead["ok"]
                errs = await FinsConnector().validate(cfg(plc.port, points=[("a", {"address": "D0", "type": "BOOL"}, "bool"), ("b", {"address": "D0.1", "type": "INT"}, "int"),
                                                                              ("c", {"status": "run_mode"}, "int"), ("d", {"address": "D0"}, "int"), ("e", {"address": "DM0"}, "int")]))
                assert len(errs) == 4 and "bit address" in errs[0] and "'string'" in errs[2] and "already tag" in errs[3]
        finally:
            plc.stop()
    asyncio.run(run())


@pytest.mark.parametrize("transport", ["udp", "tcp"])
def test_interop_fins_package_reads_the_simulator(transport):
    """The fins package (GPLv2, test-only), an independent FINS client, reads tools/simulators/fins_plc.py."""
    pytest.importorskip("fins")
    from fins import tcp as ftcp
    from fins import udp as fudp

    async def run():
        plc = await FinsPlc().start()
        box = {}

        def client():
            try:
                if transport == "udp":
                    c = fudp.UDPFinsConnection()
                    c.connect("127.0.0.1", plc.port, bind_port=0)
                    c.dest_node_add, c.srce_node_add = 10, 1
                else:
                    c = ftcp.TCPFinsConnection()
                    c.connect("127.0.0.1", plc.port)
                box["d"] = c.memory_area_read(b"\x82", b"\x00\x66\x00", 1)          # D102
                box["unit"] = c.cpu_unit_data_read()
                box["status"] = c.cpu_unit_status_read()
            except Exception as exc:                                            # noqa: BLE001 — reported below
                box["err"] = repr(exc)
        th = threading.Thread(target=client)
        th.start()
        while th.is_alive():
            await asyncio.sleep(0.05)
        plc.stop()
        assert "err" not in box, box
        d = box["d"]
        assert d[12:14] == b"\x00\x00" and 400 <= struct.unpack(">H", d[14:16])[0] <= 440
        assert box["unit"][14:24] == b"CJ2M-CPU33" and box["status"][14:16] == b"\x01\x04"
    asyncio.run(run())


def test_connection_dropped_by_the_plc_and_back():
    """The PLC closes the TCP connection (restart, too many clients): the device is unreachable, then read again."""
    async def run():
        plc = await FinsPlc().start()
        try:
            async with Harness(FinsConnector(), site=SITE) as h:
                h.config(cfg(plc.port, points=POINTS[:2], transport="tcp"))
                await h.wait_for(lambda: h.mq.latest().get(f"{SITE}.fins.level", {}).get("q") == 192, 5, "first values")
                plc.drop()
                await h.wait_for(lambda: h.rt.c.devs["plc"].state == "unreachable", 5, "device lost")
                assert h.rt.c.devs["plc"].tasks[0].done() is False                     # the device's loop is still running
                await h.wait_for(lambda: h.rt.c.devs["plc"].state == "connected", 10, "reconnected")
                before = h.mq.latest()[f"{SITE}.fins.level"]["ts"]
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.fins.level"]["ts"] != before, 5, "values again")
        finally:
            plc.stop()
    asyncio.run(run())
