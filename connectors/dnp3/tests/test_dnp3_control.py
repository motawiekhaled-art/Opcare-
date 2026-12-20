"""DNP3 control connector (spec 12a, step 5.1) against the outstation simulator over real TCP.

- A latching relay output (CROB) is switched on with select-before-operate. The outstation echoes SUCCESS to the
  select and the operate, sees the operate with the next sequence number, and the output status reads back on.
- The breaker is closed with a trip/close pulse to its own control index.
- An analog output set-point (float, g41v3) is set with a direct operate and read back.
- The outstation answers LOCAL for a switch in local: control.failed, nothing changed.
- A direct operate on a point the outstation only takes with select-before-operate is refused (NO_SELECT).
- A pulse output takes only true.
- The outstation receives nothing outside the read allow-list and SELECT, OPERATE and DIRECT_OPERATE. No time set,
  no freeze and no restart ever leave the connector.

Run from the repository root:  python -m pytest connectors/dnp3/tests -q
"""
import asyncio
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/sdk-control", "connectors/dnp3", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))
sys.path.insert(0, str(pathlib.Path(__file__).parent))

import pytest  # noqa: E402

from dnp3_control import Dnp3ControlConnector  # noqa: E402
from dnp3_control import objects as O  # noqa: E402
from opcare_connector_sdk import ConnectorError  # noqa: E402
from opcare_control import ControlGuard  # noqa: E402
from opcare_control.testing import ControlHarness  # noqa: E402
from test_dnp3 import SITE, cfg, substation as outstation  # noqa: E402

POINTS = [
    {"tag_id": "ss-giza.f1.va", "address": {"group": "analog_input", "index": 0}, "data_type": "float", "unit": "V"},
    {"tag_id": "ss-giza.f1.cb", "address": {"group": "double_bit_binary_input", "index": 0}, "data_type": "enum"},
    {"tag_id": "ss-giza.f1.pump", "address": {"group": "binary_output_status", "index": 0}, "data_type": "bool"},
    {"tag_id": "ss-giza.f1.sp", "address": {"group": "analog_output_status", "index": 0}, "data_type": "float"},
    {"tag_id": "ss-giza.f1.fan", "address": {"group": "binary_output_status", "index": 1}, "data_type": "bool"},
    {"tag_id": "ss-giza.f1.horn", "address": {"group": "binary_output_status", "index": 2}, "data_type": "bool"},
]


def test_objects_and_guard():
    assert O.crob(O.LATCH_ON) == bytes([3, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0])
    req = O.request(O.FC_SELECT, 5, 12, 1, 7, O.crob(O.LATCH_OFF))
    assert req[:5] == bytes([0xC5, 3, 12, 1, 0x28]) and req[7:9] == b"\x07\x00"
    with pytest.raises(ValueError):
        O.analog(2, 40000)
    g = ControlGuard.for_protocol("dnp3")
    for ok in ("FC1", "FC3", "FC4", "FC5", "FC2_CLEAR_RESTART"):
        g.check(ok)
    for blocked in ("FC2", "FC6", "FC7", "FC8", "FC13", "FC14", "FC24"):   # write, direct-no-ack, freeze, restarts, delay
        with pytest.raises(ConnectorError):
            g.check(blocked)


def test_crob_sbo_trip_close_analog_and_refusals():
    async def run():
        os_ = outstation()
        os_.add("binary_output_status", 1, False)
        os_.add("binary_output_status", 2, False)
        os_.control_points = {(12, 0): {"kind": "binary_output_status", "index": 0, "sbo": True},
                              (12, 5): {"kind": "double_bit_binary_input", "index": 0},
                              (41, 0): {"kind": "analog_output_status", "index": 0},
                              (12, 1): {"kind": "binary_output_status", "index": 1, "status": 7},
                              (12, 2): {"kind": "binary_output_status", "index": 2, "sbo": True}}
        await os_.start()
        async with ControlHarness(Dnp3ControlConnector(), site=SITE) as h:
            h.config(cfg(os_.port, points=POINTS))
            await h.wait_for(lambda: h.rt.state == "running", what="running")
            await h.wait_for(lambda: "ss-giza.f1.pump" in h.mq.latest(), what="values")
            h.control([{"tag_id": "ss-giza.f1.pump", "mode": "sbo"},
                       {"tag_id": "ss-giza.f1.cb", "command": {"group": 12, "index": 5, "trip_close": True}, "pulse_ms": 500},
                       {"tag_id": "ss-giza.f1.sp", "min": 0, "max": 100},
                       {"tag_id": "ss-giza.f1.fan"},
                       {"tag_id": "ss-giza.f1.horn", "pulse_ms": 2000}])
            await asyncio.sleep(0.1)
            r = await h.write("ss-giza.f1.pump", True, reason="Start booster pump B for the night fill")
            assert r["ok"], r["error"]
            assert [s.split(":")[0] for s in r["result"]["steps"]] == ["SELECT g12v1 #0", "OPERATE g12v1 #0", "READ"]
            assert r["result"]["readback"] is True and os_.db["binary_output_status"][0].value is True
            assert [c["fc"] for c in os_.controls] == ["SELECT", "OPERATE"] and all(c["status"] == 0 for c in os_.controls)
            r = await h.write("ss-giza.f1.cb", 1)                    # double point state 1 = off: trip
            assert not r["ok"] and r["error"]["code"] == "TYPE_MISMATCH"
            r = await h.write("ss-giza.f1.cb", True)
            assert r["ok"] and os_.controls[-1]["code"] == O.CLOSE | O.PULSE_ON
            r = await h.write("ss-giza.f1.sp", 62.5)
            assert r["ok"] and r["result"]["steps"][0].startswith("DIRECT_OPERATE g41v3") and r["result"]["readback"] == pytest.approx(62.5)
            r = await h.write("ss-giza.f1.fan", True)
            assert not r["ok"] and "LOCAL" in r["error"]["message"] and os_.db["binary_output_status"][1].value is False
            r = await h.write("ss-giza.f1.horn", True)
            assert not r["ok"] and "NO_SELECT" in r["error"]["message"]
            r = await h.write("ss-giza.f1.horn", False)
            assert not r["ok"] and r["error"]["code"] == "OP_FORBIDDEN"
            ev = h.events()
            assert sum(e["type"] == "control.executed" for e in ev) == 3 and sum(e["type"] == "control.failed" for e in ev) == 2
            assert h.schema_errors() == []
        assert set(os_.requests) <= {"READ", "CONFIRM", "WRITE", "ENABLE_UNSOLICITED", "DISABLE_UNSOLICITED", "SELECT", "OPERATE", "DIRECT_OPERATE"}
        await os_.stop()
    asyncio.run(run())
