"""LwM2M server connector tests: unit tests of TLV, LwM2M JSON and SenML; simulated devices (tools/simulators/
lwm2m_device.py) registering over DTLS 1.2 PSK and plain UDP, LwM2M 1.0 and 1.1 (values, Observe, multi-instance
resources, errors, events, browse, read-only, security checks, lifetime expiry, queue mode); and Eclipse Leshan's
demo client (EPL-2.0 / EDL-1.0, test-only, Java) as an independent LwM2M device when LESHAN_CLIENT_JAR points to it
(the CI job iot-interop downloads it).

Run from the repository root:  python -m pytest connectors/lwm2m/tests -q
"""
import asyncio
import os
import pathlib
import shutil
import socket
import struct
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/lwm2m", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import ALLOW, ConnectorError, ReadOnlyGuard  # noqa: E402
from opcare_connector_sdk import coap as C  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from lwm2m_connector import Lwm2mConnector  # noqa: E402
from lwm2m_connector import codec as L  # noqa: E402
from lwm2m_device import Lwm2mDevice  # noqa: E402

SITE = "hq-cairo"
KEY = "6f70636172652d6c776d326d2d6b6579"
IMEI = "urn:imei:356938035643809"


def free_udp() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def cfg(port, dport, points, devices=None, **conn):
    devs = devices or [{"id": "wm1", "endpoint": IMEI, "psk_identity": "wm-004117", "psk_key_ref": "wm1-psk", "name": "Water meter 1"},
                       {"id": "old", "endpoint": "legacy-1", "security": "none", "name": "LwM2M 1.0 sensor"}]
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "lwm2m", "name": "Meters", "enabled": True,
            "connection": {"bind_host": "127.0.0.1", "port": port, "dtls_port": dport, "devices": devs, **conn},
            "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "default_scan_ms": 1000, "request_timeout_ms": 3000},
            "points": [{"tag_id": f"{SITE}.lw.{n}", "address": {"device": d, "path": p, "observe": o}, "data_type": dt} for n, d, p, dt, o in points]}


POINTS = [("temp", "wm1", "/3303/0/5700", "float", True), ("battery", "wm1", "/3/0/9", "int", False), ("maker", "wm1", "/3/0/0", "string", False),
          ("volt0", "wm1", "/3/0/7", "int", False), ("ip", "wm1", "/4/0/4/0", "string", False), ("lat", "wm1", "/6/0/0", "float", True),
          ("din", "wm1", "/3200/0/5500", "bool", True), ("old-temp", "old", "/3303/1/5700", "float", True),
          ("old-energy", "old", "/3331/0/5805", "float", False), ("missing", "wm1", "/3303/7/5700", "float", False)]


# ===================================================================== unit tests
def test_tlv_json_senml_and_names():
    # Device object instance as TLV (OMA LwM2M Core 7.4.3.1 example layout): strings, a multiple resource, integers
    tlv = bytes([0xC8, 0x00, 0x14]) + b"Open Mobile Alliance" + bytes([0xC8, 0x01, 0x16]) + b"Lightweight M2M Client" \
        + bytes([0x88, 0x07, 0x08]) + bytes([0x42, 0x00, 0x0E, 0xD8, 0x42, 0x01, 0x13, 0x88]) + bytes([0xC1, 0x09, 0x64]) \
        + bytes([0xC4, 0x0D, 0x51, 0x82, 0x42, 0x8F]) + bytes([0xE4, 0x16, 0x44]) + struct.pack(">f", 21.5)
    recs = L.tlv_records(tlv, [3, 0])
    assert recs["/3/0/0"] == "Open Mobile Alliance" and recs["/3/0/1"] == "Lightweight M2M Client"
    assert recs["/3/0/7/0"] == 3800 and recs["/3/0/7/1"] == 5000 and recs["/3/0/9"] == 100 and recs["/3/0/13"] == 0x5182428F
    assert recs["/3/0/5700"] == 21.5                                            # 16-bit identifier, IPSO float
    obj = bytes([0x08, 0x00, 0x07]) + bytes([0xE4, 0x16, 0x44]) + struct.pack(">f", 18.25) + bytes([0x08, 0x01, 0x05]) + bytes([0xC3, 0x01, 0x41, 0x42, 0x43])
    assert L.tlv_records(obj, [3303]) == {"/3303/0/5700": 18.25, "/3303/1/1": "ABC"}
    j = b'{"bn":"/3303/0/","e":[{"n":"5700","v":22.5},{"n":"5701","sv":"Cel"}]}'
    assert L.lwm2m_json_records(j) == {"/3303/0/5700": 22.5, "/3303/0/5701": "Cel"}
    s = b'[{"bn":"/3/0/","n":"0","vs":"Opcare"},{"n":"9","v":87},{"n":"7/0","v":3700}]'
    assert L.senml_records(s, C.CF_SENML_JSON) == {"/3/0/0": "Opcare", "/3/0/9": 87, "/3/0/7/0": 3700}
    assert L.records(b"1", C.CF_TEXT, [3200, 0, 5500]) == {"/3200/0/5500": True} and L.records(b"3.25", C.CF_TEXT, [3303, 0, 5700]) == {"/3303/0/5700": 3.25}
    assert L.object_name(3303) == "Temperature" and L.resource_info(3, 9) == ("Battery Level", "integer") and L.resource_info(3304, 5700)[0] == "Sensor Value"
    g = ReadOnlyGuard("lwm2m", ALLOW["lwm2m"])
    for request in ("WRITE", "WRITE_ATTRIBUTES", "EXECUTE", "CREATE", "DELETE", "BOOTSTRAP_WRITE", "BOOTSTRAP_DELETE", "SEND_RESPONSE_WRITE"):
        with pytest.raises(ConnectorError):
            g.check(request)


