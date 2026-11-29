"""EtherNet/IP connector tests: encapsulation, path, PCCC and data-type unit tests; end-to-end runs against
tools/simulators/logix_plc.py (a ControlLogix in slot 0 and a MicroLogix 1400) over real TCP and UDP, with every
published message checked against the schemas; interoperability with cpppo (GPL, test-only) as an independent
Logix-style server, and pycomm3 (MIT, test-only) as an independent client of the simulator.

Run from the repository root:  python -m pytest connectors/enip/tests -q
"""
import asyncio
import pathlib
import socket
import struct
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/enip", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from enip_connector import EnipConnector  # noqa: E402
from enip_connector import cip as C  # noqa: E402
from enip_connector.client import EnipClient  # noqa: E402
from logix_plc import LogixPlc  # noqa: E402
from opcare_connector_sdk import ALLOW, ConnectorError, ReadOnlyGuard  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402

SITE = "hq-cairo"
READ_SERVICES = {0x03, 0x0A, 0x0E, 0x4B, 0x4C, 0x52, 0x55}


def cfg(plc_port, slc_port=None, points=None, slot=0):
    devs = [{"id": "logix", "host": "127.0.0.1", "port": plc_port, "slot": slot, "name": "Tank farm PLC"}]
    if slc_port:
        devs.append({"id": "slc", "host": "127.0.0.1", "port": slc_port, "kind": "pccc", "name": "Wellhead MicroLogix"})
    devs.append({"id": "drive", "host": "127.0.0.1", "port": plc_port, "kind": "cip", "slot": slot})
    pts = points or [
        ("logix", "level", {"tag": "Tank_Level"}, "float"), ("logix", "pump-speed", {"tag": "Pump1.Speed"}, "float"),
        ("logix", "pump-running", {"tag": "Pump1.Running"}, "bool"), ("logix", "temp-3", {"tag": "Temps[3]"}, "float"),
        ("logix", "product", {"tag": "Product_Name"}, "string"), ("logix", "flow", {"tag": "Program:MainProgram.Flow_Rate"}, "float"),
        ("logix", "status-bit5", {"tag": "Status_Word.5"}, "bool"), ("logix", "pump2-fault", {"tag": "Pumps[2].Fault"}, "bool"),
        ("logix", "missing", {"tag": "No_Such_Tag"}, "float"), ("logix", "whole-udt", {"tag": "Pump1"}, "float"),
        ("drive", "product-name", {"class": 1, "instance": 1, "attribute": 7, "cip_type": "SHORT_STRING"}, "string"),
        ("drive", "vendor", {"class": 1, "instance": 1, "attribute": 1, "cip_type": "UINT"}, "int")]
    if slc_port and not points:
        pts += [("slc", "n7-3", {"pccc": "N7:3"}, "int"), ("slc", "f8-1", {"pccc": "F8:1"}, "float"), ("slc", "b3-0-2", {"pccc": "B3:0/2"}, "bool"),
                ("slc", "t4-acc", {"pccc": "T4:0.ACC"}, "int"), ("slc", "well-name", {"pccc": "ST10:0"}, "string"),
                ("slc", "no-file", {"pccc": "N20:0"}, "int")]
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "enip", "name": "Tank farm", "enabled": True,
            "connection": {"devices": devs}, "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "default_scan_ms": 1000, "request_timeout_ms": 2000},
            "points": [{"tag_id": f"{SITE}.plc.{n}", "address": {"device": d, **a}, "data_type": dt} for d, n, a, dt in pts]}


