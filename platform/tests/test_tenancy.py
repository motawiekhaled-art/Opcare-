"""Roadmap step 7.1: one platform, several customers (tenants) who see only their own sites, and roles on assets that
hold for everything under them.

The isolation sweep calls every GET route of the API as a person of tenant B, with tenant A's ids in the paths, and
checks that nothing of tenant A comes back (tenant A's ids all contain "zq"). Routes that do not filter by tenant must
refuse customer accounts outright (deny by default).
Run from the repository root:  python -m pytest platform/tests/test_tenancy.py -q
"""
import asyncio
import json
import re
import pathlib
import sys
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "connectors/sdk-python", "security/pentest"):
    sys.path.insert(0, str(ROOT / p))

import uvicorn  # noqa: E402

from daq_platform.accounts import Accounts  # noqa: E402
from daq_platform.api import create_app  # noqa: E402
from daq_platform.assets import AssetService  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from daq_platform.tenancy import ALL, Scope, Tree  # noqa: E402
from pentest import api_routes  # noqa: E402
from test_config_screens import VALIDATOR, free_port, http  # noqa: E402

PW = "Tenancy-test-2026!"
MARK = "zq"                                  # in every id of tenant A
LEAK = re.compile(r"zqa|\bzq[ -]")              # tenant A's ids and names (not two random letters in a key)
A_TAGS = [("zqa.p1.fault", "bool"), ("zqa.p1.flow", "float"), ("zqa.p2.fault", "bool"), ("zqa.tank.level", "float"), ("zqa.gate.forced", "bool"),
          ("common.meter", "float")]             # a tag id need not start with its site: the site it is published under decides
B_TAGS = [("bet.p1.fault", "bool"), ("bet.p1.flow", "float"), ("bet.tank.level", "float"),
          ("zqa.spoof", "float")]                # tenant B's tag, named like tenant A's: still B's
SITE_OF = {**{t: "zqa" for t, _ in A_TAGS}, **{t: "bet" for t, _ in B_TAGS}}
ASSETS = {"assets": [
    {"asset_id": "zqa", "kind": "site", "name": "Zq Compound"},
    {"asset_id": "zqa-ps", "kind": "area", "name": "Zq pump station", "parent_id": "zqa"},
    {"asset_id": "zqa-p1", "kind": "equipment", "name": "Zq pump 1", "parent_id": "zqa-ps"},
    {"asset_id": "zqa-p2", "kind": "equipment", "name": "Zq pump 2", "parent_id": "zqa-ps"},
    {"asset_id": "zqa-gates", "kind": "area", "name": "Zq gates", "parent_id": "zqa"},
    {"asset_id": "bet", "kind": "site", "name": "Bet Towers"},
    {"asset_id": "bet-ps", "kind": "area", "name": "Bet pump room", "parent_id": "bet"},
    {"asset_id": "bet-p1", "kind": "equipment", "name": "Bet pump 1", "parent_id": "bet-ps"}],
    "bindings": {"zqa-p1": [{"role": "fault", "tag_id": "zqa.p1.fault"}, {"role": "flow", "tag_id": "zqa.p1.flow"}],
                 "zqa-p2": [{"role": "fault", "tag_id": "zqa.p2.fault"}],
                 "zqa-gates": [{"role": "forced", "tag_id": "zqa.gate.forced"}],
                 "bet-p1": [{"role": "fault", "tag_id": "bet.p1.fault"}, {"role": "flow", "tag_id": "bet.p1.flow"}]}}


