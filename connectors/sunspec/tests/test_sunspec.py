"""SunSpec connector tests: the model decoder (types, scale factors from the same or an enclosing group, not-implemented
values, enumerations, bit fields, repeating and nested groups) and the connector end to end with
tools/simulators/sunspec_sim.py — an inverter (1, 103, 120, 160), a battery system (1, 802, 124, 203) and a device
whose map starts at 0: discovery, values, browse, test_connection, a map change after a 'firmware update', a missing
model, an offline unit, and read-only (function code 3 only). With pysunspec2 (Apache-2.0) installed (CI), its own
Modbus client scans the same simulated devices and every value must agree with this connector's decoder.

Run from the repository root:  python -m pytest connectors/sunspec/tests -q
"""
import asyncio
import importlib.util
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/modbus", "connectors/sunspec", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import ALLOW  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from sunspec_connector import SunSpecConnector  # noqa: E402
from sunspec_connector import sunspec as S  # noqa: E402
from sunspec_sim import SunSpecDevices, encode_model  # noqa: E402

SITE = "hq-cairo"


def cfg(port, points, devices=None, **conn):
    devices = devices or [{"id": "inverter", "unit_id": 1, "name": "PV inverter"}, {"id": "battery", "unit_id": 2}, {"id": "small", "unit_id": 3}]
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "sunspec", "name": "Solar plant", "enabled": True,
            "connection": {"transport": "tcp", "host": "127.0.0.1", "port": port, "devices": devices, **conn},
            "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "default_scan_ms": 500, "request_timeout_ms": 1000},
            "points": [{"tag_id": f"{SITE}.pv.{n}", "address": a, "data_type": dt} for n, a, dt in points]}


POINTS = [("ac-power", {"device": "inverter", "model": 103, "point": "W"}, "float"),
          ("ac-energy", {"device": "inverter", "model": 103, "point": "WH"}, "float"),
          ("freq", {"device": "inverter", "model": 103, "point": "Hz"}, "float"),
          ("phase-a-v", {"device": "inverter", "model": 103, "point": "PhVphA"}, "float"),
          ("state", {"device": "inverter", "model": 103, "point": "St"}, "string"),
          ("state-code", {"device": "inverter", "model": 103, "point": "St"}, "int"),
          ("heatsink", {"device": "inverter", "model": 103, "point": "TmpSnk"}, "float"),
          ("string2-power", {"device": "inverter", "model": 160, "point": "module[2].DCW"}, "float"),
          ("string2-events", {"device": "inverter", "model": 160, "point": "module[2].DCEvt"}, "string"),
          ("serial", {"device": "inverter", "model": 1, "point": "SN"}, "string"),
          ("rating", {"device": "inverter", "model": 120, "point": "WRtg"}, "float"),
          ("soc", {"device": "battery", "model": 802, "point": "SoC"}, "float"),
          ("battery-power", {"device": "battery", "model": 802, "point": "W"}, "float"),
          ("cell-v-max", {"device": "battery", "model": 802, "point": "CellVMax"}, "float"),
          ("grid-power", {"device": "battery", "model": 203, "point": "W"}, "float"),
          ("import-wh", {"device": "battery", "model": 203, "point": "TotWhImp"}, "float"),
          ("small-power", {"device": "small", "model": 103, "point": "W"}, "float")]


def test_decoder():
    regs = encode_model(103, {"A": 1234, "A_SF": -2, "W": -150, "W_SF": 1, "WH": 4_000_000_000, "WH_SF": 0, "PhVphA": 2311, "V_SF": -1,
                              "Hz": None, "Hz_SF": -2, "St": 4, "Evt1": (1 << 0) | (1 << 7), "TmpCab": -55, "Tmp_SF": -1})
    v = S.decode_model(103, regs)
    assert v["A"].value == 12.34 and v["W"].value == -1500 and v["WH"].value == 4_000_000_000 and v["PhVphA"].value == 231.1
    assert v["Hz"].value is None and v["St"].value == "MPPT" and v["TmpCab"].value == -5.5 and v["TmpCab"].units == "°C"
    assert S.bits_text(v["Evt1"]) == "GROUND_FAULT,OVER_TEMP" and v["AphB"].raw is None              # 0xFFFF: not implemented
    assert v["W"].value is not None and S.decode_model(103, encode_model(103, {"W": 100}))["W"].value is None   # W_SF not implemented
    # a repeating group sized by a count point, nested groups (model 705: curves of points)
    m160 = S.decode_model(160, encode_model(160, {"N": 3, "DCW_SF": -1, "module[3].DCW": 4321, "module[1].IDStr": "East roof"}, {"module": 3}))
    assert m160["module[3].DCW"].value == 432.1 and m160["module[1].IDStr"].value == "East roof" and "module[4].DCW" not in m160
    assert S.point_def(160, "module[2].DCW")[:2] == ("uint16", "W") and S.point_def(160, "DCW") is None and S.point_def(103, "Nope") is None
    assert S.point_def(103, "TmpCab")[1] == "°C" and "Inverter" in S.model_name(103)
    with pytest.raises(S.SunSpecError):
        S.decode_model(103, regs[:20])
    assert ALLOW["sunspec"] == frozenset({"FC3"})


