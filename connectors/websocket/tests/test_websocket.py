"""WebSocket connector tests with tools/simulators/ws_feed.py (Opcare's WebSocket code as the server): bearer, API-key
and in-message authentication, fixed subscribe messages (sent once per connection, secrets filled in), match
conditions, arrays with [key=value] filters, time pointers (ISO and epoch), non-JSON lines, reconnection after the
server drops the connection, browse by message kind, test_connection, and read-only (the server receives nothing but
the subscribe messages). With the `websockets` library (BSD) installed (CI), a feed built on it is read the same way.

Run from the repository root:  python -m pytest connectors/websocket/tests -q
"""
import asyncio
import importlib.util
import json
import os
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/websocket", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import ALLOW, ConnectorError, ReadOnlyGuard  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from websocket_connector import WebSocketConnector  # noqa: E402
from ws_feed import WsFeed  # noqa: E402

SITE = "hq-cairo"
SECRETS = {"feed-token": "feed-token", "wrong": "nope"}
SUB = '{"action": "subscribe", "channels": ["plant", "weather"], "auth": "${token}"}'


def cfg(url, points, **conn):
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "websocket", "name": "Plant feed", "enabled": True,
            "connection": {"url": url, "auth": "bearer", "token_ref": "feed-token", "subscribe": [SUB], "silence_s": 5, "test_listen_s": 2, **conn},
            "acquisition": {"batch_max_ms": 100, "integrity_s": 0},
            "points": [{"tag_id": f"{SITE}.feed.{n}", "address": a, "data_type": dt} for n, a, dt in points]}


TEL = [{"pointer": "/type", "equals": "telemetry"}]
POINTS = [("flow", {"match": TEL, "pointer": "/values/flow", "time_pointer": "/ts"}, "float"),
          ("pressure", {"match": TEL, "pointer": "/values/pressure"}, "float"),
          ("pump", {"match": TEL, "pointer": "/values/pump_running"}, "bool"),
          ("mode", {"match": TEL, "pointer": "/values/mode"}, "string"),
          ("tt101", {"match": [{"pointer": "/type", "equals": "batch"}], "pointer": "/items/[tag=TT-101]/v"}, "float"),
          ("roof-temp", {"match": [{"pointer": "/type", "equals": "weather"}], "pointer": "/data/temp_c", "time_pointer": "/time"}, "float")]


def test_end_to_end_subscribe_match_reconnect_and_read_only():
    async def run():
        feed = await WsFeed(period_s=0.2).start()
        try:
            async with Harness(WebSocketConnector(), site=SITE, secrets=SECRETS) as h:
                h.config(cfg(feed.url, POINTS))
                await h.wait_for(lambda: len(h.mq.latest()) == len(POINTS), 10, "values")
                v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
                assert 400 < v["flow"]["v"] < 420 and v["pump"]["v"] is True and v["mode"]["v"] == "auto" and 70 < v["tt101"]["v"] < 74
                assert abs(time.time() - _epoch(v["flow"]["ts"])) < 5 and v["roof-temp"]["ts"].endswith("Z")
                assert feed.received == [SUB.replace("${token}", "feed-token")]               # once, secret filled in
                feed.drop_all()                                                              # the server drops us: reconnect, subscribe again
                await h.wait_for(lambda: len(feed.received) == 2, 10, "resubscribed")
                assert feed.received[1] == feed.received[0]
                for _ in range(30):
                    d = (await h.admin("get_diagnostics"))["result"]["connector"]
                    if d["not_json"] > 0:
                        break
                    await asyncio.sleep(0.2)
                assert d["not_json"] > 0 and d["connects"] >= 2
                kinds = {i["path"]: i for i in (await h.admin("browse", {"path": ""}))["result"]["items"]}
                assert {"kind:/type=telemetry", "kind:/type=batch", "kind:/type=weather"} <= set(kinds)
                items = {i["name"]: i for i in (await h.admin("browse", {"path": "kind:/type=telemetry"}))["result"]["items"]}
                assert items["/values/flow"]["address"] == {"pointer": "/values/flow", "match": TEL} and items["/values/pump_running"]["data_type"] == "bool"
                res = (await h.admin("test_connection", {"config": cfg(feed.url, POINTS)}))["result"]["devices"][0]
                assert res["ok"] and res["info"]["points_found"] == "6 of 6"
                got = (await h.admin("read_now", {"tag_ids": [f"{SITE}.feed.pressure"]}))["result"]["values"]
                assert 6.1 < got[0]["v"] < 6.3
                # nothing but subscribe messages ever reached the server (test and browse open their own short connections)
                assert all(m == SUB.replace("${token}", "feed-token") for m in feed.received)
                feed.stop()
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.feed.flow"]["q"] == 24, 12, "feed gone")
                assert h.schema_errors() == []
        finally:
            feed.stop()
    asyncio.run(run())