class Stack:
    async def __aenter__(self):
        self.bus, self.store = InMemoryBus(), Store("sqlite://:memory:")
        for site, tags in (("zqa", A_TAGS), ("bet", B_TAGS)):
            await self.store.run(self.store._x, "INSERT INTO sites (site_id, name) VALUES (?, ?) ON CONFLICT (site_id) DO NOTHING", (site, site))
            for t, dt in tags:
                await self.store.run(self.store._x, "INSERT INTO tags (tag_id, source_id, site_id, data_type, unit) VALUES (?, ?, ?, ?, NULL)", (t, f"plc-{site}", site, dt))
        self.platform = Platform(self.store, self.bus, VALIDATOR, available_types=set())
        await self.platform.start()
        self.accounts = Accounts(self.store)
        await self.accounts.ensure_admin("admin", PW)
        self.port = free_port()
        self.server = uvicorn.Server(uvicorn.Config(create_app(self.platform, {"t-machine": {"user": "historian-link", "role": "viewer"}}, accounts=self.accounts),
                                                    host="127.0.0.1", port=self.port, log_level="error"))
        self.srv = asyncio.create_task(self.server.serve())
        while not self.server.started:
            await asyncio.sleep(0.05)
        self.base = f"http://127.0.0.1:{self.port}"
        self.seq = 0
        return self

    async def __aexit__(self, *exc):
        self.server.should_exit = True
        await asyncio.gather(self.srv, return_exceptions=True)
        await self.platform.stop()
        self.store.close()

    async def call(self, method, path, token, body=None):
        return await asyncio.to_thread(http, method, self.base + path, token, body)

    async def login(self, user):
        st, r = await self.call("POST", "/api/login", None, {"username": user, "password": PW})
        assert st == 200, r
        return r["token"]

    async def send(self, values):
        self.seq += 1
        now = int(time.time() * 1000)
        before = self.platform.stats["batches"]
        by_site = {}
        for t, v in values:
            by_site.setdefault(SITE_OF[t], []).append((t, v))
        for site, vals in by_site.items():
            iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now / 1000)) + f".{now % 1000:03d}Z"
            batch = {"spec": "1.0", "src": f"plc-{site}", "boot": "b1", "seq": self.seq,
                     "values": [{"t": t, "v": v, "q": 192, "ts": iso, "rx": iso} for t, v in vals]}
            self.bus.publish(f"opcare/v1/{site}/data/plc-{site}", json.dumps(batch))
        for _ in range(300):
            if self.platform.stats["batches"] >= before + len(by_site) and self.platform._queue.empty():
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.1)


async def setup(s: Stack) -> dict:
    """Two tenants, their people, alarms on both sites. Returns the tokens."""
    await AssetService(s.store).import_({"assets": [{**a, **({"tags": ASSETS["bindings"][a["asset_id"]]} if a["asset_id"] in ASSETS["bindings"] else {})}
                                                    for a in ASSETS["assets"]]}, "test")
    assert len(await s.store.run(s.store.all_tag_assets)) == 6
    staff = await s.login("admin")
    for tid, name, site in (("acme", "Zq Developments", "zqa"), ("bolt", "Bet Properties", "bet")):
        st, r = await s.call("PUT", f"/api/tenants/{tid}", staff, {"name": name, "sites": [site], "roots": [site]})
        assert st == 200, r
    st, r = await s.call("PUT", "/api/tenants/bolt2", staff, {"name": "Clash", "sites": ["zqa"], "roots": []})
    assert st == 409 and "acme" in r["error"]["message"]               # a site belongs to one tenant
    people = {"acme-admin": ("acme", [{"asset": "*", "role": "admin"}]),
              "acme-op": ("acme", [{"asset": "zqa-ps", "role": "operator"}]),          # the pump station only
              "bolt-view": ("bolt", [{"asset": "*", "role": "viewer"}]),
              "bolt-eng": ("bolt", [{"asset": "bet-p1", "role": "engineer"}, {"asset": "bet", "role": "viewer"}])}
    for u, (tid, roles) in people.items():
        st, r = await s.call("POST", "/api/users", staff, {"username": u, "name": u, "password": PW, "tenant": tid, "roles": roles,
                                                          "must_change_password": False, "role": "viewer"})
        assert st == 201, r
        assert r["tenant"] == tid and r["roles"] == roles
    for rid, tag in (("zq-p1", "zqa.p1.fault"), ("zq-tank", "zqa.tank.level"), ("zq-gate", "zqa.gate.forced"), ("bt-p1", "bet.p1.fault")):
        cond = {"type": "high", "limit": 50} if "level" in tag else {"type": "equals", "value": True}
        st, r = await s.call("POST", "/api/alarm-rules", staff, {"rule_id": rid, "name": f"{rid} alarm", "target": {"tag": tag}, "condition": cond, "priority": "high"})
        assert st == 201, r
    await s.send([("zqa.p1.fault", True), ("zqa.p1.flow", 12.5), ("zqa.p2.fault", False), ("zqa.tank.level", 80.0), ("zqa.gate.forced", True),
                  ("common.meter", 3.0), ("bet.p1.fault", True), ("bet.p1.flow", 7.0), ("bet.tank.level", 20.0), ("zqa.spoof", 1.0)])
    tok = {"staff": staff, "machine": "t-machine"}
    for u in people:
        tok[u] = await s.login(u)
    return tok


