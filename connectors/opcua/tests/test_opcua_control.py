"""OPC UA control connector (spec 12a, step 5.1) against the simulator server over real TCP.

- A UInt16 speed set-point is written with its own type and read back.
- A Boolean is written and a String is written.
- A method (reset the pump's trip counter, with an argument) is called and its output returned.
- The server refuses a variable it does not let anyone write (Bad_NotWritable): control.failed.
- A value outside the UInt16 range is refused before anything is sent.
- The server only ever receives read services, Write and Call.
- The read-only image's encoder still has no Write or Call: importing it alone, Write cannot be encoded.

Run from the repository root:  python -m pytest connectors/opcua/tests -q
"""
import asyncio
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/sdk-control", "connectors/opcua", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))
sys.path.insert(0, str(pathlib.Path(__file__).parent))

import pytest  # noqa: E402

from opcua_control import OpcUaControlConnector  # noqa: E402
from opcare_connector_sdk import ALLOW  # noqa: E402
from opcare_control.testing import ControlHarness  # noqa: E402
from opcua_connector.uabin import NodeId  # noqa: E402
from test_opcua import NS, SITE, cfg, plant_server  # noqa: E402


def test_read_only_encoder_has_no_write_or_call():
    code = ("import sys; sys.path[:0]=['connectors/sdk-python','connectors/opcua']\n"
            "from opcua_connector import uabin as U\n"
            "assert 'WriteRequest' not in U.STRUCTS and 'CallRequest' not in U.STRUCTS\n"
            "try:\n    U.encode_message('WriteRequest', {})\nexcept U.UaError:\n    print('refused')\n")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "refused", out.stderr


def test_write_call_refusals():
    async def run():
        srv = plant_server()
        srv.writable = {NodeId("Pump1.Speed", 1), NodeId("Boiler1.Running", 1), NodeId("Pump1.Mode", 1)}
        reset = srv.add_variable("Pump1.TripCount", 3, folder="Plant/Pump1", name="TripCount")

        def reset_trips(args):
            if not args or args[0] not in ("operator", "engineer"):
                raise ValueError
            srv.set(reset, 0)
            return [0, True]
        srv.methods = {(NodeId("Pump1", 1), NodeId("Pump1.ResetTrips", 1)): reset_trips}
        await srv.start()
        points = [
            {"tag_id": "site-a.boiler1.temp", "address": {"node_id": f"nsu={NS};s=Boiler1.Temperature"}, "data_type": "float"},
            {"tag_id": "site-a.boiler1.running", "address": {"node_id": f"nsu={NS};s=Boiler1.Running"}, "data_type": "bool"},
            {"tag_id": "site-a.pump1.speed", "address": {"node_id": "ns=1;s=Pump1.Speed"}, "data_type": "int"},
            {"tag_id": "site-a.pump1.mode", "address": {"node_id": f"nsu={NS};s=Pump1.Mode"}, "data_type": "string"},
            {"tag_id": "site-a.pump1.trips", "address": {"node_id": "ns=1;s=Pump1.TripCount"}, "data_type": "int"},
        ]
        async with ControlHarness(OpcUaControlConnector(), site=SITE) as h:
            h.config(cfg(srv.url, points=points))
            await h.wait_for(lambda: h.rt.state == "running", what="running")
            await h.wait_for(lambda: "site-a.pump1.speed" in h.mq.latest(), what="values")
            h.control([{"tag_id": "site-a.pump1.speed", "min": 0, "max": 3000},
                       {"tag_id": "site-a.boiler1.running"},
                       {"tag_id": "site-a.pump1.mode", "values": ["AUTO", "MANUAL"]},
                       {"tag_id": "site-a.boiler1.temp"},
                       {"tag_id": "site-a.pump1.trips", "call": {"object_node": "ns=1;s=Pump1", "method_node": "ns=1;s=Pump1.ResetTrips"}}])
            await asyncio.sleep(0.1)
            r = await h.write("site-a.pump1.speed", 1200, reason="Reduce pump speed for low night demand")
            assert r["ok"], r.get("error")
            assert r["result"]["readback"] == 1200 and srv.writes[-1] == (NodeId("Pump1.Speed", 1), 1200)
            assert srv.nodes[NodeId("Pump1.Speed", 1)].value.type == 5                     # still a UInt16
            assert (await h.write("site-a.boiler1.running", False))["ok"] and srv.nodes[NodeId("Boiler1.Running", 1)].value.value is False
            assert (await h.write("site-a.pump1.mode", "MANUAL"))["ok"]
            r = await h.write("site-a.pump1.trips", ["engineer"])
            assert r["ok"] and r["result"]["readback"] == [0, True] and srv.nodes[reset].value.value == 0
            r = await h.write("site-a.pump1.trips", ["visitor"])
            assert not r["ok"] and "Bad_InvalidArgument" in r["error"]["message"]
            r = await h.write("site-a.boiler1.temp", 90.0)
            assert not r["ok"] and "Bad_NotWritable" in r["error"]["message"]
            n = len(srv.writes)
            r = await h.write("site-a.pump1.speed", 2900.5)
            assert not r["ok"] and r["error"]["code"] == "TYPE_MISMATCH" and len(srv.writes) == n
            ev = h.events()
            assert sum(e["type"] == "control.executed" for e in ev) == 4 and sum(e["type"] == "control.failed" for e in ev) == 2
            assert h.schema_errors() == []
        assert set(srv.requests) <= set(ALLOW["opcua"]) | {"Write", "Call"}, set(srv.requests)
        await srv.stop()
    asyncio.run(run())
