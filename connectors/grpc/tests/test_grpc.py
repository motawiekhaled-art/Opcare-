"""gRPC connector tests with tools/simulators/gnmi_target.py and grpc_service.py (Opcare's HTTP/2 + gRPC code as the
server): gNMI Subscribe (SAMPLE, ON_CHANGE, rates from counters), gNMI Get polling, TLS with ALPN, password and bearer
authentication, browse, test_connection; generic gRPC through server reflection (unary polling, server streaming, maps,
enums, Timestamps, [key=value] pointers) and the read-only rule (write methods refused by validation, client-streaming
and bidirectional methods refused at run time, never called).

Interoperability with independent implementations (installed in CI, skipped locally when missing):
  hpack (MIT) and the protobuf runtime (BSD) for the codecs; grpcio + grpcio-reflection (Apache-2.0) as a server for the
  connector and as a reflection client of the simulator; pygnmi (BSD-3) as a gNMI client of the simulator and its stubs
  as a grpcio gNMI server for the connector; grpcurl (MIT) and gnmic (Apache-2.0) command-line clients.

Run from the repository root:  python -m pytest connectors/grpc/tests -q
"""
import asyncio
import functools
import importlib.util
import json
import os
import pathlib
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/grpc", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from gnmi_target import GnmiTarget  # noqa: E402
from grpc_connector import GrpcConnector  # noqa: E402
from grpc_connector import gnmi as N  # noqa: E402
from grpc_connector import grpc as G  # noqa: E402
from grpc_connector import hpack, protobuf as pb  # noqa: E402
from grpc_service import PlantService  # noqa: E402
from opcare_connector_sdk import Q  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402

SITE = "hq-cairo"
SECRETS = {"gnmi-pass": "gnmi-pass", "plant-token": "plant-token", "wrong": "nope"}
IF1 = "/interfaces/interface[name=Ethernet1]/state"


def sync(f):
    """The tests are coroutines; each runs in its own event loop."""
    @functools.wraps(f)
    def run():
        asyncio.run(asyncio.wait_for(f(), 120))
    return run


def have(mod: str) -> bool:
    return importlib.util.find_spec(mod) is not None


def cfg(port, points, rev=1, **conn):
    c = {"mode": "gnmi", "host": "127.0.0.1", "port": port, "auth": "password", "username": "admin", "password_ref": "gnmi-pass", **conn}
    return {"spec": "1.0", "revision": rev, "site": SITE, "source_id": "src-test", "type": "grpc", "name": "Leaf switch", "enabled": True,
            "connection": c, "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "default_scan_ms": 500},
            "points": [{"tag_id": f"{SITE}.net.{n.replace('_', '-')}", "address": a, "data_type": dt} for n, a, dt in points]}


def plant(port, points, **conn):
    return cfg(port, points, **{"mode": "generic", "auth": "bearer", "token_ref": "plant-token", "username": None, "password_ref": None, **conn})


def _clean(c):
    c["connection"] = {k: v for k, v in c["connection"].items() if v is not None}
    return c


async def adm(h, op, args=None):
    r = await h.admin(op, args, 15000)
    return r.get("result", r)


def latest(h):
    return {k.split(".")[-1].replace("-", "_"): v for k, v in h.mq.latest().items()}


GNMI_POINTS = [
    ("if1_in_bps", {"path": f"{IF1}/counters/in-octets", "rate": True, "rate_factor": 8, "sample_interval_ms": 300}, "float"),
    ("if1_in_octets", {"path": f"{IF1}/counters/in-octets", "sample_interval_ms": 300}, "float"),
    ("if1_status", {"path": f"{IF1}/oper-status", "mode": "on_change"}, "string"),
    ("if4_status", {"path": "/interfaces/interface[name=Ethernet4]/state/oper-status", "mode": "on_change"}, "string"),
    ("hostname", {"path": "/system/state/hostname", "mode": "target_defined"}, "string"),
    ("cpu", {"path": "openconfig:/system/cpus/cpu[index=0]/state/total/instant"}, "float"),
    ("psu_temp", {"path": "/components/component[name=PSU1]/state/temperature/instant"}, "float"),
]