# ===================================================================== unit tests
def test_paths_encapsulation_and_pccc_frames():
    assert C.tag_path("Motor[3].Speed") == bytes.fromhex("91054d6f746f7200280391055370656564 00".replace(" ", ""))
    assert C.split_tag("Program:Main.Pump[2].Speed") == ["Program:Main", "Pump", 2, "Speed"] and C.split_tag("A[1,2]") == ["A", 1, 2]
    assert C.bit_of("Flags.5") == ("Flags", 5) and C.bit_of("Pump.Speed") == ("Pump.Speed", None)
    assert C.element(300) == bytes([0x29, 0, 0x2C, 0x01]) and C.class_path(0x6B, 0x1234) == bytes([0x20, 0x6B, 0x25, 0, 0x34, 0x12])
    for bad in ("1abc", "Tag..x", "Program:Main", ""):
        with pytest.raises(C.CipError):
            C.split_tag(bad)
    rr = C.send_rr_data(0x11223344, C.read_tag("X"))
    e = C.parse_encap(rr)
    assert (e.command, e.session, len(rr)) == (C.SEND_RR_DATA, 0x11223344, 24 + 16 + 8)
    us = C.unconnected_send(C.read_tag("X"), C.route(0))
    assert us[:6] == bytes([0x52, 2, 0x20, 0x06, 0x24, 0x01]) and us[-4:] == bytes([1, 0, 1, 0])
    a = C.parse_pccc_address("T4:0.ACC")
    req = C.pccc_read(a, 0x1234)
    assert req[:6] == bytes([0x4B, 2, 0x20, 0x67, 0x24, 0x01]) and req[13:] == bytes([0x0F, 0, 0x34, 0x12, 0xA2, 2, 4, 0x86, 0, 2])
    assert C.parse_pccc_address("I:0/3") == C.PcccAddress("I", 1, 0, 0, 3, "I:0/3") and C.parse_pccc_address("s:1").file_number == 2
    for bad in ("N:0", "X7:0", "N7", "N7:256"):
        with pytest.raises(C.CipError):
            C.parse_pccc_address(bad)
    assert C.decode(0xCA, None, struct.pack("<f", 21.5)) == 21.5 and C.decode(0xC1, None, b"\x01") is True
    assert C.decode(C.STRUCT, C.STRING_HANDLE, struct.pack("<i", 5) + b"Hello".ljust(82, b"\x00")) == "Hello"
    with pytest.raises(C.CipError):
        C.decode(C.STRUCT, 0x0123, bytes(12))
    g = ReadOnlyGuard("enip", ALLOW["enip"])
    for request in ("WRITE_TAG", "READ_MODIFY_WRITE", "SET_ATTRIBUTE_SINGLE", "FORWARD_OPEN", "RESET", "PCCC_WRITE_OR_OTHER"):
        with pytest.raises(ConnectorError):
            g.check(request)
    c = EnipClient(g, "127.0.0.1")
    write = C.mr_request(0x4D, C.tag_path("X"), struct.pack("<HH", 0xC4, 1) + bytes(4))
    with pytest.raises(ConnectorError):
        c._check(write)
    with pytest.raises(ConnectorError):
        c._check(C.multiple([C.read_tag("A"), write]))                               # a write hidden in a batch
    pccc_write = bytearray(C.pccc_read(a, 1))
    pccc_write[17] = 0xAA                                                              # FNC 0xAA: protected typed logical write
    with pytest.raises(ConnectorError):
        c._check(bytes(pccc_write))


# ===================================================================== end to end with the simulator
def test_logix_pccc_and_cip_values_quality_and_read_only():
    async def run():
        plc, slc = await LogixPlc(slot=0).start(), await LogixPlc(personality="slc", slot=None).start()
        try:
            async with Harness(EnipConnector(), site=SITE) as h:
                res = (await h.admin("test_connection", {"config": cfg(plc.port, slc.port)}))["result"]["devices"]
                assert [d["ok"] for d in res] == [True, True, True]
                assert res[0]["info"]["product"] == "1756-L83E/B LOGIX5583E" and res[0]["info"]["controller_tags"] == 10 and res[0]["info"]["programs"] == 1
                assert res[1]["info"]["product"].startswith("1766") and res[1]["info"]["route"] == "direct"
                h.config(cfg(plc.port, slc.port))
                await h.wait_for(lambda: len(h.mq.latest()) == 18, 5, "all points")
                v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
                assert 54 < v["level"]["v"] < 71 and 1460 < v["pump-speed"]["v"] < 1500 and v["pump-running"]["v"] is True
                assert v["product"]["v"] == "Crude blend A" and 112 < v["flow"]["v"] < 125 and v["status-bit5"]["v"] is True
                assert v["pump2-fault"]["v"] is True and 20 < v["temp-3"]["v"] < 25
                assert (v["missing"]["q"], v["missing"]["f"]) == (4, ["NOT_FOUND"]) and v["whole-udt"]["f"] == ["STRUCTURE"]
                assert v["product-name"]["v"] == "1756-L83E/B LOGIX5583E" and v["vendor"]["v"] == 1
                assert 400 <= v["n7-3"]["v"] <= 600 and 12 < v["f8-1"]["v"] < 15 and v["b3-0-2"]["v"] is True
                assert 0 <= v["t4-acc"]["v"] < 10000 and v["well-name"]["v"] == "WELL-07 GAS" and v["no-file"]["f"] == ["NOT_FOUND"]
                diag = await h.rt.c.diagnostics()
                assert diag["devices"]["logix"]["batched"] >= 1                                # Multiple Service Packet
                rn = (await h.admin("read_now", {"addresses": [{"address": {"device": "logix", "tag": "Batch_Count"}, "data_type": "int"},
                                                                {"address": {"device": "slc", "pccc": "L9:0"}, "data_type": "int"}]}))["result"]["values"]
                assert rn[0]["v"] >= 1200 and rn[1]["v"] >= 1234567
                assert h.schema_errors() == []
            assert set(plc.services) <= READ_SERVICES and set(slc.services) <= READ_SERVICES, (set(plc.services), set(slc.services))
        finally:
            plc.stop()
            slc.stop()
    asyncio.run(run())