def test_discovery_values_browse_map_change_and_read_only():
    async def run():
        sim = await SunSpecDevices(period_s=0.2).start()
        try:
            async with Harness(SunSpecConnector(), site=SITE) as h:
                h.config(cfg(sim.port, POINTS))
                await h.wait_for(lambda: len(h.mq.latest()) == len(POINTS), 10, "values")
                await h.wait_for(lambda: all(x["q"] in (192, 4) for x in h.mq.latest().values()), 5, "settled")
                v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
                assert 40_000 < v["ac-power"]["v"] < 49_000 and v["ac-energy"]["v"] > 48_000_000 and v["freq"]["v"] == 50.01
                assert v["phase-a-v"]["v"] == 231.1 and v["state"]["v"] == "MPPT" and v["state-code"]["v"] == 4
                assert v["heatsink"]["q"] == 4 and v["heatsink"]["f"] == ["NOT_IMPLEMENTED"]
                assert v["string2-power"]["v"] > 15_000 and v["serial"]["v"] == "INV-0001" and v["rating"]["v"] == 50_000
                assert 5 < v["soc"]["v"] < 98 and 3.3 < v["cell-v-max"]["v"] < 3.36 and v["import-wh"]["v"] > 1_204_000
                assert v["small-power"]["v"] == v["ac-power"]["v"] or abs(v["small-power"]["v"] - v["ac-power"]["v"]) < 2000   # map at 0
                assert {fc for _, fc, _, _ in sim.log} == {3}                                                           # read-only
                top = (await h.admin("browse", {"path": "inverter"}))["result"]["items"]
                assert [i["info"]["model"] for i in top] == [1, 103, 120, 160]
                pts = {i["address"]["point"]: i for i in (await h.admin("browse", {"path": "inverter/160.1"}))["result"]["items"]}
                assert pts["module[2].DCW"]["info"]["unit"] == "W" and pts["module[1].IDStr"]["info"]["sample"] == "String 1"
                ctl = {i["address"]["point"]: i for i in (await h.admin("browse", {"path": "battery/802.1"}))["result"]["items"]}
                assert ctl["SetOp"]["info"].get("access") == "read-write (read only here)"
                res = {d["id"]: d for d in (await h.admin("test_connection", {"config": cfg(sim.port, POINTS)}))["result"]["devices"]}
                assert res["inverter"]["ok"] and res["inverter"]["info"]["serial"] == "INV-0001" and res["small"]["info"]["base_address"] == 0
                got = (await h.admin("read_now", {"addresses": [{"address": {"device": "battery", "model": 802, "point": "ChaSt"}, "data_type": "string"}]}))["result"]["values"]
                assert got[0]["v"] in ("CHARGING", "DISCHARGING", "HOLDING") and got[0]["q"] == 192
                # a missing model is a configuration error for its points only
                h.config({**cfg(sim.port, POINTS + [("missing", {"device": "small", "model": 802, "point": "SoC"}, "float")]), "revision": 2})
                await h.wait_for(lambda: f"{SITE}.pv.missing" in h.mq.latest(), 5, "missing model")
                assert h.mq.latest()[f"{SITE}.pv.missing"]["f"] == ["MODEL_NOT_FOUND"]
                # 'firmware update': the inverter's map changes (no model 120 any more); the connector discovers it again
                sim._write = _without_120(sim)
                await h.wait_for(lambda: any(e["type"] == "sunspec.map_changed" for e in h.mq.msgs("event")), 5, "map change")
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.pv.rating"].get("f") == ["MODEL_NOT_FOUND"], 5, "rediscovered")
                assert h.mq.latest()[f"{SITE}.pv.string2-power"]["q"] == 192
                # an offline unit is unreachable on its own
                sim.offline.add(3)
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.pv.small-power"]["q"] == 24, 8, "unit 3 offline")
                assert h.mq.latest()[f"{SITE}.pv.ac-power"]["q"] == 192
                errs = await SunSpecConnector().validate(cfg(sim.port, [("a", {"device": "inverter", "model": 103, "point": "Nope"}, "float"),
                                                                        ("b", {"device": "inverter", "model": 1, "point": "SN"}, "float"),
                                                                        ("c", {"device": "x", "model": 99999, "point": "W"}, "float")]))
                assert any("has no point" in e for e in errs) and any("is text" in e for e in errs) and any("unknown device" in e for e in errs)
                assert {fc for _, fc, _, _ in sim.log} == {3}
                assert h.schema_errors() == []
        finally:
            await sim.stop()
    asyncio.run(run())


