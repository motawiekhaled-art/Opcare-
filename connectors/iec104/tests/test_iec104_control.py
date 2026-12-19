"""IEC 104 control connector (spec 12a, step 5.1) against the station simulator over real TCP.

- The circuit breaker is opened with a double command, select-before-operate, to its own command IOA. The station
  answers each step, the breaker's position comes back spontaneously and by the read command, and the station has
  received select then execute.
- The trip relay is reset with a direct single command.
- A scaled set-point (0.1 per count) and a floating set-point to a separate command IOA.
- A station that requires a select refuses a direct execute: control.failed, and the value is unchanged.
- A command IOA the station does not know is refused by the station.
- The station receives nothing outside the read allow-list and the five command types. Clock synchronisation and
  every other command never leave the connector.

Run from the repository root:  python -m pytest connectors/iec104/tests -q
"""
import asyncio
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/sdk-control", "connectors/iec104", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))
sys.path.insert(0, str(pathlib.Path(__file__).parent))

import pytest  # noqa: E402

from iec104_control import Iec104ControlConnector  # noqa: E402
from iec104_control import commands as C  # noqa: E402
from opcare_connector_sdk import ALLOW, ConnectorError  # noqa: E402
from opcare_control import ControlGuard  # noqa: E402
from opcare_control.testing import ControlHarness  # noqa: E402
from test_iec104 import SITE, cfg, substation  # noqa: E402


def test_command_asdus_round_trip():
    for tid, v, sel in ((45, True, False), (46, False, True), (48, 0.5, False), (49, -1200, True), (50, 231.25, False)):
        d = C.parse(C.build(tid, 1, 6001, v, sel))
        assert (d["type"], d["ca"], d["ioa"], d["select"]) == (tid, 1, 6001, sel) and d["value"] == pytest.approx(v)
    with pytest.raises(ValueError):
        C.build(48, 1, 1, 1.5, False)
    g = ControlGuard.for_protocol("iec104")
    g.check("C_DC_NA_1:SELECT")
    for blocked in ("C_CS_NA_1", "C_RP_NA_1", "C_BO_NA_1:DIRECT", "C_CI_NA_1:FREEZE", "F_FR_NA_1"):
        with pytest.raises(ConnectorError):
            g.check(blocked)


def test_commands_sbo_direct_setpoints_and_refusals():
    async def run():
        st = substation()
        st.command_points = {(1, 2501): {"ioa": 2001, "sbo": True}, (1, 2101): {"ioa": 2101}, (1, 1010): {"ioa": 1010},
                             (1, 6001): {"ioa": 1001}, (1, 2201): {"ioa": 2201, "sbo": True}}
        await st.start()
        async with ControlHarness(Iec104ControlConnector(), site=SITE) as h:
            h.config(cfg(st.port))
            await h.wait_for(lambda: h.rt.state == "running", what="running")
            await h.wait_for(lambda: len(h.mq.latest()) == 11, what="values")
            h.control([{"tag_id": "ss-cairo.t1.cb", "mode": "sbo", "command": {"ioa": 2501, "type": "C_DC_NA_1"}},
                       {"tag_id": "ss-cairo.t1.trip", "values": [False]},
                       {"tag_id": "ss-cairo.t1.load", "min": 0, "max": 100},
                       {"tag_id": "ss-cairo.t1.kv-a", "min": 120, "max": 145, "command": {"ioa": 6001}},
                       {"tag_id": "ss-cairo.t1.tap", "command": {"ioa": 2201, "type": "C_SE_NB_1"}},
                       {"tag_id": "ss-cairo.t1.norm", "command": {"ioa": 7777}}])
            await asyncio.sleep(0.1)
            r = await h.write("ss-cairo.t1.cb", False, reason="Open CB for line maintenance, permit 114")
            assert r["ok"], r
            assert [s.split(" ")[0] for s in r["result"]["steps"]] == ["C_DC_NA_1:SELECT", "C_DC_NA_1:EXECUTE", "C_RD_NA_1"]
            assert r["result"]["readback"] == 1 and st.get(1, 2001) == 1                  # double point 1 = off
            assert [(c["type"], c["select"]) for c in st.commands] == [("C_DC_NA_1", True), ("C_DC_NA_1", False)]
            await h.wait_for(lambda: h.mq.latest()["ss-cairo.t1.cb"]["v"] == 1, what="the breaker's position, spontaneously")
            st.set(1, 2101, True)
            await asyncio.sleep(0.1)
            r = await h.write("ss-cairo.t1.trip", False)
            assert r["ok"] and r["result"]["steps"][0].startswith("C_SC_NA_1:DIRECT") and st.get(1, 2101) is False
            r = await h.write("ss-cairo.t1.load", 47.5)
            assert r["ok"] and st.get(1, 1010) == 475 and r["result"]["readback"] == pytest.approx(47.5)
            r = await h.write("ss-cairo.t1.kv-a", 133.0)
            assert r["ok"] and st.get(1, 1001) == pytest.approx(133.0) and st.commands[-1]["ioa"] == 6001
            # the station requires a select for the tap changer; the control document says direct: refused by the station
            r = await h.write("ss-cairo.t1.tap", 10)
            assert not r["ok"] and r["error"]["code"] == "PROTOCOL_ERROR" and st.get(1, 2201) == 9
            r = await h.write("ss-cairo.t1.norm", 0.5)
            assert not r["ok"] and "unknown object address" in r["error"]["message"]
            r = await h.write("ss-cairo.t1.kv-a", 150.0)
            assert not r["ok"] and r["error"]["code"] == "OP_FORBIDDEN"
            ev = h.events()
            assert sum(e["type"] == "control.executed" for e in ev) == 4 and sum(e["type"] == "control.failed" for e in ev) == 2
            assert h.schema_errors() == []
        allowed = set(ALLOW["iec104"]) | {f"{n}:{m}" for n in C.NAMES.values() for m in ("SELECT", "EXEC")}
        assert set(st.requests) <= allowed, set(st.requests) - allowed
        await st.stop()
    asyncio.run(run())
