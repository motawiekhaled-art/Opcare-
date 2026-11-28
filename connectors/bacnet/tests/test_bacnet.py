"""BACnet connector tests: tag / NPDU / APDU unit tests and end-to-end runs against tools/simulators/bacnet_device.py
(our stack in the device and router roles) over real UDP, with every published message checked against the schemas.
With OPCARE_BACNET_INTEROP_PY pointing to a Python that has bacpypes3 (MIT, test-only, never part of the product),
the connector also runs against that independent device (CI job "bacnet-interop").

Run from the repository root:  python -m pytest connectors/bacnet/tests -q
"""
import asyncio
import os
import pathlib
import socket
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/bacnet", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import ALLOW, ConnectorError, ReadOnlyGuard  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from bacnet_connector import BacnetConnector  # noqa: E402
from bacnet_connector import apdu as A  # noqa: E402
from bacnet_connector import tags as T  # noqa: E402
from bacnet_connector.client import BacnetClient, BacnetError, Peer  # noqa: E402
from bacnet_connector.connector import coerce, error_quality, status_quality  # noqa: E402
from bacnet_device import BacnetSite  # noqa: E402

SITE = "hq-cairo"
ALLOWED = {"ReadProperty", "ReadPropertyMultiple", "SubscribeCOV", "SimpleACK", "SegmentACK"}


def free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ===================================================================== unit tests
def test_tags_and_values():
    assert T.app(True) == b"\x11" and T.app(False) == b"\x10" and T.app(None) == b"\x00"
    assert T.app(72) == bytes.fromhex("2148") and T.app(-72) == bytes.fromhex("31b8")             # ASHRAE 135 20.2
    assert T.app(72.0, T.REAL) == bytes.fromhex("4442900000")
    assert T.app("This is a BACnet string!") == bytes.fromhex("751900") + b"This is a BACnet string!"
    assert T.app(T.ObjectId(14, 15)) == bytes.fromhex("c40380000f")
    assert T.app(T.BitString((True, False, True, False, True))) == bytes.fromhex("8203a8")
    assert T.opening(3) == b"\x3e" and T.closing(3) == b"\x3f" and T.opening(20) == b"\xfe\x14"
    long = "x" * 300
    for v in (0, 255, 65536, -1, -129, 1 << 31, 1.25, "", long, "مرحبا", b"\x00" * 260, T.Enumerated(300),
              T.Date(2026, 11, 28, 6), T.Date(None, None, 1, None), T.Time(14, 5, 9, 50), T.ObjectId(8, 4194303)):
        assert T.Reader(T.app(v)).app_value() == v, v
    r = T.Reader(T.opening(3) + T.app(1.5, T.REAL) + T.opening(0) + T.app(2) + T.closing(0) + T.ctx_unsigned(1, 7) + T.closing(3))
    r.open(3)
    assert r.values_until_close(3) == [1.5, {0: [2]}, {1: b"\x07"}]
    assert T.header(20, True, 300)[:3] == bytes([0xFD, 20, 254])
    with pytest.raises(T.TagError):
        T.Reader(b"\x24\x01").app_value()
    with pytest.raises(T.TagError):
        T.objid_value(8, 1 << 22)


