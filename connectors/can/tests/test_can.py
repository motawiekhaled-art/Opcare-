"""CAN connector tests: frame codecs, J1939 decoding (ranges, DM1, transport protocol), NMEA 2000 fast packets, DBC
parsing and signal extraction (checked against cantools, MIT, when installed), and the connector end to end against
tools/simulators/vehicle_bus.py through a CAN-to-Ethernet gateway (TCP and UDP) and an SLCAN adapter: J1939 values,
requests for on-request PGNs, fault codes and events, DBC signals with multiplexing, CANopen state, PDOs, SDO reads,
emergency events, browse, test_connection, read_now, read-only.

With a vcan0 interface (CI: modprobe vcan), the SocketCAN path is tested too, and python-can + canopen (MIT, test-only)
act as an independent CANopen node and J1939 sender.

Run from the repository root:  python -m pytest connectors/can/tests -q
"""
import asyncio
import os
import pathlib
import random
import socket
import struct
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/can", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import ALLOW, ConnectorError, ReadOnlyGuard  # noqa: E402
from opcare_connector_sdk import canbus as CB  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from can_connector import CanConnector  # noqa: E402
from can_connector import canopen as CO  # noqa: E402
from can_connector import dbc as D  # noqa: E402
from can_connector import j1939 as J  # noqa: E402
from vehicle_bus import DBC_TEXT, VehicleBus  # noqa: E402

SITE = "hq-cairo"
DEVICES = [{"id": "engine", "name": "Genset engine", "kind": "j1939", "source_address": 0}, {"id": "dash", "kind": "j1939", "source_address": 23},
           {"id": "io", "name": "I/O node", "kind": "canopen", "node_id": 5}, {"id": "body", "kind": "frames"}]
POINTS = [("rpm", {"device": "engine", "spn": 190}, "float"), ("coolant", {"device": "engine", "spn": 110}, "float"),
          ("oil-pressure", {"device": "engine", "spn": 100}, "float"), ("gen-freq", {"device": "engine", "spn": 2436}, "float"),
          ("gen-power", {"device": "engine", "spn": 2452}, "float"), ("hours", {"device": "engine", "spn": 247}, "float"),
          ("fuel-temp-na", {"device": "engine", "spn": 175}, "float"),
          ("custom-load", {"device": "engine", "pgn": 61443, "start_bit": 16, "length": 8, "factor": 1, "offset": 0}, "int"),
          ("dtc-count", {"device": "engine", "dm1": "active_count"}, "int"), ("dtcs", {"device": "engine", "dm1": "dtcs"}, "string"),
          ("amber", {"device": "engine", "dm1": "lamp_amber"}, "bool"), ("fuel", {"device": "dash", "spn": 96}, "float"),
          ("ai1", {"device": "io", "pdo": 1, "start_bit": 0, "length": 16, "signed": True}, "int"),
          ("ai2", {"device": "io", "pdo": 1, "start_bit": 16, "length": 16, "signed": True}, "int"),
          ("io-temp", {"device": "io", "pdo": 2, "start_bit": 32, "length": 32, "float": True}, "float"),
          ("io-name", {"device": "io", "index": 0x1008, "data_kind": "string"}, "string"),
          ("io-location", {"device": "io", "index": 0x2003, "data_kind": "string"}, "string"),
          ("io-missing", {"device": "io", "index": 0x2222, "data_kind": "u16"}, "int"),
          ("io-state", {"device": "io", "field": "state"}, "string")]


def cfg(conn, points=POINTS, devices=DEVICES, scan=300):
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "can", "name": "Genset 1 CAN bus", "enabled": True,
            "connection": {"devices": devices, **conn}, "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "default_scan_ms": scan, "request_timeout_ms": 2000},
            "points": [{"tag_id": f"{SITE}.can.{n}", "address": a, "data_type": dt} for n, a, dt in points]}


