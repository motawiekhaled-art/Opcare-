"""CoAP connector tests: unit tests of the CoAP codec, CBOR (RFC 8949 appendix A vectors), SenML, link format; the
connector over UDP and DTLS 1.2 PSK against tools/simulators/coap_device.py (GET, Observe, block-wise, error codes,
read-only); aiocoap (MIT, test-only) as an independent CoAP server for the connector and as a client of the simulator.

Run from the repository root:  python -m pytest connectors/coap/tests -q
"""
import asyncio
import json
import pathlib
import socket
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/coap", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

try:                                                                        # aiocoap's default transports need IPv6 sockets
    socket.socket(socket.AF_INET6, socket.SOCK_DGRAM).close()
except OSError:
    import os
    os.environ.setdefault("AIOCOAP_SERVER_TRANSPORT", "simplesocketserver")
    os.environ.setdefault("AIOCOAP_CLIENT_TRANSPORT", "simple6")

from opcare_connector_sdk import ALLOW, ConnectorError, ReadOnlyGuard  # noqa: E402
from opcare_connector_sdk import coap as C  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from coap_connector import CoapConnector  # noqa: E402
from coap_device import CoapDevice  # noqa: E402

SITE = "hq-cairo"
KEY_HEX = "6f70636172652d707368617265642d6b"
POINTS = [("temp", {"path": "/sensors/temp", "observe": True}, "float"), ("hum", {"path": "/sensors/hum"}, "float"),
          ("power", {"path": "/meter/energy", "pointer": "power"}, "float"), ("relay", {"path": "/meter/energy", "pointer": "relay"}, "bool"),
          ("voltage", {"path": "/meter/energy", "pointer": "voltage", "observe": True}, "float"),
          ("battery", {"path": "/status", "pointer": "/battery"}, "int"), ("cbor-on", {"path": "/cbor", "pointer": "/on"}, "bool"),
          ("name", {"path": "/info/name"}, "string"), ("log-last", {"path": "/log", "pointer": "/109/msg"}, "string"),
          ("secret", {"path": "/secret"}, "int"), ("missing", {"path": "/nope"}, "int"), ("wrong-type", {"path": "/info/name"}, "float")]


def cfg(port, psk=False, points=POINTS, key_ref="gw-psk", identity="pump-room-gw"):
    dev = {"id": "gw", "host": "127.0.0.1", "port": port, "name": "Pump room gateway",
           **({"security": "psk", "psk_identity": identity, "psk_key_ref": key_ref} if psk else {})}
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "coap", "name": "Pump room", "enabled": True,
            "connection": {"devices": [dev]},
            "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "default_scan_ms": 1000, "request_timeout_ms": 3000},
            "points": [{"tag_id": f"{SITE}.coap.{n}", "address": {"device": "gw", **a}, "data_type": dt} for n, a, dt in points]}


