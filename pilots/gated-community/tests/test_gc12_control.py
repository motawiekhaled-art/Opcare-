"""GC.12 – control on the compound (step 5.1): a street-lighting pillar switched from the platform.

The twin's street-lighting gateway (Modbus TCP, one unit per feeder pillar) takes writes to each pillar's contactor
coil, and the twin follows them.

- The facility administrator saves the gateway's control document with one writable point, pillar FP03's contactor.
  The edge agent runs the Modbus control connector for that source.
- The administrator, granted control of the gateway, asks to switch FP03 with a reason, for example off for a lamp
  replacement at night. FP03 is critical, so the duty engineer approves (step 5.2). The write reaches the gateway and
  reads back. The twin's pillar follows, and its power comes back through the ordinary scan.
- FP04 is not in the control document: refused, and nothing reaches the gateway.
- Control disabled: the gateway's source runs the read-only connector again.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import json
import pathlib
import sys
import urllib.error
import urllib.request

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))


def call(base, method, path, token="gc-admin", body=None):
    req = urllib.request.Request(base + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def test_a_lighting_pillar_switched_from_the_platform():
    from pilot import Pilot                               # sets sys.path for the connectors
    from opcare_control import ControlRuntime

    async def run():
        async with Pilot(cameras=False, chargers=False, screens=False,
                         tokens={"gc-admin": {"user": "facility.admin", "role": "admin"}, "gc-eng": {"user": "eng", "role": "engineer"},
                                 "gc-duty": {"user": "duty.engineer", "role": "engineer"}}) as p:
            c = lambda *a, **k: asyncio.to_thread(call, p.base, *a, **k)            # noqa: E731
            st, src = await c("GET", "/api/sources/gc-lighting")
            tags = [pt["tag_id"] for pt in (src.get("config") or src)["points"]]
            fp03 = next(t for t in tags if t.endswith("fp03.on"))
            fp04 = next(t for t in tags if t.endswith("fp04.on"))
            power = next(t for t in tags if t.endswith("fp03.power"))
            key = next(k for k in p.agent.running if k[1] == "gc-lighting")
            assert type(p.agent.running[key][0]) is not ControlRuntime
            st, doc = await c("PUT", "/api/sources/gc-lighting/control", body={"enabled": True, "points": [{"tag_id": fp03, "label": "FP03 contactor", "critical": True}]})
            assert st == 200, doc
            for _ in range(100):
                rt = p.agent.running.get(key, (None,))[0]
                if type(rt) is ControlRuntime and rt.control and rt.table and rt.state == "running":
                    break
                await asyncio.sleep(0.1)
            assert type(rt) is ControlRuntime
            now_on = p.twin.model.step(p.twin.model.t)["lighting"][2]["on"]
            target = not now_on
            assert (await c("PUT", "/api/control-grants/facility.admin", body={"command": True, "scope": {"sources": ["gc-lighting"]}}))[0] == 200
            assert (await c("PUT", "/api/control-grants/duty.engineer", body={"approve": True, "scope": {"sites": ["gc"]}}))[0] == 200
            st, r = await c("POST", "/api/commands", body={"source_id": "gc-lighting", "tag_id": fp03, "value": target,
                                                          "reason": "FP03 lamp replacement, work order on site"})
            assert st == 202 and r["state"] == "pending_approval", r                 # critical: the duty engineer approves
            st, r = await c("POST", f"/api/commands/{r['command_id']}/approve", "gc-duty", {"note": "Crew on site confirmed"})
            assert st == 200 and r["readback"] is target and r["approval"]["by"] == "duty.engineer", r
            p.twin.step(p.twin.model.t + 1)
            assert p.twin.model.light_override[2] is target
            v = p.twin.model.step(p.twin.model.t)["lighting"][2]
            assert v["on"] is target and (v["kw"] > 0) is target
            n = len(p.twin.lighting.writes)
            st, e = await c("POST", "/api/sources/gc-lighting/write", body={"tag_id": fp04, "value": True, "reason": "Not allowed"})
            assert st == 409 and len(p.twin.lighting.writes) == n
            assert (await c("POST", "/api/sources/gc-lighting/write", "gc-eng", {"tag_id": fp03, "value": True, "reason": "x y z"}))[0] == 403
            assert (await c("PUT", "/api/sources/gc-lighting/control", body={"enabled": False, "points": [{"tag_id": fp03}]}))[0] == 200
            for _ in range(100):
                if key in p.agent.running and type(p.agent.running[key][0]) is not ControlRuntime:
                    break
                await asyncio.sleep(0.1)
            assert type(p.agent.running[key][0]) is not ControlRuntime
            assert power
    asyncio.run(run())