def test_codecs_j1939_fast_packets_and_dm1():
    f = CB.CanFrame(0x18FEEE00, bytes(range(8)), True, 0)
    assert CB.canet_decode(CB.canet_encode(f), 0) == f
    assert CB.slcan_decode(CB.slcan_encode(f).rstrip(b"\r"), 0) == f
    assert CB.slcan_decode(b"t3E83112233", 0) == CB.CanFrame(0x3E8, b"\x11\x22\x33", False, 0)
    assert CB.ydraw_decode(b"17:33:21.107 R 19F51323 01 02 03", 0) == CB.CanFrame(0x19F51323, b"\x01\x02\x03", True, 0)
    assert CB.j1939_split(0x0CF00400) == (3, 61444, 0, 255)
    assert CB.j1939_split(CB.j1939_id(59904, 249, 6, 0)) == (6, 59904, 249, 0)              # PDU1: destination in PS
    assert CB.j1939_id(65262, 0) == 0x18FEEE00
    # J1939-71 ranges: 0xFF.. not available, 0xFE.. error, above the valid range reserved
    assert J.decode(b"\x00\x00\x00\x20\x4E", 24, 16, 0.125, 0) == (2500.0, "ok")
    assert J.decode(b"\xff" * 8, 24, 16, 0.125, 0) == (None, "na")
    assert J.decode(b"\x00\x00\x00\x00\xFE", 24, 16, 0.125, 0) == (None, "error")
    assert J.decode(b"\xFB", 0, 8, 1, 0) == (None, "reserved") and J.decode(b"\x7D", 0, 8, 1, -40)[0] == 85
    dm = J.parse_dm1(J.encode_dm1({"amber": 1, "mil": 1}, [(100, 1, 3), (520192, 31, 127)]))
    assert dm["lamps"] == {"protect": 0, "amber": 1, "red": 0, "mil": 1} and [(d.spn, d.fmi, d.occurrences) for d in dm["dtcs"]] == [(100, 1, 3), (520192, 31, 127)]
    assert J.parse_dm1(J.encode_dm1({}, []))["dtcs"] == []
    # transport protocol (BAM) and NMEA 2000 fast packets
    tp = CB.TransportAssembler()
    payload = J.encode_dm1({"red": 1}, [(110, 0, 1), (100, 1, 2), (190, 2, 1)])
    assert tp.feed(0xEC00, 0, bytes([0x20, len(payload), 0, 2, 0xFF, 0xCA, 0xFE, 0x00]), 0) is None
    assert tp.feed(0xEB00, 0, b"\x01" + payload[:7], 0.01) is None
    assert tp.feed(0xEB00, 0, b"\x02" + payload[7:14].ljust(7, b"\xff"), 0.02) == (65226, 0, payload)
    fp = CB.FastPacketAssembler()
    msg = bytes(range(40))
    frames = CB.fast_packet_frames(msg, seq=3)
    random.Random(1).shuffle(frames[1:])
    outs = [fp.feed(129029, 7, fr, 0) for fr in [frames[0]] + sorted(frames[1:], key=lambda x: x[0] & 0x1F)]
    assert outs[-1] == msg and all(o is None for o in outs[:-1])


def test_dbc_parser_and_extraction():
    msgs = {m.name: m for m in D.parse(DBC_TEXT)}
    body, hyd = msgs["BodyStatus"], msgs["HydraulicPack"]
    assert (body.can_id, body.extended, hyd.can_id, hyd.extended) == (1000, False, 0x18FF50E5, True)
    sig = {s.name: s for s in body.signals}
    assert sig["VehicleSpeed"].byte_order == "big_endian" and sig["CabinTemp"].signed and sig["DoorOpen"].values == {0: "Closed", 1: "Open"}
    assert sig["BatterySoc"].comment.startswith("State of charge") and hyd.multiplexer.name == "Page"
    assert D.to_address(hyd, next(s for s in hyd.signals if s.name == "ValveCurrent"))["mux_value"] == 2
    rnd = random.Random(7)
    for _ in range(300):                                       # insert / extract round trip, both byte orders
        length, order = rnd.randint(1, 32), rnd.choice(["little_endian", "big_endian"])
        start = rnd.randint(0, 64 - length) if order == "little_endian" else rnd.choice([b * 8 + 7 for b in range(4)])
        v = rnd.getrandbits(length)
        buf = bytearray(8)
        D.insert(buf, v, start, length, order)
        assert D.extract(bytes(buf), start, length, order) == v
    with pytest.raises(ValueError, match="line 2"):
        D.parse("VERSION \"\"\nBO_ x Broken")
    cantools = pytest.importorskip("cantools")
    db = cantools.database.load_string(DBC_TEXT, "dbc")
    for m in msgs.values():
        ref = db.get_message_by_frame_id(m.can_id)
        for _ in range(200):
            data = bytearray(rnd.getrandbits(8) for _ in range(8))
            if m.multiplexer:
                data[0] = rnd.choice([1, 2])
            want = ref.decode(bytes(data), decode_choices=False, scaling=False)
            for s in m.signals:
                if s.name in want:
                    assert D.extract(bytes(data), s.start_bit, s.length, s.byte_order, s.signed) == want[s.name], (m.name, s.name)