# ---------------------------------------------------------------------------------------------------------- codecs
def test_codecs():
    hdrs = [(":method", "POST"), (":path", "/gnmi.gNMI/Subscribe"), ("content-type", "application/grpc"), ("te", "trailers"),
            ("x-custom", "välue " * 30)]
    assert hpack.Decoder().decode(hpack.encode(hdrs)) == hdrs
    assert hpack.huffman_encode(b"www.example.com").hex() == "f1e3c2e5f23a6ba0ab90f4ff"          # RFC 7541 C.4.1
    # RFC 7541 C.4: three requests with Huffman coding and the dynamic table
    d = hpack.Decoder()
    assert d.decode(bytes.fromhex("828684418cf1e3c2e5f23a6ba0ab90f4ff"))[3] == (":authority", "www.example.com")
    assert d.decode(bytes.fromhex("828684be5886a8eb10649cbf"))[4] == ("cache-control", "no-cache")
    third = d.decode(bytes.fromhex("828785bf408825a849e95ba97d7f8925a849e95bb8e8b4bf"))
    assert third[-1] == ("custom-key", "custom-value") and third[3] == (":authority", "www.example.com")
    # protobuf: varints, zigzag, negative int64, packed repeated, maps, oneof, nested messages
    r = pb.Registry()
    r.enum(".t.E", {0: "ZERO", 5: "FIVE"})
    r.message(".t.M", (1, "i", "int64"), (2, "s", "sint32"), (3, "d", "double"), (4, "r", "uint32", True), (5, "m", "message", True, ".t.M.E2"),
              (6, "e", "enum", False, ".t.E"), (7, "b", "bytes"), (8, "n", "message", False, ".t.M"), (9, "x", "string", False, None, "o"))
    r.message(".t.M.E2", (1, "key", "string"), (2, "value", "int32"), map_entry=True)
    v = {"i": -5, "s": -3, "d": 1.5, "r": [1, 300, 70000], "m": {"a": 1, "b": -2}, "e": "FIVE", "b": b"\x00\xff", "n": {"i": 7}, "x": "y"}
    back = r.decode(".t.M", r.encode(".t.M", v))
    back.pop("_oneof")
    assert back == v
    with pytest.raises(pb.ProtoError):
        r.decode(".t.M", b"\x08")                                                                  # varint cut short
    assert N.path_text(N.parse_path("oc:/a/b[k=v][j=x\\]y]/c"), origin=True) == "oc:/a/b[j=x\\]y][k=v]/c"
    with pytest.raises(N.PathError):
        N.parse_path("interfaces/x")
    if have("hpack"):
        import hpack as ref
        enc = ref.Encoder()
        assert hpack.Decoder().decode(enc.encode(hdrs)) == hdrs
        assert [(k.decode() if isinstance(k, bytes) else k, v.decode() if isinstance(v, bytes) else v) for k, v in ref.Decoder().decode(hpack.encode(hdrs))] == hdrs
    if have("pygnmi"):
        from pygnmi.spec.v080 import gnmi_pb2 as g
        m = g.SubscribeRequest()
        m.ParseFromString(N.G.encode(".gnmi.SubscribeRequest", {"subscribe": {"subscription": [{"path": N.parse_path(f"{IF1}/counters/in-octets"),
                                                                                                  "mode": "SAMPLE", "sample_interval": 10 ** 9}],
                                                                               "mode": "STREAM", "encoding": "JSON_IETF"}}))
        assert m.subscribe.subscription[0].path.elem[1].key["name"] == "Ethernet1" and m.subscribe.encoding == g.JSON_IETF
        n = g.Notification(timestamp=5, update=[g.Update(path=g.Path(elem=[g.PathElem(name="a")]), val=g.TypedValue(decimal_val=g.Decimal64(digits=1234, precision=2))),
                                                g.Update(path=g.Path(elem=[g.PathElem(name="b")]), val=g.TypedValue(json_ietf_val=b'{"m:c": {"d": "5"}}'))])
        assert N.notification_leaves(N.G.decode(".gnmi.Notification", n.SerializeToString())) == [("/a", 12.34, 5), ("/b/c/d", "5", 5)]


