"""KNX IP connector tests: frame, cEMI and datapoint-type unit tests; end-to-end runs against
tools/simulators/knx_gateway.py over real UDP (tunnelling, and routing on Linux), with every published message
checked against the schemas; interoperability with xknx (MIT, test-only) devices over KNX IP routing, and with
knxd (GPL, test-only, CI job building-interop) as the tunnelling server when OPCARE_KNXD_PORT is set.

Run from the repository root:  python -m pytest connectors/knx/tests -q
"""
import asyncio
import os
import pathlib
import struct
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/knx", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from knx_connector import KnxConnector  # noqa: E402
from knx_connector import knxip as K  # noqa: E402
from knx_gateway import KnxGateway, cemi_ind, enc_float16, encode  # noqa: E402
from opcare_connector_sdk import ALLOW, ConnectorError, ReadOnlyGuard  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402

SITE = "hq-cairo"


def cfg(port: int, points=None, **conn) -> dict:
    pts = points or [("room-temp", "1/1/1", "9.001", "float", {}), ("lights", "0/0/1", "1.001", "bool", {}),
                     ("wind", "4/0/2", "9.005", "float", {}), ("floor", "5/0/1", "16.001", "string", {}),
                     ("energy", "3/0/1", "13.013", "int", {}), ("power", "3/0/2", "14.056", "float", {"read": "poll"}),
                     ("dimmer", "0/0/2", "5.001", "float", {}), ("hvac", "1/1/3", "20.102", "enum", {})]
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "knx", "name": "Floor 3 KNX", "enabled": True,
            "connection": {"host": "127.0.0.1", "port": port, **conn},
            "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "default_scan_ms": 2000, "request_timeout_ms": 1500},
            "points": [{"tag_id": f"{SITE}.knx.{t}", "address": {"group_address": ga, "dpt": dpt, **extra}, "data_type": dt}
                       for t, ga, dpt, dt, extra in pts]}


# ===================================================================== unit tests
def test_addresses_frames_and_cemi():
    assert K.parse_group("1/2/3") == 0x0A03 and K.parse_group("1/515") == 0x0A03 and K.parse_group("2563") == 2563
    assert K.group_str(0x0A03) == "1/2/3" and K.individual_str(K.parse_individual("1.1.250")) == "1.1.250"
    for bad in ("32/0/0", "1/8/0", "1/1/256", "0/0/0", "x"):
        with pytest.raises(K.KnxIpError):
            K.parse_group(bad)
    req = K.connect_request(("0.0.0.0", 0), ("0.0.0.0", 0))
    assert req[:6] == bytes([0x06, 0x10, 0x02, 0x05, 0x00, 0x1A]) and req[-4:] == bytes([4, 4, 2, 0])          # 03_08_04 example
    assert K.group_read_req(K.parse_group("1/1/1")) == bytes.fromhex("1100bce000000901010000")
    t = K.parse_cemi(cemi_ind(K.parse_individual("1.1.11"), 0x0901, 0x080, enc_float16(21.5), False))
    assert (t.code, t.source, t.dest, t.apci, t.payload, t.small) == (K.L_DATA_IND, 0x110B, 0x0901, K.GROUP_WRITE, bytes.fromhex("0c33"), False)
    s = K.parse_cemi(cemi_ind(1, 1, 0x040, b"\x01", True))
    assert s.apci == K.GROUP_RESPONSE and s.small and s.payload == b"\x01"
    with pytest.raises(K.KnxIpError):
        K.parse_cemi(b"\xfc\x00")
    dibs = K.parse_dibs(bytes([0x36, 0x01, 0x20, 0x00]) + struct.pack(">HH", 0x1100, 0) + bytes(6) + bytes([224, 0, 23, 12]) + bytes(6)
                        + b"Gira X1".ljust(30, b"\x00") + bytes([4, 0x02, 0x04, 0x02]))
    assert dibs["name"] == "Gira X1" and dibs["individual_address"] == "1.1.0" and dibs["services"] == {"tunnelling": 2}


