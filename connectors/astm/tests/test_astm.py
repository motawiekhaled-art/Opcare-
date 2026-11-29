"""ASTM E1381 / E1394 connector tests with the simulated analyzer (tools/simulators/astm_analyzer.py): the
low-level receiver (checksums, frame numbers, ETB continuation, NAK and retransmission, repeated frames), records
and results, analyzer time zone, host queries left unanswered, patient privacy, TCP in both directions and a
serial line (a pseudo-terminal pair, Linux and macOS), browse and read_now. Every published message is checked
against the schemas.

Run from the repository root:  python -m pytest connectors/astm/tests -q
"""
import asyncio
import json
import os
import pathlib
import socket
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/astm", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from astm_analyzer import AstmAnalyzer  # noqa: E402
from astm_connector import AstmConnector  # noqa: E402
from astm_connector import protocol as P  # noqa: E402
from opcare_connector_sdk import ALLOW, ConnectorError, ReadOnlyGuard  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402

SITE = "hq-cairo"


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Pipe:
    """Two in-memory byte streams: analyzer side and receiver side."""

    def __init__(self):
        self.a2r, self.r2a = asyncio.Queue(), asyncio.Queue()

    def side(self, inbox, outbox):
        buf = bytearray()

        async def read(n):
            while not buf:
                item = await inbox.get()
                if item is None:
                    return b""
                buf.extend(item)
            out = bytes(buf[:n])
            del buf[:n]
            return out

        async def write(b):
            await outbox.put(bytes(b))
        return read, write


def test_low_level_receiver():
    async def run():
        pipe = Pipe()
        an_read, an_write = pipe.side(pipe.r2a, pipe.a2r)
        rx_read, rx_write = pipe.side(pipe.a2r, pipe.r2a)
        got, stats = [], {}
        link = asyncio.create_task(P.Link(rx_read, rx_write, got.append, stats).run())
        an = AstmAnalyzer(frame_size=60)
        an.corrupt_next = True                                   # first frame damaged -> NAK -> sent again
        assert await an.send_over(an_read, an_write)
        assert an.naks == 1 and stats["nak"] == 1 and an.replies[0] == P.ACK
        await asyncio.sleep(0.05)                                 # the receiver handles EOT
        text = got[0].decode("latin-1")
        assert text.startswith("H|\\^&|") and text.endswith("L|1|N") and "Result reviewed automatically" in text
        assert all(len(r) for r in text.split("\r"))
        assert "by the analyzer rule engine" in text.split("\r")[-2]               # ETB frames joined into one record
        # a frame repeated because its ACK was lost is acknowledged and not added twice
        f = an.frames(["H|\\^&|||X", "R|1|^^^GLU|5|mmol/L", "L|1|N"])
        await an_write(P.ENQ)
        assert await an_read(1) == P.ACK
        for x in (f[0], f[1], f[1], f[2]):
            await an_write(x)
            assert await an_read(1) == P.ACK
        await an_write(P.EOT)
        await asyncio.sleep(0.05)
        assert got[1].decode().count("R|1|") == 1 and stats["repeated_frames"] == 1
        # wrong frame number -> NAK
        await an_write(P.ENQ)
        assert await an_read(1) == P.ACK
        await an_write(f[2])
        assert await an_read(1) == P.NAK
        await an_write(P.EOT)
        await pipe.a2r.put(None)
        await link
    asyncio.run(run())
    assert P.checksum(b"1H|\\^&\r\x03") == f"{sum(b'1H|\\^&\r\x03') % 256:02X}".encode()
    msg = P.parse("1H|\\^&|||A^1\r2R|1|^^^GLU|5,4|mmol/L||H||F||||20261129101500\r3L|1")    # frame numbers in a stream
    r = msg.records[1]
    assert r.type == "R" and r.comp(3, 4) == "GLU" and r.comp(4) == "5,4" and r.comp(7) == "H" and r.comp(13) == "20261129101500"
    assert msg.header().comp(5, 1) == "A" and P.parse("H|\\^&\rR|1|^^^X&F&Y|1").records[1].comp(3, 4) == "X|Y"
    with pytest.raises(P.AstmError):
        P.parse("R|1|x")


def cfg(conn: dict, privacy=None) -> dict:
    if privacy:
        conn = {**conn, "privacy": privacy}
    pts = [("glucose", {"test": "GLU"}, "float"), ("creatinine", {"test": "CREA", "instrument": "cobas-c311"}, "float"),
           ("potassium", {"test": "K"}, "float"), ("glucose-flag", {"test": "GLU", "field": "abnormal_flag"}, "string"),
           ("glucose-units", {"test": "GLU", "field": "units"}, "string"), ("other", {"test": "ALT", "instrument": "XN-1000"}, "float")]
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "astm", "name": "Chemistry",
            "enabled": True, "connection": {"time_zone": "Africa/Cairo", **conn}, "acquisition": {"batch_max_ms": 100},
            "points": [{"tag_id": f"hq-cairo.lab.{n}", "address": a, "data_type": d} for n, a, d in pts]}


def series(h, tag):
    return [x for b in h.mq.msgs("data") for x in b["values"] if x["t"] == f"hq-cairo.lab.{tag}"]