# ---------------------------------------------------------------------------------------------------------- gNMI
@sync
async def test_gnmi_subscribe():
    t = await GnmiTarget().start()
    try:
        h = Harness(GrpcConnector(), site=SITE, secrets=SECRETS)
        async with h:
            h.config(cfg(t.port, GNMI_POINTS))
            await h.wait_for(lambda: {"if1_in_bps", "if1_status", "if4_status", "hostname", "cpu", "psu_temp"} <= set(latest(h)), 10)
            v = latest(h)
            assert v["if1_status"]["v"] == "UP" and v["if4_status"]["v"] == "DOWN" and v["hostname"]["v"] == "opcare-leaf-1"
            assert abs(v["if1_in_bps"]["v"] - 8e6) < 8e5, v["if1_in_bps"]                     # 1 MB/s of octets = 8 Mbit/s
            assert 10 < v["cpu"]["v"] < 25 and 40 < v["psu_temp"]["v"] < 43 and v["cpu"]["q"] == Q.GOOD
            sl = t.subscribes[0]
            modes = {N.path_text(s["path"]): (s.get("mode", "TARGET_DEFINED"), s.get("sample_interval", 0)) for s in sl["subscription"]}
            assert modes[f"{IF1}/counters/in-octets"] == ("SAMPLE", 300_000_000) and modes[f"{IF1}/oper-status"][0] == "ON_CHANGE"
            assert sl.get("encoding") == "JSON_IETF" and len(sl["subscription"]) == 6                 # one subscription per path
            t.down.discard("Ethernet4")                                                                  # ON_CHANGE
            await h.wait_for(lambda: latest(h)["if4_status"]["v"] == "UP", 5)
            assert any(e["type"] == "grpc.synced" for e in h.mq.msgs("event"))
            res = await adm(h, "test_connection", {"config": cfg(t.port, GNMI_POINTS)})
            info = res["devices"][0]["info"]
            assert res["devices"][0]["ok"] and info["gnmi_version"] == "0.10.0" and info["paths_found"] == "6 of 6" and "JSON_IETF" in info["encodings"]
            top = await adm(h, "browse", {"path": ""})
            assert {i["name"] for i in top["items"]} == {"interfaces", "system", "components"}
            ifs = await adm(h, "browse", {"path": "/interfaces/interface"})
            assert "interface[name=Ethernet3]" in {i["name"] for i in ifs["items"]}
            ctr = await adm(h, "browse", {"path": "/interfaces/interface[name=Ethernet2]/state/counters"})
            octets = next(i for i in ctr["items"] if i["name"] == "in-octets")
            assert octets["kind"] == "variable" and octets["address"] == {"path": "/interfaces/interface[name=Ethernet2]/state/counters/in-octets", "rate": True}
            rn = await adm(h, "read_now", {"addresses": [{"address": {"path": "/system/state/hostname"}, "data_type": "string"}]})
            assert rn["values"][0]["v"] == "opcare-leaf-1"
            assert (await adm(h, "get_diagnostics"))["connector"]["notifications"] > 3
            t.stop()                                                                                     # the target goes away
            await h.wait_for(lambda: latest(h)["cpu"]["q"] == Q.BAD_COMM_FAILURE, 10)
        assert t.set_calls == 0 and h.schema_errors() == []
    finally:
        t.stop()


@sync
async def test_gnmi_get_polling_tls_and_auth():
    d = tempfile.mkdtemp()
    pem = os.path.join(d, "server.pem")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=127.0.0.1",
                    "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", pem, "-out", pem + ".crt"], check=True, capture_output=True)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(pem + ".crt", pem)
    t = await GnmiTarget().start(ssl_ctx=ctx)
    try:
        secrets = {**SECRETS, "ca": pathlib.Path(pem + ".crt").read_text()}
        pts = [("cpu", {"path": "/system/cpus/cpu[index=0]/state/total/instant"}, "float"),
               ("eth2_in", {"path": "/interfaces/interface[name=Ethernet2]/state/counters/in-octets"}, "float"),
               ("missing", {"path": "/interfaces/interface[name=Ethernet9]/state/oper-status"}, "string")]
        h = Harness(GrpcConnector(), site=SITE, secrets=secrets)
        async with h:
            h.config(cfg(t.port, pts, gnmi_method="get", tls={"enabled": True, "ca_cert_ref": "ca"}))
            await h.wait_for(lambda: {"cpu", "eth2_in"} <= set(latest(h)), 10)
            await h.wait_for(lambda: t.gets >= 3, 10)                                                     # polled at the scan rate
            assert latest(h)["cpu"]["q"] == Q.GOOD and t.subscribes == []
            await h.wait_for(lambda: "missing" in latest(h), 5)
            assert latest(h)["missing"]["q"] == Q.BAD_CONFIG_ERROR                                     # a path the target does not have
            bad = await adm(h, "test_connection", {"config": cfg(t.port, pts, password_ref="wrong", tls={"enabled": True, "ca_cert_ref": "ca"})})
            assert bad["devices"][0]["error"]["code"] == "AUTH_FAILED"
            plain = await adm(h, "test_connection", {"config": cfg(t.port, pts)})                      # cleartext to a TLS port
            assert not plain["devices"][0]["ok"]
        assert t.set_calls == 0 and h.schema_errors() == []
    finally:
        t.stop()


