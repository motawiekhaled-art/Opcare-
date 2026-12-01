"""S7 connector tests: unit tests of addresses, frames and decoding; end-to-end against tools/simulators/s7_plc.py;
python-snap7 (MIT, test-only) as an independent S7 server for the connector and as an independent client of the
simulator.

Run from the repository root:  python -m pytest connectors/s7/tests -q
"""
import asyncio
import ctypes
import pathlib
import socket
import struct
import sys
import threading

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/s7", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import ALLOW, ConnectorError, ReadOnlyGuard  # noqa: E402
from opcare_connector_sdk.areas import AreaError, Item, plan  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from s7_connector import S7Connector  # noqa: E402
from s7_connector import s7 as S  # noqa: E402
from s7_plc import S7Plc  # noqa: E402

SITE = "hq-cairo"
POINTS = [("level", {"address": "DB1.DBD0", "type": "REAL"}, "float"), ("pressure", {"address": "DB1.DBD4", "type": "REAL"}, "float"),
          ("batch", {"address": "DB1.DBD12"}, "int"), ("speed", {"address": "DB1.DBW16"}, "int"),
          ("running", {"address": "DB1.DBX18.0"}, "bool"), ("alarm", {"address": "DB1.DBX18.3"}, "bool"),
          ("product", {"address": "DB1.DBB20", "type": "STRING", "length": 16}, "string"),
          ("energy", {"address": "DB2.DBB0", "type": "LREAL"}, "float"), ("run-s", {"address": "DB2.DBD8", "type": "UDINT"}, "int"),
          ("mw10", {"address": "MW10", "type": "WORD"}, "int"), ("ambient", {"address": "MD30", "type": "REAL"}, "float"),
          ("in-2", {"address": "I0.2"}, "bool"), ("ib2", {"address": "IB2"}, "int"), ("q1-7", {"address": "Q1.7"}, "bool"),
          ("timer", {"address": "T5"}, "float"), ("counter", {"address": "C3"}, "int"),
          ("optimized", {"address": "DB3.DBW0"}, "int"), ("no-db", {"address": "DB9.DBW0"}, "int"), ("past-end", {"address": "DB1.DBD38"}, "int"),
          ("state", {"status": "cpu_state"}, "string")]


def cfg(port, points=POINTS, **dev):
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "s7", "name": "Tank farm CPU", "enabled": True,
            "connection": {"devices": [{"id": "cpu", "host": "127.0.0.1", "port": port, "cpu": "s7-300", "name": "CPU 315", **dev}]},
            "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "default_scan_ms": 500, "request_timeout_ms": 2000},
            "points": [{"tag_id": f"{SITE}.s7.{n}", "address": {"device": "cpu", **a}, "data_type": dt} for n, a, dt in points]}