def test_npdu_apdu_and_services():
    routed = A.npdu(b"\x02", dnet=5, dadr=b"\x0c", expecting_reply=True)
    n = A.parse_npdu(routed)
    assert (n.dnet, n.dadr, n.expecting_reply, n.apdu) == (5, b"\x0c", True, b"\x02")
    back = A.parse_npdu(A.npdu(b"\x30", snet=5, sadr=b"\x0c"))
    assert (back.snet, back.sadr, back.dnet) == (5, b"\x0c", None)
    fn, npdu_bytes, orig = A.parse_bvlc(bytes([0x81, 0x04, 0, 12, 10, 0, 0, 5, 0xBA, 0xC0]) + b"\x01\x00")
    assert fn == 4 and orig == ("10.0.0.5", 47808) and npdu_bytes == b"\x01\x00"
    req = A.parse_apdu(A.confirmed_request(9, A.READ_PROPERTY, A.read_property(0, 3, 85)))
    assert (req.type, req.invoke, req.service, req.seg_accepted, req.max_apdu) == (A.CONFIRMED, 9, 12, True, 1476)
    assert A.read_property(8, 1001, 76, 0) == bytes.fromhex("0c020003e9194c2900")
    rpm = A.rpm_ack([(T.ObjectId(0, 1), [(85, None, T.app(21.5, T.REAL)), (117, None, (2, 32))])])
    res = A.parse_read_property_multiple_ack(rpm)
    assert res[0].object == T.ObjectId(0, 1) and res[0].results[0].values == [21.5]
    assert res[0].results[1].error.text == "property:unknown-property"
    note = A.parse_cov_notification(A.cov_notification_data(7, 1001, T.ObjectId(3, 2), 120,
                                                            [(85, T.app(T.Enumerated(1))), (111, T.app(T.BitString((0, 0, 1, 0))))]))
    assert (note.pid, note.device, note.object, note.time_remaining) == (7, T.ObjectId(8, 1001), T.ObjectId(3, 2), 120)
    assert note.values[1].values[0][2] and A.parse_subscribe_cov(A.subscribe_cov(7, 0, 1, True, 300)) == (7, T.ObjectId(0, 1), True, 300)
    assert A.parse_subscribe_cov(A.subscribe_cov(7, 0, 1)) == (7, T.ObjectId(0, 1), None, None)          # cancel
    seg = A.parse_apdu(A.complex_ack(4, 14, b"abc", seq=2, more=True, window=1))
    assert (seg.segmented, seg.more, seg.seq, seg.data) == (True, True, 2, b"abc")
    err = A.parse_apdu(A.error_pdu(4, 12, 1, 31))
    assert err.error == (1, 31) and A.parse_apdu(A.reject(4, 9)).reason == 9 and A.parse_apdu(A.abort(4, 4)).server
    assert A.guard_name(A.segment_ack(4, 2)) == "SegmentACK" and A.guard_name(A.simple_ack(4, 1)) == "SimpleACK"
    # quality and conversions
    assert status_quality(T.BitString((0, 0, 0, 0))) == (192, [])
    assert status_quality(T.BitString((1, 0, 1, 0))) == (216, ["IN_ALARM", "OVERRIDDEN"])
    assert status_quality(T.BitString((0, 1, 1, 1)))[0] == 12 and status_quality(T.BitString((0, 0, 1, 1)))[0] == 64
    assert error_quality(1, 31) == (4, ["UNKNOWN_OBJECT"]) and error_quality(5, 29) == (0, ["ERROR:service-request-denied"])
    assert coerce(3, 85, [T.Enumerated(1)], "bool") is True and coerce(3, 85, [T.Enumerated(0)], "string", {"inactive": "Stopped"}) == "Stopped"
    assert coerce(19, 85, [2], "string", {"states": ["Off", "Day", "Night"]}) == "Day" and coerce(19, 85, [2], "enum") == 2
    assert coerce(0, 117, [T.Enumerated(62)], "int") == 62 and coerce(8, 76, [T.ObjectId(0, 1), T.ObjectId(3, 2)], "string") == \
        "analog-input 1, binary-input 2"
    with pytest.raises(TypeError):
        coerce(0, 85, [21.5], "bool")