# ---------------------------------------------------------------------------------------------------------- generic gRPC
PLANT = "opcare.plant.v1.PlantService"
PLANT_POINTS = [
    ("tk1_level", {"method": f"{PLANT}/GetTank", "request": {"id": "TK-1"}, "pointer": "/level_m"}, "float"),
    ("tk1_status", {"method": f"{PLANT}/GetTank", "request": {"id": "TK-1"}, "pointer": "/status"}, "string"),
    ("tk1_pump", {"method": f"{PLANT}/GetTank", "request": {"id": "TK-1"}, "pointer": "/pumps/[name=P-101]/speed_rpm"}, "float"),
    ("tk1_pump2_running", {"method": f"{PLANT}/GetTank", "request": {"id": "TK-1"}, "pointer": "/pumps/[name=P-102]/running"}, "bool"),
    ("tk1_ph", {"method": f"{PLANT}/GetTank", "request": {"id": "TK-1"}, "pointer": "/analog/ph"}, "float"),
    ("tk1_updated", {"method": f"{PLANT}/GetTank", "request": {"id": "TK-1"}, "pointer": "/updated"}, "string"),
    ("tk2_temp", {"method": f"{PLANT}/ListTanks", "pointer": "/tanks/[id=TK-2]/temperature_c"}, "float"),
    ("tk3_stream", {"method": f"{PLANT}/StreamReadings", "request": {"tank_id": "TK-3", "interval_ms": 200}, "pointer": "/level_m"}, "float"),
    ("tk9", {"method": f"{PLANT}/GetTank", "request": {"id": "TK-9"}, "pointer": "/level_m"}, "float"),
]


@sync
async def test_generic_reflection():
    s = await PlantService().start()
    try:
        h = Harness(GrpcConnector(), site=SITE, secrets=SECRETS)
        async with h:
            h.config(_clean(plant(s.port, PLANT_POINTS)))
            want = {"tk1_level", "tk1_status", "tk1_pump", "tk1_pump2_running", "tk1_ph", "tk1_updated", "tk2_temp", "tk3_stream", "tk9"}
            await h.wait_for(lambda: want <= set(latest(h)), 10)
            v = latest(h)
            assert 2 <= v["tk1_level"]["v"] <= 6 and v["tk1_status"]["v"] in ("FILLING", "DRAINING", "IDLE")
            assert v["tk1_pump"]["v"] == 1450.0 and v["tk1_pump2_running"]["v"] is False                # a proto3 default (absent on the wire)
            assert v["tk1_ph"]["v"] == 7.2 and v["tk1_updated"]["v"].endswith("Z") and 22 < v["tk2_temp"]["v"] < 25
            assert v["tk9"]["q"] == Q.BAD_CONFIG_ERROR                                                  # NOT_FOUND from the server
            n = s.calls.count("StreamReadings")
            await h.wait_for(lambda: sum(1 for m in h.mq.values() if m["t"].endswith("tk3-stream")) >= 4, 5)
            assert s.calls.count("StreamReadings") == n                                                 # one long-lived stream
            res = await adm(h, "test_connection", {"config": _clean(plant(s.port, PLANT_POINTS))})
            info = res["devices"][0]["info"]
            assert res["devices"][0]["ok"] and info["reflection"] == "v1" and PLANT in info["services"] and info["methods_ok"] == "3 of 3"
            top = await adm(h, "browse", {"path": ""})
            assert [i["name"] for i in top["items"]] == [PLANT]
            ms = {i["name"]: i for i in (await adm(h, "browse", {"path": f"svc:{PLANT}"}))["items"]}
            assert ms["GetTank"]["info"]["read_only"] and ms["StreamReadings"]["info"]["call"] == "server-streaming"
            assert not ms["SetSetpoint"]["info"]["read_only"] and not ms["UploadLog"]["has_children"] and ms["WatchCommands"]["info"]["call"] == "bidirectional"
            leaves = (await adm(h, "browse", {"path": f"method:{PLANT}/ListTanks"}))["items"]
            assert any(i["address"]["pointer"] == "/tanks/[id=TK-2]/level_m" for i in leaves)
            rn = await adm(h, "read_now", {"addresses": [{"address": {"method": f"{PLANT}/GetTank", "request": {"id": "TK-2"}, "pointer": "/cycles"}}]})
            assert rn["values"][0]["v"] >= 2000
        assert "SetSetpoint" not in s.calls and h.schema_errors() == []
    finally:
        s.stop()


