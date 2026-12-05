"""OPC Classic connector tests with the simulated DA/HDA servers of tools/simulators/opc_classic.py (any system):
DA values with the server's time stamps and qualities, rejected and unreadable items, HDA back-fill and the mark
across restarts, browse, read_now, reconnection, read-only; and the COM layer's pure helpers.

The COM path itself runs on Windows in CI (test_opcda_com.py) against the OPC Foundation's OPC DA test server.

Run from the repository root:  python -m pytest connectors/opcda/tests -q
"""
import asyncio
import datetime as dt
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/opcda", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import ALLOW  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from opc_classic import HDA_PROGID, HDA_STEP, PROGID, Plant, SimBackend  # noqa: E402
from opcda_connector import OpcdaConnector  # noqa: E402
from opcda_connector.connector import opc_quality, to_type  # noqa: E402

SITE = "hq-cairo"
POINTS = [("pressure", {"item_id": "Plant.Separator.PT101.PV"}, "float"), ("level", {"item_id": "Plant.Separator.LT102.PV"}, "float"),
          ("running", {"item_id": "Plant.Compressor.K201.Running"}, "bool"), ("status", {"item_id": "Plant.Export.FT301.Status"}, "string"),
          ("bad", {"item_id": "Simulation.Bad.Sensor"}, "float"), ("missing", {"item_id": "Plant.Nope"}, "float"),
          ("pressure-history", {"item_id": "Plant.Separator.PT101.PV", "source": "hda"}, "float"),
          ("speed-history", {"item_id": "Plant.Compressor.K201.Speed", "source": "hda"}, "float")]


def cfg(points=POINTS, progid=PROGID, hda=HDA_PROGID, backfill_h=0.5):
    conn = {"server_progid": progid, "hda_backfill_h": backfill_h, "hda_scan_ms": 1000, "read_source": "cache"}
    if hda:
        conn["hda_progid"] = hda
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "opcda", "name": "Plant DCS (OPC DA/HDA)",
            "enabled": True, "edge_id": "opc-host-01", "connection": conn,
            "acquisition": {"batch_max_ms": 100, "batch_max_values": 5000, "integrity_s": 0, "default_scan_ms": 500},
            "points": [{"tag_id": f"{SITE}.opc.{n}", "address": a, "data_type": t} for n, a, t in points]}


def connector(plant):
    return OpcdaConnector(backend_factory=lambda conn, guard: SimBackend(conn, guard, plant))


def test_helpers_and_guard():
    assert opc_quality(0xC0) == 192 and opc_quality(0xC3) == 192 and opc_quality(0xD8) == 216 and opc_quality(0x54) == 84
    assert opc_quality(0x08) == 24 and opc_quality(0x10) == 12 and opc_quality(0x44) == 68 and opc_quality(0x58) == 64
    assert to_type(True, "bool") is True and to_type(3.0, "int") == 3 and to_type(dt.datetime(2026, 1, 1), "string").startswith("2026")
    with pytest.raises(TypeError):
        to_type("x", "float")
    assert not {"WRITE", "WRITE_VQT", "HDA_INSERT", "HDA_REPLACE", "HDA_DELETE"} & ALLOW["opcda"]