def test_only_allowed_requests_exist_and_guard_blocks_others():
    assert ALLOW["bacnet"] == ALLOWED
    built = {A.parse_apdu(A.confirmed_request(1, s, b"")).name for s in (A.READ_PROPERTY, A.READ_PROPERTY_MULTIPLE, A.SUBSCRIBE_COV)}
    assert built == {"ReadProperty", "ReadPropertyMultiple", "SubscribeCOV"}
    for name in ("write", "reinitialize", "communication", "time_sync", "create", "delete", "acknowledge"):
        assert not any(name in n.lower() for n in dir(A) if callable(getattr(A, n)) and not n.startswith("_")), name

    async def run():
        blocked = []
        c = BacnetClient(ReadOnlyGuard("bacnet", ALLOW["bacnet"], on_block=blocked.append), timeout=0.2, retries=0)
        await c.open()
        peer = Peer("127.0.0.1", free_udp_port())
        for service, data in ((15, T.ctx_objid(0, 1, 1) + T.ctx_enum(1, 85) + T.opening(3) + T.app(50.0, T.REAL) + T.closing(3)),
                              (20, T.ctx_enum(0, 1)),          # ReinitializeDevice
                              (17, T.ctx_enum(1, 1)),          # DeviceCommunicationControl
                              (16, b""), (28, b"")):           # WritePropertyMultiple, SubscribeCOVProperty
            with pytest.raises(ConnectorError) as e:
                await c.request(peer, service, data)
            assert e.value.code == "OP_FORBIDDEN"
        with pytest.raises(ConnectorError):
            c._send("127.0.0.1", peer, A.unconfirmed(6, b""), False)                 # TimeSynchronization
        await c.close()
        assert blocked == ["WriteProperty", "ReinitializeDevice", "DeviceCommunicationControl", "WritePropertyMultiple",
                           "SubscribeCOVProperty", "TimeSynchronization"]
    asyncio.run(run())


# ===================================================================== end to end with the test devices
def building(**kw) -> BacnetSite:
    site = BacnetSite(**kw)
    ahu = site.add_device(1001, "AHU-1 controller")
    ahu.add("analog-input", 1, "Supply air temperature", 14.2, units=62, cov_increment=0.1, description="AHU-1 supply")
    ahu.add("analog-value", 1, "Supply air setpoint", 14.0, units=62)
    ahu.add("binary-input", 1, "Supply fan status", 1, texts=("Running", "Stopped"))
    ahu.add("multi-state-value", 1, "Operating mode", 2, states=["Off", "Day", "Night"])
    ahu.add("analog-output", 1, "Cooling valve", 35.0, units=98)
    vav = site.add_device(3012, "VAV 3-12", routed_mac=12, rpm=False)       # MS/TP behind the router, no RPM
    vav.add("analog-input", 0, "Zone temperature", 23.4, units=62, cov_increment=0.2)
    vav.add("analog-output", 0, "Damper position", 40.0, units=98)
    return site


def cfg(port: int, rev=1, acq=None, points=None, conn=None):
    pts = points or [
        {"tag_id": "hq-cairo.ahu-1.sat", "address": {"device": "ahu-1", "object_type": "analog-input", "instance": 1}, "data_type": "float"},
        {"tag_id": "hq-cairo.ahu-1.sat-sp", "address": {"device": "ahu-1", "object_type": "analog-value", "instance": 1}, "data_type": "float"},
        {"tag_id": "hq-cairo.ahu-1.fan", "address": {"device": "ahu-1", "object_type": "binary-input", "instance": 1}, "data_type": "bool"},
        {"tag_id": "hq-cairo.ahu-1.fan-text", "address": {"device": "ahu-1", "object_type": "binary-input", "instance": 1}, "data_type": "string"},
        {"tag_id": "hq-cairo.ahu-1.mode", "address": {"device": "ahu-1", "object_type": "multi-state-value", "instance": 1}, "data_type": "string"},
        {"tag_id": "hq-cairo.ahu-1.valve", "address": {"device": "ahu-1", "object_type": "analog-output", "instance": 1}, "data_type": "float"},
        {"tag_id": "hq-cairo.ahu-1.sat-units", "address": {"device": "ahu-1", "object_type": "analog-input", "instance": 1, "property": "units"}, "data_type": "int"},
        {"tag_id": "hq-cairo.ahu-1.missing", "address": {"device": "ahu-1", "object_type": "analog-input", "instance": 99}, "data_type": "float"},
        {"tag_id": "hq-cairo.vav-3-12.zone", "address": {"device": "vav-3-12", "object_type": "analog-input", "instance": 0}, "data_type": "float"},
        {"tag_id": "hq-cairo.vav-3-12.damper", "address": {"device": "vav-3-12", "object_type": "analog-output", "instance": 0}, "data_type": "float"},
    ]
    return {"spec": "1.0", "revision": rev, "site": SITE, "source_id": "src-test", "type": "bacnet", "name": "Building A BMS",
            "enabled": True,
            "connection": {"devices": [{"id": "ahu-1", "host": "127.0.0.1", "port": port},
                                       {"id": "vav-3-12", "host": "127.0.0.1", "port": port, "network": 5, "mac": "0c",
                                        "device_instance": 3012}],
                           "apdu_timeout_ms": 400, "retries": 1, **(conn or {})},
            "acquisition": {"batch_max_ms": 100, "default_scan_ms": 300, "cov": True, "cov_lifetime_s": 60, **(acq or {})},
            "points": pts}