def test_values_events_requests_and_read_only_through_a_canet_gateway():
    async def run():
        sim = await VehicleBus(period_s=0.05).start()
        try:
            conn = {"adapter": "canet", "host": "127.0.0.1", "port": sim.ports["canet"],
                    "request_pgns": [{"pgn": 65253, "device": "engine", "interval_s": 2}, {"pgn": 65257, "interval_s": 3}]}
            async with Harness(CanConnector(), site=SITE) as h:
                res = (await h.admin("test_connection", {"config": cfg(conn)}, timeout_ms=15000))["result"]["devices"]
                byid = {d["id"]: d for d in res}
                assert all(d["ok"] for d in res), res
                assert byid["engine"]["info"]["active_dtcs"] == 2 and "EEC1" in byid["engine"]["info"]["known"]
                assert byid["io"]["info"]["name"] == "Opcare IO-8 simulated node" and byid["io"]["info"]["state"] == "operational"
                # DBC import through browse, into the frames device
                dbc_items = (await h.admin("browse", {"config": cfg(conn), "path": "dbc", "dbc": DBC_TEXT}))["result"]["items"]
                assert {i["name"] for i in dbc_items} >= {"BodyStatus.VehicleSpeed", "HydraulicPack.PumpPressure", "HydraulicPack.ValveCurrent"}
                c = cfg(conn)
                c["points"] += [{"tag_id": f"{SITE}.can.{i['name'].lower().replace('.', '-')}", "address": i["address"], "data_type": "float"}
                                for i in dbc_items]
                h.config(c)
                await h.wait_for(lambda: {"hours", "io-temp", "hydraulicpack-valvecurrent", "hydraulicpack-pumppressure", "io-name", "io-missing"}
                                 <= {k.split(".")[-1] for k in h.mq.latest()}, 15, "values")
                v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
                assert 1480 < v["rpm"]["v"] < 1520 and v["coolant"]["v"] in (82.0, 83.0, 84.0, 85.0, 86.0) and v["gen-freq"]["q"] == 192
                assert 230000 < v["gen-power"]["v"] < 280000 and abs(v["hours"]["v"] - 12345.6) < 1 and 65 < v["fuel"]["v"] < 72
                assert v["fuel-temp-na"]["q"] == 192 and v["custom-load"]["v"] in range(50, 75)
                assert v["dtc-count"]["v"] == 2 and v["dtcs"]["v"] == "100/1; 110/0" and v["amber"]["v"] is True
                assert 800 < v["ai1"]["v"] < 1600 and 39 < v["io-temp"]["v"] < 44 and v["io-state"]["v"] == "operational"
                assert v["io-name"]["v"] == "Opcare IO-8 simulated node" and v["io-location"]["v"] == "Pump room west, cabinet 2"
                assert v["io-missing"]["q"] == 4 and v["io-missing"]["f"] == ["NOT_FOUND"]
                assert 70 < v["bodystatus-batterysoc"]["v"] < 90 and 30 < v["bodystatus-vehiclespeed"]["v"] < 50
                assert v["bodystatus-odometer"]["v"] == 12345.6 and v["hydraulicpack-pumppressure"]["v"] == 185.5 and v["hydraulicpack-valvecurrent"]["v"] == 640
                # DM1 changes and CANopen emergencies are events
                sim.genset.dtcs = [(100, 1, 4)]
                sim.genset.lamps = {"red": 1}
                sim.node.emcy(0x4210)
                await h.wait_for(lambda: {"j1939.dtc_cleared", "canopen.emcy"} <= {e["type"] for e in h.mq.msgs("event")}, 5, "events")
                ev = {e["type"]: e for e in h.mq.msgs("event")}
                assert ev["j1939.dtc_active"]["severity"] == "medium" and ev["canopen.emcy"]["attrs"]["code"] == 0x4210
                assert "temperature" in ev["canopen.emcy"]["message"]
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.can.dtc-count"]["v"] == 1, 5, "one fault")
                # read_now: the newest frame value and a live SDO read
                got = (await h.admin("read_now", {"addresses": [{"address": {"device": "engine", "spn": 190}}, {"address": {"device": "io", "index": 0x1018, "subindex": 4, "data_kind": "u32"}, "data_type": "int"}]}))["result"]["values"]
                assert got[0]["q"] == 192 and got[1]["v"] == 26120531
                assert h.schema_errors() == []
            assert sim.bus.refused == [] and 65253 in sim.genset.requests and 65257 in sim.genset.requests
            assert {(0x1008, 0), (0x2003, 0)} <= set(sim.node.uploads)
            sent = [f for f in sim.bus.received if f.extended]
            assert sent and all(CB.j1939_split(f.can_id)[1] in (J.REQUEST, J.ADDRESS_CLAIM) for f in sent)
            assert CB.j1939_split(sent[0].can_id)[1] == J.ADDRESS_CLAIM and CB.j1939_split(sent[0].can_id)[2] == 249
        finally:
            sim.stop()
    asyncio.run(run())