def test_roles_on_assets_are_inherited():
    class St:
        def list_assets(self):
            return [{"asset_id": a["asset_id"], "parent_id": a.get("parent_id")} for a in ASSETS["assets"]]

        def all_tag_assets(self):
            return {b["tag_id"]: aid for aid, bs in ASSETS["bindings"].items() for b in bs}

        def tag_site_exceptions(self):
            return {"common.meter": "zqa", "zqa.spoof": "bet"}
    tree = Tree(St()).fresh()
    t = {"tenant_id": "acme", "sites": ["zqa"], "roots": ["zqa"]}
    op = Scope(t, [{"asset": "zqa-ps", "role": "operator"}, {"asset": "zqa-p2", "role": "engineer"}], tree)
    assert op.asset("zqa-p1", "operator") and not op.asset("zqa-p1", "engineer")      # inherited from the pump station
    assert op.asset("zqa-p2", "engineer")                                               # the highest role that applies
    assert not op.asset("zqa-gates") and not op.asset("zqa") and not op.asset("bet-p1")
    assert op.tag("zqa.p1.flow") and not op.tag("zqa.gate.forced")
    assert not op.tag("zqa.tank.level")                    # bound to no asset: needs a role on the whole tenant
    assert not op.tag("bet.p1.flow") and not op.site("zqa")
    wide_a = Scope(t, [{"asset": "*", "role": "viewer"}], tree)
    assert wide_a.tag("common.meter") and not wide_a.tag("zqa.spoof")
    wide = Scope(t, [{"asset": "*", "role": "viewer"}], tree)
    assert wide.tag("zqa.tank.level") and wide.site("zqa") and not wide.tag("zqa.tank.level", "operator")
    assert not wide.asset("bet-p1") and not wide.tag("bet.tank.level")
    assert ALL.everything and ALL.tag("anything")


def test_every_route_keeps_tenants_apart():
    async def run():
        async with Stack() as s:
            tok = await setup(s)
            b = tok["bolt-view"]
            a_ids = {"aid": "zqa-p1", "tag": "zqa.p1.flow", "name": "acme-op", "tid": "acme", "area": "zqa-ps", "iid": "zq", "wid": "1",
                     "pid": "zq", "eid": "zq", "line": "zq", "sid": "plc-zqa", "rid": "zq-p1"}
            routes = [r for r in api_routes() if r["method"] == "GET" and r["path"] != "/api/live" and r["role"]]
            served, refused, leaks = [], [], []
            for r in routes:
                path = r["path"]
                for k in [x.strip("{}").split(":")[0] for x in path.split("/") if x.startswith("{")]:
                    path = path.replace("{" + k + "}", a_ids.get(k, "zq-" + k)).replace("{" + k + ":path}", a_ids.get(k, "zq-" + k))
                st, body = await s.call("GET", path, b)
                text = json.dumps(body, ensure_ascii=False) if body is not None else ""
                if st == 403 and body and body["error"]["code"] == "TENANT_FORBIDDEN":
                    refused.append(r["path"])
                    assert not r["tenant"], f"{r['path']} says it filters by tenant but refuses"
                    continue
                assert r["tenant"], f"{r['path']}: a route that does not filter by tenant answered a customer ({st})"
                served.append(r["path"])
                if st < 400 and (LEAK.search(text.lower().replace("zqa.spoof", "")) or "common.meter" in text):     # an error may echo the probe id it was asked for; data must never carry A's
                    leaks.append((r["path"], st, text[:300]))
                elif st >= 400 and any(m in text.lower() for m in ("zq compound", "zq pump", "zq gates", "zq developments")):
                    leaks.append((r["path"], st, text[:300]))
            assert not leaks, leaks
            assert len(served) >= 25 and len(refused) >= 60, (len(served), len(refused))
            # what tenant B does see is its own
            st, tags = await s.call("GET", "/api/tags", b)
            assert {t["tag_id"] for t in tags} == {t for t, _ in B_TAGS}
            st, tags = await s.call("GET", "/api/tags", tok["acme-admin"])
            assert {t["tag_id"] for t in tags} == {t for t, _ in A_TAGS}           # common.meter yes, zqa.spoof no
            st, v = await s.call("GET", "/api/values?tags=zqa.spoof,common.meter", tok["acme-admin"])
            assert set(v) == {"common.meter"}
            st, r = await s.call("GET", "/api/tags/zqa.spoof/history", tok["acme-admin"])
            assert st == 404
            st, al = await s.call("GET", "/api/alarms", b)
            assert [a["tag_id"] for a in al["alarms"]] == ["bet.p1.fault"] and al["summary"]["active"] == 1
            st, tree = await s.call("GET", "/api/assets", b)
            assert {a["asset_id"] for a in tree["assets"]} == {"bet", "bet-ps", "bet-p1"}
            st, me = await s.call("GET", "/api/me", b)
            assert me["tenant"]["tenant_id"] == "bolt" and me["roles"] == [{"asset": "*", "role": "viewer"}]
            st, v = await s.call("GET", "/api/values?tags=zqa.p1.flow,bet.p1.flow", b)
            assert set(v) == {"bet.p1.flow"}
            # staff and machines still see everything
            for who in ("staff", "machine"):
                st, tags = await s.call("GET", "/api/tags", tok[who])
                assert len(tags) == len(A_TAGS) + len(B_TAGS)
            return len(served), len(refused)
    served, refused = asyncio.run(run())
    print(f"isolation sweep: {served} routes serve customers, filtered; {refused} refuse them")