def test_end_to_end_cov_polling_routed_device_status_flags_link_loss_and_schemas():
    async def run():
        site = building()
        await site.start()
        async with Harness(BacnetConnector(), site=SITE) as h:
            h.config(cfg(site.port))
            await h.wait_for(lambda: h.rt.state == "running", what="running")
            await h.wait_for(lambda: len(h.mq.latest()) == 10, what="10 tags")
            v = h.mq.latest()
            assert v["hq-cairo.ahu-1.sat"]["v"] == pytest.approx(14.2) and v["hq-cairo.ahu-1.sat"]["q"] == 192
            assert v["hq-cairo.ahu-1.fan"]["v"] is True and v["hq-cairo.ahu-1.fan-text"]["v"] == "Running"
            assert v["hq-cairo.ahu-1.mode"]["v"] == "Day" and v["hq-cairo.ahu-1.sat-units"]["v"] == 62
            assert v["hq-cairo.ahu-1.missing"]["q"] == 4 and v["hq-cairo.ahu-1.missing"]["f"] == ["UNKNOWN_OBJECT"]
            assert v["hq-cairo.vav-3-12.zone"]["v"] == pytest.approx(23.4)       # routed MS/TP device, ReadProperty
            diag = (await h.admin("get_diagnostics"))["result"]["connector"]
            assert diag["devices"]["ahu-1"]["instance"] == 1001                   # learned with the wildcard instance
            assert diag["devices"]["vav-3-12"]["read_property_multiple"] is False
            assert diag["devices"]["ahu-1"]["cov_subscriptions"] == 5 and diag["devices"]["vav-3-12"]["cov_subscriptions"] == 2

            # changes come by COV, with status-flags as quality
            rpm_before = site.requests.count("ReadPropertyMultiple")
            site.set(1001, "analog-input", 1, 15.5)
            await h.wait_for(lambda: h.mq.latest()["hq-cairo.ahu-1.sat"]["v"] == pytest.approx(15.5), what="COV analog")
            site.set(1001, "binary-input", 1, 0)
            await h.wait_for(lambda: h.mq.latest()["hq-cairo.ahu-1.fan-text"]["v"] == "Stopped", what="COV binary text")
            site.set(1001, "multi-state-value", 1, 3)
            await h.wait_for(lambda: h.mq.latest()["hq-cairo.ahu-1.mode"]["v"] == "Night", what="COV multi-state text")
            site.set(1001, "analog-output", 1, status=(False, False, True, False))
            await h.wait_for(lambda: h.mq.latest()["hq-cairo.ahu-1.valve"]["q"] == 216, what="overridden")
            assert h.mq.latest()["hq-cairo.ahu-1.valve"]["f"] == ["OVERRIDDEN"]
            site.set(1001, "analog-value", 1, status=(True, True, False, False))
            await h.wait_for(lambda: h.mq.latest()["hq-cairo.ahu-1.sat-sp"]["q"] == 12, what="fault")
            site.set(3012, "analog-input", 0, 24.1, status=(False, False, False, True))
            await h.wait_for(lambda: h.mq.latest()["hq-cairo.vav-3-12.zone"]["v"] == pytest.approx(24.1), what="routed COV")
            assert h.mq.latest()["hq-cairo.vav-3-12.zone"]["q"] == 64 and "OUT_OF_SERVICE" in h.mq.latest()["hq-cairo.vav-3-12.zone"]["f"]
            assert site.requests.count("ReadPropertyMultiple") - rpm_before <= 12       # only the units point is polled

            # admin requests
            res = (await h.admin("read_now", {"tag_ids": ["hq-cairo.ahu-1.mode", "hq-cairo.vav-3-12.damper"],
                                              "addresses": [{"address": {"device": "ahu-1", "object_type": "analog-input",
                                                                         "instance": 1, "property": "description"}, "data_type": "string"}]}))["result"]
            assert [(x["v"], x["q"]) for x in res["values"]] == [("Night", 192), (40.0, 192), ("AHU-1 supply", 192)]
            b = (await h.admin("browse", {}))["result"]["items"]
            assert [i["path"] for i in b] == ["ahu-1", "vav-3-12"] and b[0]["info"]["name"] == "AHU-1 controller"
            assert b[1]["info"]["via"] == "network 5, MAC 0c"
            objs = (await h.admin("browse", {"path": "ahu-1"}))["result"]["items"]
            sat = next(i for i in objs if i["name"] == "Supply air temperature")
            assert sat["address"] == {"device": "ahu-1", "object_type": "analog-input", "instance": 1}
            assert sat["info"]["unit"] == "°C" and sat["info"]["description"] == "AHU-1 supply" and sat["data_type"] == "float"
            page = (await h.admin("browse", {"path": "ahu-1", "max_items": 3}))["result"]
            assert len(page["items"]) == 2 and page["next_path"] == "ahu-1>3"            # device object is not listed
            more = (await h.admin("browse", {"path": page["next_path"]}))["result"]
            assert [i["name"] for i in more["items"]] == ["Supply fan status", "Operating mode", "Cooling valve"] and "next_path" not in more
            t = (await h.admin("test_connection", {}))["result"]["devices"]
            assert t[0]["ok"] and t[0]["info"]["objects"] == 6 and t[1]["info"]["vendor"] == "Opcare Smart Services"

            # the site stops answering: q 24, then back with new subscriptions
            subs = site.requests.count("SubscribeCOV")
            site.respond = False
            await h.wait_for(lambda: all(x["q"] == 24 for t_, x in h.mq.latest().items() if t_ != "hq-cairo.ahu-1.missing"),
                             timeout=8, what="q 24")
            site.respond = True
            await h.wait_for(lambda: h.rt.state == "running", timeout=10, what="back")
            await h.wait_for(lambda: site.requests.count("SubscribeCOV") >= subs + 7, timeout=8, what="re-subscribed")
            site.set(1001, "analog-input", 1, 16.5)
            await h.wait_for(lambda: h.mq.latest()["hq-cairo.ahu-1.sat"]["v"] == pytest.approx(16.5), what="COV again")
            assert h.schema_errors() == []
        await site.stop()
        assert set(site.requests) <= ALLOWED, set(site.requests)
    asyncio.run(run())