@sync
async def test_read_only_rule():
    s = await PlantService().start()
    try:
        h = Harness(GrpcConnector(), site=SITE, secrets=SECRETS)
        async with h:
            writes = _clean(plant(s.port, [("sp", {"method": f"{PLANT}/SetSetpoint", "request": {"tank_id": "TK-1", "level_m": 9}, "pointer": "/accepted"}, "bool")]))
            errs = await GrpcConnector().validate(writes)
            assert any("not a read method" in e for e in errs)                                         # refused by validation
            pts = [("watch", {"method": f"{PLANT}/WatchCommands", "pointer": "/level_m"}, "float"),        # a read verb, but bidirectional
                   ("lvl", {"method": f"{PLANT}/GetTank", "request": {"id": "TK-1"}, "pointer": "/level_m"}, "float")]
            h.config({**_clean(plant(s.port, pts)), "revision": 2})
            await h.wait_for(lambda: {"watch", "lvl"} <= set(latest(h)), 10)
            assert latest(h)["watch"]["q"] == Q.BAD_CONFIG_ERROR and latest(h)["lvl"]["q"] == Q.GOOD
            ev = [e for e in h.mq.msgs("event") if e["type"] == "grpc.method_refused"]
            assert ev and "bidirectional" in ev[0]["message"]
            bad = await adm(h, "browse", {"path": f"method:{PLANT}/SetSetpoint"})
            assert bad.get("error", {}).get("code") == "OP_FORBIDDEN" or "error" in json.dumps(bad)
            noauth = await adm(h, "test_connection", {"config": _clean(plant(s.port, pts, token_ref="wrong"))})
            assert noauth["devices"][0]["ok"]                                                           # reflection is open on this server …
            r = await adm(h, "read_now", {"addresses": [{"address": pts[1][1]}]})
            assert r["values"][0]["q"] == Q.GOOD
        assert not {"SetSetpoint", "WatchCommands", "UploadLog"} & set(s.calls) and h.schema_errors() == []
    finally:
        s.stop()


# ---------------------------------------------------------------------------------------------------------- interoperability
def _thread_loop(coro):
    loop, box = asyncio.new_event_loop(), {}

    def run():
        asyncio.set_event_loop(loop)
        box["v"] = loop.run_until_complete(coro)
        loop.run_forever()
    threading.Thread(target=run, daemon=True).start()
    while "v" not in box:
        time.sleep(0.02)
    return box["v"], loop


@pytest.mark.skipif(not (have("grpc") and have("grpc_reflection") and have("grpc_tools") and have("pygnmi")),
                    reason="grpcio, grpcio-reflection, grpcio-tools and pygnmi are installed in CI")