# ===================================================================== unit tests
def test_codec_cbor_senml_links():
    m = C.Message(C.CON, C.GET, 0x1234, b"\x01\x02", C.path_options("/a/very-long-path-segment-name/x?k=v") + [(C.O_ACCEPT, b"\x6e"), (C.O_BLOCK2, C.block_option(3, True, 6)), (300, b"z" * 300)], b"hi")
    r = C.decode(C.encode(m))
    assert (r.mtype, r.code, r.mid, r.token, r.path, r.query, r.uint(C.O_ACCEPT), r.payload) == (C.CON, C.GET, 0x1234, b"\x01\x02", "/a/very-long-path-segment-name/x", {"k": "v"}, 110, b"hi")
    assert C.parse_block(r.opt(C.O_BLOCK2)) == (3, True, 6) and r.opt(300) == b"z" * 300
    assert C.encode(C.Message(C.CON, C.GET, 1, b"", C.path_options("/temp"))) == bytes.fromhex("40010001b474656d70")
    for hexv, want in [("00", 0), ("17", 23), ("1818", 24), ("1903e8", 1000), ("3903e7", -1000), ("f93c00", 1.0), ("f97bff", 65504.0), ("fa47c35000", 100000.0),
                       ("fb3ff199999999999a", 1.1), ("f4", False), ("f5", True), ("f6", None), ("6449455446", "IETF"), ("4401020304", b"\x01\x02\x03\x04"),
                       ("83010203", [1, 2, 3]), ("a201020304", {1: 2, 3: 4}), ("9f018202039f0405ffff", [1, [2, 3], [4, 5]]), ("c11a514b67b0", 1363896240),
                       ("7f657374726561646d696e67ff", "streaming"), ("bf61610161629f0203ffff", {"a": 1, "b": [2, 3]})]:
        assert C.cbor_loads(bytes.fromhex(hexv)) == want, hexv
    pack = [{"bn": "urn:dev:x:", "bt": 1000, "bu": "V", "n": "a", "v": 1.5}, {"n": "b", "vs": "ok", "t": 5}, {"n": "c", "vb": True, "u": "/"}]
    assert C.senml(pack) == [{"name": "urn:dev:x:a", "value": 1.5, "unit": "V", "time": 1000}, {"name": "urn:dev:x:b", "value": "ok", "unit": "V", "time": 1005},
                             {"name": "urn:dev:x:c", "value": True, "unit": "/", "time": 1000}]
    cbor_pack = bytes.fromhex("81a3216378793a00616102f93e00")                    # [{-2: "xy:", 0: "a", 2: 1.5}]
    assert C.senml_loads(cbor_pack, C.CF_SENML_CBOR)[0] == {"name": "xy:a", "value": 1.5, "unit": None, "time": 0}
    assert C.payload_value(json.dumps(pack).encode(), C.CF_SENML_JSON, "b") == "ok" and C.payload_value(b" 21.50 ", C.CF_TEXT) == 21.5
    assert C.payload_value(b'{"a": [1, {"b": 7}]}', C.CF_JSON, "/a/1/b") == 7
    links = C.parse_links('</s/t>;rt="temp";ct=0;obs,</s/h>;if="sensor";title="Humidity, room 2"')
    assert links == [{"href": "/s/t", "rt": "temp", "ct": "0", "obs": True}, {"href": "/s/h", "if": "sensor", "title": "Humidity, room 2"}]
    g = ReadOnlyGuard("coap", ALLOW["coap"])
    for request in ("PUT", "POST", "DELETE", "FETCH", "PATCH", "IPATCH"):
        with pytest.raises(ConnectorError):
            g.check(request)


# ===================================================================== end to end
@pytest.mark.parametrize("psk", [False, True])
def test_values_observe_blockwise_errors_and_read_only(psk):
    async def run():
        dev = await CoapDevice(dtls_port=0).start()
        port = dev.dtls_port if psk else dev.port
        try:
            async with Harness(CoapConnector(), site=SITE, secrets={"gw-psk": KEY_HEX}) as h:
                res = (await h.admin("test_connection", {"config": cfg(port, psk)}))["result"]["devices"][0]
                assert res["ok"] and res["info"]["resources"] == 8 and res["info"]["observable"] == 2
                assert res["info"]["security"] == ("DTLS 1.2 PSK (TLS_PSK_WITH_AES_128_CCM_8), identity pump-room-gw" if psk else "none (UDP)")
                h.config(cfg(port, psk))
                await h.wait_for(lambda: len(h.mq.latest()) == len(POINTS), 6, "every point")
                v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
                assert 19 <= v["temp"]["v"] <= 24 and 40 <= v["hum"]["v"] <= 55 and v["power"]["v"] > 2000 and v["relay"]["v"] is True
                assert v["battery"]["v"] == 87 and v["cbor-on"]["v"] is True and v["name"]["v"] == "Pump room gateway" and v["log-last"]["v"] == "event 0109"
                assert (v["secret"]["q"], v["secret"]["f"]) == (4, ["ACCESS_DENIED"]) and (v["missing"]["q"], v["missing"]["f"]) == (4, ["NOT_FOUND"])
                assert (v["wrong-type"]["q"], v["wrong-type"]["f"]) == (4, ["TYPE_MISMATCH"])
                await asyncio.sleep(2.5)                                         # notifications arrive by themselves
                assert h.rt.c.stats["notifications"] >= 3 and h.rt.c.stats["observations"] == 2
                assert h.schema_errors() == []
            assert {m for m, _ in dev.requests} == {C.GET}
            assert ("/log") in {p for _, p in dev.requests}
        finally:
            dev.stop()
    asyncio.run(run())


