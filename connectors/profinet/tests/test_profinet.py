"""PROFINET connector tests: DCP and Read Implicit unit tests; end-to-end runs against tools/simulators/
profinet_device.py on an in-memory Ethernet segment (everywhere) and over real AF_PACKET sockets on the loopback
interface (Linux, with CAP_NET_RAW); pnio-dcp (MIT, test-only) as an independent DCP client of the simulator; and
Wireshark's dissectors (tshark, test-only) decoding the connector's frames and the replies when tshark is installed.

Run from the repository root:  python -m pytest connectors/profinet/tests -q
"""
import asyncio
import json
import os
import pathlib
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import uuid

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/profinet", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import ALLOW, ConnectorError, ReadOnlyGuard  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from profinet_connector import ProfinetConnector  # noqa: E402
from profinet_connector import dcp as D  # noqa: E402
from profinet_connector import rpc as R  # noqa: E402
from profinet_device import ProfinetDevices  # noqa: E402

SITE = "hq-cairo"
VALS = {"online": "bool", "ip_address": "string", "order_id": "string", "serial_number": "string", "software_revision": "string",
        "diagnosis_count": "int", "diagnosis_active": "bool", "maintenance_required": "bool", "diagnosis_text": "string"}


def raw_ok() -> bool:
    if not hasattr(socket, "AF_PACKET"):
        return False
    try:
        socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x8892)).close()
        return True
    except OSError:
        return False


def cfg(rpc_port, interface="eth1", devices=None):
    devs = devices or [{"id": "io", "name_of_station": "et200sp-tank1", "name": "Tank 1 remote I/O"},
                       {"id": "drive", "name_of_station": "g120-pump1"}, {"id": "ghost", "name_of_station": "nobody-here"}]
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "profinet", "name": "Tank farm PROFINET", "enabled": True,
            "connection": {"interface": interface, "identify_interval_s": 5, "identify_timeout_s": 0.5, "rpc_port": rpc_port, "rpc_timeout_ms": 400,
                           "devices": devs},
            "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "default_scan_ms": 1000},
            "points": [{"tag_id": f"{SITE}.pn.{d['id']}-{v.replace('_', '-')}", "address": {"device": d["id"], "value": v}, "data_type": dt}
                       for d in devs for v, dt in VALS.items()]}


@pytest.fixture
def segment(monkeypatch):
    seg = D.Segment()
    monkeypatch.setattr(D, "open_link", lambda interface: seg.join())
    return seg


# ===================================================================== unit tests
def test_dcp_and_read_implicit_frames():
    src = bytes.fromhex("020000000001")
    f = D.identify(src, 0x01020304)
    assert f[:6] == D.MULTICAST and f[12:14] == b"\x88\x92" and len(f) == 60
    assert f[14:30] == bytes.fromhex("fefe05000102030400010004ffff0000")       # FrameID, Identify request, xid, delay 1, all
    by_name = D.identify(src, 7, "et200sp-1")
    assert by_name[26:30] == bytes([2, 2, 0, 9]) and by_name[30:39] == b"et200sp-1"
    assert D.get(bytes(6), src, 1, [(1, 2)])[14:16] == b"\xfe\xfd"
    obj = R.object_uuid(0x002A, 0x0313, 1)
    assert str(obj) == "dea00000-6c97-11d1-8271-00010313002a"
    pdu = R.read_implicit(9, uuid.UUID(int=1), obj, 0, 0, 1, R.IM0)
    assert pdu[:8] == bytes([4, 0, 0x20, 0, 0x10, 0, 0, 0]) and pdu[8:24] == obj.bytes_le and pdu[24:40] == R.IF_IO_DEVICE.bytes_le
    assert struct.unpack_from("<H", pdu, 68)[0] == 5 and struct.unpack_from("<H", pdu, 74)[0] == len(pdu) - 80
    blk = pdu[100:]
    assert blk[:6] == bytes([0x00, 0x09, 0x00, 0x3C, 1, 0]) and struct.unpack_from(">H", blk, 34)[0] == 0xAFF0 and len(blk) == 64
    sim = ProfinetDevices()
    im = R.parse_im0(sim.im0(sim.devices[0]))
    assert (im["order_id"], im["serial_number"], im["software_revision"], im["hardware_revision"]) == ("6ES7155-6AU01-0BN0", "S C-K6PN12345", "V4.2.1", 3)
    sim.force_diag = True
    diags = R.parse_diagnosis(sim.diag_blocks(sim.devices[0], None))
    assert [(d.slot, d.subslot, d.channel, d.text, d.maintenance) for d in diags] == [(2, 1, 3, "slot 2.1 channel 3: line break", "fault")]
    assert R.parse_diagnosis(sim.diag_blocks(sim.devices[1], None))[0].maintenance == "maintenance required"
    with pytest.raises(R.RpcError, match="invalid index"):
        R.parse_read_response(bytes([0xDE, 0x80, 0xB0, 0x0A]) + bytes(16))
    g = ReadOnlyGuard("profinet", ALLOW["profinet"])
    for request in ("DCP_SET", "DCP_HELLO", "RPC_CONNECT", "RPC_WRITE", "RPC_CONTROL", "RPC_RELEASE"):
        with pytest.raises(ConnectorError):
            g.check(request)


