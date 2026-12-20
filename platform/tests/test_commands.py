"""The command service (step 5.2): grants, interlocks, the reason, four-eyes approval and the record.

A feeder relay on a Modbus simulator:
- the breaker coil: critical, interlocked on the earth switch (open) and on no active alarm on the breaker;
- a set-point register: routine, interlocked on the tank level (at least 10 %);
- the earth switch and the tank level as inputs.
The people: op.sara (operator), eng.ahmed (engineer), khaled (admin), control-room (viewer).

1. Nobody commands without a grant, the admin included.
2. Grants: op.sara may command on feeder F1; khaled may approve on the site; control-room, a viewer, may command
   only the set-point source.
3. The set-point goes straight through and reads back.
4. The breaker waits for approval:
   - op.sara may not approve her own command;
   - eng.ahmed, without a grant, may not approve;
   - khaled approves, and the breaker closes.
5. Interlocks refuse, and say why:
   - the earth switch closed;
   - an active alarm on the breaker;
   - an open lock-out work order on the feeder above it;
   - a value too old;
   - a value missing.
6. Interlocks are checked again at approval: the earth switch closes while the command waits, and it is refused.
7. Rejection needs a reason. A requester cancels their own command. A pending command expires after 10 minutes.
8. The record: every command with its interlocks as found and who approved; the audit log has each step.

Run from the repository root:  python -m pytest platform/tests/test_commands.py -q
"""
import asyncio
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "connectors/sdk-control", "connectors/modbus", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import uvicorn  # noqa: E402

from daq_platform.api import create_app  # noqa: E402
from daq_platform.assets import AssetService  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from edge_agent import LocalAgent  # noqa: E402
from modbus_connector import ModbusConnector  # noqa: E402
from modbus_control import ModbusControlConnector  # noqa: E402
from modbus_sim import ModbusSimulator  # noqa: E402
from opcare_control import ControlRuntime  # noqa: E402
from test_config_screens import TOKENS, VALIDATOR, free_port, http  # noqa: E402

TOK = {**TOKENS, "t-op": {"user": "op.sara", "role": "operator"}}
BRK, SP, ES, LVL, GHOST = "plant-a.f1.breaker", "plant-a.f1.setpoint", "plant-a.f1.earth-switch", "plant-a.f1.tank-level", "plant-a.f1.ghost"


def relay_cfg(port: int) -> dict:
    d = lambda t, a, enc="uint16": {"device": "relay", "table": t, "address": a, "encoding": enc}     # noqa: E731
    return {"site": "plant-a", "source_id": "f1-relay", "name": "Feeder F1 relay", "type": "modbus", "enabled": True,
            "connection": {"transport": "tcp", "host": "127.0.0.1", "port": port, "devices": [{"id": "relay", "unit_id": 1}]},
            "acquisition": {"default_scan_ms": 200, "batch_max_ms": 100, "request_timeout_ms": 500},
            "points": [{"tag_id": BRK, "data_type": "bool", "address": d("coil", 0, "bool")},
                       {"tag_id": SP, "data_type": "float", "scaling": {"gain": 0.1, "offset": 0}, "address": d("holding_register", 10)},
                       {"tag_id": ES, "data_type": "bool", "address": d("discrete_input", 0, "bool")},
                       {"tag_id": LVL, "data_type": "float", "address": d("input_register", 0)},
                       {"tag_id": GHOST, "data_type": "float", "address": d("input_register", 5)}]}


CONTROL = {"enabled": True, "points": [
    {"tag_id": BRK, "label": "F1 breaker", "asset_id": "f1-cb", "critical": True,
     "interlocks": [{"kind": "value", "tag_id": ES, "op": "==", "value": False, "max_age_s": 30, "text": "Earth switch open"},
                    {"kind": "alarm"}]},
    {"tag_id": SP, "label": "F1 pump set-point", "asset_id": "f1-pump", "min": 0, "max": 100,
     "interlocks": [{"kind": "value", "tag_id": LVL, "op": ">=", "value": 10, "text": "Tank above 10 %"}]}]}