# ===================================================================== unit tests
def test_addresses_frames_decoding_and_planning():
    assert S.parse_address("DB10.DBX4.3") == S.S7Address("DB", 10, 4, 3, "X")
    assert S.parse_address("mw20") == S.S7Address("M", 0, 20, None, "W") and S.parse_address("E1.2") == S.S7Address("I", 0, 1, 2, "X")
    assert S.parse_address("AW4") == S.S7Address("Q", 0, 4, None, "W") and S.parse_address("Z7") == S.S7Address("C", 0, 7, None, "W")
    for bad in ("DB1.DBX4", "DB1.DBW4.1", "M10", "MW1.2", "DB0.DBW0", "X1", ""):
        with pytest.raises(AreaError):
            S.parse_address(bad)
    a = S.parse_address("DB1.DBW0")
    with pytest.raises(AreaError):
        S.check_type(a, "REAL", None)                                            # 4 bytes at a W address
    assert S.check_type(S.parse_address("DB1.DBB0"), "LREAL", None) == 8 and S.check_type(S.parse_address("DB1.DBB2"), "STRING", 10) == 12
    assert S.cotp_cr(0x0100, 0x0102)[4:] == bytes.fromhex("11e00000000100c1020100c2020102c0010a")
    rv = S.read_var(5, [(0x84, 1, 4, 2, 0x02)])
    assert rv == bytes.fromhex("32010000000500 0e0000 0401120a10020002000184000020".replace(" ", ""))
    assert S.decode("S5TIME", struct.pack(">H", 0x2000 | 0x025), None) == 25.0 and S.decode("S5TIME", struct.pack(">H", 0x0123), None) == 1.23
    assert S.decode("STRING", bytes([10, 3]) + b"abcXXXX", None) == "abc" and S.decode("BOOL", bytes([0b1000]), 3) is True
    with pytest.raises(AreaError):
        S.decode("STRING", bytes([2, 5]) + b"abcde", None)
    reply = bytes([0xFF, 4, 0, 8, 0x2A, 0]) + bytes([0x0A, 0, 0, 0]) + bytes([0xFF, 9, 0, 2, 1, 2])
    res = S.parse_read_data(reply, 3)
    assert res[0] == b"\x2a" and isinstance(res[1], AreaError) and res[1].flag == "NOT_FOUND" and res[2] == b"\x01\x02"
    items = [Item(("DB", 1), 0, 4), Item(("DB", 1), 8, 2), Item(("DB", 1), 300, 4), Item("M", 0, 2), Item(("DB", 2), 0, 2)]
    ranges = plan(items, lambda area: 200, 32)
    assert sorted((str(r.area), r.start, r.count, r.members) for r in ranges) == sorted(
        [(str(("DB", 1)), 0, 10, [0, 1]), (str(("DB", 1)), 300, 4, [2]), ("M", 0, 2, [3]), (str(("DB", 2)), 0, 2, [4])])
    g = ReadOnlyGuard("s7", ALLOW["s7"])
    for request in ("WRITE_VAR", "PLC_STOP", "PLC_HOT_START", "DOWNLOAD", "UPLOAD", "DELETE_BLOCK", "SET_CLOCK", "COPY_RAM_TO_ROM"):
        with pytest.raises(ConnectorError):
            g.check(request)


# ===================================================================== end to end
def test_values_quality_cpu_state_and_read_only():
    async def run():
        plc = await S7Plc(pdu=240).start()
        try:
            async with Harness(S7Connector(), site=SITE) as h:
                res = (await h.admin("test_connection", {"config": cfg(plc.port)}))["result"]["devices"][0]
                assert res["ok"] and res["info"]["order_number"] == "6ES7 315-2EH14-0AB0" and res["info"]["firmware"] == "V3.3.14"
                assert res["info"]["module_type"] == "CPU 315-2 PN/DP" and res["info"]["serial_number"] == "S C-X4U421302009"
                assert res["info"]["cpu_state"] == "RUN" and res["info"]["route"] == "rack 0 slot 2" and res["info"]["pdu_size"] == 240
                h.config(cfg(plc.port))
                await h.wait_for(lambda: len(h.mq.latest()) == len(POINTS), 5, "every point")
                v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
                assert 55 <= v["level"]["v"] <= 70 and v["speed"]["q"] == 192 and v["running"]["v"] is True
                assert v["product"]["v"] == "Crude blend A" and v["mw10"]["v"] == 4321 and v["energy"]["v"] > 182340
                assert v["in-2"]["v"] in (True, False) and v["ib2"]["v"] == 0x12 and v["q1-7"]["v"] is True
                assert v["timer"]["v"] == 25.0 and v["counter"]["v"] == 17 and v["state"]["v"] == "RUN"
                assert (v["optimized"]["q"], v["optimized"]["f"]) == (4, ["ACCESS_DENIED"])
                assert (v["no-db"]["q"], v["no-db"]["f"]) == (4, ["NOT_FOUND"]) and (v["past-end"]["q"], v["past-end"]["f"]) == (4, ["OUT_OF_RANGE"])
                assert h.rt.c.stats["requests_split"] >= 1                         # DB1.DBD38 shared a range with good values
                plc.running = False
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.s7.state"]["v"] == "STOP", 3, "CPU stopped")
                r = (await h.admin("read_now", {"addresses": [{"address": {"device": "cpu", "address": "DB1.DBD8", "type": "REAL"}, "data_type": "float"}]}))
                assert r["result"]["values"][0]["q"] == 192
                assert h.schema_errors() == []
            assert set(plc.functions) <= {0xF0, 0x04} and set(plc.userdata) <= {(4, 1), (3, 2)}
        finally:
            plc.stop()
    asyncio.run(run())