def test_auth_variants_and_validation():
    async def run():
        feed = await WsFeed(period_s=0.2).start()
        try:
            c = WebSocketConnector()
            c.secrets_dir = None
            async with Harness(WebSocketConnector(), site=SITE, secrets=SECRETS) as h:
                ok = (await h.admin("test_connection", {"config": cfg(feed.url, POINTS[:1], auth="api_key", api_key_name="apikey", api_key_in="query",
                                                                      api_key_ref="feed-token", subscribe=['{"action": "subscribe", "channels": ["plant"]}'])}))["result"]["devices"][0]
                assert ok["ok"] and "apikey" not in ok["info"]["url"]                           # the key never appears in results
                bad = (await h.admin("test_connection", {"config": cfg(feed.url, POINTS[:1], token_ref="wrong")}))["result"]["devices"][0]
                assert not bad["ok"] and bad["error"]["code"] == "AUTH_FAILED"
                quiet = (await h.admin("test_connection", {"config": cfg(feed.url, POINTS[:1], auth="none", subscribe=['{"action": "nothing"}'])}))["result"]["devices"][0]
                assert not quiet["ok"] or quiet["info"]["messages"] <= 1
            errs = await WebSocketConnector().validate(cfg(feed.url, [("x", {"pointer": "values/flow"}, "float")], subscribe=['{"key": "${api_key}"}']))
            assert any("not a JSON pointer" in e for e in errs) and any("${api_key}" in e for e in errs)
            g = ReadOnlyGuard("websocket", ALLOW["websocket"])
            with pytest.raises(ConnectorError, match="read-only"):
                g.check("SEND")
        finally:
            feed.stop()
    asyncio.run(run())


@pytest.mark.skipif(not os.environ.get("OPCARE_WEBSOCKET_INTEROP") and importlib.util.find_spec("websockets") is None, reason="needs the websockets library (CI)")
def test_interop_feed_built_on_the_websockets_library():
    import websockets

    received = []

    async def handler(ws, *a):
        received.append(await ws.recv())
        for i in range(1000):
            await ws.send(json.dumps({"type": "tick", "n": i, "values": [{"id": "a", "x": i * 1.5}, {"id": "b", "x": -i}]}))
            await asyncio.sleep(0.05)

    async def run():
        server = await websockets.serve(handler, "127.0.0.1", 0)
        url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/feed"
        try:
            pts = [("n", {"pointer": "/n"}, "int"), ("b", {"pointer": "/values/[id=b]/x"}, "float")]
            async with Harness(WebSocketConnector(), site=SITE, secrets=SECRETS) as h:
                h.config(cfg(url, pts, auth="none", subscribe=['{"op": "subscribe", "args": ["ticks"]}']))
                await h.wait_for(lambda: len(h.mq.latest()) == 2 and h.mq.latest()[f"{SITE}.feed.n"]["v"] > 3, 10, "values")
                v = {k.split(".")[-1]: x["v"] for k, x in h.mq.latest().items()}
                assert v["b"] == -v["n"] or abs(v["b"] + v["n"]) <= 2
                assert received == ['{"op": "subscribe", "args": ["ticks"]}']
        finally:
            server.close()
    asyncio.run(run())


def _epoch(ts: str) -> float:
    from datetime import datetime
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