async def stack():
    sim = ModbusSimulator(strict=True, accept_writes=True)
    sim.set_bit(1, "coil", 0, False)
    sim.set_regs(1, "holding_register", 10, [400])
    sim.set_bit(1, "discrete_input", 0, False)
    sim.set_regs(1, "input_register", 0, [55, 0, 0, 0, 0, 0])
    await sim.start()
    bus, store = InMemoryBus(), Store("sqlite://:memory:")
    platform = Platform(store, bus, VALIDATOR, available_types={"modbus"}, secrets_dir=pathlib.Path(tempfile.mkdtemp()))
    await platform.start()
    await AssetService(store).import_({"assets": [
        {"asset_id": "plant-a", "kind": "site", "name": "Plant A"},
        {"asset_id": "f1", "kind": "area", "name": "Feeder F1", "name_ar": "المغذي 1", "parent_id": "plant-a"},
        {"asset_id": "f1-cb", "kind": "equipment", "name": "F1 breaker", "name_ar": "قاطع المغذي 1", "parent_id": "f1"},
        {"asset_id": "f1-pump", "kind": "equipment", "name": "F1 pump", "name_ar": "مضخة المغذي 1", "parent_id": "f1"}]}, "t")
    agent = LocalAgent(bus, {"modbus": ModbusConnector}, VALIDATOR, secrets_dir=platform.secrets_dir, controls={"modbus": ModbusControlConnector})
    await agent.start()
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(create_app(platform, TOK), host="127.0.0.1", port=port, log_level="error"))
    srv = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    return sim, store, platform, agent, server, srv, f"http://127.0.0.1:{port}"


