"""Control from the platform (step 5.1, connector spec 12a) end to end.

The stack: a Modbus meter simulator that accepts writes, the edge agent with the read-only and the control Modbus
connectors, the platform and its HTTP API.

- The source runs read-only until an administrator saves and enables its control document. The edge agent then
  restarts it with the control connector, and the document reaches the connector, retained.
- An administrator writes the breaker coil, with a reason. The write reaches the device and is read back, and the
  audit log keeps who, what, why and the result.
- Refused by the platform: an engineer or a viewer; no reason; a point not in the document.
- Refused by the connector: a value outside the limits. The audit log records the refusal.
- Control disabled: the source goes back to the read-only connector, and writes are refused.
- Sources of a read-only type cannot have a control document. Deleting a source leaves no control document behind.

Run from the repository root:  python -m pytest platform/tests/test_control.py -q
"""
import asyncio
import json
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "connectors/sdk-control", "connectors/modbus", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import uvicorn  # noqa: E402

from daq_platform.api import create_app  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from edge_agent import LocalAgent  # noqa: E402
from modbus_connector import ModbusConnector  # noqa: E402
from modbus_control import ModbusControlConnector  # noqa: E402
from modbus_sim import ModbusSimulator  # noqa: E402
from opcare_control import ControlRuntime  # noqa: E402
from test_config_screens import TOKENS, VALIDATOR, free_port, http  # noqa: E402


def meter_cfg(port: int) -> dict:
    return {"site": "plant-a", "source_id": "mcc1", "name": "MCC 1 feeder relay", "type": "modbus", "enabled": True,
            "connection": {"transport": "tcp", "host": "127.0.0.1", "port": port, "devices": [{"id": "relay", "unit_id": 1}]},
            "acquisition": {"default_scan_ms": 300, "batch_max_ms": 100, "request_timeout_ms": 500},
            "points": [{"tag_id": "plant-a.mcc1.breaker", "data_type": "bool", "address": {"device": "relay", "table": "coil", "address": 0, "encoding": "bool"}},
                       {"tag_id": "plant-a.mcc1.setpoint", "data_type": "float", "scaling": {"gain": 0.1, "offset": 0},
                        "address": {"device": "relay", "table": "holding_register", "address": 10, "encoding": "uint16"}},
                       {"tag_id": "plant-a.mcc1.current", "data_type": "float",
                        "address": {"device": "relay", "table": "input_register", "address": 0, "encoding": "uint16"}}]}