def test_datapoint_types():
    assert K.float16(bytes.fromhex("0c33")) == 21.5 and K.float16(bytes.fromhex("8a24")) == -30.0 and K.float16(b"\x7f\xff") is None
    for v in (0.0, 21.5, -30.0, 670433.28, -671088.64, 0.01, 1234.56):
        assert abs(K.float16(enc_float16(v)) - v) <= abs(v) * 0.001 + 0.01, v
    assert K.decode("1.001", b"\x01", True) is True and K.decode("3.007", b"\x0b", True) == 3 and K.decode("3.007", b"\x03", True) == -3
    assert K.decode("5.001", b"\xff", False) == 100.0 and K.decode("5.010", b"\x80", False) == 128
    assert K.decode("9.001", *encode("9.001", 22.5)) == 22.5 and K.decode("13.013", *encode("13.013", -5)) == -5
    assert K.decode("14.056", *encode("14.056", 4321.5)) == 4321.5 and K.decode("16.001", *encode("16.001", "Floor 3 Ost")) == "Floor 3 Ost"
    assert K.decode("10.001", bytes([0x4E, 0x1E, 0x05]), False) == "14:30:05" and K.decode("11.001", bytes([29, 11, 26]), False) == "2026-11-29"
    assert K.decode("232.600", bytes.fromhex("ff8000"), False) == "#ff8000" and K.decode("DPST-20-102", b"\x03", False) == 3
    with pytest.raises(K.KnxIpError):
        K.decode("9.001", b"\x01", True)                  # a 1-bit telegram is not a 2-byte float
    with pytest.raises(K.KnxIpError):
        K.decode("9.001", b"\x7f\xff", False)
    assert K.guess(*encode("13.013", 128400))[0][0] == "13.001" and K.guess(*encode("14.056", 4200.5))[0][0] == "14.000"
    assert K.guess(*encode("9.001", 21.5))[0] == ("9.001", 21.5)
    g = ReadOnlyGuard("knx", ALLOW["knx"])
    for request in ("GROUP_WRITE", "GROUP_RESPONSE", "PROPERTY_WRITE", "MEMORY_WRITE", "ROUTING_INDICATION"):
        with pytest.raises(ConnectorError):
            g.check(request)


