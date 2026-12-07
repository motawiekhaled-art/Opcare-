"""ETP 1.2 connector tests: the Avro codec and messages, the WebSocket layer, and the connector end to end against
tools/simulators/etp_store.py: session, discovery, channel metadata, subscription with back-fill from the start index,
live data, the saved mark across restarts, a depth-indexed log, browse, errors and read-only. Independent peers,
test-only: fastavro (MIT) with the etptypes schemas (Apache-2.0) decodes and re-encodes our messages byte for byte,
and an etpproto/etptypes + websockets client reads the simulated store (CI job oil-gas-interop).

Run from the repository root:  python -m pytest connectors/etp/tests -q
"""
import asyncio
import base64
import importlib
import io
import json
import os
import pathlib
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/etp", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import ALLOW, ReadOnlyGuard  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from drilling_rig import PASSWORD, USER, model  # noqa: E402
from etp_connector import EtpConnector  # noqa: E402
from etp_connector import avro as A  # noqa: E402
from etp_connector import etp as E  # noqa: E402
from etp_store import DEPTH_LOG, TIME_LOG, EtpStore  # noqa: E402

SITE = "hq-cairo"
SECRETS = {"etp-pw": PASSWORD, "bad-pw": "wrong"}
DEVICES = [{"id": "surface", "name": "Surface time log", "uri": TIME_LOG, "backfill_h": 0.1},
           {"id": "depth", "uri": DEPTH_LOG}]
POINTS = [("surface", "hookload", "HKLD", "float"), ("surface", "spp", "SPP", "float"), ("surface", "rpm", "RPM", "float"),
          ("surface", "missing", "NOPE", "float"), ("depth", "gas", "GASA", "float"), ("depth", "rop", "ROP", "float")]


def cfg(url, devices=DEVICES, points=POINTS, pw="etp-pw"):
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "etp", "name": "ZOHR-7 ETP",
            "enabled": True, "connection": {"url": url, "username": USER, "password_ref": pw, "devices": devices},
            "acquisition": {"batch_max_ms": 100, "batch_max_values": 5000, "integrity_s": 0, "request_timeout_ms": 5000},
            "points": [{"tag_id": f"{SITE}.etp.{n}", "address": {"device": d, "mnemonic": m}, "data_type": t} for d, n, m, t in points]}


def test_codec_messages_and_guard():
    body = {"data": [{"channelId": 7, "indexes": [{"item": ("long", 1764936000000000)}], "value": {"item": ("double", 1234.5)}},
                     {"channelId": 9, "indexes": [{"item": ("double", 3512.25)}], "value": {"item": ("string", "ok")}}]}
    raw = A.message("ChannelData", body, 3)
    hdr, name, got = A.parse_message(raw)
    assert (hdr["protocol"], hdr["messageType"], hdr["messageId"], hdr["messageFlags"]) == (21, 4, 3, 2) and name == "ChannelData"
    assert got["data"][0]["value"]["item"] == 1234.5 and got["data"][1]["indexes"][0]["item"] == 3512.25
    assert A.parse_message(raw, tag_unions=True)[2]["data"][0]["value"]["item"] == ("double", 1234.5)
    assert A.dumps("long", -1) if False else A.dumps(A.BY_NAME["Ping"], {"currentDateTime": -1}) == b"\x01"
    with pytest.raises(A.AvroError, match="required"):
        A.dumps(A.BY_NAME["Ping"], {})
    assert E.iso(1764936000123456) == "2025-12-05T12:00:00.123Z" and E.plain({"values": [1, 2]}) == [1, 2]
    assert "PutDataObjects" not in ALLOW["etp"] and "SubscribeChannels" in ALLOW["etp"]
    from etp_connector import ws as W                                   # RFC 6455 section 1.3 example
    assert base64.b64encode(__import__("hashlib").sha1(("dGhlIHNhbXBsZSBub25jZQ==" + W.GUID).encode()).digest()) == b"s3pPLMBiTxaQ9kYGzzhZRbK+xOo="


def test_fastavro_agrees_with_our_encoding():
    """fastavro (MIT) with the etptypes schemas (Apache-2.0), test-only: our bytes decode and re-encode identically."""
    fastavro = pytest.importorskip("fastavro")
    pytest.importorskip("etptypes")
    v = "etptypes.energistics.etp.v12."
    cases = [("protocol.channel_subscribe.channel_data", "ChannelData",
              {"data": [{"channelId": 7, "indexes": [{"item": ("long", 1764936000000000)}], "value": {"item": ("double", 1.5)}}]}),
             ("protocol.channel_subscribe.subscribe_channels", "SubscribeChannels",
              {"channels": {"0": {"channelId": 5, "startIndex": {"item": 17}, "requestLatestIndexCount": None}}}),
             ("protocol.discovery.get_resources", "GetResources",
              {"context": {"uri": TIME_LOG, "depth": 1, "dataObjectTypes": ["witsml20.Channel"], "navigableEdges": "Primary"}, "scope": "targets"}),
             ("protocol.core.request_session", "RequestSession",
              {"applicationName": "Opcare DAQ", "applicationVersion": "1.0.0", "clientInstanceId": bytes(16),
               "requestedProtocols": [{"protocol": 21, "protocolVersion": E.VERSION, "role": "store"}], "supportedDataObjects": [],
               "currentDateTime": 1, "earliestRetainedChangeTime": 0})]
    for mod, name, body in cases:
        schema = fastavro.parse_schema(json.loads(importlib.import_module(v + mod).avro_schema), _write_hint=False)
        ours = A.dumps(A.BY_NAME[name], body)
        rec = fastavro.schemaless_reader(io.BytesIO(ours), schema, None)
        again = io.BytesIO()
        fastavro.schemaless_writer(again, schema, rec)
        assert again.getvalue() == ours, name


