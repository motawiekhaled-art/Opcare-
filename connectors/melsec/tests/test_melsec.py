"""MELSEC connector tests: unit tests of device addresses, frames and decoding; end-to-end over TCP and UDP against
tools/simulators/melsec_plc.py; pymcprotocol (MIT, test-only) as an independent MC protocol client of the simulator.

Run from the repository root:  python -m pytest connectors/melsec/tests -q
"""
import asyncio
import pathlib
import struct
import sys
import threading

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/melsec", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import ALLOW, ConnectorError, ReadOnlyGuard  # noqa: E402
from opcare_connector_sdk.areas import AreaError  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from melsec_connector import MelsecConnector  # noqa: E402
from melsec_connector import mc as M  # noqa: E402
from melsec_plc import MelsecPlc  # noqa: E402

SITE = "hq-cairo"
POINTS = [("level", {"address": "D100", "type": "REAL"}, "float"), ("speed", {"address": "D102"}, "int"), ("batch", {"address": "D104", "type": "DINT"}, "int"),
          ("product", {"address": "D110", "type": "STRING", "length": 16}, "string"), ("shift", {"address": "D120", "type": "BCD"}, "int"),
          ("bit-d120-2", {"address": "D120.2"}, "bool"), ("running", {"address": "M0"}, "bool"), ("alarm", {"address": "M1"}, "bool"),
          ("m13", {"address": "M13"}, "bool"), ("x1a", {"address": "X1A"}, "bool"), ("y3", {"address": "Y3"}, "bool"),
          ("w1a0", {"address": "W1A0", "type": "WORD"}, "int"), ("r0", {"address": "R0"}, "int"), ("timer", {"address": "TN5"}, "int"),
          ("counter", {"address": "CN3"}, "int"), ("status", {"address": "SD203"}, "int"), ("always-on", {"address": "SM400"}, "bool"),
          ("beyond", {"address": "D20000"}, "int"), ("latch", {"address": "L0"}, "bool")]


def cfg(port, points=POINTS, **dev):
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "melsec", "name": "Press line", "enabled": True,
            "connection": {"devices": [{"id": "plc", "host": "127.0.0.1", "port": port, "name": "Q03UDV", **dev}]},
            "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "default_scan_ms": 500, "request_timeout_ms": 1500},
            "points": [{"tag_id": f"{SITE}.mc.{n}", "address": {"device": "plc", **a}, "data_type": dt} for n, a, dt in points]}


def test_addresses_frames_and_decoding():
    assert M.parse_address("D100") == M.McAddress("D", 100, None) and M.parse_address("x1f") == M.McAddress("X", 0x1F, None)
    assert M.parse_address("W1A0") == M.McAddress("W", 0x1A0, None) and M.parse_address("D10.F") == M.McAddress("D", 10, 15)
    assert M.parse_address("ZR100") == M.McAddress("ZR", 0x100, None) and M.parse_address("STN3") == M.McAddress("STN", 3, None)
    for bad in ("D1A", "M1.2", "Q100", "D", "100"):
        with pytest.raises(AreaError):
            M.parse_address(bad)
    with pytest.raises(AreaError):
        M.words_for(M.parse_address("M0"), "INT", None)                        # a bit device as a word
    assert M.words_for(M.parse_address("D0"), "LREAL", None) == 4 and M.words_for(M.parse_address("D0"), "STRING", 9) == 5
    req = M.frame(0, 0xFF, 0x03FF, 0, 4, M.CMD_BATCH_READ, 0, M.batch_read(100, 0xA8, 3))
    assert req == bytes.fromhex("500000ffff03000c000400010400006400 00a80300".replace(" ", ""))
    assert M.decode("REAL", struct.pack("<f", 1.5), None) == 1.5 and M.decode("DINT", struct.pack("<i", -70000), None) == -70000
    assert M.decode("BCD", struct.pack("<H", 0x1234), None) == 1234 and M.decode("BOOL", struct.pack("<H", 0x8000), 15) is True
    assert M.decode("STRING", b"AB\x00\x00", None) == "AB"
    with pytest.raises(AreaError):
        M.decode("BCD", struct.pack("<H", 0x00AF), None)
    end, data = M.parse_response(bytes.fromhex("d00000ff ff0300 0400 0000 3412".replace(" ", "")))
    assert end == 0 and data == b"\x34\x12"
    g = ReadOnlyGuard("melsec", ALLOW["melsec"])
    for request in ("BATCH_WRITE", "RANDOM_WRITE", "REMOTE_RUN", "REMOTE_STOP", "REMOTE_RESET", "REMOTE_UNLOCK", "FILE_WRITE"):
        with pytest.raises(ConnectorError):
            g.check(request)


