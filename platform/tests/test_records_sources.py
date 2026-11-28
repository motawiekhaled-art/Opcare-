"""Record sources through the platform — REST API, exported files and SQL databases: test, browse, save, live
values and read_now through the edge agent, with the demo's simulated portal and exports folder; plus the
configuration screens in a real browser (skipped without Playwright). SQL runs when OPCARE_SQL_POSTGRESQL is set
(connectors/sql/tests/dbsetup.py; the Linux CI job has TimescaleDB).

Run from the repository root:  python -m pytest platform/tests/test_records_sources.py -q
"""
import asyncio
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "connectors/sql", "connectors/rest", "connectors/file",
          "connectors/sql/tests", "tools/simulators", "tools/demo"):
    sys.path.insert(0, str(ROOT / p))
os.environ["no_proxy"] = os.environ["NO_PROXY"] = ",".join(filter(None, [os.environ.get("NO_PROXY"), "127.0.0.1", "localhost"]))

import pytest  # noqa: E402
import uvicorn  # noqa: E402

import dbsetup  # noqa: E402
from daq_platform.api import create_app  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from edge_agent import LocalAgent  # noqa: E402
from file_connector import FileConnector  # noqa: E402
from rest_connector import RestConnector  # noqa: E402
from sql_connector import SqlConnector  # noqa: E402
from test_config_screens import TOKENS, VALIDATOR, free_port, http  # noqa: E402

PG = dbsetup.settings("postgresql")


class Stack:
    """Plant portal REST API + exports folder + agent + platform + HTTP server, like the demo."""

    async def __aenter__(self):
        import run_demo
        self.api = run_demo.demo_rest_api(0).start()
        self.exports = run_demo.demo_exports(pathlib.Path(tempfile.mkdtemp()) / "exports")
        self.drive = asyncio.create_task(run_demo.drive_exports(self.exports))
        self.bus, self.store = InMemoryBus(), Store("sqlite://:memory:")
        self.platform = Platform(self.store, self.bus, VALIDATOR, available_types={"sql", "rest", "file"},
                                 secrets_dir=pathlib.Path(tempfile.mkdtemp()))
        await self.platform.start()
        self.agent = LocalAgent(self.bus, {"sql": SqlConnector, "rest": RestConnector, "file": FileConnector}, VALIDATOR,
                                secrets_dir=self.platform.secrets_dir)
        await self.agent.start()
        devices = [
            {"type": "rest", "name": "Tank farm portal (REST API)", "base_url": f"http://127.0.0.1:{self.api.port}", "auth": "api_key",
             "connection": {"api_key_name": "X-API-Key", "api_key_in": "header"}, "secrets": {"api-key": run_demo.REST_DEMO_KEY},
             "requests": [{"id": "plant", "path": "/api/v1/plant", "scan_ms": 2000},
                          {"id": "tags", "path": "/api/v1/tags.csv", "format": "csv", "decimal": ",", "scan_ms": 2000}],
             "description": "portal"},
            {"type": "file", "name": "Lab and logger exports (folder)", "kind": "local", "root": str(self.exports), "time_zone": "Africa/Cairo",
             "files": [{"id": "lab", "pattern": "lims/results_*.csv", "delimiter": ";", "decimal": ",", "skip_rows": 2, "encoding": "utf-8-sig",
                        "key_column": "parameter", "value_column": "result", "time_column": "time", "time_format": "%d.%m.%Y %H:%M:%S", "scan_ms": 2000},
                       {"id": "logger", "pattern": "logger/*.log", "mode": "new_rows", "key_column": "tag", "value_column": "value",
                        "time_column": "ts", "scan_ms": 2000},
                       {"id": "weather", "pattern": "weather.json", "format": "json", "time_column": "/time", "scan_ms": 2000}],
             "description": "exports"}]
        if PG:
            devices.append({"type": "sql", "name": "Plant database", "engine": "postgresql", "engine_label": "PostgreSQL",
                            "host": PG["host"], "port": PG["port"], "database": PG["database"], "username": PG["user"], "password": PG["password"],
                            "description": "tanks, tag values, events"})
        self.demo = {"site": "hq-cairo", "devices": devices}
        self.port = free_port()
        self.server = uvicorn.Server(uvicorn.Config(create_app(self.platform, TOKENS, demo_info=self.demo),
                                                    host="127.0.0.1", port=self.port, log_level="error"))
        self.srv = asyncio.create_task(self.server.serve())
        while not self.server.started:
            await asyncio.sleep(0.05)
        self.base = f"http://127.0.0.1:{self.port}"
        return self

    async def __aexit__(self, *exc):
        self.server.should_exit = True
        await asyncio.gather(self.srv, return_exceptions=True)
        self.drive.cancel()
        await self.agent.stop()
        await self.platform.stop()
        self.api.stop()
        self.store.close()

    async def call(self, *a, **k):
        return await asyncio.to_thread(http, *a, **k)

    async def good_values(self, source: str, n: int, timeout: float = 30) -> dict:
        for _ in range(int(timeout * 5)):
            _, tags = await self.call("GET", f"{self.base}/api/tags?source={source}", "t-view")
            good = {t["tag_id"]: t["v"] for t in tags if t["q"] == 192}
            if len(good) >= n:
                return good
            await asyncio.sleep(0.2)
        raise AssertionError(f"{source}: {len(good)} of {n} good values: {tags}")


