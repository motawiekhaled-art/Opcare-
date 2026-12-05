"""The OPC Classic connector over real COM (Windows only): against the OPC Foundation's OPC DA 2.05a test server
(OPC-Classic-CoreComponents, OPC Foundation MIT License; built and registered by CI job opc-classic-windows together
with the OPC proxy/stub DLLs), and against Opcare's OPC HDA test server (tools/simulators/windows/hda_test_server.py,
a comtypes local server marshalled by the OPC Foundation's HDA proxy/stub).

Skipped unless OPC_DA_PROGID (and OPC_HDA_PROGID for the history test) are set.

Run on Windows from the repository root:  python -m pytest connectors/opcda/tests/test_opcda_com.py -v
"""
import asyncio
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/opcda"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "win32" or not os.environ.get("OPC_DA_PROGID"),
                                reason="OPC Classic over COM: Windows with the OPC test servers registered (CI sets OPC_DA_PROGID)")

from opcare_connector_sdk import ALLOW, ReadOnlyGuard  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from opcda_connector import OpcdaConnector  # noqa: E402

SITE = "hq-cairo"
DA = os.environ.get("OPC_DA_PROGID", "OPC.OpcTestServer_x64.1")
HDA = os.environ.get("OPC_HDA_PROGID")


def cfg(points, hda=None):
    conn = {"server_progid": DA}
    if hda:
        conn.update(hda_progid=hda, hda_backfill_h=1, hda_scan_ms=1000)
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "opcda", "name": "OPC test server",
            "enabled": True, "connection": conn, "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "default_scan_ms": 500},
            "points": [{"tag_id": f"{SITE}.opc.{n}", "address": a, "data_type": t} for n, a, t in points]}


POINTS = [("int32", {"item_id": "Test/Int32"}, "int"), ("float", {"item_id": "Test/Float"}, "float"),
          ("string", {"item_id": "Test/String"}, "string"), ("missing", {"item_id": "Test/Nope"}, "float")]


def test_com_da_values_browse_and_read_now():
    async def run():
        async with Harness(OpcdaConnector(), site=SITE) as h:
            res = (await h.admin("test_connection", {"config": cfg(POINTS)}, timeout_ms=30000))["result"]["devices"]
            assert res[0]["ok"], res
            assert res[0]["info"]["state"] == "running" and res[0]["info"]["items_rejected"] == ["Test/Nope: unknown item id"], res
            top = (await h.admin("browse", {"config": cfg(POINTS), "path": "da"}, timeout_ms=30000))["result"]["items"]
            assert "Test" in [i["name"] for i in top], top
            leaves = (await h.admin("browse", {"config": cfg(POINTS), "path": "da/Test"}, timeout_ms=30000))["result"]["items"]
            byname = {i["name"]: i for i in leaves}
            assert byname["Int32"]["address"] == {"item_id": "Test/Int32"} and byname["Int32"]["info"]["sample"] == "42", leaves
            got = (await h.admin("read_now", {"config": cfg(POINTS), "addresses": [{"address": {"item_id": "Test/Float"}}]}, timeout_ms=30000))["result"]["values"]
            assert got[0]["q"] == 192 and abs(got[0]["v"] - 3.14159) < 1e-4, got
            h.config(cfg(POINTS))
            await h.wait_for(lambda: len(h.mq.latest()) == 4, 30, "values")
            v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
            assert v["int32"]["v"] == 42 and v["string"]["v"] == "OPC Test" and abs(v["float"]["v"] - 3.14159) < 1e-4, v
            assert all(v[k]["q"] == 192 for k in ("int32", "float", "string")) and v["missing"]["f"] == ["NOT_FOUND"]
            assert h.schema_errors() == []
    asyncio.run(run())


def test_com_guard_has_no_write_path():
    from opcda_connector import com
    g = ReadOnlyGuard("opcda", ALLOW["opcda"])
    with pytest.raises(Exception, match="read-only"):
        g.check("WRITE")
    assert "_never_Write" in [m[1] for m in com.IOPCSyncIO._methods_] and not hasattr(com.ComDa, "write")


@pytest.mark.skipif(not HDA, reason="OPC_HDA_PROGID not set")
def test_com_hda_history_backfill():
    async def run():
        pts = [("hist", {"item_id": "Plant/PT101", "source": "hda"}, "float")]
        async with Harness(OpcdaConnector(), site=SITE) as h:
            res = (await h.admin("test_connection", {"config": cfg(POINTS[:1] + pts, HDA)}, timeout_ms=30000))["result"]["devices"]
            assert [r["ok"] for r in res] == [True, True], res
            h.config(cfg(POINTS[:1] + pts, HDA))
            try:
                await h.wait_for(lambda: len([m for m in h.mq.values() if m["t"].endswith(".hist")]) >= 360, 30, "history")
            except AssertionError:
                raise AssertionError(f"history: {len([m for m in h.mq.values() if m['t'].endswith('.hist')])} values; "
                                     f"events {h.mq.msgs('event')[-5:]}; status {h.mq.msgs('status')[-1:]}") from None
            hist = [m for m in h.mq.values() if m["t"].endswith(".hist")]
            assert [m["ts"] for m in hist] == sorted({m["ts"] for m in hist}) and all(m["q"] == 192 for m in hist)
    asyncio.run(run())