# ===================================================================== end to end with the simulator
def test_tunnelling_values_reads_browse_and_read_only():
    async def run():
        gw = await KnxGateway().start()
        try:
            async with Harness(KnxConnector(), site=SITE) as h:
                res = (await h.admin("test_connection", {"config": cfg(gw.port)}))["result"]["devices"][0]
                assert res["ok"] and res["info"]["name"] == "Opcare KNX IP Router" and res["info"]["tunnel_address"].startswith("1.1.")
                h.config(cfg(gw.port))
                await h.wait_for(lambda: len([v for v in h.mq.latest().values() if v["q"] == 192]) >= 7, 8, "values from reads")
                got = {k.split(".")[-1]: v for k, v in h.mq.latest().items()}
                assert 19 < got["room-temp"]["v"] < 24 and isinstance(got["lights"]["v"], bool) and got["floor"]["v"] == "Floor 3 East"
                assert got["energy"]["v"] >= 128400 and got["hvac"]["v"] in (1, 3) and got["dimmer"]["v"] in (40.0, 60.0, 80.0)
                await h.wait_for(lambda: h.mq.latest().get(f"{SITE}.knx.wind", {}).get("f") == ["NO_RESPONSE"]
                                 or h.mq.latest().get(f"{SITE}.knx.wind", {}).get("q") == 192, 6, "wind: no answer to reads, then telegrams")
                gw.override[K.parse_group("1/1/1")] = 25.0
                await gw.send_group(K.parse_group("1/1/1"))
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.knx.room-temp"]["v"] == 25.0, 3, "spontaneous telegram")
                items = (await h.admin("browse", {"listen_s": 1}))["result"]["items"]
                byga = {i["name"]: i for i in items}
                assert byga["1/1/1"]["address"]["dpt"] == "9.001" and byga["1/1/1"]["info"]["sample"] == "25.0"
                assert byga["5/0/1"]["data_type"] == "string" and byga["3/0/1"]["address"]["dpt"] == "13.001"
                r = (await h.admin("read_now", {"addresses": [{"address": {"group_address": "1/1/2", "dpt": "9.001"}, "data_type": "float"},
                                                               {"address": {"group_address": "4/0/2", "dpt": "9.005"}, "data_type": "float"}]}))["result"]["values"]
                assert r[0]["v"] == 22.0 and r[0]["q"] == 192 and r[1]["q"] == 64              # wind has no read flag
                polls = (await h.rt.c.diagnostics())["link"]["reads_sent"]
                await asyncio.sleep(2.5)
                assert (await h.rt.c.diagnostics())["link"]["reads_sent"] > polls                # the 'poll' point is read again
                assert h.schema_errors() == []
            sent = {(s, a) for s, a in gw.received}
            assert sent <= {("DESCRIPTION", None), ("CONNECT", None), ("CONNECTIONSTATE", None), ("DISCONNECT", None),
                            ("TUNNEL_ACK", None), ("TUNNELLING_REQUEST", K.GROUP_READ)}, sent
            assert ("TUNNELLING_REQUEST", K.GROUP_READ) in sent and not gw.tunnels                  # the tunnel was closed
        finally:
            gw.stop()
    asyncio.run(run())


def test_tunnel_full_lost_acks_and_reconnect():
    async def run():
        gw = await KnxGateway(tunnels=1).start()
        try:
            async with Harness(KnxConnector(), site=SITE) as h:
                h.config(cfg(gw.port))
                await h.wait_for(lambda: h.mq.latest().get(f"{SITE}.knx.room-temp", {}).get("q") == 192, 5, "first value")
                res = (await h.admin("test_connection", {"config": cfg(gw.port)}))["result"]["devices"][0]
                assert not res["ok"] and "E_NO_MORE_CONNECTIONS" in res["error"]["message"]
                gw.drop_acks = 2                                      # the interface gets no ack twice and drops the tunnel
                await gw.send_group(K.parse_group("1/1/1"))
                await h.wait_for(lambda: h.rt.c.stats["reconnects"] >= 1, 5, "tunnel lost")
                assert any(d.get("state") == "unreachable" for m in h.mq.msgs("status") for d in m.get("devices") or [])
                await h.wait_for(lambda: gw.tunnels and h.rt.c.link and h.rt.c.link.up, 8, "reconnected")
                await h.wait_for(lambda: h.mq.msgs("status")[-1]["state"] == "running", 5, "running again")
                assert h.schema_errors() == []
        finally:
            gw.stop()
    asyncio.run(run())


@pytest.mark.skipif(sys.platform != "linux", reason="KNX IP routing on the loopback multicast: Linux runners")
def test_routing_with_the_simulator():
    async def run():
        gw = await KnxGateway(routing=True, multicast=("224.0.23.12", 13671)).start()
        try:
            conf = cfg(0, mode="routing", interface="127.0.0.1")
            conf["connection"] = {"mode": "routing", "interface": "127.0.0.1", "port": 13671, "individual_address": "1.1.240"}
            async with Harness(KnxConnector(), site=SITE) as h:
                h.config(conf)
                await h.wait_for(lambda: h.mq.latest().get(f"{SITE}.knx.floor", {}).get("v") == "Floor 3 East", 6, "answer to a routed read")
                assert ("ROUTING_INDICATION", K.GROUP_READ) in gw.received
                assert {a for s, a in gw.received if s == "ROUTING_INDICATION"} == {K.GROUP_READ}
                assert h.schema_errors() == []
        finally:
            gw.stop()
    asyncio.run(run())


