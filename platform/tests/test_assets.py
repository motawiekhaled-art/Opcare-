"""Asset model (roadmap step 1.1): the ISA-95 hierarchy through the HTTP API — create, rules, cycles, tag bindings with
live values, move, delete, import / export (JSON and CSV), roles — the 10,000-asset performance gate, and the screens
in a real browser: model a pump station from nothing and bind its tags (skipped without Playwright).

Run from the repository root:  python -m pytest platform/tests/test_assets.py -q
"""
import asyncio
import json
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "connectors/modbus", "tools/simulators", "tools/demo"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402
import uvicorn  # noqa: E402

from daq_platform.accounts import Accounts  # noqa: E402
from daq_platform.api import create_app  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from edge_agent import LocalAgent  # noqa: E402
from modbus_connector import ModbusConnector  # noqa: E402
from modbus_sim import ModbusSimulator  # noqa: E402
from test_config_screens import VALIDATOR, free_port, http  # noqa: E402

ADMIN_PW = "Assets-admin-2026"
TOKENS = {"t-view": {"user": "viewer", "role": "viewer"}, "t-eng": {"user": "eng", "role": "engineer"}, "t-admin": {"user": "boss", "role": "admin"}}


class Stack:
    def __init__(self, db: str = "sqlite://:memory:"):
        self.db = db

    async def __aenter__(self):
        import run_demo
        self.sim = ModbusSimulator()
        self.sim_port = await self.sim.start()
        self.drive = asyncio.create_task(run_demo.drive_pump_station(self.sim))
        self.bus, self.store = InMemoryBus(), Store(self.db)
        self.platform = Platform(self.store, self.bus, VALIDATOR, available_types={"modbus"})
        await self.platform.start()
        self.agent = LocalAgent(self.bus, {"modbus": ModbusConnector}, VALIDATOR)
        await self.agent.start()
        self.accounts = Accounts(self.store)
        await self.accounts.ensure_admin("admin", ADMIN_PW, "Khaled")
        self.port = free_port()
        demo = {"site": "ps-west", "devices": [{"name": "Pump Station West", "device_id": "pump-plc", "host": "127.0.0.1", "port": self.sim_port,
                                               "unit_id": 1, "tags": run_demo.PUMP_TAGS}]}
        app = create_app(self.platform, TOKENS, demo_info=demo, accounts=self.accounts)
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="error"))
        self.srv = asyncio.create_task(self.server.serve())
        while not self.server.started:
            await asyncio.sleep(0.05)
        self.base = f"http://127.0.0.1:{self.port}"
        return self

    async def __aexit__(self, *exc):
        self.drive.cancel()
        self.server.should_exit = True
        await asyncio.gather(self.srv, self.drive, return_exceptions=True)
        await self.agent.stop()
        await self.platform.stop()
        await self.sim.stop()
        self.store.close()

    async def call(self, method, path, token="t-eng", body=None):
        return await asyncio.to_thread(http, method, self.base + path, token, body)

    async def pump_source(self):
        cfg = {"site": "ps-west", "source_id": "pump-plc", "name": "Pump Station West", "type": "modbus", "enabled": True,
               "connection": {"transport": "tcp", "host": "127.0.0.1", "port": self.sim_port, "devices": [{"id": "plc", "unit_id": 1}]},
               "acquisition": {"default_scan_ms": 500, "batch_max_ms": 200, "integrity_s": 0, "request_timeout_ms": 2000},
               "points": [{"tag_id": f"ps-west.pump.{n}", "address": {"device": "plc", "table": "holding_register", "address": a, "encoding": "float32"},
                           "data_type": "float", "unit": u} for n, a, u in (("flow", 0, "m3/h"), ("discharge-pressure", 2, "bar"))]
               + [{"tag_id": "ps-west.pump.p1-running", "address": {"device": "plc", "table": "coil", "address": 0, "encoding": "bool"}, "data_type": "bool"}]}
        st, r = await self.call("POST", "/api/sources", body=cfg)
        if st == 409:   # a shared PostgreSQL database keeps it from an earlier run
            st, r = await self.call("PUT", "/api/sources/pump-plc", body=cfg)
        assert st in (200, 201), r