# ===================================================================== end to end
def test_presence_identification_diagnosis_events_and_read_only(segment):
    async def run():
        sim = await ProfinetDevices().start()
        sim.attach(segment.join())
        sim.force_diag = False
        try:
            async with Harness(ProfinetConnector(), site=SITE) as h:
                res = (await h.admin("test_connection", {"config": cfg(sim.rpc_port)}))["result"]["devices"]
                assert [d["ok"] for d in res] == [True, True, False]
                assert res[0]["info"]["order_id"] == "6ES7155-6AU01-0BN0" and res[0]["info"]["vendor"] == "Siemens"
                assert "nobody-here" in res[2]["error"]["message"] and "1 without a name" in res[2]["error"]["message"]
                h.config(cfg(sim.rpc_port))
                await h.wait_for(lambda: h.mq.latest().get(f"{SITE}.pn.io-order-id", {}).get("q") == 192
                                 and h.mq.latest().get(f"{SITE}.pn.drive-diagnosis-count", {}).get("q") == 192, 5, "identification and diagnosis")
                v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
                assert v["io-online"]["v"] is True and v["io-ip-address"]["v"] == "127.0.0.1" and v["io-software-revision"]["v"] == "V4.2.1"
                assert v["io-diagnosis-active"]["v"] is False and v["drive-maintenance-required"]["v"] is True
                assert v["drive-diagnosis-text"]["v"] == "slot 1.1: threshold warning"
                assert v["ghost-online"]["v"] is False and v["ghost-online"]["q"] == 192 and v["ghost-order-id"]["q"] == 24
                sim.force_diag = True                                                 # the line break appears
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.pn.io-diagnosis-active"]["v"] is True, 4, "diagnosis appears")
                assert h.mq.latest()[f"{SITE}.pn.io-diagnosis-text"]["v"] == "slot 2.1 channel 3: line break"
                sim.force_diag = False
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.pn.io-diagnosis-active"]["v"] is False, 4, "diagnosis gone")
                evs = [(e["severity"], e["message"]) for e in h.mq.msgs("event") if e["type"] == "profinet.diagnosis"]
                assert ("high", "et200sp-tank1 slot 2.1 channel 3: line break appears") in evs
                assert ("info", "et200sp-tank1 slot 2.1 channel 3: line break is gone") in evs
                assert ("low", "g120-pump1 slot 1.1: threshold warning appears (maintenance required)") in evs
                assert h.schema_errors() == []
            assert set(sim.received) <= {("DCP", D.SVC_IDENTIFY), ("DCP", D.SVC_GET), ("RPC", R.OP_READ_IMPLICIT)}
        finally:
            sim.stop()
    asyncio.run(run())