def test_browse_wrong_key_unreachable_and_validation():
    async def run():
        dev = await CoapDevice(dtls_port=0).start()
        try:
            async with Harness(CoapConnector(), site=SITE, secrets={"gw-psk": KEY_HEX, "bad": "00" * 16}) as h:
                items = (await h.admin("browse", {"config": cfg(dev.port), "path": "gw"}))["result"]["items"]
                by = {i["name"]: i for i in items}
                assert set(by) == {"/sensors/temp", "/sensors/hum", "/meter/energy", "/status", "/cbor", "/info/name", "/log", "/secret"}
                assert by["/sensors/temp"]["address"] == {"device": "gw", "path": "/sensors/temp", "observe": True} and by["/sensors/temp"]["info"]["rt"] == "temperature"
                assert by["/meter/energy"]["info"]["format"] == "application/senml+json" and by["/secret"]["info"]["sample"] == "4.01 Unauthorized"
                bad = (await h.admin("test_connection", {"config": cfg(dev.dtls_port, True, key_ref="bad")}, timeout_ms=20000))["result"]["devices"][0]
                assert not bad["ok"] and "wrong pre-shared key" in bad["error"]["message"]
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                    s.bind(("127.0.0.1", 0))
                    dead_port = s.getsockname()[1]
                conf = cfg(dead_port, points=POINTS[1:2])
                conf["acquisition"]["request_timeout_ms"] = 500
                dead = (await h.admin("test_connection", {"config": conf}))["result"]["devices"][0]
                assert not dead["ok"] and dead["error"]["code"] == "CONN_TIMEOUT"
                bad_cfg = cfg(dev.port, points=[("a", {"path": "sensors/temp"}, "float")])
                bad_cfg["connection"]["devices"][0].update(security="psk")
                errs = await CoapConnector().validate(bad_cfg)
                assert len(errs) == 2 and "psk_identity" in errs[0] and "must start with '/'" in errs[1]
        finally:
            dev.stop()
    asyncio.run(run())


# ===================================================================== independent peers (aiocoap, MIT, test-only)
def test_interop_aiocoap_server():
    aiocoap = pytest.importorskip("aiocoap")
    from aiocoap import resource

    class Temp(resource.ObservableResource):
        def __init__(self):
            super().__init__()
            self.value = 20.0

        async def render_get(self, request):
            return aiocoap.Message(payload=f"{self.value:.1f}".encode(), content_format=0)

    class Big(resource.Resource):
        async def render_get(self, request):
            return aiocoap.Message(payload=json.dumps({"rows": list(range(600))}).encode(), content_format=50)

    async def run():
        site = resource.Site()
        temp = Temp()
        site.add_resource([".well-known", "core"], resource.WKCResource(site.get_resources_as_linkheader))
        site.add_resource(["temp"], temp)
        site.add_resource(["big"], Big())
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        ctx = await aiocoap.Context.create_server_context(site, bind=("127.0.0.1", port))
        try:
            pts = [("t", {"path": "/temp", "observe": True}, "float"), ("big-last", {"path": "/big", "pointer": "/rows/599"}, "int")]
            async with Harness(CoapConnector(), site=SITE) as h:
                res = (await h.admin("test_connection", {"config": cfg(port, points=pts)}))["result"]["devices"][0]
                assert res["ok"] and res["info"]["resources"] >= 2 and res["info"]["observable"] == 1
                h.config(cfg(port, points=pts))
                await h.wait_for(lambda: len(h.mq.latest()) == 2, 5, "values from aiocoap")
                assert h.mq.latest()[f"{SITE}.coap.t"]["v"] == 20.0 and h.mq.latest()[f"{SITE}.coap.big-last"]["v"] == 599
                temp.value = 23.5
                temp.updated_state()                                             # aiocoap sends a notification
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.coap.t"]["v"] == 23.5, 5, "notification from aiocoap")
        finally:
            await ctx.shutdown()
    asyncio.run(run())


def test_interop_aiocoap_client_reads_the_simulator():
    aiocoap = pytest.importorskip("aiocoap")

    async def run():
        dev = await CoapDevice().start()
        ctx = await aiocoap.Context.create_client_context()
        try:
            base = f"coap://127.0.0.1:{dev.port}"
            r = await ctx.request(aiocoap.Message(code=aiocoap.GET, uri=f"{base}/log")).response
            assert json.loads(r.payload)[-1]["msg"] == "event 0109"                # block-wise, reassembled by aiocoap
            req = ctx.request(aiocoap.Message(code=aiocoap.GET, uri=f"{base}/sensors/temp", observe=0))
            first = await req.response
            note = await asyncio.wait_for(req.observation.__aiter__().__anext__(), 4)
            assert float(first.payload) and float(note.payload) and note.opt.observe > first.opt.observe
            req.observation.cancel()
            r = await ctx.request(aiocoap.Message(code=aiocoap.GET, uri=f"{base}/meter/energy")).response
            assert r.opt.content_format == 110 and json.loads(r.payload)[2]["n"] == "power"
        finally:
            await ctx.shutdown()
            dev.stop()
    asyncio.run(run())