def test_interop_xknx_devices_over_routing():
    """Independent KNX devices (xknx, MIT, test-only): our reads are answered, their writes are received."""
    pytest.importorskip("xknx")
    if sys.platform != "linux":
        pytest.skip("loopback multicast: Linux runners")
    from xknx import XKNX
    from xknx.devices import ExposeSensor, Switch
    from xknx.io import ConnectionConfig, ConnectionType

    async def run():
        x = XKNX(connection_config=ConnectionConfig(connection_type=ConnectionType.ROUTING, local_ip="127.0.0.1",
                                                    multicast_group="224.0.23.12", multicast_port=23671, individual_address="1.1.100"))
        temp = ExposeSensor(x, name="temp", group_address="1/1/1", value_type="temperature")
        power = ExposeSensor(x, name="power", group_address="3/0/2", value_type="power")
        light = Switch(x, name="light", group_address="0/0/1")
        for d in (temp, power, light):
            x.devices.async_add(d)
        await x.start()
        try:
            await temp.set(23.4)
            conf = cfg(0, points=[("temp", "1/1/1", "9.001", "float", {}), ("power", "3/0/2", "14.056", "float", {"read": "never"}),
                                  ("light", "0/0/1", "1.001", "bool", {"read": "never"})])
            conf["connection"] = {"mode": "routing", "interface": "127.0.0.1", "port": 23671, "individual_address": "1.1.200"}
            async with Harness(KnxConnector(), site=SITE) as h:
                h.config(conf)
                await h.wait_for(lambda: h.mq.latest().get(f"{SITE}.knx.temp", {}).get("v") == 23.4, 6, "xknx answers our read")
                await power.set(4321.5)
                await light.set_on()
                await h.wait_for(lambda: h.mq.latest().get(f"{SITE}.knx.power", {}).get("v") == 4321.5
                                 and h.mq.latest().get(f"{SITE}.knx.light", {}).get("v") is True, 5, "xknx writes")
                assert h.schema_errors() == []
        finally:
            await x.stop()
    asyncio.run(run())


@pytest.mark.skipif(not os.environ.get("OPCARE_KNXD_PORT"), reason="OPCARE_KNXD_PORT not set (CI job building-interop starts knxd)")
def test_interop_knxd_tunnelling_server():
    """knxd (GPL, test-only container in CI) as the KNX IP tunnelling server; an xknx device on a second tunnel."""
    pytest.importorskip("xknx")
    from xknx import XKNX
    from xknx.devices import ExposeSensor
    from xknx.io import ConnectionConfig, ConnectionType
    port = int(os.environ["OPCARE_KNXD_PORT"])

    async def run():
        x = XKNX(connection_config=ConnectionConfig(connection_type=ConnectionType.TUNNELING, gateway_ip="127.0.0.1", gateway_port=port))
        temp = ExposeSensor(x, name="temp", group_address="1/1/1", value_type="temperature")
        x.devices.async_add(temp)
        await x.start()
        try:
            await temp.set(19.75)
            conf = cfg(port, points=[("temp", "1/1/1", "9.001", "float", {})])
            async with Harness(KnxConnector(), site=SITE) as h:
                res = (await h.admin("test_connection", {"config": conf}))["result"]["devices"][0]
                assert res["ok"], res
                h.config(conf)
                await h.wait_for(lambda: h.mq.latest().get(f"{SITE}.knx.temp", {}).get("v") == 19.75, 10, "read answered through knxd")
                await temp.set(20.5)
                await h.wait_for(lambda: h.mq.latest().get(f"{SITE}.knx.temp", {}).get("v") == 20.5, 5, "write through knxd")
                assert h.schema_errors() == []
        finally:
            await x.stop()
    asyncio.run(run())