def test_device_lost_and_back_browse_discovery_and_api_record_fallback(segment):
    async def run():
        sim = await ProfinetDevices().start()
        sim.attach(segment.join())
        sim.no_device_diag_record = True                                              # some devices have no 0xF80C record
        try:
            conf = cfg(sim.rpc_port, devices=[{"id": "io", "name_of_station": "et200sp-tank1"}])
            conf["connection"]["identify_interval_s"] = 5
            async with Harness(ProfinetConnector(), site=SITE) as h:
                items = (await h.admin("browse", {"config": conf}))["result"]["items"]
                assert items[0]["info"]["online"] is True
                new = [i for i in items if i["info"].get("found")]
                assert {i["name"] for i in new} == {"g120-pump1", "(no name) 02:00:5e:00:00:07"}
                assert next(i for i in new if i["name"] == "g120-pump1")["device_entry"] == {"id": "g120-pump1", "name_of_station": "g120-pump1", "name": "SINAMICS G120"}
                vals = {i["name"]: i["info"]["sample"] for i in (await h.admin("browse", {"config": conf, "path": "new:g120-pump1"}))["result"]["items"]}
                assert vals["order id"] == "6SL3246-0BA22-1FA0" and vals["diagnosis count"] == "1"
                h.config(conf)
                await h.wait_for(lambda: h.mq.latest().get(f"{SITE}.pn.io-diagnosis-count", {}).get("q") == 192, 5, "API record instead")
                assert h.rt.c.devs["io"].diag_index == R.DIAG_API
                sim.offline.add("et200sp-tank1")
                h.rt.c.config["connection"]["identify_interval_s"] = 0.3
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.pn.io-online"]["v"] is False, 15, "device lost")
                assert h.mq.latest()[f"{SITE}.pn.io-order-id"]["q"] == 24
                sim.offline.clear()
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.pn.io-online"]["v"] is True
                                 and h.mq.latest()[f"{SITE}.pn.io-order-id"]["q"] == 192, 15, "device back")
                assert h.schema_errors() == []
        finally:
            sim.stop()
    asyncio.run(run())


@pytest.mark.skipif(not raw_ok(), reason="raw Ethernet (AF_PACKET with CAP_NET_RAW) not available")
def test_raw_sockets_on_loopback():
    async def run():
        sim = await ProfinetDevices().start()
        sim.attach(D.RawLink("lo"))
        try:
            async with Harness(ProfinetConnector(), site=SITE) as h:
                res = (await h.admin("test_connection", {"config": cfg(sim.rpc_port, interface="lo")}))["result"]["devices"]
                assert [d["ok"] for d in res] == [True, True, False] and res[1]["info"]["serial_number"] == "XA-J81234567"
        finally:
            sim.stop()
    asyncio.run(run())


@pytest.mark.skipif(not raw_ok(), reason="raw Ethernet (AF_PACKET with CAP_NET_RAW) not available")
def test_interop_pnio_dcp_reads_the_simulator():
    """pnio-dcp (MIT, test-only), an independent DCP client, identifies the simulated devices over a raw socket."""
    pnio_dcp = pytest.importorskip("pnio_dcp")

    async def run():
        sim = await ProfinetDevices().start()
        sim.attach(D.RawLink("lo"))
        box = {}

        def ask():
            try:
                box["devs"] = {(d.name_of_station, d.IP, d.MAC, d.family) for d in pnio_dcp.DCP("127.0.0.1").identify_all(timeout=1)}
            except Exception as exc:                                              # noqa: BLE001 — reported below
                box["err"] = exc
        th = threading.Thread(target=ask)
        th.start()
        while th.is_alive():
            await asyncio.sleep(0.05)
        sim.stop()
        assert "err" not in box, box
        assert {("et200sp-tank1", "127.0.0.1", "28:63:36:5a:10:01", "ET200SP"), ("g120-pump1", "127.0.0.1", "28:63:36:5a:20:02", "SINAMICS G120")} <= box["devs"]
    asyncio.run(run())