def test_control_document_admin_write_audit_and_back_to_read_only():
    async def run():
        sim = ModbusSimulator(strict=True, accept_writes=True)
        sim.set_bit(1, "coil", 0, False)
        sim.set_regs(1, "holding_register", 10, [500])
        sim.set_regs(1, "input_register", 0, [42])
        await sim.start()
        bus, store = InMemoryBus(), Store("sqlite://:memory:")
        platform = Platform(store, bus, VALIDATOR, available_types={"modbus", "snmp"}, secrets_dir=pathlib.Path(tempfile.mkdtemp()))
        await platform.start()
        agent = LocalAgent(bus, {"modbus": ModbusConnector}, VALIDATOR, secrets_dir=platform.secrets_dir,
                           controls={"modbus": ModbusControlConnector})
        await agent.start()
        port = free_port()
        server = uvicorn.Server(uvicorn.Config(create_app(platform, TOKENS), host="127.0.0.1", port=port, log_level="error"))
        srv = asyncio.create_task(server.serve())
        while not server.started:
            await asyncio.sleep(0.05)
        base = f"http://127.0.0.1:{port}"
        call = lambda *a, **k: asyncio.to_thread(http, *a, **k)            # noqa: E731

        async def until(pred, what, t=10):
            for _ in range(int(t / 0.1)):
                if pred():
                    return
                await asyncio.sleep(0.1)
            raise AssertionError(what)
        try:
            st, _ = await call("POST", f"{base}/api/sources", "t-eng", meter_cfg(sim.port))
            assert st in (200, 201)
            await until(lambda: ("plant-a", "mcc1") in agent.running, "source running")
            assert type(agent.running[("plant-a", "mcc1")][0]) is not ControlRuntime
            st, d = await call("GET", f"{base}/api/sources/mcc1/control", "t-eng")
            assert st == 200 and d["enabled"] is False and d["revision"] == 0
            doc = {"enabled": True, "points": [{"tag_id": "plant-a.mcc1.breaker", "label": "Feeder breaker"},
                                               {"tag_id": "plant-a.mcc1.setpoint", "min": 40, "max": 60}]}
            assert (await call("PUT", f"{base}/api/sources/mcc1/control", "t-eng", doc))[0] == 403
            assert (await call("PUT", f"{base}/api/sources/mcc1/control", "t-admin",
                               {"enabled": True, "points": [{"tag_id": "plant-a.other"}]}))[0] == 422
            st, saved = await call("PUT", f"{base}/api/sources/mcc1/control", "t-admin", doc)
            assert st == 200 and saved["revision"] == 1
            await until(lambda: type(agent.running.get(("plant-a", "mcc1"), (None,))[0]) is ControlRuntime, "control connector")
            rt = agent.running[("plant-a", "mcc1")][0]
            await until(lambda: rt.control is not None and rt.table is not None and rt.state == "running", "control document at the connector")
            # writes need a control grant (step 5.2), administrators included
            body0 = {"tag_id": "plant-a.mcc1.breaker", "value": True, "reason": "Close feeder after cable repair, permit 2291"}
            st, e = await call("POST", f"{base}/api/sources/mcc1/write", "t-admin", body0)
            assert st == 403 and e["error"]["code"] == "NO_CONTROL_GRANT"
            assert (await call("PUT", f"{base}/api/control-grants/khaled", "t-admin", {"command": True, "scope": {"sources": ["mcc1"]}}))[0] == 200
            body = {"tag_id": "plant-a.mcc1.breaker", "value": True, "reason": "Close feeder after cable repair, permit 2291"}
            assert (await call("POST", f"{base}/api/sources/mcc1/write", "t-eng", body))[0] == 403
            assert (await call("POST", f"{base}/api/sources/mcc1/write", "t-admin", {**body, "reason": ""}))[0] == 400
            st, e = await call("POST", f"{base}/api/sources/mcc1/write", "t-admin", {**body, "tag_id": "plant-a.mcc1.current"})
            assert st == 409 and e["error"]["code"] == "NOT_WRITABLE"
            st, r = await call("POST", f"{base}/api/sources/mcc1/write", "t-admin", body)
            assert st == 200 and r["readback"] is True and sim.unit(1)["coil"][0] == 1, r
            st, r = await call("POST", f"{base}/api/sources/mcc1/write", "t-admin",
                               {"tag_id": "plant-a.mcc1.setpoint", "value": 52.5, "reason": "Raise the set-point for the summer load"})
            assert st == 200 and sim.unit(1)["holding_register"][10] == 525
            st, e = await call("POST", f"{base}/api/sources/mcc1/write", "t-admin",
                               {"tag_id": "plant-a.mcc1.setpoint", "value": 75, "reason": "Too high on purpose"})
            assert st == 409 and e["error"]["code"] == "OP_FORBIDDEN" and sim.unit(1)["holding_register"][10] == 525
            st, audit = await call("GET", f"{base}/api/audit", "t-admin")
            rows = [a for a in (audit if isinstance(audit, list) else audit.get("entries", audit.get("rows", []))) if a.get("action", "").startswith("command.")]
            acts = [a["action"] for a in rows]
            assert acts.count("command.executed") == 2 and acts.count("command.refused") == 2 and "command.denied" in acts, acts
            assert any(a["action"] == "command.requested" and "permit 2291" in a["detail"] and a["user"] == "khaled" for a in rows)
            assert any(a["action"] == "command.refused" and "OP_FORBIDDEN" in a["detail"] for a in rows)
            # control disabled: back to the read-only connector
            st, _ = await call("PUT", f"{base}/api/sources/mcc1/control", "t-admin", {**doc, "enabled": False})
            await until(lambda: type(agent.running.get(("plant-a", "mcc1"), (None,))[0]) is not ControlRuntime
                        and ("plant-a", "mcc1") in agent.running, "read-only connector again")
            st, e = await call("POST", f"{base}/api/sources/mcc1/write", "t-admin", body)
            assert st == 409 and e["error"]["code"] == "NOT_WRITABLE"
            # a read-only type
            snmp = {"site": "plant-a", "source_id": "ups1", "name": "UPS", "type": "snmp", "enabled": True,
                    "connection": {"version": "2c", "community_ref": "ups-community", "devices": [{"id": "ups", "host": "127.0.0.1"}]},
                    "points": [{"tag_id": "plant-a.ups1.load", "data_type": "float", "address": {"device": "ups", "oid": "1.3.6.1.2.1.33.1.4.4.1.5.1"}}]}
            (platform.secrets_dir / "ups-community").write_text("public")
            assert (await call("POST", f"{base}/api/sources", "t-eng", snmp))[0] in (200, 201)
            st, e = await call("PUT", f"{base}/api/sources/ups1/control", "t-admin", {"enabled": True, "points": []})
            assert st == 422 and e["error"]["code"] == "NOT_CONTROLLABLE"
            # deleted: the retained control document goes too
            seen = []
            bus.subscribe("opcare/v1/plant-a/control/mcc1", lambda t, p: seen.append(p))
            assert (await call("DELETE", f"{base}/api/sources/mcc1", "t-admin"))[0] in (200, 204)
            await until(lambda: b"" in seen, "control document removed")
        finally:
            server.should_exit = True
            await asyncio.gather(srv, return_exceptions=True)
            await agent.stop()
            await platform.stop()
            await sim.stop()
            store.close()
    asyncio.run(run())