def test_browse_wrong_slot_put_get_and_validation():
    async def run():
        plc = await S7Plc().start()
        locked = await S7Plc(put_get=False, slot=1, model="CPU 1516-3 PN/DP").start()
        try:
            async with Harness(S7Connector(), site=SITE) as h:
                conf = cfg(plc.port)
                items = (await h.admin("browse", {"config": conf, "path": "cpu"}))["result"]["items"]
                assert [i["name"] for i in items] == ["CPU operating mode", "DB1", "DB2", "DB3", "Markers (M)", "Inputs (I)", "Outputs (Q)"]
                db1 = (await h.admin("browse", {"config": conf, "path": "cpu/DB1"}))["result"]
                assert db1["info"]["size_bytes"] == 40 and db1["items"][0]["address"] == {"device": "cpu", "address": "DB1.DBW0", "type": "INT"}
                bad = await h.admin("browse", {"config": conf, "path": "cpu/DB3"})
                assert not bad["ok"] and "optimized block access" in bad["error"]["message"]
                m = (await h.admin("browse", {"config": conf, "path": "cpu/M"}))["result"]["items"]
                assert any(i["name"] == "MW10" and i["info"]["sample"] == "4321" for i in m)
                wrong = (await h.admin("test_connection", {"config": cfg(plc.port, slot=1)}))["result"]["devices"][0]
                assert not wrong["ok"] and "rack and slot" in wrong["error"]["message"]
                h.config(cfg(locked.port, cpu="s7-1500", points=POINTS[:2]))
                await h.wait_for(lambda: len(h.mq.latest()) == 2, 5, "values from a CPU without PUT/GET")
                lv = h.mq.latest()[f"{SITE}.s7.level"]
                assert (lv["q"], lv["f"]) == (4, ["ACCESS_DENIED"])
                bad_cfg = cfg(plc.port, points=[("x", {"address": "DB1.DBW0", "type": "REAL"}, "float"), ("y", {"address": "DB1.DBB0", "type": "STRING"}, "float"),
                                                ("z", {"address": "M5"}, "bool")])
                errs = await S7Connector().validate(bad_cfg)
                assert len(errs) == 3 and "4 byte(s)" in errs[0] and "data type 'string'" in errs[1] and "give a bit" in errs[2]
        finally:
            plc.stop()
            locked.stop()
    asyncio.run(run())