def test_hierarchy_rules_bindings_and_import():
    async def run():
        async with Stack() as s:
            await s.pump_source()
            ok = lambda st: st in (200, 201)  # noqa: E731
            st, r = await s.call("POST", "/api/assets", body={"asset_id": "acme", "kind": "enterprise", "name": "ACME Water"})
            assert st == 201 and r["allowed_children"] == ["site"]
            st, r = await s.call("POST", "/api/assets", body={"kind": "site", "name": "Pump Station West", "parent_id": "acme"})
            assert st == 201 and r["asset_id"] == "pump-station-west" and r["path"] == [{"asset_id": "acme", "name": "ACME Water", "name_ar": None, "kind": "enterprise"}]
            site = r["asset_id"]
            # ISA-95 rules: equipment cannot sit directly under a site; an area cannot be top level
            st, r = await s.call("POST", "/api/assets", body={"asset_id": "p1", "kind": "equipment", "name": "Pump 1", "parent_id": site})
            assert st == 422 and "belongs under" in r["error"]["message"]
            st, r = await s.call("POST", "/api/assets", body={"asset_id": "x", "kind": "area", "name": "Loose area"})
            assert st == 422
            for doc in ({"asset_id": "house", "kind": "area", "name": "Pump house", "parent_id": site},
                        {"asset_id": "line-1", "kind": "unit", "name": "Line 1", "parent_id": "house"},
                        {"asset_id": "p1", "kind": "equipment", "name": "Pump P-101", "parent_id": "line-1", "attrs": {"Manufacturer": "Grundfos", "Rated power kW": 132}},
                        {"asset_id": "p1-motor", "kind": "equipment", "name": "Motor", "parent_id": "p1"}):
                st, r = await s.call("POST", "/api/assets", body=doc)
                assert ok(st), r
            st, r = await s.call("POST", "/api/assets", body={"asset_id": "p1", "kind": "equipment", "name": "again", "parent_id": "line-1"})
            assert st == 409
            st, r = await s.call("POST", "/api/assets", body={"asset_id": "Bad Id", "kind": "equipment", "name": "x", "parent_id": "line-1"})
            assert st == 422 and "asset_id" in r["error"]["message"]
            # bindings: only configured tags, each tag on one asset, live values in the detail
            st, r = await s.call("PUT", "/api/assets/p1/tags", body={"tags": [{"role": "flow", "tag_id": "ps-west.pump.flow"},
                                                                             {"role": "running", "tag_id": "ps-west.pump.p1-running"}]})
            assert st == 200 and len(r["tag_bindings"]) == 2
            st, r = await s.call("PUT", "/api/assets/line-1/tags", body={"tags": [{"role": "x", "tag_id": "ps-west.nope"}]})
            assert st == 422 and "not configured" in r["error"]["message"]
            st, r = await s.call("PUT", "/api/assets/p1/tags", body={"tags": [{"role": "a", "tag_id": "ps-west.pump.flow"}, {"role": "a", "tag_id": "ps-west.pump.p1-running"}]})
            assert st == 422 and "twice" in r["error"]["message"]
            for _ in range(50):
                st, d = await s.call("GET", "/api/assets/p1", token="t-view")
                if all(b["q"] == 192 for b in d["tag_bindings"]):
                    break
                await asyncio.sleep(0.2)
            flow = next(b for b in d["tag_bindings"] if b["role"] == "flow")
            assert flow["q"] == 192 and 100 < flow["v"] < 400 and flow["unit"] == "m3/h"
            assert [c["asset_id"] for c in d["children"]] == ["p1-motor"] and d["attrs"]["Rated power kW"] == 132
            # binding a tag to a second asset moves it
            st, r = await s.call("PUT", "/api/assets/line-1/tags", body={"tags": [{"role": "line_flow", "tag_id": "ps-west.pump.flow"}]})
            assert st == 200
            st, d = await s.call("GET", "/api/assets/p1", token="t-view")
            assert [b["role"] for b in d["tag_bindings"]] == ["running"]
            # move: rules and loops
            st, r = await s.call("PUT", "/api/assets/house", body={"parent_id": "p1"})
            assert st == 422
            st, r = await s.call("PUT", "/api/assets/p1", body={"parent_id": "p1-motor"})
            assert st == 422 and "loop" in r["error"]["message"]
            st, r = await s.call("POST", "/api/assets", body={"asset_id": "line-2", "kind": "unit", "name": "Line 2", "parent_id": "house"})
            st, r = await s.call("PUT", "/api/assets/p1", body={"parent_id": "line-2", "name": "Pump P-101A"})
            assert st == 200 and r["path"][-1]["asset_id"] == "line-2" and r["name"] == "Pump P-101A"
            st, r = await s.call("PUT", "/api/assets/house", body={"kind": "unit"})
            assert st == 422
            # roles
            st, _ = await s.call("POST", "/api/assets", token="t-view", body={"kind": "enterprise", "name": "x"})
            assert st == 403
            st, _ = await s.call("DELETE", "/api/assets/house", token="t-eng")
            assert st == 403
            st, r = await s.call("DELETE", "/api/assets/house", token="t-admin")
            assert st == 409 and r["error"]["code"] == "HAS_CHILDREN"
            # export, then CSV import of a second site, then replace with the export
            st, exp = await s.call("GET", "/api/assets-export", token="t-view")
            assert st == 200 and len(exp["assets"]) == 7 and any(a.get("tags") for a in exp["assets"])
            csv = ("asset_id;parent_id;kind;name;description;tags;Manufacturer\n"
                   "ps-east;acme;site;Pump Station East;;;\n"
                   "ps-east-house;ps-east;area;Pump house;;;\n"
                   "ps-east-p1;ps-east-house;equipment;Pump E-1;spare;running=ps-west.pump.p1-running;KSB\n")
            st, r = await s.call("POST", "/api/assets-import", body={"csv": csv})
            assert st == 200 and r == {"imported": 3, "deleted": 0}, r
            st, d = await s.call("GET", "/api/assets/ps-east-p1", token="t-view")
            assert d["attrs"] == {"Manufacturer": "KSB"} and d["tag_bindings"][0]["role"] == "running"
            st, r = await s.call("POST", "/api/assets-import", body={"csv": "asset_id,kind,name,parent_id\nq1,equipment,Q,nowhere\nq2,planet,Q,\n"})
            assert st == 422 and "planet" in r["error"]["details"][0]
            st, r = await s.call("POST", "/api/assets-import", body={**exp, "mode": "replace"})
            assert st == 200 and r["deleted"] == 3
            st, tree = await s.call("GET", "/api/assets", token="t-view")
            assert tree["count"] == 7 and {k["id"] for k in tree["kinds"]} == {"enterprise", "site", "area", "unit", "equipment"}
            st, r = await s.call("DELETE", "/api/assets/house?recursive=1", token="t-admin")
            assert st == 200 and r["deleted"] == 5
            st, audit = await s.call("GET", "/api/audit", token="t-admin")
            assert any(a["action"] == "assets.save" for a in audit)
    asyncio.run(run())