def test_polling_without_cov_segmentation_confirmed_cov_and_validation():
    async def run():
        site = BacnetSite()
        d = site.add_device(2001, "Chiller plant", max_apdu=128)              # small APDU: answers are segmented
        for i in range(40):
            d.add("analog-value", i, f"Chiller value {i}", float(i), units=48)
        await site.start()
        c = BacnetClient(ReadOnlyGuard("bacnet", ALLOW["bacnet"]), timeout=1.0)
        await c.open()
        whole = await c.read_property(Peer("127.0.0.1", site.port), 8, 2001, 76)
        assert len(whole) == 41 and site.segments_sent >= 2                  # reassembled from several segments
        with pytest.raises(BacnetError) as e:
            await c.read_property(Peer("127.0.0.1", site.port), 0, 5, 85)
        assert e.value.text == "object:unknown-object"
        notes = []
        c.on_cov = lambda src, n: notes.append(n)
        await c.subscribe_cov(Peer("127.0.0.1", site.port), 42, 2, 3, True, 60)        # confirmed notifications
        site.set(2001, "analog-value", 3, 9.5)
        for _ in range(50):
            if len(notes) >= 2:
                break
            await asyncio.sleep(0.05)
        assert notes[-1].values[0].values == [9.5] and site.requests.count("SimpleACK") >= 2
        await c.close()

        pts = [{"tag_id": f"hq-cairo.chiller.v{i}", "address": {"device": "chiller", "object_type": "analog-value", "instance": i},
                "data_type": "float"} for i in range(40)]
        conf = {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "bacnet", "name": "Chillers",
                "enabled": True, "connection": {"devices": [{"id": "chiller", "host": "127.0.0.1", "port": site.port,
                                                             "device_instance": 2001}], "max_properties_per_request": 15},
                "acquisition": {"batch_max_ms": 100, "default_scan_ms": 300, "cov": False}, "points": pts}
        async with Harness(BacnetConnector(), site=SITE) as h:
            h.config(conf)
            await h.wait_for(lambda: len(h.mq.latest()) == 40, what="40 polled values")
            site.set(2001, "analog-value", 39, 77.0)
            await h.wait_for(lambda: h.mq.latest()["hq-cairo.chiller.v39"]["v"] == 77.0, what="polled change")
            assert "SubscribeCOV" not in site.requests[site.requests.index("ReadPropertyMultiple"):] and h.schema_errors() == []
        await site.stop()
        assert set(site.requests) <= ALLOWED

        bad = cfg(1, points=[
            {"tag_id": "hq-cairo.x", "address": {"device": "nope", "object_type": "binary-input", "instance": 1}, "data_type": "float"},
            {"tag_id": "hq-cairo.y", "address": {"device": "ahu-1", "object_type": "analog-input", "instance": 1, "property": "flux"}, "data_type": "float"},
            {"tag_id": "hq-cairo.z", "address": {"device": "ahu-1", "object_type": "analog-input", "instance": 1}, "data_type": "float"},
            {"tag_id": "hq-cairo.z2", "address": {"device": "ahu-1", "object_type": "analog-input", "instance": 1}, "data_type": "float"}])
        bad["connection"]["devices"].append({"id": "ahu-1", "host": "127.0.0.2"})
        errs = await BacnetConnector().validate(bad)
        assert any("unknown device 'nope'" in e for e in errs) and any("cannot be 'float'" in e for e in errs)
        assert any("unknown property 'flux'" in e for e in errs) and any("already tag" in e for e in errs)
        assert any("used twice" in e for e in errs)
    asyncio.run(run())