def test_roles_decide_what_a_person_may_do():
    async def run():
        async with Stack() as s:
            tok = await setup(s)
            op = tok["acme-op"]
            st, al = await s.call("GET", "/api/alarms", op)
            ids = {a["tag_id"]: a["alarm_id"] for a in al["alarms"]}
            assert set(ids) == {"zqa.p1.fault"}                        # not the tank (unbound) nor the gate
            st, r = await s.call("POST", "/api/alarms-ack", op, {"all": True})
            assert st == 200 and r["acknowledged"] == 1
            st, adm = await s.call("GET", "/api/alarms", tok["acme-admin"])
            gate = next(a for a in adm["alarms"] if a["tag_id"] == "zqa.gate.forced")
            assert not gate["acked"]                                     # "all" meant all the operator may operate
            st, r = await s.call("POST", f"/api/alarms/{gate['alarm_id']}/shelve", op, {"minutes": 10, "reason": "x"})
            assert st == 404
            # work orders: on equipment the person may operate
            st, w = await s.call("POST", "/api/work-orders", op, {"title": "Check pump 1 seal", "asset_id": "zqa-p1"})
            assert st == 201, w
            st, r = await s.call("POST", "/api/work-orders", op, {"title": "Gate", "asset_id": "zqa-gates"})
            assert st == 404
            st, r = await s.call("POST", "/api/work-orders", tok["bolt-view"], {"title": "x", "asset_id": "bet-p1"})
            assert st == 403                                             # a viewer
            st, r = await s.call("GET", f"/api/work-orders/{w['wo_id']}", tok["bolt-eng"])
            assert st == 404                                             # another tenant's work order does not exist for them
            st, lst = await s.call("GET", "/api/work-orders", tok["acme-admin"])
            assert [x["wo_id"] for x in lst["work_orders"]] == [w["wo_id"]]
            # a role on one asset: engineer there, viewer elsewhere in the site
            st, r = await s.call("POST", "/api/work-orders", tok["bolt-eng"], {"title": "Pump", "asset_id": "bet-p1"})
            assert st == 201
            st, r = await s.call("GET", "/api/tags/zqa.p1.flow/history", tok["bolt-eng"])
            assert st == 404
            st, r = await s.call("GET", "/api/tags/bet.p1.flow/history", tok["bolt-eng"])
            assert st == 200
            # configuration stays with Opcare's staff, whatever the customer's role
            st, r = await s.call("GET", "/api/alarm-rules", tok["acme-admin"])
            assert st == 403 and r["error"]["code"] == "TENANT_FORBIDDEN"
            st, r = await s.call("POST", "/api/sources", tok["acme-admin"], {"source_id": "x"})
            assert st == 403
    asyncio.run(run())