def test_asset_model_on_postgres():
    """The same rules, bindings, import and the 10,000-asset gate on PostgreSQL + TimescaleDB (CI)."""
    import os
    dsn = os.environ.get("OPCARE_TEST_PG_DSN")
    if not dsn:
        pytest.skip("set OPCARE_TEST_PG_DSN (CI runs this against PostgreSQL + TimescaleDB)")
    pytest.importorskip("psycopg")

    async def run():
        async with Stack(dsn) as s:
            await s.store.run(s.store._x, "DELETE FROM asset_tags")
            await s.store.run(s.store._x, "DELETE FROM assets")
            await s.pump_source()
            for doc in ({"asset_id": "pg-site", "kind": "site", "name": "PG site", "attrs": {"Region": "Giza"}},
                        {"asset_id": "pg-area", "kind": "area", "name": "Area", "parent_id": "pg-site"},
                        {"asset_id": "pg-pump", "kind": "equipment", "name": "Pump", "parent_id": "pg-area"}):
                st, r = await s.call("POST", "/api/assets", body=doc)
                assert st == 201, r
            st, r = await s.call("POST", "/api/assets", body={"asset_id": "bad", "kind": "unit", "name": "x", "parent_id": "pg-site"})
            assert st == 422
            st, r = await s.call("PUT", "/api/assets/pg-pump/tags", body={"tags": [{"role": "flow", "tag_id": "ps-west.pump.flow"}]})
            assert st == 200 and r["tag_bindings"][0]["unit"] == "m3/h"
            st, r = await s.call("PUT", "/api/assets/pg-area", body={"parent_id": "pg-pump"})
            assert st == 422
            st, d = await s.call("GET", "/api/assets/pg-site", token="t-view")
            assert d["attrs"] == {"Region": "Giza"} and [c["asset_id"] for c in d["children"]] == ["pg-area"]
            model = big_model()
            st, r = await s.call("POST", "/api/assets-import", body={**model, "mode": "replace"})
            assert st == 200 and r["deleted"] == 3, r
            t0 = time.perf_counter()
            st, tree = await s.call("GET", "/api/assets", token="t-view")
            ms = (time.perf_counter() - t0) * 1000
            assert tree["count"] == len(model["assets"]) and ms < 2000, f"{ms:.0f} ms"
            st, r = await s.call("DELETE", "/api/assets/corp?recursive=1", token="t-admin")
            assert st == 200 and r["deleted"] == len(model["assets"])
    asyncio.run(run())