# ===================================================================== independent peers (python-snap7, MIT, test-only)
def test_interop_snap7_server():
    snap7 = pytest.importorskip("snap7")
    from snap7.type import SrvArea

    async def run():
        srv = snap7.server.Server()
        db1 = bytearray(32)
        struct.pack_into(">fhi", db1, 0, 61.25, -1234, 987654)
        db1[10], db1[12], db1[13], db1[14:19] = 0b1000, 8, 5, b"PUMP1"
        mk = bytearray(16)
        struct.pack_into(">H", mk, 4, 4321)
        keep = [(ctypes.c_uint8 * len(b)).from_buffer(b) for b in (db1, mk)]
        srv.register_area(SrvArea.DB, 1, keep[0])
        srv.register_area(SrvArea.MK, 0, keep[1])
        with socket.socket() as probe:                                          # a free port for snap7's server
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        srv.start(tcp_port=port)
        try:
            pts = [("real", {"address": "DB1.DBD0", "type": "REAL"}, "float"), ("int", {"address": "DB1.DBW4"}, "int"),
                   ("dint", {"address": "DB1.DBD6"}, "int"), ("bit", {"address": "DB1.DBX10.3"}, "bool"),
                   ("name", {"address": "DB1.DBB12", "type": "STRING", "length": 8}, "string"), ("mw", {"address": "MW4", "type": "WORD"}, "int"),
                   ("missing", {"address": "DB9.DBW0"}, "int"), ("state", {"status": "cpu_state"}, "string")]
            async with Harness(S7Connector(), site=SITE) as h:
                res = (await h.admin("test_connection", {"config": cfg(port, pts)}))["result"]["devices"][0]
                assert res["ok"] and res["info"]["order_number"].startswith("6ES7") and res["info"]["cpu_state"] == "RUN"
                h.config(cfg(port, pts))
                await h.wait_for(lambda: len(h.mq.latest()) == len(pts), 5, "values from snap7's server")
                v = {k.split(".")[-1]: (x["v"], x["q"]) for k, x in h.mq.latest().items()}
                assert v == {"real": (61.25, 192), "int": (-1234, 192), "dint": (987654, 192), "bit": (True, 192), "name": ("PUMP1", 192),
                             "mw": (4321, 192), "missing": (None, 4), "state": ("RUN", 192)}
                dbs = (await h.admin("browse", {"config": cfg(port, pts), "path": "cpu"}))["result"]["items"]
                assert any(i["name"] == "DB1" for i in dbs)
        finally:
            srv.stop()
    asyncio.run(run())


def test_interop_snap7_client_reads_the_simulator():
    """python-snap7's client reads tools/simulators/s7_plc.py: the simulator behaves like a CPU."""
    snap7 = pytest.importorskip("snap7")

    async def run():
        plc = await S7Plc().start()
        box = {}

        def client():
            try:
                c = snap7.client.Client()
                c.connect("127.0.0.1", 0, 2, plc.port)
                box["level"] = snap7.util.get_real(c.db_read(1, 0, 4), 0)
                box["order"] = c.get_order_code().OrderCode
                box["state"] = c.get_cpu_state()
                box["dbs"] = list(c.list_blocks_of_type(snap7.type.Block.DB, 10))
                c.disconnect()
            except Exception as exc:                                            # noqa: BLE001 — reported below
                box["err"] = repr(exc)
        th = threading.Thread(target=client)
        th.start()
        while th.is_alive():
            await asyncio.sleep(0.05)
        plc.stop()
        assert "err" not in box, box
        assert 55 <= box["level"] <= 70 and box["order"] == b"6ES7 315-2EH14-0AB0" and box["state"] == "S7CpuStatusRun" and box["dbs"] == [1, 2, 3]
    asyncio.run(run())


def test_connection_dropped_by_the_cpu_and_back():
    """The CPU closes the connection (restart, too many clients): the device is unreachable, then read again."""
    async def run():
        plc = await S7Plc().start()
        try:
            async with Harness(S7Connector(), site=SITE) as h:
                h.config(cfg(plc.port, points=POINTS[:2]))
                await h.wait_for(lambda: h.mq.latest().get(f"{SITE}.s7.level", {}).get("q") == 192, 5, "first values")
                plc.drop()
                await h.wait_for(lambda: h.rt.c.devs["cpu"].state == "unreachable", 5, "device lost")
                assert h.rt.c.devs["cpu"].tasks[0].done() is False                     # the device's loop is still running
                await h.wait_for(lambda: h.rt.c.devs["cpu"].state == "connected", 10, "reconnected")
                before = h.mq.latest()[f"{SITE}.s7.level"]["ts"]
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.s7.level"]["ts"] != before, 5, "values again")
        finally:
            plc.stop()
    asyncio.run(run())