def test_stream_backfill_restart_depth_and_read_only():
    async def run():
        store = await EtpStore(step_s=1.0).start()
        data = tempfile.mkdtemp()
        try:
            async with Harness(EtpConnector(), site=SITE, secrets=SECRETS, data_dir=data) as h:
                res = (await h.admin("test_connection", {"config": cfg(store.url)}, timeout_ms=10000))["result"]["devices"]
                assert [r["ok"] for r in res] == [True, True], res
                assert res[0]["info"]["channels"] == 14 and res[0]["info"]["index_kinds"] == ["DateTime"] and res[0]["info"]["protocols"] == [3, 21]
                assert res[1]["info"]["index_kinds"] == ["MeasuredDepth"] and res[0]["info"]["server"] == "Opcare simulated ETP store"
                h.config(cfg(store.url))
                rows = int(0.1 * 3600)
                await h.wait_for(lambda: len([m for m in h.mq.values() if m["t"].endswith(".hookload")]) >= rows, 20, "back-fill")
                hk = [m for m in h.mq.values() if m["t"].endswith(".hookload")]
                ts = [m["ts"] for m in hk]
                assert ts == sorted(ts) and len(set(ts)) == len(ts)
                last = hk[-1]
                t = time.mktime(time.strptime(last["ts"][:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone
                assert last["v"] == model(t)["HKLD"]
                await h.wait_for(lambda: f"{SITE}.etp.gas" in h.mq.latest(), 10, "depth data")
                v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
                assert (v["missing"]["q"], v["missing"]["f"]) == (4, ["NOT_FOUND"]) and v["gas"]["q"] == 192
                n = len(hk)
                await h.wait_for(lambda: len([m for m in h.mq.values() if m["t"].endswith(".hookload")]) >= n + 2, 10, "live rows")
                diag = (await h.admin("get_diagnostics"))["result"]["connector"]
                assert diag["backfilled"] >= rows - 70 and diag["channels"] == 5 and diag["session"]["protocols"] == [3, 21]
                assert h.schema_errors() == []
                mark = [m["ts"] for m in h.mq.values() if m["t"].endswith(".hookload")][-1]
            await asyncio.sleep(2.2)
            async with Harness(EtpConnector(), site=SITE, secrets=SECRETS, data_dir=data) as h:     # restart: continue from the mark
                h.config(cfg(store.url))
                await h.wait_for(lambda: len([m for m in h.mq.values() if m["t"].endswith(".hookload")]) >= 2, 10, "after restart")
                again = [m["ts"] for m in h.mq.values() if m["t"].endswith(".hookload")]
                assert all(x > mark for x in again) and len(again) < 20
            assert set(store.received) <= ALLOW["etp"] and not store.refused
        finally:
            store.stop()
    asyncio.run(run())


def test_browse_errors_and_guard():
    async def run():
        store = await EtpStore(step_s=1.0).start()
        try:
            async with Harness(EtpConnector(), site=SITE, secrets=SECRETS) as h:
                c = cfg(store.url)
                top = (await h.admin("browse", {"config": c, "path": ""}, timeout_ms=10000))["result"]["items"]
                found = [i for i in top if i.get("device_entry")]
                assert [i["device_entry"]["uri"] for i in found] == [TIME_LOG, DEPTH_LOG] and found[0]["info"]["known"]
                assert found[0]["device_entry"]["id"] == "surface-time-log"
                chans = (await h.admin("browse", {"config": c, "path": "surface"}, timeout_ms=10000))["result"]["items"]
                byname = {x["name"]: x for x in chans}
                assert byname["HKLD"]["info"]["unit"] == "kN" and byname["HKLD"]["address"] == {"device": "surface", "mnemonic": "HKLD"}
                assert byname["HKLD"]["info"]["index"] == "DateTime" and len(chans) == 14
                bad = (await h.admin("test_connection", {"config": cfg(store.url, pw="bad-pw")}))["result"]["devices"]
                assert bad[0]["error"]["code"] == "AUTH_FAILED"
                nf = (await h.admin("test_connection", {"config": cfg(store.url, devices=[{"id": "x", "uri": "eml:///witsml20.Log(nope)"}], points=[])}))["result"]["devices"]
                assert nf[0]["error"]["code"] == "POINT_NOT_FOUND"
                down = (await h.admin("test_connection", {"config": cfg("ws://127.0.0.1:9/etp")}))["result"]["devices"]
                assert down[0]["error"]["code"] == "CONN_REFUSED"
            blocked = []
            s = await E.EtpSession.open(store.url, ReadOnlyGuard("etp", ALLOW["etp"], on_block=blocked.append),
                                        {"Authorization": "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()})
            with pytest.raises(Exception, match="read-only"):
                await s.send("PutDataObjects" if "PutDataObjects" in A.BY_NAME else "ChannelData", {"data": []})
            await s.close()
            assert blocked and not store.refused
            errs = await EtpConnector().validate(cfg(store.url, devices=[DEVICES[0], {**DEVICES[0], "id": "dup"}], points=[("x", "p", "A", "float")]))
            assert any("same data object" in e for e in errs) and any("unknown device 'x'" in e for e in errs)
        finally:
            store.stop()
    asyncio.run(run())


def test_interop_etpproto_client_reads_the_store():
    """An independent client (websockets, BSD; etptypes + fastavro encoding, Apache-2.0 / MIT; test-only) opens a
    session with the simulated store, lists the logs and receives channel data."""
    websockets = pytest.importorskip("websockets")
    fastavro = pytest.importorskip("fastavro")
    pytest.importorskip("etptypes")
    v = "etptypes.energistics.etp.v12."

    def schema(mod):
        return fastavro.parse_schema(json.loads(importlib.import_module(v + mod).avro_schema), _write_hint=False)
    hdr_s = schema("datatypes.message_header")

    def msg(proto, mtype, mid, mod, body):
        out = io.BytesIO()
        fastavro.schemaless_writer(out, hdr_s, {"protocol": proto, "messageType": mtype, "correlationId": 0, "messageId": mid, "messageFlags": 2})
        fastavro.schemaless_writer(out, schema(mod), body)
        return out.getvalue()

    def read(raw, mod=None):
        b = io.BytesIO(raw)
        h = fastavro.schemaless_reader(b, hdr_s, None)
        return h, (fastavro.schemaless_reader(b, schema(mod), None) if mod else None)

    async def run():
        store = await EtpStore(step_s=1.0).start()
        try:
            auth = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
            kw = {"additional_headers": {"Authorization": auth}} if "additional_headers" in websockets.connect.__init__.__code__.co_varnames \
                else {"extra_headers": {"Authorization": auth}}
            async with websockets.connect(store.url, subprotocols=["etp12.energistics.org"], **kw) as ws:
                await ws.send(msg(0, 1, 2, "protocol.core.request_session", {
                    "applicationName": "independent", "applicationVersion": "1", "clientInstanceId": os.urandom(16),
                    "requestedProtocols": [{"protocol": 21, "protocolVersion": E.VERSION, "role": "store", "protocolCapabilities": {}}],
                    "supportedDataObjects": [], "supportedCompression": [], "supportedFormats": ["xml"], "currentDateTime": int(time.time() * 1e6),
                    "earliestRetainedChangeTime": 0, "serverAuthorizationRequired": False, "endpointCapabilities": {}}))
                h, body = read(await ws.recv(), "protocol.core.open_session")
                assert (h["protocol"], h["messageType"], h["correlationId"]) == (0, 2, 2) and body["applicationName"] == "Opcare simulated ETP store"
                await ws.send(msg(3, 1, 4, "protocol.discovery.get_resources", {
                    "context": {"uri": "eml:///", "depth": 2, "dataObjectTypes": [], "navigableEdges": "Primary",
                                "includeSecondaryTargets": False, "includeSecondarySources": False},
                    "scope": "targets", "countObjects": False, "storeLastWriteFilter": None, "activeStatusFilter": None, "includeEdges": False}))
                h, body = read(await ws.recv(), "protocol.discovery.get_resources_response")
                assert [r["uri"] for r in body["resources"]] == [TIME_LOG, DEPTH_LOG]
                await ws.send(msg(21, 3, 6, "protocol.channel_subscribe.subscribe_channels", {
                    "channels": {"a": {"channelId": 105, "startIndex": {"item": int((time.time() - 10) * 1e6)}, "dataChanges": True,
                                       "requestLatestIndexCount": None}}}))
                got = []
                for _ in range(4):
                    h, _ = read(raw := await ws.recv())
                    if (h["protocol"], h["messageType"]) == (21, 4):
                        _, body = read(raw, "protocol.channel_subscribe.channel_data")
                        got += body["data"]
                        break
                # channel 105 is 0 while the simulated rig is on a connection (the last 3 minutes of every 30): any number will do
                assert got and got[0]["channelId"] == 105 and isinstance(got[0]["value"]["item"], float) and got[0]["indexes"][0]["item"] > 0
        finally:
            store.stop()
    asyncio.run(run())