def rest_cfg(port: int) -> dict:
    return {"site": "hq-cairo", "source_id": "portal", "name": "Tank farm portal", "type": "rest", "enabled": True,
            "connection": {"base_url": f"http://127.0.0.1:{port}", "auth": "api_key", "api_key_name": "X-API-Key",
                           "api_key_in": "header", "api_key_ref": "portal-api-key"},
            "acquisition": {"batch_max_ms": 200, "integrity_s": 0, "default_scan_ms": 2000,
                            "requests": [{"id": "plant", "path": "/api/v1/plant"}, {"id": "tags", "path": "/api/v1/tags.csv", "format": "csv", "decimal": ","}]},
            "points": [{"tag_id": "hq-cairo.portal.t1-level", "address": {"request": "plant", "pointer": "/tanks/[id=T1]/level_m",
                                                                          "time_pointer": "/tanks/[id=T1]/updated"}, "data_type": "float", "unit": "m"},
                       {"tag_id": "hq-cairo.portal.p101", "address": {"request": "plant", "pointer": "/pumps/P101/running"}, "data_type": "bool"},
                       {"tag_id": "hq-cairo.portal.fic101", "address": {"request": "tags", "pointer": "/[tag=FIC101.PV]/value"}, "data_type": "float"}]}


def file_cfg(root: str) -> dict:
    return {"site": "hq-cairo", "source_id": "exports", "name": "Lab exports", "type": "file", "enabled": True,
            "connection": {"kind": "local", "root": root, "time_zone": "Africa/Cairo"},
            "acquisition": {"batch_max_ms": 200, "integrity_s": 0, "default_scan_ms": 2000, "files": [
                {"id": "lab", "pattern": "lims/results_*.csv", "delimiter": ";", "decimal": ",", "skip_rows": 2, "encoding": "utf-8-sig",
                 "key_column": "parameter", "value_column": "result", "time_column": "time", "time_format": "%d.%m.%Y %H:%M:%S"},
                {"id": "logger", "pattern": "logger/*.log", "mode": "new_rows", "key_column": "tag", "value_column": "value", "time_column": "ts"},
                {"id": "weather", "pattern": "weather.json", "format": "json", "time_column": "/time"}]},
            "points": [{"tag_id": "hq-cairo.exports.ph", "address": {"file": "lab", "key": "pH"}, "data_type": "float"},
                       {"tag_id": "hq-cairo.exports.fic101", "address": {"file": "logger", "key": "FIC101"}, "data_type": "float"},
                       {"tag_id": "hq-cairo.exports.temp", "address": {"file": "weather", "pointer": "/obs/[name=temp]/value"}, "data_type": "float"}]}