# ===================================================================== end to end
def test_devices_register_values_observe_events_and_read_only():
    async def run():
        port, dport = free_udp(), free_udp()
        async with Harness(Lwm2mConnector(), site=SITE, secrets={"wm1-psk": KEY}) as h:
            h.config(cfg(port, dport, POINTS))
            await asyncio.sleep(0.3)
            d1 = await Lwm2mDevice(("127.0.0.1", dport), psk=(b"wm-004117", bytes.fromhex(KEY))).start()
            d2 = await Lwm2mDevice(("127.0.0.1", port), endpoint="legacy-1", version="1.0").start()
            stranger = await Lwm2mDevice(("127.0.0.1", port), endpoint="stranger-9").start()
            try:
                # before registering, a device's points read 24 (no communication); then good values, and 4 for the missing one
                await h.wait_for(lambda: sum(x["q"] == 192 for x in h.mq.latest().values()) == len(POINTS) - 1
                                 and h.mq.latest().get(f"{SITE}.lw.missing", {}).get("q") == 4, 8, "every point")
                v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
                assert 19 <= v["temp"]["v"] <= 24 and v["battery"]["v"] == 98 and v["maker"]["v"] == "Opcare Labs" and v["volt0"]["v"] == 3700
                assert v["ip"]["v"] == "10.120.4.17" and v["lat"]["v"] == 30.0444 and v["din"]["v"] in (True, False)
                assert 6 <= v["old-temp"]["v"] <= 11 and v["old-energy"]["v"] > 152340 and (v["missing"]["q"], v["missing"]["f"]) == (4, ["NOT_FOUND"])
                await asyncio.sleep(2.5)
                st = h.rt.c.stats
                assert st["registrations"] == 2 and st["observations"] == 4 and st["notifications"] >= 6
                assert ("lwm2m.registered", f"{IMEI} registered (LwM2M 1.1, binding U, lifetime 300 s)") in [(e["type"], e["message"]) for e in h.mq.msgs("event")]
                assert {(c, a) for c, _p, a in d2.requests if _p == "/3303/1"} <= {(1, C.CF_LWM2M_TLV)}    # LwM2M 1.0: no SenML asked
                tc = (await h.admin("test_connection", {"config": cfg(port, dport, POINTS)}))["result"]["devices"]
                assert tc[0]["info"]["security"] == "DTLS PSK" and tc[1]["info"]["lwm2m"] == "1.0"
                await d2.stop()                                                   # de-registers
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.lw.old-temp"]["q"] == 24, 3, "points of a de-registered device")
                assert any(e["type"] == "lwm2m.deregistered" and e["severity"] == "medium" for e in h.mq.msgs("event"))
                assert h.schema_errors() == []
            finally:
                await d1.stop()
                await stranger.stop(deregister=False)
            assert {c for c, _p, _a in d1.requests} == {C.GET} and {c for c, _p, _a in d2.requests} == {C.GET}
            assert all(p.split("/")[1] != "0" for _c, p, _a in d1.requests)     # the Security object is never read
    asyncio.run(run())