def _without_120(sim):
    orig = sim._write

    def write():
        orig()
        u = sim.sim.units[1]["holding_register"]
        regs = [u[a] for a in range(40000, 40000 + 400) if a in u]
        out, a = regs[:2], 2
        while regs[a] != 0xFFFF:
            mid, length = regs[a], regs[a + 1]
            if mid != 120:
                out += regs[a:a + 2 + length]
            a += 2 + length
        out += [0xFFFF, 0]
        for k in list(u):
            if k >= 40000:
                del u[k]
        sim.sim.set_regs(1, "holding_register", 40000, out)
    write()
    return write


@pytest.mark.skipif(not os.environ.get("OPCARE_SUNSPEC_INTEROP") and importlib.util.find_spec("sunspec2") is None,
                    reason="needs pysunspec2 (CI)")
def test_interop_pysunspec2_reads_the_same_values():
    import sunspec2.modbus.client as client

    async def run():
        sim = await SunSpecDevices(period_s=3600).start()          # frozen values
        try:
            def scan(unit):
                d = client.SunSpecModbusClientDeviceTCP(slave_id=unit, ipaddr="127.0.0.1", ipport=sim.port)
                d.scan()
                out = {}
                for mid, ms in d.models.items():
                    if not isinstance(mid, int):
                        continue
                    for inst, m in enumerate(ms, 1):
                        def walk(g, prefix=""):
                            for name, p in g.points.items():
                                out[(mid, inst, prefix + name)] = p.cvalue
                            for gname, gg in g.groups.items():
                                for i, x in enumerate(gg if isinstance(gg, list) else [gg], 1):
                                    walk(x, f"{prefix}{gname}[{i}]." if isinstance(gg, list) else f"{prefix}{gname}.")
                        walk(m)
                d.close()
                return out
            theirs = {}
            for unit in (1, 2):
                theirs.update({(unit,) + k: v for k, v in (await asyncio.to_thread(scan, unit)).items()})
            ours, checked = {}, 0
            for unit in (1, 2):
                u = sim.sim.units[unit]["holding_register"]
                a = 40002
                inst = {}
                while u[a] != 0xFFFF:
                    mid, length = u[a], u[a + 1]
                    inst[mid] = inst.get(mid, 0) + 1
                    for k, v in S.decode_model(mid, [u[x] for x in range(a, a + 2 + length)]).items():
                        ours[(unit, mid, inst[mid], k)] = v
                    a += 2 + length
            for k, mine in ours.items():
                if mine.type in ("pad",) or k not in theirs:
                    continue
                other = theirs[k]
                mv = mine.raw if mine.type.startswith(("enum", "bitfield")) else mine.value
                if mine.type == "string":
                    other = (other or None) and str(other).strip("\x00").strip() or None
                if isinstance(mv, float) or isinstance(other, float):
                    assert (mv is None and other is None) or abs(float(mv) - float(other)) < 1e-6 * max(1, abs(float(other))), (k, mv, other)
                else:
                    assert mv == other, (k, mv, other)
                checked += 1
            assert checked > 250
        finally:
            await sim.stop()
    asyncio.run(run())