def test_slcan_listen_only_and_udp_gateway():
    async def run():
        sim = await VehicleBus(period_s=0.05).start()
        try:
            pts = [p for p in POINTS if "index" not in p[1]]
            conn = {"adapter": "slcan", "host": "127.0.0.1", "port": sim.ports["slcan"]}
            async with Harness(CanConnector(), site=SITE) as h:
                h.config(cfg(conn, pts))
                await h.wait_for(lambda: len(h.mq.latest()) >= 12, 15, "values over SLCAN")
            assert sim.bus.received == [] and sim.bus.refused == []                     # opened with "L": nothing sent
            # a CAN-to-Ethernet gateway over UDP: datagrams from the configured gateway only
            u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            u.bind(("127.0.0.1", 0))
            local = u.getsockname()[1]
            u.close()
            sim2 = await VehicleBus(period_s=0.05).start(udp_to=("127.0.0.1", local))
            try:
                conn = {"adapter": "canet", "transport": "udp", "host": "127.0.0.1", "port": sim2.ports["udp"], "local_port": local}
                async with Harness(CanConnector(), site=SITE) as h:
                    h.config(cfg(conn, [p for p in pts if p[1]["device"] in ("engine", "body")], devices=DEVICES[:1] + DEVICES[3:]))
                    await h.wait_for(lambda: f"{SITE}.can.rpm" in h.mq.latest(), 10, "values over UDP")
            finally:
                sim2.stop()
        finally:
            sim.stop()
    asyncio.run(run())


def test_unreachable_devices_validation_guard_and_browse():
    async def run():
        sim = await VehicleBus(period_s=0.05).start()
        try:
            devs = DEVICES + [{"id": "missing", "kind": "j1939", "source_address": 40, "silence_s": 2}]
            conn = {"adapter": "canet", "host": "127.0.0.1", "port": sim.ports["canet"]}
            async with Harness(CanConnector(), site=SITE) as h:
                top = (await h.admin("browse", {"config": cfg(conn, devices=devs), "path": ""}))["result"]["items"]
                assert [i["path"] for i in top][-1] == "heard"
                heard = {i["path"]: i for i in (await h.admin("browse", {"config": cfg(conn, devices=devs), "path": "heard", "listen_s": 2}))["result"]["items"]}
                assert heard["heard/sa0"]["info"]["known"] and heard["heard/node5"]["device_entry"] == {"id": "node-5", "name": "CANopen node 5", "kind": "canopen", "node_id": 5}
                eng = {i["path"]: i for i in (await h.admin("browse", {"config": cfg(conn, devices=devs), "path": "engine", "listen_s": 2}))["result"]["items"]}
                assert eng["engine/spn190"]["info"]["unit"] == "rpm" and eng["engine/spn2436"]["address"] == {"device": "engine", "spn": 2436}
                assert "engine/dm1/dtcs" in eng and "engine/spn247" not in eng                   # hours: only on request
                io = {i["path"]: i for i in (await h.admin("browse", {"config": cfg(conn, devices=devs), "path": "io"}, timeout_ms=20000))["result"]["items"]}
                assert io["io/tpdo1/16"]["address"] == {"device": "io", "pdo": 1, "start_bit": 16, "length": 16, "signed": True}
                assert io["io/1018.4"]["info"]["sample"] == "0x018E9153" and io["io/state"]["info"]["sample"] == "operational"
                h.config(cfg(conn, [("rpm", {"device": "engine", "spn": 190}, "float"), ("x", {"device": "missing", "spn": 190}, "float")], devices=devs))
                await h.wait_for(lambda: h.mq.latest().get(f"{SITE}.can.x", {}).get("q") == 24, 6, "missing ECU unreachable")
            errs = await CanConnector().validate(cfg(conn, [("a", {"device": "io", "spn": 190}, "float"), ("b", {"device": "engine", "spn": 99999}, "float"),
                                                            ("c", {"device": "body", "can_id": 0x900, "start_bit": 0, "length": 8}, "float"),
                                                            ("d", {"device": "nope", "spn": 190}, "float"), ("e", {"device": "engine", "spn": 190}, "string")]))
            assert any("belong to a J1939 device" in e for e in errs) and any("not in the built-in table" in e for e in errs)
            assert any("extended: true" in e for e in errs) and any("unknown device" in e for e in errs) and any("are text" in e for e in errs)
            errs = await CanConnector().validate(cfg({**conn, "listen_only": True, "request_pgns": [{"pgn": 65253}]}, []))
            assert any("listen_only" in e for e in errs)
            g = ReadOnlyGuard("can", ALLOW["can"])
            for req in ("NMT", "SDO_DOWNLOAD", "SYNC", "RPDO", "SEND_FRAME"):
                with pytest.raises(ConnectorError, match="read-only"):
                    g.check(req)
            assert ALLOW["can"] == frozenset({"REQUEST_PGN", "ADDRESS_CLAIM", "SDO_UPLOAD"})
            assert sim.bus.refused == []
        finally:
            sim.stop()
    asyncio.run(run())