def big_model(n_sites: int = 10, areas: int = 4, units: int = 5, equip: int = 49) -> dict:
    """1 enterprise + 10 sites × 4 areas × 5 units × 49 pieces of equipment = 10,051 assets."""
    out = [{"asset_id": "corp", "kind": "enterprise", "name": "Corp"}]
    for s in range(n_sites):
        out.append({"asset_id": f"s{s}", "parent_id": "corp", "kind": "site", "name": f"Site {s}"})
        for a in range(areas):
            out.append({"asset_id": f"s{s}a{a}", "parent_id": f"s{s}", "kind": "area", "name": f"Area {a}"})
            for u in range(units):
                out.append({"asset_id": f"s{s}a{a}u{u}", "parent_id": f"s{s}a{a}", "kind": "unit", "name": f"Line {u}"})
                for e in range(equip):
                    out.append({"asset_id": f"s{s}a{a}u{u}e{e}", "parent_id": f"s{s}a{a}u{u}", "kind": "equipment", "name": f"Motor {e:02d}",
                                "attrs": {"Serial": f"SN-{s}{a}{u}{e:03d}"}})
    return {"assets": out}


def test_ten_thousand_assets_load_in_under_two_seconds():
    async def run():
        async with Stack() as s:
            model = big_model()
            assert len(model["assets"]) > 10000
            st, r = await s.call("POST", "/api/assets-import", body=model)
            assert st == 200 and r["imported"] == len(model["assets"])
            t0 = time.perf_counter()
            st, tree = await s.call("GET", "/api/assets", token="t-view")
            ms = (time.perf_counter() - t0) * 1000
            assert st == 200 and tree["count"] == len(model["assets"])
            assert ms < 2000, f"GET /api/assets took {ms:.0f} ms"
            t0 = time.perf_counter()
            st, d = await s.call("GET", "/api/assets/s9a3u4e48", token="t-view")
            assert st == 200 and len(d["path"]) == 4 and (time.perf_counter() - t0) < 2
    asyncio.run(run())