def test_da_hda_backfill_restart_and_read_only():
    async def run():
        plant = Plant()
        data = tempfile.mkdtemp()
        async with Harness(connector(plant), site=SITE, data_dir=data) as h:
            res = (await h.admin("test_connection", {"config": cfg()}))["result"]["devices"]
            assert [r["id"] for r in res] == ["da", "hda"] and all(r["ok"] for r in res), res
            assert res[0]["info"]["state"] == "running" and res[0]["info"]["items_rejected"] == ["Plant.Nope: unknown item id"]
            assert res[1]["info"]["vendor"] == "Opcare simulated OPC HDA server"
            h.config(cfg())
            rows = int(0.5 * 3600 / HDA_STEP)
            await h.wait_for(lambda: len([m for m in h.mq.values() if m["t"].endswith(".pressure-history")]) >= rows, 15, "history")
            await h.wait_for(lambda: f"{SITE}.opc.pressure" in h.mq.latest(), 5, "da values")
            v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
            assert 40 < v["pressure"]["v"] < 44 and v["pressure"]["q"] == 192 and v["pressure"]["ts"].endswith(".000Z")
            assert v["running"]["v"] is True and v["bad"]["q"] == 12
            assert (v["missing"]["q"], v["missing"]["f"]) == (4, ["NOT_FOUND"]) and (v["status"]["q"], v["status"]["f"]) == (4, ["ACCESS_DENIED"])
            hist = [m for m in h.mq.values() if m["t"].endswith(".pressure-history")]
            ts = [m["ts"] for m in hist]
            assert ts == sorted(ts) and len(set(ts)) == len(ts)                   # no repeats across the 500-value pages
            gaps = {(dt.datetime.fromisoformat(b.replace("Z", "+00:00")) - dt.datetime.fromisoformat(a.replace("Z", "+00:00"))).total_seconds()
                    for a, b in zip(ts, ts[1:])}
            assert gaps == {HDA_STEP}
            assert h.schema_errors() == []
            mark = ts[-1]
        await asyncio.sleep(HDA_STEP + 0.5)
        async with Harness(connector(plant), site=SITE, data_dir=data) as h:     # restart: continue from the mark
            h.config(cfg())
            await h.wait_for(lambda: any(m["t"].endswith(".pressure-history") for m in h.mq.values()), 10, "after restart")
            again = [m["ts"] for m in h.mq.values() if m["t"].endswith(".pressure-history")]
            assert all(x > mark for x in again) and len(again) <= 3
            diag = (await h.admin("get_diagnostics"))["result"]["connector"]
            assert diag["server"]["vendor"] == "Opcare simulated OPC DA server" and diag["server"]["historian"]["state"] == "up"
        assert set(plant.calls) <= ALLOW["opcda"] | {"REMOVE_GROUP"}
    asyncio.run(run())


def test_browse_read_now_reconnect_and_validation():
    async def run():
        plant = Plant()
        async with Harness(connector(plant), site=SITE) as h:
            top = (await h.admin("browse", {"config": cfg(), "path": ""}))["result"]["items"]
            assert [i["path"] for i in top] == ["da", "hda"]
            lvl1 = (await h.admin("browse", {"config": cfg(), "path": "da"}))["result"]["items"]
            assert [i["name"] for i in lvl1] == ["Plant", "Simulation"]
            sep = (await h.admin("browse", {"config": cfg(), "path": "da/Plant/Separator/PT101"}))["result"]["items"]
            assert sep[0]["address"] == {"item_id": "Plant.Separator.PT101.PV"} and sep[0]["info"]["unit"] == "bar" and sep[0]["info"]["quality"] == 192
            hist = (await h.admin("browse", {"config": cfg(), "path": "hda/Plant/Export/FT301"}))["result"]["items"]
            assert [i["address"] for i in hist] == [{"item_id": "Plant.Export.FT301.Total", "source": "hda"}]
            got = (await h.admin("read_now", {"config": cfg(), "addresses": [{"address": {"item_id": "Plant.Compressor.K201.Speed"}},
                                                                             {"address": {"item_id": "Nope"}}]}))["result"]["values"]
            assert got[0]["q"] == 192 and 9000 < got[0]["v"] < 9600 and got[1]["f"] == ["NOT_FOUND"]
            bad = (await h.admin("test_connection", {"config": cfg(progid="Vendor.Missing.1", hda=None)}))["result"]["devices"]
            assert bad[0]["error"]["code"] == "CONN_REFUSED" and "not installed" in bad[0]["error"]["message"]
            h.config(cfg(points=POINTS[:2], hda=None))
            await h.wait_for(lambda: f"{SITE}.opc.pressure" in h.mq.latest(), 5, "values")
            plant.down = True
            await h.wait_for(lambda: any(e.get("type") == "conn.lost" for e in h.mq.msgs("event")), 10, "lost")
            n = plant.connections
            plant.down = False
            await h.wait_for(lambda: plant.connections > n, 15, "reconnect")
        errs = await OpcdaConnector().validate({**cfg(), "connection": {"host": "dcs-01", "server_progid": "X.Y.1"}})
        assert any("needs its CLSID" in e for e in errs) and any("needs the historian" in e for e in errs)
    asyncio.run(run())


def test_without_windows_the_com_backend_explains_the_bridge():
    if sys.platform == "win32":
        pytest.skip("on Windows the COM backend is real")

    async def run():
        async with Harness(OpcdaConnector(), site=SITE) as h:
            res = (await h.admin("test_connection", {"config": cfg(hda=None)}))["result"]["devices"]
            assert res[0]["error"]["code"] == "OP_UNSUPPORTED" and "OPC Classic bridge" in res[0]["error"]["message"]
    asyncio.run(run())