# ===================================================================== Wireshark decodes our frames
def pcap(frames: list[bytes]) -> bytes:
    out = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)
    for k, f in enumerate(frames):
        out += struct.pack("<IIII", 1_700_000_000 + k, 0, len(f), len(f)) + f
    return out


def udp_frame(src_port: int, dst_port: int, payload: bytes) -> bytes:
    udp = struct.pack(">HHHH", src_port, dst_port, 8 + len(payload), 0) + payload
    ip = bytearray(struct.pack(">BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), 1, 0, 64, 17, 0, bytes([10, 0, 0, 1]), bytes([10, 0, 0, 2])))
    s = sum(struct.unpack(">10H", bytes(ip)))
    s = (s & 0xFFFF) + (s >> 16)
    ip[10:12] = struct.pack(">H", ~s & 0xFFFF)
    return bytes.fromhex("28633600aa01") + bytes.fromhex("020000000001") + b"\x08\x00" + bytes(ip) + udp


def tshark_json(frames: list[bytes]) -> list[dict]:
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "c.pcap")
        with open(path, "wb") as f:
            f.write(pcap(frames))
        out = subprocess.run(["tshark", "-r", path, "-T", "json", "--no-duplicate-keys", "-V"], capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, out.stderr[-500:]
        return json.loads(out.stdout)


def flat(obj, acc=None) -> dict:
    acc = {} if acc is None else acc
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, (dict, list)):
                flat(v, acc)
            else:
                acc.setdefault(k, []).append(v)
    elif isinstance(obj, list):
        for v in obj:
            flat(v, acc)
    return acc


@pytest.mark.skipif(shutil.which("tshark") is None, reason="tshark not installed (CI job plc-interop installs it)")
def test_wireshark_decodes_dcp_and_read_implicit():
    sim = ProfinetDevices()
    d = sim.devices[0]
    req = D.identify(bytes.fromhex("020000000001"), 0x11223344)
    blocks = sim._blocks(d)
    res = bytes.fromhex("020000000001") + bytes.fromhex(d["mac"].replace(":", "")) + b"\x88\x92" \
        + struct.pack(">HBBIHH", 0xFEFF, 5, 1, 0x11223344, 0, len(blocks)) + blocks
    pdu = R.read_implicit(1, uuid.UUID(int=7), R.object_uuid(d["vendor"], d["device"]), 0, 0, 1, R.IM0)
    answer = sim._rpc(pdu)
    packets = tshark_json([req, res, udp_frame(50000, 34964, pdu), udp_frame(34964, 50000, answer)])
    fields = [flat(p["_source"]["layers"]) for p in packets]
    for f in fields:
        assert "_ws.malformed" not in f and not any(k.startswith("_ws.malformed") for k in f), f.keys()
    layers = [p["_source"]["layers"] for p in packets]
    assert "pn_dcp" in layers[0] and "pn_dcp" in layers[1], [list(x) for x in layers[:2]]
    assert "et200sp-tank1" in json.dumps(layers[1]) and "ET200SP" in json.dumps(layers[1])   # NameOfStation and TypeOfStation decoded
    assert "dcerpc" in layers[2] and any(k.startswith("pn_io") or k == "pn_rt" for k in layers[2]), list(layers[2])
    req_text = json.dumps(layers[2]).lower()
    assert "0xaff0" in req_text or '"45040"' in req_text, req_text[:2000]            # the I&M0 record index, as Wireshark reads it
    texts = json.dumps(packets[3])
    assert "6ES7155-6AU01-0BN0" in texts and "S C-K6PN12345" in texts