def test_screens_model_a_pump_station_in_a_browser():
    pw = pytest.importorskip("playwright.async_api")

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            await s.pump_source()
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1440, "height": 1000})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(s.base)
            await pg.fill("#login-user", "admin")
            await pg.fill("#login-pass", ADMIN_PW)
            await pg.click("#login-btn")
            await pg.wait_for_selector("#source-list")
            await pg.click("#tab-assets")
            await pg.wait_for_selector("#add-top")

            async def add(kind, name, attrs=()):
                await pg.select_option("#f-kind", kind)
                await pg.fill("#f-name", name)
                for i, (k, v) in enumerate(attrs):
                    await pg.fill(f"#a-name-{i}", k)
                    await pg.locator("#asset-form tbody tr").nth(i).locator("input").nth(1).fill(v)
                await pg.click("#save-asset")
                await pg.wait_for_selector(f"#a-name:has-text('{name}')")

            await pg.click("#add-top")
            await add("site", "Pump Station West", [("Location", "6th of October City")])
            for kind, name, attrs in (("area", "Pump house", ()), ("unit", "Pumping line 1", ()),
                                      ("equipment", "Pump P-101", [("Manufacturer", "Grundfos"), ("Rated power kW", "132")])):
                await pg.click("#add-child")
                await add(kind, name, attrs)
            assert "132" in await pg.locator("#asset-detail").inner_text()
            await pg.click("#bind-tags")
            await pg.fill("#tag-search", "flow")
            await pg.click("[data-tag='ps-west.pump.flow']")
            await pg.fill("#tag-search", "running")
            await pg.click("[data-tag='ps-west.pump.p1-running']")
            await pg.click("#save-tags")
            await pg.wait_for_selector("#asset-tags .q-good", timeout=15000)
            text = await pg.locator("#asset-tags").inner_text()
            assert "ps-west.pump.flow" in text and "m3/h" in text and "running" in text
            tree = await pg.locator("#asset-tree").inner_text()
            assert "Pump station west".lower() in tree.lower() and "Pump P-101" in tree
            # search and breadcrumbs
            await pg.fill("#asset-search", "grundfos")
            await pg.wait_for_selector("#asset-tree li[data-id='pump-p-101']")
            await pg.fill("#asset-search", "")
            await pg.click("#asset-detail .crumbs a:has-text('Pump house')")
            await pg.wait_for_selector("#a-name:has-text('Pump house')")
            # 10,000 assets: the screen opens in under 2 s
            st, r = await s.call("POST", "/api/assets-import", body=big_model())
            assert st == 200
            await pg.goto(s.base + "/#live")
            await pg.wait_for_selector("#source-list")
            t0 = time.perf_counter()
            await pg.click("#tab-assets")
            await pg.wait_for_function("document.querySelectorAll('#asset-tree li.node').length > 10 && document.getElementById('tree-ms')")
            ms = (time.perf_counter() - t0) * 1000
            assert ms < 2000, f"the Assets screen took {ms:.0f} ms with 10,000 assets"
            await pg.fill("#asset-search", "SN-934048")
            await pg.wait_for_selector("#asset-tree li[data-id='s9a3u4e48']", timeout=3000)
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())


def test_hosted_demo_assets_screen(tmp_path):
    """The hosted demo (no server; tools/demo/web/mock-backend.js) shows the seeded plant and keeps the same rules."""
    pw = pytest.importorskip("playwright.async_api")
    import importlib.util
    spec = importlib.util.spec_from_file_location("build_web_demo", ROOT / "tools" / "demo" / "build_web_demo.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    page_file = tmp_path / "demo.html"
    page_file.write_text("<!DOCTYPE html><html><head><meta charset='utf-8'></head><body>" + mod.build() + "</body></html>", encoding="utf-8")

    async def run():
        async with pw.async_playwright() as p:
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1440, "height": 1000})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(page_file.as_uri())
            if await pg.locator("#login-user").is_visible():
                await pg.fill("#login-user", "admin")
                await pg.fill("#login-pass", "Opcare@2026")
                await pg.click("#login-btn")
            await pg.wait_for_selector("#source-list")
            await pg.click("#tab-assets")
            await pg.wait_for_selector("#asset-tree li[data-id='ss-giza-220kv']")
            await pg.fill("#asset-search", "incomer")
            await pg.click("#asset-tree li[data-id='giza-incomer'] .node-btn")
            await pg.wait_for_selector("#asset-tags .q-good", timeout=15000)
            assert "active power" in (await pg.locator("#asset-tags").inner_text()).lower()
            r = await pg.evaluate("""async () => { const t = sessionStorage.getItem('opcare-token') || localStorage.getItem('opcare-token');
                const res = await fetch('/api/assets', {method: 'POST', headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + t},
                  body: JSON.stringify({kind: 'equipment', name: 'Loose', parent_id: 'ss-giza-220kv'})}); return res.status; }""")
            assert r in (401, 422)
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())