def test_browse_tags_programs_udts_arrays_pccc_and_discovery():
    async def run():
        plc, slc = await LogixPlc(slot=0).start(), await LogixPlc(personality="slc", slot=None).start()
        try:
            async with Harness(EnipConnector(), site=SITE) as h:
                conf = cfg(plc.port, slc.port)
                top = {i["name"]: i for i in (await h.admin("browse", {"config": conf, "path": "logix"}))["result"]["items"]}
                assert "__internal" not in top and top["Tank_Level"]["address"] == {"device": "logix", "tag": "Tank_Level"}
                assert top["Pump1"]["kind"] == "folder" and top["Pump1"]["info"]["type"] == "PUMP_UDT"
                assert top["Temps[10]"]["kind"] == "folder" and top["Product_Name"]["data_type"] == "string" and top["Program:MainProgram"]["kind"] == "folder"
                members = {i["name"]: i for i in (await h.admin("browse", {"config": conf, "path": "logix/Pump1"}))["result"]["items"]}
                assert set(members) == {"Speed", "Hours", "Running", "Fault"} and members["Running"]["data_type"] == "bool"   # hidden BOOL host left out
                prog = [i["address"]["tag"] for i in (await h.admin("browse", {"config": conf, "path": "logix/Program:MainProgram"}))["result"]["items"]]
                assert prog == ["Program:MainProgram.Step", "Program:MainProgram.Flow_Rate", "Program:MainProgram.Valve_Open"]
                temps = (await h.admin("browse", {"config": conf, "path": "logix/Temps[]"}))["result"]["items"]
                assert len(temps) == 10 and temps[3]["address"]["tag"] == "Temps[3]" and float(temps[3]["info"]["sample"]) > 20
                pump2 = {i["name"] for i in (await h.admin("browse", {"config": conf, "path": "logix/Pumps[2]"}))["result"]["items"]}
                assert pump2 == {"Speed", "Hours", "Running", "Fault"}
                files = [i["name"] for i in (await h.admin("browse", {"config": conf, "path": "slc"}))["result"]["items"]]
                assert {"N7:0", "F8:0", "B3:0", "T4:0.ACC", "S:1"} <= set(files) and "N10:0" not in files
                ident = (await h.admin("browse", {"config": conf, "path": "drive"}))["result"]["items"]
                assert any(i["name"] == "Identity › Product name" for i in ident)
                other = await LogixPlc(host="127.0.0.2", personality="slc", slot=None).start() if sys.platform == "linux" else None
                if other:
                    try:
                        found = (await h.admin("browse", {"config": conf, "address": "127.0.0.2", "port": other.port, "listen_s": 1}))["result"]["items"]
                        new = [i for i in found if i.get("device_entry")]
                        assert new and new[0]["device_entry"]["kind"] == "pccc" and new[0]["device_entry"]["host"] == "127.0.0.2"
                    finally:
                        other.stop()
            c = EnipClient(ReadOnlyGuard("enip", ALLOW["enip"]), "127.0.0.1", plc.port, 0)
            await c.open()
            try:
                t, _, raw = (await c.read_tags([("Big_Array", 200)]))[0]                        # 800 bytes: Read Tag Fragmented
                assert t == 0xC4 and C.decode(t, None, raw, 200) == list(range(1000, 1200)) and c.stats["fragments"] >= 1
            finally:
                await c.close()
            assert set(plc.services) <= READ_SERVICES and set(slc.services) <= READ_SERVICES
        finally:
            plc.stop()
            slc.stop()
    asyncio.run(run())


def test_wrong_slot_and_unreachable_device():
    async def run():
        plc = await LogixPlc(slot=3).start()
        try:
            async with Harness(EnipConnector(), site=SITE) as h:
                res = (await h.admin("test_connection", {"config": cfg(plc.port, slot=0)}))["result"]["devices"][0]
                assert not res["ok"] and "slot 0" in res["error"]["message"]
                conf = cfg(plc.port, points=[("logix", "level", {"tag": "Tank_Level"}, "float")], slot=3)
                conf["connection"]["devices"].append({"id": "gone", "host": "127.0.0.1", "port": 1})
                conf["points"].append({"tag_id": f"{SITE}.plc.gone", "address": {"device": "gone", "tag": "X"}, "data_type": "float"})
                h.config(conf)
                await h.wait_for(lambda: h.mq.latest().get(f"{SITE}.plc.level", {}).get("q") == 192
                                 and h.mq.latest().get(f"{SITE}.plc.gone", {}).get("q") == 24, 6, "one device up, one down")
                assert h.schema_errors() == []
        finally:
            plc.stop()
    asyncio.run(run())