def test_tcp_listen_results_queries_privacy_browse():
    port = free_port()

    async def run():
        an = AstmAnalyzer(period_s=0.3)
        an.override = {"GLU": "7.8", "K": "<1.5"}
        async with Harness(AstmConnector(), site=SITE) as h:
            h.config(cfg({"transport": "tcp_listen", "bind_host": "127.0.0.1", "bind_port": port,
                          "senders": [{"id": "chem1", "host": "127.0.0.1"}]}))
            await h.wait_for(lambda: h.rt.c.listener is not None, timeout=10, what="listening")
            task = asyncio.create_task(an.send_to_host("127.0.0.1", port))
            await h.wait_for(lambda: len(series(h, "glucose")) >= 3, timeout=15, what="three glucose results")
            g = series(h, "glucose")
            assert [x["v"] for x in g[:3]] == [7.8, 7.8, 7.8] and g[0]["f"] == ["ABN:H"]       # every result, even repeats
            assert g[0]["ts"].endswith("Z")
            v = h.mq.latest()
            assert v["hq-cairo.lab.glucose-flag"]["v"] == "H" and v["hq-cairo.lab.glucose-units"]["v"] == "mmol/L"
            assert v["hq-cairo.lab.potassium"]["v"] == 1.5 and "LT" in v["hq-cairo.lab.potassium"]["f"]
            assert 60 < v["hq-cairo.lab.creatinine"]["v"] < 100 and "hq-cairo.lab.other" not in v      # other instrument
            assert h.rt.c.stats["queries_unanswered"] == 1 and an.replies.count(P.ACK) == len(an.replies)
            text = json.dumps([h.mq.msgs(k) for k in ("data", "event", "status")])
            for secret in ("PID12345", "PID67890", "Ibrahim", "Mona", "Kamel", "19810302"):
                assert secret not in text, secret
            items = (await h.admin("browse", {}))["result"]["items"]
            assert [i["name"] for i in items] == ["cobas-c311"]
            tests = (await h.admin("browse", {"path": items[0]["path"]}))["result"]["items"]
            glu = next(i for i in tests if i["name"] == "GLU")
            assert glu["address"] == {"test": "GLU", "sender": "chem1", "instrument": "cobas-c311"} and glu["data_type"] == "float"
            assert glu["info"]["units"] == "mmol/L" and glu["info"]["patient"].startswith("p-")
            res = (await h.admin("read_now", {"tag_ids": ["hq-cairo.lab.glucose"], "addresses": [{"address": {"test": "NA"}, "data_type": "float"}]}))["result"]
            assert res["values"][0]["v"] == 7.8 and 120 < float(res["values"][1]["v"]) < 160
            task.cancel()
            assert h.schema_errors() == []
    asyncio.run(run())


def test_tcp_connect_and_result_times():
    async def run():
        an = AstmAnalyzer(period_s=0.3)
        await an.serve(0)
        async with Harness(AstmConnector(), site=SITE) as h:
            h.config(cfg({"transport": "tcp_connect", "host": "127.0.0.1", "port": an.port}, privacy={"mode": "keep"}))
            await h.wait_for(lambda: series(h, "glucose"), timeout=10, what="a result")
            g = series(h, "glucose")[0]
            from datetime import datetime, timezone
            ts = datetime.strptime(g["ts"], "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
            assert abs((datetime.now(timezone.utc) - ts).total_seconds()) < 30           # Cairo time converted to UTC
            items = (await h.admin("browse", {"path": "analyzer/cobas-c311"}))["result"]["items"]
            assert items[0]["info"]["patient"].startswith("PID")                          # keep mode
            assert h.schema_errors() == []
        an.server.close()
    asyncio.run(run())


@pytest.mark.skipif(not hasattr(os, "openpty"), reason="pseudo-terminals: Linux and macOS")
def test_serial_line_over_a_pty():
    pytest.importorskip("serial")
    import tty
    master, slave = os.openpty()
    tty.setraw(master)
    tty.setraw(slave)
    dev = os.ttyname(slave)

    async def run():
        loop = asyncio.get_running_loop()
        an = AstmAnalyzer()

        async def read(n):
            return await loop.run_in_executor(None, os.read, master, n)

        async def write(b):
            os.write(master, b)
        async with Harness(AstmConnector(), site=SITE) as h:
            h.config(cfg({"transport": "serial", "serial": {"device": dev, "baud": 9600}}))
            await h.wait_for(lambda: h.rt.c.state.get("analyzer") == "connected", timeout=10, what="serial open")
            assert await asyncio.wait_for(an.send_over(read, write), 20)
            await h.wait_for(lambda: series(h, "glucose"), timeout=10, what="result over serial")
            t = (await h.admin("test_connection", {}))["result"]["devices"][0]
            assert t["ok"] and t["info"]["serial"] == dev
            assert h.schema_errors() == []
    try:
        asyncio.run(run())
    finally:
        os.close(master)
        os.close(slave)


def test_guard_and_validation():
    blocked = []
    g = ReadOnlyGuard("astm", ALLOW["astm"], on_block=blocked.append)
    for op in ("ENQ", "SEND_ORDER", "QUERY_REPLY"):
        with pytest.raises(ConnectorError):
            g.check(op)
    assert blocked == ["ENQ", "SEND_ORDER", "QUERY_REPLY"]
    bad = cfg({"transport": "tcp_listen", "bind_port": 5001, "senders": [{"id": "a", "host": "nope"}], "time_zone": "Mars/Base"})
    bad["points"].append({"tag_id": "hq-cairo.lab.x", "address": {"test": "X", "sender": "zz", "field": "units"}, "data_type": "float"})
    errs = asyncio.run(AstmConnector().validate(bad))
    for frag in ("IANA", "not an address", "unknown sender 'zz'", "use data_type string"):
        assert any(frag in e for e in errs), (frag, errs)