def test_grants_interlocks_four_eyes_and_record():
    async def run():
        sim, store, platform, agent, server, srv, base = await stack()
        call = lambda *a, **k: asyncio.to_thread(http, *a, **k)            # noqa: E731
        cmd = lambda tok, tag, v, why="Routine operation per the shift plan": call("POST", f"{base}/api/commands", tok,      # noqa: E731
                                                                               {"source_id": "f1-relay", "tag_id": tag, "value": v, "reason": why})

        async def until(pred, what, t=10):
            for _ in range(int(t / 0.1)):
                if pred():
                    return
                await asyncio.sleep(0.1)
            raise AssertionError(what)
        try:
            assert (await call("POST", f"{base}/api/sources", "t-eng", relay_cfg(sim.port)))[0] in (200, 201)
            assert (await call("PUT", f"{base}/api/sources/f1-relay/control", "t-admin", CONTROL))[0] == 200
            key = ("plant-a", "f1-relay")
            await until(lambda: type(agent.running.get(key, (None,))[0]) is ControlRuntime and agent.running[key][0].state == "running"
                        and agent.running[key][0].control is not None, "control connector")
            await until(lambda: len(store.latest_of([ES, LVL])) == 2, "interlock values")
            # 1. no grant
            for tok in ("t-op", "t-admin"):
                st, e = await cmd(tok, SP, 50)
                assert st == 403 and e["error"]["code"] == "NO_CONTROL_GRANT"
            # 2. grants (admin only)
            assert (await call("PUT", f"{base}/api/control-grants/op.sara", "t-eng", {"command": True, "scope": {"assets": ["f1"]}}))[0] == 403
            assert (await call("PUT", f"{base}/api/control-grants/op.sara", "t-admin", {"command": True, "scope": {}}))[0] == 400
            assert (await call("PUT", f"{base}/api/control-grants/op.sara", "t-admin", {"command": True, "scope": {"assets": ["f1"]}}))[0] == 200
            assert (await call("PUT", f"{base}/api/control-grants/khaled", "t-admin", {"approve": True, "scope": {"sites": ["plant-a"]}}))[0] == 200
            st, pts = await call("GET", f"{base}/api/commands/points", "t-op")
            byt = {p["tag_id"]: p for p in pts["points"]}
            assert byt[BRK]["critical"] and byt[BRK]["can_command"] and not byt[BRK]["can_approve"] and byt[SP]["value"] == 40.0
            # 3. routine set-point: straight through
            st, r = await cmd("t-op", SP, 62.5)
            assert st == 200 and r["state"] == "executed" and r["readback"] == 62.5 and sim.unit(1)["holding_register"][10] == 625
            assert all(i["ok"] for i in r["interlocks"]) and r["interlocks"][0]["found"] == 55
            # 4. critical breaker: four eyes
            st, p1 = await cmd("t-op", BRK, True, "Close F1 after cable test, permit 7781")
            assert st == 202 and p1["state"] == "pending_approval" and not p1["can_approve"] and p1["can_cancel"]
            assert sim.unit(1)["coil"][0] == 0
            cid = p1["command_id"]
            assert (await call("POST", f"{base}/api/commands/{cid}/approve", "t-op", {}))[1]["error"]["code"] == "FOUR_EYES"
            assert (await call("POST", f"{base}/api/commands/{cid}/approve", "t-eng", {}))[1]["error"]["code"] == "NO_APPROVE_GRANT"
            st, pend = await call("GET", f"{base}/api/commands?state=pending", "t-admin")
            assert [c["command_id"] for c in pend["commands"]] == [cid] and pend["commands"][0]["can_approve"]
            st, r = await call("POST", f"{base}/api/commands/{cid}/approve", "t-admin", {"note": "Permit checked on site"})
            assert st == 200 and r["state"] == "executed" and r["readback"] is True and sim.unit(1)["coil"][0] == 1
            assert r["approval"]["by"] == "khaled" and r["requested_by"] == "op.sara"
            # 5. interlocks
            sim.set_bit(1, "discrete_input", 0, True)
            await until(lambda: store.latest_of([ES])[ES][0] is True, "earth switch closed")
            st, e = await cmd("t-op", BRK, False)
            assert st == 409 and e["error"]["code"] == "INTERLOCK" and "Earth switch open: True" in e["error"]["message"]
            sim.set_bit(1, "discrete_input", 0, False)
            await until(lambda: store.latest_of([ES])[ES][0] is False, "earth switch open")
            platform.alarms.alarms["x1"] = {"alarm_id": "x1", "rule_id": "sf6-low", "asset_id": "f1-cb", "active": True, "priority": "high", "name": "SF6 pressure low"}
            st, e = await cmd("t-op", BRK, False)
            assert st == 409 and "SF6 pressure low (high)" in e["error"]["message"]
            del platform.alarms.alarms["x1"]
            wo = await platform.field.create({"title": "Lock-out F1 for cable jointing", "asset_id": "f1", "lockout": True}, "eng.ahmed")
            st, e = await cmd("t-op", SP, 30)
            assert st == 409 and f"#{wo['wo_id']} Lock-out F1" in e["error"]["message"]
            await platform.field.update(wo["wo_id"], {"state": "done", "result": "Jointing done, lock-out removed"}, "eng.ahmed")
            assert (await cmd("t-op", SP, 30))[0] == 200
            sim.set_regs(1, "input_register", 0, [5])
            await until(lambda: store.latest_of([LVL])[LVL][0] == 5, "tank low")
            st, e = await cmd("t-op", SP, 31)
            assert st == 409 and "Tank above 10 %: 5" in e["error"]["message"]
            sim.set_regs(1, "input_register", 0, [55])
            await until(lambda: store.latest_of([LVL])[LVL][0] == 55, "tank back")
            ctl = {**CONTROL, "points": [CONTROL["points"][0], {**CONTROL["points"][1],
                   "interlocks": [{"kind": "value", "tag_id": GHOST, "op": "<", "value": 1}, {"kind": "value", "tag_id": "plant-a.nowhere", "op": "<", "value": 1}]}]}
            assert (await call("PUT", f"{base}/api/sources/f1-relay/control", "t-admin", ctl))[0] == 200
            await asyncio.sleep(0.3)
            old = platform.commands.clock
            platform.commands.clock = lambda: old() + 600_000                    # ten minutes on: the ghost value is stale
            st, e = await cmd("t-op", SP, 31)
            platform.commands.clock = old
            assert st == 409 and "s old, more than 300 s" in e["error"]["message"] and "plant-a.nowhere < 1: no value" in e["error"]["message"]
            assert (await call("PUT", f"{base}/api/sources/f1-relay/control", "t-admin", CONTROL))[0] == 200
            await asyncio.sleep(0.3)
            # 6. interlock again at approval
            st, p2 = await cmd("t-op", BRK, False, "Open F1 for the transformer inspection")
            assert st == 202
            sim.set_bit(1, "discrete_input", 0, True)
            await until(lambda: store.latest_of([ES])[ES][0] is True, "earth switch closed while waiting")
            st, e = await call("POST", f"{base}/api/commands/{p2['command_id']}/approve", "t-admin", {})
            assert st == 409 and e["error"]["code"] == "INTERLOCK" and sim.unit(1)["coil"][0] == 1
            assert platform.commands.commands[p2["command_id"]]["state"] == "refused"
            sim.set_bit(1, "discrete_input", 0, False)
            await until(lambda: store.latest_of([ES])[ES][0] is False, "open again")
            # 7. reject, cancel, expire
            st, p3 = await cmd("t-op", BRK, False)
            assert (await call("POST", f"{base}/api/commands/{p3['command_id']}/reject", "t-admin", {}))[0] == 400
            st, r = await call("POST", f"{base}/api/commands/{p3['command_id']}/reject", "t-admin", {"note": "Not during the peak"})
            assert r["state"] == "rejected" and r["rejection"]["note"] == "Not during the peak"
            st, p4 = await cmd("t-op", BRK, False)
            assert (await call("POST", f"{base}/api/commands/{p4['command_id']}/cancel", "t-admin", {}))[0] == 403
            assert (await call("POST", f"{base}/api/commands/{p4['command_id']}/cancel", "t-op", {}))[1]["state"] == "cancelled"
            st, p5 = await cmd("t-op", BRK, False)
            platform.commands.clock = lambda: old() + 11 * 60_000
            st, lst = await call("GET", f"{base}/api/commands", "t-view")
            platform.commands.clock = old
            assert next(c for c in lst["commands"] if c["command_id"] == p5["command_id"])["state"] == "expired"
            assert (await call("POST", f"{base}/api/commands/{p5['command_id']}/approve", "t-admin", {}))[0] == 409
            assert sim.unit(1)["coil"][0] == 1                              # nothing reached the breaker since the approved close
            # a viewer granted the set-point source
            assert (await call("PUT", f"{base}/api/control-grants/control-room", "t-admin", {"command": True, "scope": {"sources": ["f1-relay"]}}))[0] == 200
            assert (await cmd("t-view", SP, 45))[0] == 200
            # 8. the record
            states = [c["state"] for c in lst["commands"]]
            assert states.count("executed") >= 3 and states.count("refused") >= 6 and {"rejected", "cancelled", "expired"} <= set(states)
            st, audit = await call("GET", f"{base}/api/audit", "t-admin")
            rows = audit if isinstance(audit, list) else audit.get("entries", audit.get("rows", []))
            acts = {a["action"] for a in rows}
            assert {"command.requested", "command.approved", "command.executed", "command.refused", "command.rejected",
                    "command.cancelled", "command.expired", "command.denied", "control.grant"} <= acts
            await platform.commands.load()
            assert len(platform.commands.commands) == len(lst["commands"]) + 1 and "op.sara" in platform.commands.grants
            assert (await call("DELETE", f"{base}/api/control-grants/op.sara", "t-admin"))[0] == 200
            assert (await cmd("t-op", SP, 50))[0] == 403
        finally:
            server.should_exit = True
            await asyncio.gather(srv, return_exceptions=True)
            await agent.stop()
            await platform.stop()
            await sim.stop()
            store.close()
    asyncio.run(run())
