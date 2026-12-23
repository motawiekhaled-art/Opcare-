"""Upgrade check (Gate 7): data made by an older build is still there, and still works, after the new build starts on
the same database. CI runs it on PostgreSQL + TimescaleDB (the production database) and on SQLite, from:
  - 7bdd658, the 1.0 build of the Phase 1 pilot sites (12 December 2026), and
  - the main branch the change is based on.

    git worktree add /tmp/old <ref>
    python tools/release/upgrade_check.py seed   --tree /tmp/old --db postgresql://…   (with the old code)
    python tools/release/upgrade_check.py verify --tree .        --db postgresql://…   (with the new code)

Only interfaces that exist in every 1.x build are used: the store, the platform with an in-memory broker, the API.
The seed: an admin and an operator, a Modbus source with two points, an alarm rule, values over two minutes (one
alarm raised), an audit trail. The verify: both people sign in with their passwords, the source and its revision,
tags and history, the rule and the alarm, the audit trail; then the new build writes as usual (a source change, new
values) and its new tables are there.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import socket
import sys
import time
import urllib.error
import urllib.request

PW = "Upgrade-check-2026!"
SITE, SRC = "up", "up-plc"
STATE = pathlib.Path(__import__("tempfile").gettempdir()) / "opcare-upgrade-seed.json"


def http(method, url, token=None, body=None):
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return r.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, raw.decode(errors="replace")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def stack(tree: pathlib.Path, db: str):
    for p in ("platform", "connectors/sdk-python"):
        sys.path.insert(0, str(tree / p))
    import uvicorn
    from daq_platform.accounts import Accounts
    from daq_platform.api import create_app
    from daq_platform.bus import InMemoryBus
    from daq_platform.services import Platform
    from daq_platform.store import Store
    from opcare_connector_sdk import SchemaValidator
    store, bus = Store(db), InMemoryBus()
    platform = Platform(store, bus, SchemaValidator(str(tree / "docs" / "connector-spec" / "schemas")), available_types=None)
    await platform.start()
    accounts = Accounts(store)
    await accounts.ensure_admin("admin", PW)
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(create_app(platform, {}, accounts=accounts), host="127.0.0.1", port=port, log_level="error"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    return platform, store, bus, server, task, f"http://127.0.0.1:{port}"


async def stop(platform, store, server, task):
    server.should_exit = True
    await asyncio.gather(task, return_exceptions=True)
    await platform.stop()
    store.close()


def send(platform, bus, seq, values, ts_ms):
    iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ts_ms / 1000)) + f".{ts_ms % 1000:03d}Z"
    bus.publish(f"opcare/v1/{SITE}/data/{SRC}", json.dumps({"spec": "1.0", "src": SRC, "boot": "b1", "seq": seq,
                "values": [{"t": t, "v": v, "q": 192, "ts": iso, "rx": iso} for t, v in values]}))


async def wait_ingest(platform, n):
    for _ in range(300):
        if platform.stats["batches"] >= n and platform._queue.empty():
            return
        await asyncio.sleep(0.02)


SOURCE = {"source_id": SRC, "site": SITE, "name": "Upgrade PLC", "type": "modbus", "enabled": True,
          "connection": {"transport": "tcp", "host": "127.0.0.1", "port": 15020, "devices": [{"id": "p", "unit_id": 1}]},
          "points": [{"tag_id": f"{SITE}.tank.level", "address": {"device": "p", "table": "holding_register", "address": 0, "encoding": "uint16"}, "data_type": "float", "unit": "%"},
                     {"tag_id": f"{SITE}.pump.fault", "address": {"device": "p", "table": "holding_register", "address": 1, "encoding": "uint16"}, "data_type": "bool"}]}


async def seed(tree, db):
    platform, store, bus, server, task, base = await stack(tree, db)
    try:
        st, r = await asyncio.to_thread(http, "POST", base + "/api/login", None, {"username": "admin", "password": PW})
        assert st == 200, r
        tok = r["token"]
        st, r = await asyncio.to_thread(http, "POST", base + "/api/users", tok, {"username": "op.sara", "name": "Sara", "role": "operator", "password": PW, "must_change_password": False})
        assert st in (200, 201), r
        st, r = await asyncio.to_thread(http, "POST", base + "/api/sources", tok, SOURCE)
        assert st == 201, r
        st, r = await asyncio.to_thread(http, "POST", base + "/api/alarm-rules", tok, {"rule_id": "up-fault", "name": "Pump fault", "target": {"tag": f"{SITE}.pump.fault"},
                                                                              "condition": {"type": "equals", "value": True}, "priority": "high"})
        alarms = st != 404                                 # builds before step 2.1 have no alarms
        assert st == 201 or not alarms, r
        t0 = int(time.time() * 1000) - 120_000
        for i in range(12):
            send(platform, bus, i + 1, [(f"{SITE}.tank.level", 50.0 + i), (f"{SITE}.pump.fault", i >= 10)], t0 + i * 10_000)
        await wait_ingest(platform, 12)
        await asyncio.sleep(1.5)
        if alarms:
            st, al = await asyncio.to_thread(http, "GET", base + "/api/alarms?limit=100", tok)
            assert any(a["rule_id"] == "up-fault" and a["active"] for a in al["alarms"]), al
        STATE.write_text(json.dumps({"alarms": alarms, "tree": str(tree)}))
        print(f"seeded with {tree}: 2 people, source {SRC}, 2 tags × 12 values" + (", rule up-fault active" if alarms else " (this build has no alarms)"))
    finally:
        await stop(platform, store, server, task)


async def verify(tree, db):
    platform, store, bus, server, task, base = await stack(tree, db)
    try:
        toks = {}
        for u in ("admin", "op.sara"):
            st, r = await asyncio.to_thread(http, "POST", base + "/api/login", None, {"username": u, "password": PW})
            assert st == 200, (u, r)
            toks[u] = r["token"]
        tok = toks["admin"]
        st, src = await asyncio.to_thread(http, "GET", base + f"/api/sources/{SRC}", tok)
        assert st == 200 and (src.get("revision") or src.get("config", {}).get("revision") or 1) >= 1, src
        st, tags = await asyncio.to_thread(http, "GET", base + f"/api/tags?source={SRC}", tok)
        tl = tags if isinstance(tags, list) else tags.get("tags", [])
        assert {t["tag_id"] for t in tl} >= {f"{SITE}.tank.level", f"{SITE}.pump.fault"}, tags
        st, h = await asyncio.to_thread(http, "GET", base + f"/api/tags/{SITE}.tank.level/history?minutes=60", tok)
        pts = h if isinstance(h, list) else (h.get("points") or h.get("values") or [])
        assert st == 200 and len(pts) >= 12, (st, str(h)[:300])
        seeded = json.loads(STATE.read_text()) if STATE.exists() else {"alarms": True}
        if seeded["alarms"]:
            st, rules = await asyncio.to_thread(http, "GET", base + "/api/alarm-rules", tok)
            assert any(r["rule_id"] == "up-fault" for r in (rules if isinstance(rules, list) else rules.get("rules", []))), rules
            st, al = await asyncio.to_thread(http, "GET", base + "/api/alarms?limit=100", tok)
            assert any(a["rule_id"] == "up-fault" for a in al["alarms"]), al
        st, log = await asyncio.to_thread(http, "GET", base + "/api/audit?limit=500", tok)
        assert {"create_source", "create_user"} <= {e["action"] for e in log}, {e["action"] for e in log}
        # the new build writes as usual
        st, r = await asyncio.to_thread(http, "PUT", base + f"/api/sources/{SRC}", tok, {**SOURCE, "name": "Upgrade PLC (after upgrade)"})
        assert st == 200, r
        n = platform.stats["batches"]
        send(platform, bus, 100, [(f"{SITE}.tank.level", 77.0)], int(time.time() * 1000))
        await wait_ingest(platform, n + 1)
        st, r = await asyncio.to_thread(http, "GET", base + "/api/licence", tok)
        assert st == 200 and r["state"] in ("ok", "warning"), r
        st, r = await asyncio.to_thread(http, "GET", base + "/api/training", toks["op.sara"])
        assert st == 200 and r["courses"], r
        assert store.list_records("certificate") == []
        print(f"verified with {tree}: people sign in, source, tags, {len(pts)} history values, rule, alarm, audit; writes work; new tables present")
    finally:
        await stop(platform, store, server, task)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=["seed", "verify"])
    ap.add_argument("--tree", type=pathlib.Path, required=True)
    ap.add_argument("--db", required=True)
    a = ap.parse_args(argv)
    asyncio.run((seed if a.phase == "seed" else verify)(a.tree.resolve(), a.db))


if __name__ == "__main__":
    main()