@sync
async def test_interop_grpcio():
    """grpcio servers (plant service from plant.proto with grpcio-reflection; gNMI from pygnmi's stubs) read by the
    connector; pygnmi and grpcio's reflection client reading the simulators."""
    from concurrent import futures

    import grpc
    from grpc_reflection.v1alpha import reflection
    from grpc_tools import protoc
    from pygnmi.spec.v080 import gnmi_pb2, gnmi_pb2_grpc
    out = tempfile.mkdtemp()
    inc = str(pathlib.Path(protoc.__file__).parent / "_proto")
    assert protoc.main(["protoc", f"-I{ROOT / 'connectors/grpc/tests'}", f"-I{inc}", f"--python_out={out}", f"--grpc_python_out={out}", "plant.proto"]) == 0
    sys.path.insert(0, out)
    import plant_pb2
    import plant_pb2_grpc
    from google.protobuf.timestamp_pb2 import Timestamp

    class Plant(plant_pb2_grpc.PlantServiceServicer):
        def GetTank(self, req, ctx):
            if dict(ctx.invocation_metadata()).get("authorization") != "Bearer plant-token":
                ctx.abort(grpc.StatusCode.UNAUTHENTICATED, "token")
            ts = Timestamp()
            ts.FromSeconds(1765000000)
            return plant_pb2.Tank(id=req.id, level_m=3.25, status=plant_pb2.DRAINING, updated=ts, pumps=[plant_pb2.Pump(name="P-1", speed_rpm=990)],
                                  analog={"ph": 6.9}, cycles=-4)

        def StreamReadings(self, req, ctx):
            for i in range(1000):
                yield plant_pb2.Reading(tank_id=req.tank_id, level_m=1 + i / 10)
                time.sleep(0.1)

    class Gnmi(gnmi_pb2_grpc.gNMIServicer):
        def Capabilities(self, req, ctx):
            return gnmi_pb2.CapabilityResponse(gNMI_version="0.8.0", supported_encodings=[gnmi_pb2.JSON, gnmi_pb2.PROTO])

        def Subscribe(self, it, ctx):
            sl = next(it).subscribe
            yield gnmi_pb2.SubscribeResponse(sync_response=True)
            for i in range(1000):
                for s in sl.subscription:
                    yield gnmi_pb2.SubscribeResponse(update=gnmi_pb2.Notification(timestamp=time.time_ns(), prefix=sl.prefix, update=[
                        gnmi_pb2.Update(path=s.path, val=gnmi_pb2.TypedValue(uint_val=1000 + i))]))
                time.sleep(0.1)

    srv = grpc.server(futures.ThreadPoolExecutor(8))
    plant_pb2_grpc.add_PlantServiceServicer_to_server(Plant(), srv)
    gnmi_pb2_grpc.add_gNMIServicer_to_server(Gnmi(), srv)
    reflection.enable_server_reflection([plant_pb2.DESCRIPTOR.services_by_name["PlantService"].full_name, reflection.SERVICE_NAME], srv)
    port = srv.add_insecure_port("127.0.0.1:0")
    srv.start()
    try:
        h = Harness(GrpcConnector(), site=SITE, secrets=SECRETS)
        async with h:
            pts = [("lvl", {"method": f"{PLANT}/GetTank", "request": {"id": "TK-7"}, "pointer": "/level_m"}, "float"),
                   ("st", {"method": f"{PLANT}/GetTank", "request": {"id": "TK-7"}, "pointer": "/status"}, "string"),
                   ("ph", {"method": f"{PLANT}/GetTank", "request": {"id": "TK-7"}, "pointer": "/analog/ph"}, "float"),
                   ("cyc", {"method": f"{PLANT}/GetTank", "request": {"id": "TK-7"}, "pointer": "/cycles"}, "float"),
                   ("upd", {"method": f"{PLANT}/GetTank", "request": {"id": "TK-7"}, "pointer": "/updated"}, "string"),
                   ("rpm", {"method": f"{PLANT}/GetTank", "request": {"id": "TK-7"}, "pointer": "/pumps/[name=P-1]/speed_rpm"}, "float"),
                   ("stream", {"method": f"{PLANT}/StreamReadings", "request": {"tank_id": "TK-7"}, "pointer": "/level_m"}, "float")]
            h.config(_clean(plant(port, pts)))
            await h.wait_for(lambda: {"lvl", "st", "ph", "cyc", "upd", "rpm", "stream"} <= set(latest(h)), 10)
            v = latest(h)
            assert (v["lvl"]["v"], v["st"]["v"], v["ph"]["v"], v["cyc"]["v"], v["rpm"]["v"]) == (3.25, "DRAINING", 6.9, -4, 990)
            assert v["upd"]["v"] == "2025-12-06T05:46:40.000Z"
            res = await adm(h, "test_connection", {"config": _clean(plant(port, pts))})
            assert res["devices"][0]["info"]["reflection"] == "v1alpha" or res["devices"][0]["info"]["reflection"] == "v1"
            h.config({**cfg(port, [("octets", {"path": f"{IF1}/counters/in-octets", "sample_interval_ms": 100}, "float"),
                                         ("rate", {"path": f"{IF1}/counters/in-octets", "rate": True}, "float")], auth="none",
                                  username=None, password_ref=None), "revision": 2} | {"connection": {"mode": "gnmi", "host": "127.0.0.1", "port": port}})
            await h.wait_for(lambda: "octets" in latest(h) and latest(h)["octets"]["v"] >= 1001 and "rate" in latest(h), 10)
            assert 5 < latest(h)["rate"]["v"] < 15                                                     # +1 every 0.1 s
            assert (await adm(h, "get_diagnostics"))["connector"]["gnmi_version"] == "0.8.0"
    finally:
        srv.stop(0)

    # the other direction: independent clients against Opcare's servers
    from grpc_reflection.v1alpha.proto_reflection_descriptor_database import ProtoReflectionDescriptorDatabase
    from google.protobuf import message_factory
    from google.protobuf.descriptor_pool import DescriptorPool
    from pygnmi.client import gNMIclient
    sim, loop = _thread_loop(PlantService().start())
    tgt, loop2 = _thread_loop(GnmiTarget().start())
    try:
        ch = grpc.insecure_channel(f"127.0.0.1:{sim.port}")
        pool = DescriptorPool(ProtoReflectionDescriptorDatabase(ch))
        sd = pool.FindServiceByName(PLANT)
        assert [(m.name, m.client_streaming, m.server_streaming) for m in sd.methods][2] == ("StreamReadings", False, True)
        req = message_factory.GetMessageClass(pool.FindMessageTypeByName("opcare.plant.v1.TankRequest"))
        tank = message_factory.GetMessageClass(pool.FindMessageTypeByName("opcare.plant.v1.Tank"))
        r = ch.unary_unary(f"/{PLANT}/GetTank", request_serializer=req.SerializeToString, response_deserializer=tank.FromString)(
            req(id="TK-2"), metadata=[("authorization", "Bearer plant-token")])
        assert r.id == "TK-2" and r.analog["ph"] == 7.2 and r.pumps[0].speed_rpm == 1450
        ch.close()
        with gNMIclient(target=("127.0.0.1", tgt.port), username="admin", password="gnmi-pass", insecure=True) as gc:
            assert gc.capabilities()["gnmi_version"] == "0.10.0"
            g = gc.get(path=["/system/state/hostname"], encoding="json_ietf")
            assert g["notification"][0]["update"][0]["val"] == "opcare-leaf-1"
    finally:
        loop.call_soon_threadsafe(sim.stop)
        loop2.call_soon_threadsafe(tgt.stop)