def test_browse_security_checks_expiry_and_queue_mode():
    async def run():
        port, dport = free_udp(), free_udp()
        devices = [{"id": "wm1", "endpoint": IMEI, "psk_identity": "wm-004117", "psk_key_ref": "wm1-psk"},
                   {"id": "wm2", "endpoint": "urn:imei:000000000000002", "psk_identity": "wm-000002", "psk_key_ref": "wm2-psk"},
                   {"id": "q", "endpoint": "queue-1", "security": "none"}]
        pts = [("t", "wm1", "/3303/0/5700", "float", True), ("q-bat", "q", "/3/0/9", "int", False)]
        async with Harness(Lwm2mConnector(), site=SITE, secrets={"wm1-psk": KEY, "wm2-psk": "00112233445566778899aabbccddeeff"}) as h:
            h.config(cfg(port, dport, pts, devices))
            await asyncio.sleep(0.3)
            d1 = await Lwm2mDevice(("127.0.0.1", dport), psk=(b"wm-004117", bytes.fromhex(KEY))).start()
            # the right key for wm-004117, but registering as wm2's endpoint: refused
            impostor = await Lwm2mDevice(("127.0.0.1", dport), endpoint="urn:imei:000000000000002", psk=(b"wm-004117", bytes.fromhex(KEY))).start()
            # wm1's endpoint without DTLS: refused
            plain = await Lwm2mDevice(("127.0.0.1", port), endpoint=IMEI).start()
            qdev = await Lwm2mDevice(("127.0.0.1", port), endpoint="queue-1", binding="UQ", lifetime=600).start()   # no update during the test
            try:
                await h.wait_for(lambda: all(h.mq.latest().get(f"{SITE}.lw.{n}", {}).get("q") == 192 for n in ("t", "q-bat")), 8, "values")
                await asyncio.sleep(1)
                assert not impostor.registered.is_set() and not plain.registered.is_set() and h.rt.c.stats["refused"] >= 2
                items = (await h.admin("browse", {}))["result"]["items"]
                assert [i["info"]["registered"] for i in items] == [True, False, True]
                objs = [i["name"] for i in (await h.admin("browse", {"path": "wm1"}))["result"]["items"]]
                assert objs[:3] == ["/1/0 · LwM2M Server", "/3/0 · Device", "/4/0 · Connectivity Monitoring"]
                res = {i["name"]: i for i in (await h.admin("browse", {"path": "wm1/3/0"}))["result"]["items"]}
                assert res["/3/0/9 · Battery Level"]["info"]["sample"] == "98" and res["/3/0/9 · Battery Level"]["data_type"] == "int"
                assert res["/3/0/7/1 · Power Source Voltage"]["address"] == {"device": "wm1", "path": "/3/0/7/1"}
                not_reg = await h.admin("browse", {"path": "wm2"})
                assert not not_reg["ok"] and "not registered" in not_reg["error"]["message"]
                # queue mode: while the device sleeps, the server sends it nothing
                reg = h.rt.c.regs["queue-1"]
                reg.last_seen -= 200                                              # asleep, lifetime not yet expired for this check
                reg.lifetime = 10_000
                n = len(qdev.requests)
                await asyncio.sleep(2.5)
                assert len(qdev.requests) == n
                # lifetime expiry: no update for lifetime + 30 s
                h.rt.c.regs[IMEI].last_seen -= 400
                await h.wait_for(lambda: IMEI not in h.rt.c.regs, 3, "expired registration")
                assert any(e["type"] == "lwm2m.deregistered" and "expired" in e["message"] for e in h.mq.msgs("event"))
                assert h.schema_errors() == []
            finally:
                for dv in (d1, impostor, plain, qdev):
                    await dv.stop(deregister=False)
            errs = await Lwm2mConnector().validate(cfg(port, None, [("a", "wm1", "/3/0", "int", True), ("b", "wm1", "/0/0/3", "string", False)], devices))
            assert len(errs) == 3 and "dtls_port is switched off" in errs[0] and "/object/instance/resource" in errs[1] and "Security object" in errs[2]
    asyncio.run(run())


# ===================================================================== Eclipse Leshan's demo client (test-only, Java)
def leshan_jar() -> str | None:
    jar = os.environ.get("LESHAN_CLIENT_JAR")
    return jar if jar and pathlib.Path(jar).is_file() and shutil.which("java") else None


@pytest.mark.skipif(leshan_jar() is None, reason="LESHAN_CLIENT_JAR not set (the CI job iot-interop downloads Leshan's demo client)")
def test_interop_leshan_client_registers_over_dtls():
    """Eclipse Leshan's demo client, an independent LwM2M implementation, registers over DTLS PSK; the server reads
    its Device object, observes its temperature and browses it."""
    async def run():
        port, dport = free_udp(), free_udp()
        devices = [{"id": "leshan", "endpoint": "leshan-ci", "psk_identity": "leshan-id", "psk_key_ref": "leshan-psk"}]
        pts = [("maker", "leshan", "/3/0/0", "string", False), ("model", "leshan", "/3/0/1", "string", False),
               ("temp", "leshan", "/3303/0/5700", "float", True)]
        async with Harness(Lwm2mConnector(), site=SITE, secrets={"leshan-psk": KEY}) as h:
            h.config(cfg(port, dport, pts, devices))
            proc = subprocess.Popen(["java", "-jar", leshan_jar(), "-n", "leshan-ci", "-u", f"coaps://127.0.0.1:{dport}", "-i", "leshan-id", "-p", KEY],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            try:
                try:
                    await h.wait_for(lambda: all(h.mq.latest().get(f"{SITE}.lw.{n}", {}).get("q") == 192 for n in ("maker", "model", "temp")), 60, "values from Leshan")
                except AssertionError:
                    proc.kill()
                    raise AssertionError(f"Leshan output:\n{proc.stdout.read()[-3000:]}") from None
                assert "leshan-ci" in h.rt.c.regs and h.rt.c.regs["leshan-ci"].secure
                assert isinstance(h.mq.latest()[f"{SITE}.lw.temp"]["v"], float)
                objs = [i["name"] for i in (await h.admin("browse", {"path": "leshan"}))["result"]["items"]]
                assert any(o.startswith("/3/0 ") for o in objs) and any(o.startswith("/3303/0 ") for o in objs)
            finally:
                proc.kill()
    asyncio.run(run())