def _vcan():
    try:
        s = socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW)
        s.bind(("vcan0",))
        s.close()
        return True
    except (AttributeError, OSError):
        return False


@pytest.mark.skipif(not _vcan(), reason="needs a vcan0 interface (CI: modprobe vcan; ip link add vcan0 type vcan)")
def test_socketcan_with_python_can_and_canopen_peers():
    """An independent CANopen node (canopen, MIT) and a J1939 sender (python-can) on vcan0; the connector reads them
    through SocketCAN, and never sends anything but SDO upload requests."""
    can = pytest.importorskip("can")
    canopen = pytest.importorskip("canopen")

    async def run():
        peer_bus = can.Bus(interface="socketcan", channel="vcan0")
        net = canopen.Network(peer_bus)
        od = canopen.ObjectDictionary()
        for idx, name, dtype, val in ((0x1008, "Device name", canopen.objectdictionary.VISIBLE_STRING, "peer node via canopen"),
                                      (0x2100, "Temperature x10", canopen.objectdictionary.INTEGER16, struct.pack("<h", 215))):
            var = canopen.objectdictionary.ODVariable(name, idx, 0)
            var.data_type = dtype
            var.access_type = "ro"
            var.default = val if dtype == canopen.objectdictionary.VISIBLE_STRING else 215
            od.add_object(var)
        node = canopen.LocalNode(9, od)
        net.add_node(node)
        sent = []
        orig_send = peer_bus.send
        stop = asyncio.Event()

        async def j1939_sender():
            while not stop.is_set():
                peer_bus.send(can.Message(arbitration_id=0x0CF00400, data=bytes([0xF1, 0x91, 0x91, 0x80, 0x2E, 0, 0xFF, 0xFF]), is_extended_id=True))
                peer_bus.send(can.Message(arbitration_id=0x709, data=b"\x05", is_extended_id=False))
                await asyncio.sleep(0.1)
        # one notifier for the bus: the canopen node's SDO server plus a recorder of what the connector sent it
        listener = net.notifier = can.Notifier(peer_bus, [*net.listeners, lambda m: sent.append(m) if m.arbitration_id == 0x609 else None])
        task = asyncio.create_task(j1939_sender())
        try:
            conn = {"adapter": "socketcan", "interface": "vcan0"}
            devs = [{"id": "ecu", "kind": "j1939", "source_address": 0}, {"id": "peer", "kind": "canopen", "node_id": 9}]
            pts = [("rpm", {"device": "ecu", "spn": 190}, "float"), ("name", {"device": "peer", "index": 0x1008, "data_kind": "string"}, "string"),
                   ("temp", {"device": "peer", "index": 0x2100, "data_kind": "i16", "factor": 0.1}, "float"), ("state", {"device": "peer", "field": "state"}, "string")]
            async with Harness(CanConnector(), site=SITE) as h:
                h.config(cfg(conn, pts, devices=devs))
                await h.wait_for(lambda: len(h.mq.latest()) == 4, 20, "values over SocketCAN")
                v = {k.split(".")[-1]: x["v"] for k, x in h.mq.latest().items()}
                assert v["rpm"] == 1488.0 and v["name"] == "peer node via canopen" and v["temp"] == 21.5 and v["state"] == "operational"
            assert sent and all(m.data[0] in (0x40, 0x60, 0x70) for m in sent)          # SDO upload requests only
        finally:
            stop.set()
            await task
            listener.stop()
            peer_bus.shutdown()
        _ = orig_send, time
    asyncio.run(run())