@pytest.mark.skipif(not (shutil.which("grpcurl") and shutil.which("gnmic")), reason="grpcurl and gnmic are installed in CI")
@sync
async def test_interop_cli():
    """grpcurl (reflection, unary call) and gnmic (capabilities, get, subscribe once) against Opcare's servers."""
    s = await PlantService().start()
    t = await GnmiTarget().start()
    try:
        async def run(*args):
            p = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            out, err = await asyncio.wait_for(p.communicate(), 30)
            assert p.returncode == 0, (args, err.decode())
            return out.decode()
        addr = f"127.0.0.1:{s.port}"
        assert PLANT in await run("grpcurl", "-plaintext", addr, "list")
        assert "rpc StreamReadings" in await run("grpcurl", "-plaintext", addr, "describe", PLANT)
        out = json.loads(await run("grpcurl", "-plaintext", "-H", "authorization: Bearer plant-token", "-d", '{"id": "TK-3"}', addr, f"{PLANT}/GetTank"))
        assert out["id"] == "TK-3" and out["analog"]["ph"] == 7.2 and out["status"] in ("FILLING", "DRAINING", "IDLE")
        g = ["gnmic", "-a", f"127.0.0.1:{t.port}", "-u", "admin", "-p", "gnmi-pass", "--insecure", "--format", "json"]
        assert "openconfig-interfaces" in await run(*g, "capabilities")
        out = await run(*g, "get", "--path", "/system/state/hostname", "--encoding", "json_ietf")
        assert "opcare-leaf-1" in out
        out = await run(*g, "subscribe", "--path", f"{IF1}/counters/in-octets", "--mode", "once")
        assert "in-octets" in out
        assert t.set_calls == 0
    finally:
        s.stop()
        t.stop()