def test_rest_and_file_sources_test_browse_save_values_and_read_now():
    async def run():
        async with Stack() as s:
            _, cat = await s.call("GET", f"{s.base}/api/catalog", "t-view")
            assert cat["available"] == ["file", "rest", "sql"]
            protos = {p["name"]: p for t in cat["types"] for p in t["protocols"]}
            assert protos["Microsoft SQL Server"]["status"] == "available" and protos["SFTP"]["preset"] == {"kind": "sftp"}
            assert (await s.call("PUT", f"{s.base}/api/secrets/portal-api-key", "t-eng", {"value": "opcare-demo-key"}))[0] in (200, 204)
            status, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", rest_cfg(s.api.port))
            dev = res["result"]["devices"][0]
            assert status == 200 and dev["ok"] and dev["info"]["requests"][0].startswith("plant: HTTP 200"), dev
            status, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": rest_cfg(s.api.port), "path": "plant"})
            assert status == 200 and "tanks/[id=T2]/level_m" in [i["name"] for i in res["result"]["items"]]
            status, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng",
                                       {"config": rest_cfg(s.api.port), "address": "/api/v1/alarms?limit=5"})
            assert status == 200 and res["result"]["items"][0]["request"]["query"] == {"limit": "5"}, res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", rest_cfg(s.api.port)))[0] == 201
            good = await s.good_values("portal", 3)
            assert good["hq-cairo.portal.t1-level"] == 3.25 and good["hq-cairo.portal.p101"] is True and good["hq-cairo.portal.fic101"] == 42.5

            status, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", file_cfg(str(s.exports)))
            assert status == 200 and res["result"]["devices"][0]["ok"], res
            status, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": file_cfg(str(s.exports)), "path": "lab"})
            assert [i["name"] for i in res["result"]["items"]] == ["sample", "parameter", "result", "unit", "time"]
            status, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": file_cfg(str(s.exports)), "address": "lims/*.csv"})
            assert status == 200 and res["result"]["items"][0]["file"]["pattern"] == "lims/*.csv"
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", file_cfg(str(s.exports))))[0] == 201
            good = await s.good_values("exports", 3)
            assert 7 < good["hq-cairo.exports.ph"] < 7.5 and 35 < good["hq-cairo.exports.fic101"] < 45
            status, res = await s.call("POST", f"{s.base}/api/sources/exports/admin/read_now", "t-eng",
                                       {"addresses": [{"address": {"file": "lab", "key": "chlorine"}, "data_type": "float"}]})
            assert status == 200 and 0.4 < res["result"]["values"][0]["v"] < 0.6, res
            files = {p.relative_to(s.exports).as_posix() for p in s.exports.rglob("*")}
            assert "logger/plc.log" in files and not any(f.endswith(".tmp") for f in files)
            assert {m for m, _ in s.api.requests} == {"GET"}
    asyncio.run(run())


@pytest.mark.skipif(PG is None, reason="OPCARE_SQL_POSTGRESQL not set (Linux CI job)")
def test_sql_source_through_the_platform():
    schema = dbsetup.setup("postgresql", PG)

    async def run():
        async with Stack() as s:
            assert (await s.call("PUT", f"{s.base}/api/secrets/db-password", "t-eng", {"value": PG["password"]}))[0] in (200, 204)
            cfg = {"site": "hq-cairo", "source_id": "plantdb", "name": "Plant database", "type": "sql", "enabled": True,
                   "connection": {"engine": "postgresql", "host": PG["host"], "port": PG["port"], "database": PG["database"],
                                  "username": PG["user"], "password_ref": "db-password"},
                   "acquisition": {"batch_max_ms": 200, "integrity_s": 0, "default_scan_ms": 2000, "queries": [
                       {"id": "tags", "sql": "SELECT tag, value, quality, ts FROM plant.tag_values", "shape": "narrow",
                        "key_column": "tag", "value_column": "value", "quality_column": "quality", "time_column": "ts"}]},
                   "points": [{"tag_id": "hq-cairo.plantdb.fic101", "address": {"query": "tags", "key": "FIC101.PV"}, "data_type": "float"}]}
            status, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", cfg)
            assert status == 200 and res["result"]["devices"][0]["ok"], res["result"]
            status, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": cfg, "path": f"{schema}/tanks"})
            assert status == 200 and res["result"]["items"][0]["query"]["sql"].startswith('SELECT * FROM "plant"."tanks"')
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", cfg))[0] == 201
            good = await s.good_values("plantdb", 1)
            assert good["hq-cairo.plantdb.fic101"] == 42.5
    asyncio.run(run())


def test_screens_create_rest_and_file_sources_in_a_browser():
    pw = pytest.importorskip("playwright.async_api")

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1440, "height": 1000})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(f"{s.base}/?token=t-eng")
            await pg.wait_for_selector("#source-list")

            # REST: demo settings, test, browse an answer, try a path, save
            await pg.goto(f"{s.base}/#new-source")
            await pg.click(".type:has-text('Web & Cloud')")
            await pg.click(".proto:has-text('REST')")
            await pg.click("#next")
            await pg.locator(".demo-dev:has-text('Tank farm portal') button").click()
            await pg.click("#test-btn")
            await pg.wait_for_selector(".test-results .q-good", timeout=15000)
            assert "plant: HTTP 200" in await pg.locator(".test-results").inner_text()
            await pg.click("#next")
            assert await pg.locator("#r-path-1").input_value() == "/api/v1/tags.csv"
            await pg.click("#discover")
            await pg.locator(".browse-list tr:has-text('plant') button:has-text('Open')").click()
            await pg.wait_for_selector(".browse-list tr:has-text('tanks/[id=T1]/level_m')", timeout=15000)
            await pg.locator(".browse-list tbody tr:has-text('tanks/[id=T1]/level_m') button:has-text('Add')").click()
            await pg.locator(".browse-list tbody tr:has-text('pumps/P101/running') button:has-text('Add')").click()
            await pg.fill("#try-path", "/api/v1/alarms?limit=5")
            await pg.click("#try-path-btn")
            await pg.wait_for_selector(".browse-list tr:has-text('[id=1]/text')", timeout=15000)
            await pg.locator(".browse-list tbody tr:has-text('[id=1]/text') button:has-text('Add')").click()
            assert await pg.locator(".tags-edit tbody tr").count() == 3
            assert await pg.locator("#r-id-2").input_value() == "alarms"                    # the path became a request
            await pg.click("#next")
            await pg.wait_for_selector(".ok-line", timeout=10000)
            assert "GET /api/v1/alarms?limit=5" in await pg.locator("dl.summary").inner_text()
            await pg.click("#save")
            await pg.wait_for_selector("#view-live:not([hidden])")
            await pg.wait_for_function("[...document.querySelectorAll('#tag-rows tr:not([hidden]) .q-good')].length === 3", timeout=20000)

            # Files: demo settings, test, browse the lab export's columns, save
            await pg.goto(f"{s.base}/#new-source")
            await pg.click(".type:has-text('Files')")
            await pg.click(".proto:has-text('Folder')")
            await pg.click("#next")
            await pg.locator(".demo-dev:has-text('Lab and logger exports') button").click()
            await pg.click("#test-btn")
            await pg.wait_for_selector(".test-results .q-good", timeout=15000)
            assert "lab: 1 file(s)" in await pg.locator(".test-results").inner_text()
            await pg.click("#next")
            await pg.click("#discover")
            await pg.locator(".browse-list tr:has-text('lab') button:has-text('Open')").click()
            await pg.wait_for_selector(".browse-list tr:has-text('result')", timeout=15000)
            await pg.locator(".browse-list tbody tr:has-text('result') button:has-text('Add')").first.click()
            await pg.fill("#p-key-0", "pH")
            await pg.click("#add-tag")
            await pg.select_option("#p-file-1", "weather")
            await pg.fill("#p-ptr-1", "/obs/[name=humidity]/value")
            await pg.fill("#find-files", "lims/*.csv")
            await pg.click("#find-files-btn")
            await pg.wait_for_selector("#use-pattern", timeout=15000)
            await pg.click("#next")
            await pg.wait_for_selector(".ok-line", timeout=10000)
            assert "lab: lims/results_*.csv (csv, newest file)" in await pg.locator("dl.summary").inner_text()
            await pg.click("#save")
            await pg.wait_for_selector("#view-live:not([hidden])")
            await pg.wait_for_function("[...document.querySelectorAll('#tag-rows tr:not([hidden]) .q-good')].length === 2", timeout=20000)
            await pg.goto(f"{s.base}/#sources")
            await pg.wait_for_selector("tr[data-source='lab-and-logger-exports-folder']")
            text = await pg.locator("#sources-table").inner_text()
            assert "REST · 127.0.0.1" in text and "Files · " in text

            # SQL screens: the engine choice sets the port; a configuration without queries cannot add tags
            await pg.goto(f"{s.base}/#new-source")
            await pg.click(".type:has-text('Databases')")
            await pg.click(".proto:has-text('Oracle')")
            await pg.click("#next")
            assert await pg.locator("#f-port").input_value() == "1521"
            await pg.select_option("#f-engine", "mysql")
            assert await pg.locator("#f-port").input_value() == "3306"
            assert errors == []
            await browser.close()
    asyncio.run(run())