def test_test_connection_errors_and_unknown_instance():
    async def run():
        site = BacnetSite()
        site.add_device(1001, "AHU-1 controller")
        await site.start()
        c = BacnetConnector()
        conf = cfg(site.port)
        conf["connection"]["devices"].append({"id": "ghost", "host": "127.0.0.1", "port": free_udp_port()})
        res = {d["id"]: d for d in (await c.test_connection(conf))["devices"]}
        assert res["ahu-1"]["ok"] and res["ahu-1"]["info"]["device_instance"] == 1001
        assert res["ghost"]["error"]["code"] == "CONN_TIMEOUT"
        assert res["vav-3-12"]["error"]["code"] == "CONN_TIMEOUT"              # nothing behind the router here
        b = (await c.browse({"config": conf}))["items"]
        assert [i["has_children"] for i in b] == [True, False, False] and "error" in b[2]["info"]
        await site.stop()
        assert set(site.requests) <= ALLOWED
    asyncio.run(run())


# ===================================================================== independent device (CI: bacnet-interop)
def test_interop_with_bacpypes3_device():
    py = os.environ.get("OPCARE_BACNET_INTEROP_PY")
    if not py:
        pytest.skip("OPCARE_BACNET_INTEROP_PY not set (the CI interop job sets it to a Python with bacpypes3)")

    def device(port):
        proc = subprocess.Popen([py, str(ROOT / "tools/interop/bacpypes3_device.py"), str(port)], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, text=True,
                                stderr=open(os.environ.get("OPCARE_BACNET_INTEROP_LOG", os.devnull), "a"))
        for _ in range(100):
            if "READY" in proc.stdout.readline():
                break
        return proc

    def send(proc, line):
        proc.stdin.write(line + "\n")
        proc.stdin.flush()

    pts = [{"tag_id": "hq-cairo.bp3.zone", "address": {"device": "bp3", "object_type": "analog-input", "instance": 1}, "data_type": "float"},
           {"tag_id": "hq-cairo.bp3.sp", "address": {"device": "bp3", "object_type": "analog-value", "instance": 1}, "data_type": "float"},
           {"tag_id": "hq-cairo.bp3.fan", "address": {"device": "bp3", "object_type": "binary-input", "instance": 1}, "data_type": "bool"},
           {"tag_id": "hq-cairo.bp3.mode", "address": {"device": "bp3", "object_type": "multi-state-value", "instance": 1}, "data_type": "string"},
           {"tag_id": "hq-cairo.bp3.units", "address": {"device": "bp3", "object_type": "analog-input", "instance": 1, "property": "units"}, "data_type": "int"}]

    async def run(cov: bool):
        """One fresh bacpypes3 device per pass: after it refuses COV for a multi-state value, bacpypes3 0.1.0 crashes
        when that object's value changes (its COV criteria object is incomplete), so the multi-state change is only
        made in the pass without COV."""
        port = free_udp_port()
        proc = device(port)
        try:
            conf = {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "bacnet", "name": "bacpypes3",
                    "enabled": True, "connection": {"devices": [{"id": "bp3", "host": "127.0.0.1", "port": port,
                                                                 "device_instance": 599}], "apdu_timeout_ms": 1000},
                    "acquisition": {"batch_max_ms": 100, "default_scan_ms": 300, "cov": cov, "cov_confirmed": True}, "points": pts}
            async with Harness(BacnetConnector(), site=SITE) as h:
                h.config(conf)
                await h.wait_for(lambda: len(h.mq.latest()) == 5, timeout=10, what="5 tags from bacpypes3")
                v = h.mq.latest()
                assert v["hq-cairo.bp3.fan"]["v"] is True and v["hq-cairo.bp3.mode"]["v"] == "Day"
                assert v["hq-cairo.bp3.units"]["v"] == 62 and v["hq-cairo.bp3.zone"]["q"] == 192
                send(proc, "set analog-input 1 30.5")
                await h.wait_for(lambda: h.mq.latest()["hq-cairo.bp3.zone"]["v"] == 30.5, timeout=10, what="analog change")
                send(proc, "set binary-input 1 inactive")
                await h.wait_for(lambda: h.mq.latest()["hq-cairo.bp3.fan"]["v"] is False, timeout=10, what="binary change")
                if cov:
                    diag = (await h.admin("get_diagnostics"))["result"]["connector"]
                    # bacpypes3 has no COV for multi-state values: that object is polled instead
                    assert diag["devices"]["bp3"]["cov_subscriptions"] == 3 and diag["link"]["cov_notifications"] >= 5
                    assert diag["devices"]["bp3"]["cov_rejected"] == ["multi-state-value:1"]
                    assert any(e["type"] == "config.rejected" for e in h.mq.msgs("event"))
                else:
                    send(proc, "set multi-state-value 1 3")
                    await h.wait_for(lambda: h.mq.latest()["hq-cairo.bp3.mode"]["v"] == "Night", timeout=10, what="multi-state")
                t = (await h.admin("test_connection", {}))["result"]["devices"][0]
                assert t["ok"] and t["info"]["name"] == "bacpypes3 test device" and t["info"]["objects"] == 7
                objs = (await h.admin("browse", {"path": "bp3"}))["result"]["items"]
                assert {i["name"] for i in objs} == {"Zone temperature", "Setpoint", "Fan status", "Occupied", "Mode"}
                assert next(i for i in objs if i["name"] == "Zone temperature")["info"]["unit"] == "°C"
                assert h.schema_errors() == []
            assert proc.poll() is None, "the bacpypes3 device stopped"
        finally:
            if proc.poll() is None:
                send(proc, "quit")
                proc.wait(10)
    asyncio.run(run(cov=True))
    asyncio.run(run(cov=False))
