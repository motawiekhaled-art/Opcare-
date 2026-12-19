"""Modbus control connector (spec 12a, step 5.1) against the simulator over real TCP.

Before the control document arrives, every write is refused and nothing reaches the device. With it:
- the breaker coil is switched (FC5) and read back;
- a scaled set-point (0.1 V per count) is written with FC6;
- a float32 and a little-endian int32 are written with FC16 in the right word order.

Refused before anything is sent:
- a value outside the limits;
- a point not in the control document;
- an expired command;
- a repeated command id;
- an input register;
- a bit inside a register;
- a point set to select-before-operate.

Each write and each refusal is an event with the operator and the reason. The read-only connector, against the same
device, still cannot send a write.

Run from the repository root:  python -m pytest connectors/modbus/tests -q
"""
import asyncio
import pathlib
import struct
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/sdk-control", "connectors/modbus", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))
sys.path.insert(0, str(pathlib.Path(__file__).parent))

import pytest  # noqa: E402

from modbus_control import ModbusControlConnector  # noqa: E402
from modbus_control.connector import encode  # noqa: E402
from modbus_connector import ModbusConnector  # noqa: E402
from opcare_connector_sdk import ALLOW, ConnectorError, ReadOnlyGuard  # noqa: E402
from opcare_control import ALLOW_CONTROL, ControlGuard  # noqa: E402
from opcare_control.testing import ControlHarness  # noqa: E402
from test_modbus import config, make_sim  # noqa: E402

CTL = [{"tag_id": "site-a.m1.breaker", "values": [True, False], "label": "Feeder breaker"},
       {"tag_id": "site-a.m1.voltage", "min": 200, "max": 250},
       {"tag_id": "site-a.m1.p-total", "min": 0, "max": 1000},
       {"tag_id": "site-a.m1.energy"},
       {"tag_id": "site-a.m2.temp"},
       {"tag_id": "site-a.m1.alarm"},
       {"tag_id": "site-a.m1.model", "mode": "sbo"}]


def test_encode_is_the_reverse_of_decode():
    from modbus_connector.decode import decode
    for a, v in (({"table": "holding_register", "encoding": "float32"}, 412.5),
                 ({"table": "holding_register", "encoding": "int32", "word_order": "little"}, -123456),
                 ({"table": "holding_register", "encoding": "uint32", "word_order": "little", "byte_order": "little"}, 70000),
                 ({"table": "holding_register", "encoding": "string", "length": 2}, "AB")):
        assert decode(a, encode(a, v)) == v
    with pytest.raises(ConnectorError):
        encode({"encoding": "uint16"}, 70000)


def test_guard_allows_writes_only_in_the_control_image():
    g = ControlGuard.for_protocol("modbus")
    for fc in ("FC1", "FC3", "FC5", "FC6", "FC15", "FC16"):
        g.check(fc)
    for fc in ("FC8", "FC22", "FC23", "FC43"):                  # diagnostics, mask write, read/write, device id: still blocked
        with pytest.raises(ConnectorError):
            g.check(fc)
    assert ALLOW_CONTROL["modbus"] == {"FC5", "FC6", "FC15", "FC16"}


def test_writes_readback_refusals_and_events():
    async def run():
        sim = make_sim()
        sim.accept_writes = True
        port = await sim.start()
        cfg = config(port)
        async with ControlHarness(ModbusControlConnector(), site="site-a", source_id="modbus-test") as h:
            h.config(cfg)
            await h.wait_for(lambda: "site-a.m1.breaker" in h.mq.latest(), what="first values")
            r = await h.write("site-a.m1.breaker", True)
            assert not r["ok"] and r["error"]["code"] == "OP_FORBIDDEN" and sim.writes == []          # no control document yet
            h.control(CTL)
            await asyncio.sleep(0.1)
            r = await h.write("site-a.m1.breaker", True, reason="Close feeder 3 after maintenance")
            assert r["ok"], r
            assert r["result"]["readback"] is True and r["result"]["steps"] == ["FC5", "FC1"] and sim.unit(1)["coil"][0] == 1
            r = await h.write("site-a.m1.voltage", 231.4)
            assert r["ok"] and sim.unit(1)["holding_register"][2] == 2314 and abs(r["result"]["readback"] - 231.4) < 1e-6
            r = await h.write("site-a.m1.p-total", 512.25)
            assert r["ok"] and r["result"]["steps"][0] == "FC16" and r["result"]["readback"] == 512.25
            r = await h.write("site-a.m1.energy", -7)
            regs = [sim.unit(1)["holding_register"][10], sim.unit(1)["holding_register"][11]]
            assert r["ok"] and struct.unpack(">i", struct.pack(">HH", regs[1], regs[0]))[0] == -7 and r["result"]["readback"] == -7
            n = len(sim.writes)
            refused = [("site-a.m1.voltage", 300, "OP_FORBIDDEN"), ("site-a.m1.gap-a", 5, "POINT_NOT_FOUND"),
                       ("site-a.m2.temp", 20.0, "OP_FORBIDDEN"), ("site-a.m1.alarm", True, "OP_UNSUPPORTED"),
                       ("site-a.m1.model", "XY", "OP_UNSUPPORTED"), ("site-a.m1.breaker", 1, "TYPE_MISMATCH")]
            for tag, v, code in refused:
                r = await h.write(tag, v)
                assert not r["ok"] and r["error"]["code"] == code, (tag, r)
            assert not (await h.write("site-a.m1.voltage", 230, expires_s=-5))["ok"]
            cid = "11111111-2222-4333-8444-555555555555"
            assert (await h.write("site-a.m1.voltage", 230, command_id=cid))["ok"]
            r = await h.write("site-a.m1.voltage", 240, command_id=cid)
            assert not r["ok"] and "already" in r["error"]["message"]
            assert len(sim.writes) == n + 1                                         # only the one good write reached the device
            ev = h.events()
            ok = [e for e in ev if e["type"] == "control.executed"]
            assert len(ok) == 5 and ok[0]["attrs"]["reason"] == "Close feeder 3 after maintenance" and ok[0]["attrs"]["requested_by"] == "test"
            assert sum(e["type"] == "control.refused" for e in ev) >= 9
            # control switched off: refused again
            h.control(CTL, enabled=False, revision=2)
            await asyncio.sleep(0.1)
            assert (await h.write("site-a.m1.breaker", False))["error"]["code"] == "OP_FORBIDDEN"
            d = await h.admin("get_diagnostics")
            assert d["result"]["control"]["executed"] == 5 and not d["result"]["control"]["enabled"]
            assert h.schema_errors() == []
        # the read-only connector on the same device: its runtime has no write op and its guard blocks FC5
        from opcare_connector_sdk.testing import Harness
        async with Harness(ModbusConnector(), site="site-a", source_id="modbus-test") as h2:
            h2.config(cfg)
            r = await h2.admin("write", {"tag_id": "site-a.m1.breaker", "value": False})
            assert not r["ok"] and r["error"]["code"] == "OP_UNSUPPORTED"
        with pytest.raises(ConnectorError):
            ModbusConnector()._make_link(cfg["connection"], ReadOnlyGuard("modbus", ALLOW["modbus"])).guard.check("FC5")
        assert len(sim.writes) == n + 1
        await sim.stop()
    asyncio.run(run())
