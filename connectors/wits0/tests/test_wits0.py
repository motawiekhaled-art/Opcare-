"""WITS level 0 connector tests: the block parser (framed and unframed feeds, CR/LF variants, absent values), and
the connector end to end against tools/simulators/drilling_rig.py as a TCP server, as a client of the connector's
listener, and on a "serial" line (pyserial's socket:// URL); heartbeats; browse with WITS names; read-only.

Run from the repository root:  python -m pytest connectors/wits0/tests -q
"""
import asyncio
import pathlib
import socket
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/wits0", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import ALLOW  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from drilling_rig import WitsFeed, model  # noqa: E402
from wits0_connector import Wits0Connector  # noqa: E402
from wits0_connector import wits as W  # noqa: E402
from wits0_connector.connector import block_time  # noqa: E402

SITE = "hq-cairo"
POINTS = [("bit-depth", "0108", "float"), ("hole-depth", "0110", "float"), ("hookload", "0114", "float"), ("wob", "0116", "float"),
          ("rpm", "0120", "float"), ("spp", "0121", "float"), ("well", "0101", "string"), ("not-sent", "0199", "float")]


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def cfg(conn, points=POINTS):
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "wits0", "name": "Rig 7 WITS feed",
            "enabled": True, "connection": conn, "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "request_timeout_ms": 3000},
            "points": [{"tag_id": f"{SITE}.wits.{n}", "address": {"item": i}, "data_type": dt} for n, i, dt in points]}


def test_parser():
    p = W.Parser()
    blocks = p.feed(b"junk\r\n&&\r\n01083512.42\r\n0110 3515.06\r\n0101ZOHR-7\r\n!!\r\n&&\n0108")
    assert [b.items for b in blocks] == [{"0108": "3512.42", "0110": "3515.06", "0101": "ZOHR-7"}]
    blocks = p.feed(b"3513.0\n!!\n")
    assert blocks[0].items == {"0108": "3513.0"} and blocks[0].records == ["01"] and p.bad_lines == 1
    q = W.Parser()                                                   # a feed without && / !! framing
    assert [b.items for b in q.feed(b"0108 12.5\r0121 20000\r")] == [{"0108": "12.5"}, {"0121": "20000"}]
    assert W.value_of("-999.25", "float") is None and W.value_of("12", "int") == 12 and W.value_of(" ab ", "string") == "ab"
    assert W.item_name("0114") == ("Hookload (avg)", "kN") and W.item_name("0999")[0] == "Record 09 item 99"
    assert W.encode({"0108": 1.5}) == b"&&\r\n01081.5\r\n!!\r\n"
    assert block_time({"0105": "261205", "0106": "101530"}, "Africa/Cairo") == "2026-12-05T08:15:30.000Z"
    assert block_time({"0105": "x"}, None) is None
    assert ALLOW["wits0"] == frozenset({"CONNECT", "RECEIVE", "HEARTBEAT"})


@pytest.mark.parametrize("mode", ["client", "listen", "serial"])
def test_feed_modes_values_heartbeat_and_browse(mode):
    if mode == "serial":
        pytest.importorskip("serial")
    async def run():
        feed = await WitsFeed(interval_s=0.3).start()
        try:
            if mode == "client":
                conn = {"host": "127.0.0.1", "port": feed.port, "heartbeat_s": 1, "use_block_time": True}
            elif mode == "serial":
                conn = {"mode": "serial", "serial": {"device": f"socket://127.0.0.1:{feed.port}"}}
            else:
                port = free_port()
                conn = {"mode": "listen", "bind_address": "127.0.0.1", "bind_port": port, "silence_s": 5, "allowed_senders": ["127.0.0.1"]}
                await feed.push_to("127.0.0.1", port)
            async with Harness(Wits0Connector(), site=SITE) as h:
                if mode != "listen":
                    res = (await h.admin("test_connection", {"config": cfg(conn)}, timeout_ms=15000))["result"]["devices"]
                    assert res[0]["ok"] and res[0]["info"]["items"] == 17 and res[0]["info"]["records"] == ["01"], res
                    items = (await h.admin("browse", {"config": cfg(conn), "path": "", "listen_s": 3}, timeout_ms=10000))["result"]["items"]
                    names = {i["address"]["item"]: i for i in items}
                    assert names["0114"]["name"] == "0114 · Hookload (avg)" and names["0114"]["info"]["unit"] == "kN"
                    assert names["0101"]["data_type"] == "string" and names["0108"]["data_type"] == "float"
                h.config(cfg(conn))
                await h.wait_for(lambda: len(h.mq.latest()) == 7, 15, "values")
                v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
                m = model(__import__("time").time())
                assert abs(v["hole-depth"]["v"] - m["HOLEDEP"]) < 1 and v["well"]["v"] == "ZOHR-7"
                assert all(x["q"] == 192 for x in v.values())
                if mode == "client":
                    await asyncio.sleep(1.5)
                    assert feed.received.startswith(b"&&\r\n!!\r\n")                    # heartbeats only
                    assert v["bit-depth"]["ts"].endswith(".000Z")                         # the block's own time (whole seconds)
                else:
                    assert feed.received == b""
                if mode == "listen":
                    items = (await h.admin("browse", {"config": cfg(conn), "path": ""}))["result"]["items"]
                    assert len(items) == 17                                                # what the running feed heard
                diag = (await h.admin("get_diagnostics"))["result"]["connector"]
                assert diag["blocks"] >= 1 and diag["items_seen"] == 17
                feed.stop()
                await h.wait_for(lambda: any(e.get("type") == "conn.lost" for e in h.mq.msgs("event")), 15, "feed lost")
                assert h.schema_errors() == []
        finally:
            feed.stop()
    asyncio.run(run())


def test_validation():
    async def run():
        errs = await Wits0Connector().validate(cfg({"mode": "client"}, [("a", "0108", "float"), ("b", "0108", "float")]))
        assert any("host and port" in e for e in errs) and any("item 0108 is also" in e for e in errs)
        errs = await Wits0Connector().validate(cfg({"mode": "listen"}, []))
        assert any("bind_port" in e for e in errs) and any("allowed_senders" in e for e in errs)
    asyncio.run(run())


def test_listener_closes_unknown_senders():
    """Spec 2 rule 4: a connection from an address that is not a configured sender is closed before anything is read."""
    from wits0_connector.connector import Feed
    from opcare_connector_sdk import ReadOnlyGuard

    async def run():
        port = free_port()
        feed = Feed({"mode": "listen", "bind_address": "127.0.0.1", "bind_port": port, "allowed_senders": ["10.20.30.40"]},
                    ReadOnlyGuard("wits0", ALLOW["wits0"]), 2)
        opening = asyncio.create_task(feed.open())
        await asyncio.sleep(0.2)
        r, w = await asyncio.open_connection("127.0.0.1", port)
        w.write(W.encode({"0108": 1.5}))
        try:
            got = await asyncio.wait_for(r.read(10), 3)
        except ConnectionResetError:
            got = b""
        assert got == b""                                                  # closed (or reset) by the listener
        assert feed.rejected == {"127.0.0.1": 1} and not opening.done()
        opening.cancel()
        await feed.close()
    asyncio.run(run())