def test_a_tenant_admin_manages_only_its_own_people():
    async def run():
        async with Stack() as s:
            tok = await setup(s)
            ad = tok["acme-admin"]
            st, r = await s.call("GET", "/api/users", ad)
            assert st == 200 and {u["username"] for u in r["users"]} == {"acme-admin", "acme-op"}
            st, r = await s.call("POST", "/api/users", ad, {"username": "acme-new", "password": PW, "roles": [{"asset": "zqa-p2", "role": "operator"}],
                                                            "tenant": "bolt", "role": "admin", "must_change_password": False})
            assert st == 201 and r["tenant"] == "acme" and r["role"] == "operator"     # the tenant and role are not the caller's to choose
            st, r = await s.call("POST", "/api/users", ad, {"username": "acme-bad", "password": PW, "roles": [{"asset": "bet-p1", "role": "viewer"}]})
            assert st == 400                                                         # another tenant's asset
            st, r = await s.call("PUT", "/api/users/bolt-view/access", ad, {"roles": [{"asset": "*", "role": "admin"}]})
            assert st == 404
            st, r = await s.call("POST", "/api/users/bolt-view/password", ad, {"password": PW + "x"})
            assert st == 404
            st, r = await s.call("PUT", "/api/users/acme-op/access", ad, {"roles": [{"asset": "zqa", "role": "viewer"}]})
            assert st == 200 and r["role"] == "viewer"
            st, r = await s.call("GET", "/api/alarms", tok["acme-op"])
            assert st == 401                                                         # the new roles apply from the next sign-in
            op = await s.login("acme-op")
            st, al = await s.call("GET", "/api/alarms", op)
            assert {a["tag_id"] for a in al["alarms"]} == {"zqa.p1.fault", "zqa.gate.forced", "zqa.tank.level"}    # a role on the site root: all of it
            st, r = await s.call("PUT", "/api/users/acme-admin/access", ad, {"roles": [{"asset": "zqa", "role": "viewer"}]})
            assert st == 400                                                         # not their own admin role
            st, r = await s.call("GET", "/api/users", op)
            assert st == 403
            st, r = await s.call("GET", "/api/tenants", ad)
            assert st == 403 and r["error"]["code"] == "TENANT_FORBIDDEN"
            # a customer's admin is not one of the platform's admins: the last Opcare admin is still protected
            st, r = await s.call("DELETE", "/api/users/admin", tok["staff"])
            assert st == 400
            st, r = await s.call("GET", "/api/tenants", tok["staff"])
            assert {t["tenant_id"]: t["users"] for t in r["tenants"]} == {"acme": 3, "bolt": 2}
            st, r = await s.call("DELETE", "/api/tenants/bolt", tok["staff"])
            assert st == 409                                                         # people still in it
            audit = await s.store.run(s.store._q, "SELECT action FROM audit_log WHERE action LIKE 'tenant.%' OR action = 'user.access'")
            assert len(audit) >= 5
    asyncio.run(run())


def test_the_live_stream_carries_only_the_tenants_values():
    async def run():
        async with Stack() as s:
            tok = await setup(s)
            st, t = await s.call("POST", "/api/live/ticket", tok["bolt-view"])
            got = []

            def read():
                with urllib.request.urlopen(f"{s.base}/api/live?ticket={t['ticket']}", timeout=10) as r:
                    for raw in r:
                        line = raw.decode().strip()
                        if line.startswith("data:"):
                            got.append(json.loads(line[5:]))
                            if any(v.get("t") == "bet.p1.flow" and v.get("v") == 99.0 for m in got for v in m.get("values", [])):
                                return
            reader = asyncio.create_task(asyncio.to_thread(read))
            await asyncio.sleep(0.5)
            await s.send([("zqa.p1.flow", 55.0), ("zqa.tank.level", 90.0)])
            await s.send([("bet.p1.flow", 99.0)])
            await asyncio.wait_for(reader, 15)
            text = json.dumps(got)
            assert "bet.p1.flow" in text and not LEAK.search(text)
    asyncio.run(run())