@pytest.mark.parametrize("transport", ["tcp", "udp"])
def test_values_quality_and_read_only(transport):
    async def run():
        plc = await MelsecPlc().start()
        try:
            port = plc.port if transport == "tcp" else plc.udp_port
            async with Harness(MelsecConnector(), site=SITE) as h:
                res = (await h.admin("test_connection", {"config": cfg(port, transport=transport)}))["result"]["devices"][0]
                assert res["ok"] and res["info"]["model"] == "Q03UDVCPU" and res["info"]["model_code"] == "0366"
                assert res["info"]["frame"] == f"3E binary over {transport.upper()}"
                h.config(cfg(port, transport=transport))
                await h.wait_for(lambda: len(h.mq.latest()) == len(POINTS), 5, "every point")
                v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
                assert 55 <= v["level"]["v"] <= 70 and 1460 <= v["speed"]["v"] <= 1500 and v["batch"]["v"] >= 1200
                assert v["product"]["v"] == "LINE 3 PRESS" and v["shift"]["v"] == 1234 and v["bit-d120-2"]["v"] is True
                assert v["running"]["v"] is True and v["m13"]["v"] is True and v["x1a"]["v"] is True and v["y3"]["v"] is True
                assert v["w1a0"]["v"] == 0x1234 and v["r0"]["v"] == 777 and v["timer"]["v"] == 42 and v["counter"]["v"] == 17
                assert v["status"]["v"] == 0 and v["always-on"]["v"] is True
                assert (v["beyond"]["q"], v["beyond"]["f"]) == (4, ["OUT_OF_RANGE"]) and (v["latch"]["q"], v["latch"]["f"]) == (4, ["NOT_SUPPORTED"])
                plc.running = False
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.mc.status"]["v"] == 2, 3, "CPU in STOP")
                assert h.schema_errors() == []
            assert set(plc.commands) <= {(0x0401, 0x0000), (0x0101, 0x0000)}
            # few requests: the D points share one batch read, the M points another
            assert plc.commands.count((0x0401, 0)) < len(POINTS) * 4
        finally:
            plc.stop()
    asyncio.run(run())


def test_browse_unreachable_and_validation():
    async def run():
        plc = await MelsecPlc().start()
        try:
            async with Harness(MelsecConnector(), site=SITE) as h:
                conf = cfg(plc.port)
                kinds = [i["name"] for i in (await h.admin("browse", {"config": conf, "path": "plc"}))["result"]["items"]]
                assert kinds[0] == "D · data registers" and "SD · special registers" in kinds
                d = {i["name"]: i for i in (await h.admin("browse", {"config": conf, "path": "plc/D"}))["result"]["items"]}
                assert len(d) == 32 and d["D31"]["address"] == {"device": "plc", "address": "D31", "type": "INT"}
                x = {i["name"]: i["info"]["sample"] for i in (await h.admin("browse", {"config": conf, "path": "plc/X"}))["result"]["items"]}
                assert x["X1A"] == "True" and len(x) == 32
                sd = (await h.admin("browse", {"config": conf, "path": "plc/SD"}))["result"]["items"]
                assert any(i["name"] == "SD203" and "operating status" in i["info"]["description"] for i in sd)
                dead = (await h.admin("test_connection", {"config": cfg(1)}))["result"]["devices"][0]
                assert not dead["ok"] and dead["error"]["code"] in ("CONN_REFUSED", "CONN_TIMEOUT")
                errs = await MelsecConnector().validate(cfg(plc.port, points=[("a", {"address": "M0", "type": "INT"}, "int"), ("b", {"address": "D0"}, "bool"),
                                                                                ("c", {"address": "D0", "type": "STRING"}, "int"), ("d", {"address": "X1G"}, "bool")]))
                assert len(errs) == 4 and "bit device" in errs[0] and "needs a bit" in errs[1] and "'string'" in errs[2]
        finally:
            plc.stop()
    asyncio.run(run())


def test_interop_pymcprotocol_reads_the_simulator():
    """pymcprotocol (MIT, test-only), an independent MC protocol client, reads tools/simulators/melsec_plc.py."""
    pymc = pytest.importorskip("pymcprotocol")

    async def run():
        plc = await MelsecPlc().start()
        box = {}

        def client():
            try:
                c = pymc.Type3E()
                c.connect("127.0.0.1", plc.port)
                box["cpu"] = c.read_cputype()
                box["d"] = c.batchread_wordunits("D102", 1)
                box["m"] = c.batchread_bitunits("M0", 2)
                box["w"] = c.batchread_wordunits("W1A0", 1)
                c.close()
            except Exception as exc:                                            # noqa: BLE001 — reported below
                box["err"] = repr(exc)
        th = threading.Thread(target=client)
        th.start()
        while th.is_alive():
            await asyncio.sleep(0.05)
        plc.stop()
        assert "err" not in box, box
        assert box["cpu"] == ("Q03UDVCPU", "0366") and 1460 <= box["d"][0] <= 1500 and box["m"][0] == 1 and box["w"] == [0x1234]
    asyncio.run(run())


def test_connection_dropped_by_the_plc_and_back():
    """The PLC closes the TCP connection (restart, too many clients): the device is unreachable, then read again."""
    async def run():
        plc = await MelsecPlc().start()
        try:
            async with Harness(MelsecConnector(), site=SITE) as h:
                h.config(cfg(plc.port, points=POINTS[:2]))
                await h.wait_for(lambda: h.mq.latest().get(f"{SITE}.mc.level", {}).get("q") == 192, 5, "first values")
                plc.drop()
                await h.wait_for(lambda: h.rt.c.devs["plc"].state == "unreachable", 5, "device lost")
                assert h.rt.c.devs["plc"].tasks[0].done() is False                     # the device's loop is still running
                await h.wait_for(lambda: h.rt.c.devs["plc"].state == "connected", 10, "reconnected")
                before = h.mq.latest()[f"{SITE}.mc.level"]["ts"]
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.mc.level"]["ts"] != before, 5, "values again")
        finally:
            plc.stop()
    asyncio.run(run())