def test_validation():
    async def run():
        c = EnipConnector()
        bad = cfg(44818, 44819, points=[("logix", "a", {"pccc": "N7:0"}, "int"), ("slc", "b", {"tag": "X"}, "int"),
                                         ("logix", "c", {"tag": "X", "pccc": "N7:0"}, "int"), ("ghost", "d", {"tag": "X"}, "int"),
                                         ("slc", "e", {"pccc": "ST9:0"}, "int"), ("logix", "f", {"tag": "X"}, "int"), ("logix", "g", {"tag": "X"}, "int")])
        errs = " | ".join(await c.validate(bad))
        for text in ("is a logix device; this address is for a pccc device", "is a pccc device; this address is for a logix device",
                     "exactly one of", "unknown device 'ghost'", "string file", "already tag"):
            assert text in errs, (text, errs)
        assert await c.validate(cfg(44818, 44819)) == []
    asyncio.run(run())


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    try:
        return s.getsockname()[1]
    finally:
        s.close()


def test_interop_cpppo_logix_server():
    """cpppo (GPL, test-only) as an independent Logix-style server behind a backplane route: our reads, batching, routing."""
    pytest.importorskip("cpppo")
    port = _free_port()
    proc = subprocess.Popen([sys.executable, "-m", "cpppo.server.enip", "-a", f"127.0.0.1:{port}", "--route-path", '"1/0"', "--no-print",
                             "Tank_Level=REAL", "Counts=DINT[10]", "Running=BOOL", "Speed=INT"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", port), 0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        seed = subprocess.run([sys.executable, "-m", "cpppo.server.enip.client", "-a", f"127.0.0.1:{port}", "--route-path", '"1/0"',
                               "Tank_Level=(REAL)42.5", "Counts[3]=(DINT)777", "Running=(BOOL)1", "Speed=(INT)-12"], capture_output=True, timeout=30)
        assert seed.returncode == 0, seed.stderr[-500:]

        async def run():
            conf = cfg(port, points=[("logix", "level", {"tag": "Tank_Level"}, "float"), ("logix", "c3", {"tag": "Counts[3]"}, "int"),
                                     ("logix", "running", {"tag": "Running"}, "bool"), ("logix", "speed", {"tag": "Speed"}, "int"),
                                     ("logix", "nope", {"tag": "Nope"}, "int")])
            conf["connection"]["devices"] = conf["connection"]["devices"][:1]
            async with Harness(EnipConnector(), site=SITE) as h:
                res = (await h.admin("test_connection", {"config": conf}))["result"]["devices"][0]
                assert res["ok"] and res["info"]["vendor"].startswith("Rockwell"), res
                h.config(conf)
                await h.wait_for(lambda: len(h.mq.latest()) == 5, 6, "values from cpppo")
                v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
                assert (v["level"]["v"], v["c3"]["v"], v["running"]["v"], v["speed"]["v"]) == (42.5, 777, True, -12)
                assert v["nope"]["f"] == ["NOT_FOUND"] and (await h.rt.c.diagnostics())["devices"]["logix"]["batched"] >= 1
                assert h.schema_errors() == []
        asyncio.run(run())
    finally:
        proc.terminate()
        proc.wait(5)


def test_interop_pycomm3_reads_the_simulator():
    """pycomm3 (MIT, test-only), an independent Logix client, reads the simulator's tag list, UDT template, program tags
    and values — so the simulator our tests use behaves like a controller."""
    pytest.importorskip("pycomm3")
    import threading

    from pycomm3 import LogixDriver
    loop, box = asyncio.new_event_loop(), {}

    def serve():
        asyncio.set_event_loop(loop)
        box["plc"] = loop.run_until_complete(LogixPlc(slot=0).start())
        loop.run_forever()
    threading.Thread(target=serve, daemon=True).start()
    for _ in range(50):
        if "plc" in box:
            break
        time.sleep(0.05)
    try:
        with LogixDriver(f"127.0.0.1:{box['plc'].port}/0", init_program_tags=True) as d:
            assert {"Tank_Level", "Pump1", "Pumps", "Program:MainProgram.Flow_Rate"} <= set(d.tags)
            assert d.tags["Pump1"]["data_type"]["name"] == "PUMP_UDT"
            assert d.read("Pump1.Running").value is True and d.read("Product_Name").value == "Crude blend A"
            assert 20 < d.read("Temps[3]").value < 25 and d.read("Pumps[2].Fault").value is True
    finally:
        loop.call_soon_threadsafe(lambda: (box["plc"].stop(), loop.stop()))
