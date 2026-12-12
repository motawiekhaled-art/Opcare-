"""Medical sources through the platform — HL7 v2 (MLLP), ASTM / LIS2-A2, IEEE 11073 SDC and FHIR R4: test, browse,
save, live values and read_now through the edge agent with the simulated gateway, analyzer, SDC monitor and FHIR
server; patient identifiers never reach the platform (spec 14a); plus the configuration screens in a real browser
(skipped without Playwright).

Run from the repository root:  python -m pytest platform/tests/test_medical_sources.py -q
"""
import asyncio
import json
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "connectors/hl7", "connectors/astm", "connectors/sdc", "connectors/fhir",
          "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))
os.environ["no_proxy"] = os.environ["NO_PROXY"] = ",".join(filter(None, [os.environ.get("NO_PROXY"), "127.0.0.1", "localhost"]))

import pytest  # noqa: E402
import uvicorn  # noqa: E402

from astm_analyzer import AstmAnalyzer  # noqa: E402
from astm_connector import AstmConnector  # noqa: E402
from daq_platform.api import create_app  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from edge_agent import LocalAgent  # noqa: E402
from fhir_connector import FhirConnector  # noqa: E402
from fhir_server import FhirServer  # noqa: E402
from hl7_connector import Hl7Connector  # noqa: E402
from hl7_gateway import Hl7Gateway  # noqa: E402
from sdc_connector import SdcConnector  # noqa: E402
from sdc_connector import soap as sdc_soap  # noqa: E402
from sdc_monitor import SdcMonitor  # noqa: E402
from test_config_screens import TOKENS, VALIDATOR, free_port, http  # noqa: E402

PATIENT_DATA = ["MRN1001", "MRN1002", "Doe", "Hassan", "PID12345", "Ibrahim", "19810302", "19720314", "pat-1001", "pat-1002"]
MED = {"hl7", "astm", "sdc", "fhir"}


class Stack:
    """Monitor gateway + analyzer (both push to the ports the sources listen on) + SDC monitor + FHIR server +
    agent + platform + HTTP server, like the demo."""

    async def __aenter__(self):
        self.hl7_port, self.astm_port = free_port(), free_port()
        self.gateway, self.analyzer = Hl7Gateway(period_s=1), AstmAnalyzer(period_s=1)
        self.tasks = [asyncio.create_task(self.gateway.push_to("127.0.0.1", self.hl7_port)),
                      asyncio.create_task(self.analyzer.send_to_host("127.0.0.1", self.astm_port))]
        self.monitor = await SdcMonitor().start()
        self.old_discovery, sdc_soap.DISCOVERY = sdc_soap.DISCOVERY, ("127.0.0.1", self.monitor.discovery_port)
        self.fhir = FhirServer(auth="bearer", period_s=2).start()
        self.bus, self.store = InMemoryBus(), Store("sqlite://:memory:")
        self.platform = Platform(self.store, self.bus, VALIDATOR, available_types=MED, secrets_dir=pathlib.Path(tempfile.mkdtemp()))
        await self.platform.start()
        self.agent = LocalAgent(self.bus, {"hl7": Hl7Connector, "astm": AstmConnector, "sdc": SdcConnector, "fhir": FhirConnector}, VALIDATOR,
                                secrets_dir=self.platform.secrets_dir)
        await self.agent.start()
        self.demo = {"site": "hq-cairo", "devices": [
            {"type": "hl7", "name": "ICU monitor gateway (HL7 v2)", "bind_port": self.hl7_port, "bind_host": "127.0.0.1",
             "senders": [{"id": "icu-gateway", "host": "127.0.0.1", "name": "ICU gateway"}], "time_zone": "Africa/Cairo", "description": "ICU"},
            {"type": "astm", "name": "Chemistry analyzer (ASTM)", "bind_port": self.astm_port, "bind_host": "127.0.0.1",
             "senders": [{"id": "cobas", "host": "127.0.0.1", "name": "cobas"}], "time_zone": "Africa/Cairo", "description": "lab"},
            {"type": "sdc", "name": "ICU Bed 1 monitor (SDC)", "devices": [{"id": "bed1-monitor", "epr": self.monitor.epr, "name": "ICU Bed 1 monitor"}],
             "description": "SDC"},
            {"type": "fhir", "name": "Hospital FHIR server (vitals)", "base_url": self.fhir.base_url, "auth": "bearer", "secrets": {"token": "tok-fhir"},
             "searches": [{"id": "icu-vitals", "params": {"category": "vital-signs", "device": "Device/monitor-1"}, "mode": "latest", "scan_ms": 2000}],
             "description": "FHIR"}]}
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
        for t in self.tasks:
            t.cancel()
        await self.agent.stop()
        await self.platform.stop()
        self.monitor.stop()
        self.fhir.stop()
        sdc_soap.DISCOVERY = self.old_discovery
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


def base(sid, typ, name, conn, points, acq=None):
    return {"site": "hq-cairo", "source_id": sid, "name": name, "type": typ, "enabled": True, "connection": conn,
            "acquisition": {"batch_max_ms": 200, "integrity_s": 0, "default_scan_ms": 1000, **(acq or {})},
            "points": [{"tag_id": f"hq-cairo.{sid}.{t}", "address": a, "data_type": d} for t, a, d in points]}


def configs(s: Stack) -> dict:
    return {
        "hl7": base("icu", "hl7", "ICU gateway", {"bind_host": "127.0.0.1", "bind_port": s.hl7_port, "senders": [{"id": "gw", "host": "127.0.0.1"}]},
                    [("bed1-hr", {"code": "147842", "location": "ICU^^Bed 1"}, "float"),
                     ("bed2-spo2", {"code": "150456", "location": "ICU^^Bed 2"}, "float")]),
        "astm": base("lab", "astm", "Chemistry analyzer", {"transport": "tcp_listen", "bind_host": "127.0.0.1", "bind_port": s.astm_port,
                                                           "senders": [{"id": "cobas", "host": "127.0.0.1"}]},
                     [("glucose", {"test": "GLU"}, "float"), ("glucose-flag", {"test": "GLU", "field": "abnormal_flag"}, "string")]),
        "sdc": base("or3", "sdc", "Bed 1 SDC monitor", {"devices": [{"id": "mon", "epr": s.monitor.epr}]},
                    [("hr", {"device": "mon", "handle": "hr"}, "float"), ("spo2", {"device": "mon", "handle": "spo2"}, "float")]),
        "fhir": base("ehr", "fhir", "FHIR vitals", {"base_url": s.fhir.base_url, "auth": "bearer", "token_ref": "ehr-token"},
                     [("hr", {"search": "v", "code": "http://loinc.org|8867-4"}, "float"),
                      ("bp-sys", {"search": "v", "code": "85354-9", "component": "8480-6"}, "float")],
                     {"default_scan_ms": 2000, "searches": [{"id": "v", "params": {"category": "vital-signs", "device": "Device/monitor-1"}}]})}


def test_medical_sources_test_browse_save_values_without_patient_data():
    async def run():
        async with Stack() as s:
            _, cat = await s.call("GET", f"{s.base}/api/catalog", "t-view")
            assert cat["available"] == ["astm", "fhir", "hl7", "sdc"]
            med = next(t for t in cat["types"] if t["id"] == "med")
            status = {p["name"]: p["status"] for p in med["protocols"]}
            assert status == {"HL7 v2 (MLLP)": "available", "IEEE 11073 SDC": "available", "ASTM / LIS2-A2 (laboratory analyzers)": "available",
                              "HL7 FHIR R4 (REST)": "available", "DICOM (PACS, modalities, worklists)": "specified"}, status   # dicom is not run here
            assert (await s.call("PUT", f"{s.base}/api/secrets/ehr-token", "t-eng", {"value": "tok-fhir"}))[0] in (200, 204)
            cfgs = configs(s)

            # pull sources: test and browse before saving
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", cfgs["sdc"])
            dev = res["result"]["devices"][0]
            assert st == 200 and dev["ok"] and dev["info"]["metrics"] >= 6, dev
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": cfgs["sdc"]})
            assert st == 200 and [i["path"] for i in res["result"]["items"]] == ["mon"]
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": cfgs["sdc"], "path": "mon"})
            handles = {i["address"]["handle"] for i in res["result"]["items"]}
            assert {"hr", "spo2", "nibp.sys", "ac.hr.hi"} <= handles, handles
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", cfgs["fhir"])
            dev = res["result"]["devices"][0]
            assert st == 200 and dev["ok"] and dev["info"]["fhir_version"].startswith("4.0"), dev
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": cfgs["fhir"], "address": "Observation?category=vital-signs"})
            items = res["result"]["items"]
            assert st == 200 and items and items[0]["search_entry"]["params"] == {"category": "vital-signs"}
            assert all(i["info"]["patient"].startswith("p-") for i in items if "patient" in i["info"]), items[0]

            # push sources: the port is checked, nothing is listened on until the source is saved
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", cfgs["hl7"])
            assert st == 200 and res["result"]["devices"][0]["ok"], res
            for typ in ("hl7", "astm", "sdc", "fhir"):
                assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", cfgs[typ]))[0] == 201, typ
            good = await s.good_values("icu", 2)
            assert 60 < good["hq-cairo.icu.bed1-hr"] < 100 and 90 < good["hq-cairo.icu.bed2-spo2"] <= 100
            good = await s.good_values("lab", 2)
            assert good["hq-cairo.lab.glucose"] > 0 and isinstance(good["hq-cairo.lab.glucose-flag"], str)
            good = await s.good_values("or3", 2)
            assert 50 < good["hq-cairo.or3.hr"] < 130
            good = await s.good_values("ehr", 2)
            assert 100 < good["hq-cairo.ehr.bp-sys"] < 140

            # browse what the gateway sent, on the running source; read_now by address
            st, res = await s.call("POST", f"{s.base}/api/sources-browse?mode=update&source_id=icu", "t-eng", {"config": cfgs["hl7"]})
            folders = [i["path"] for i in res["result"]["items"]]
            assert st == 200 and "gw/ICU^^Bed 1" in folders, folders
            st, res = await s.call("POST", f"{s.base}/api/sources-browse?mode=update&source_id=icu", "t-eng", {"config": cfgs["hl7"], "path": "gw/ICU^^Bed 2"})
            names = {i["name"] for i in res["result"]["items"]}
            assert "MDC_PRESS_BLD_NONINV_SYS" in names, names
            st, res = await s.call("POST", f"{s.base}/api/sources/icu/admin/read_now", "t-eng",
                                   {"addresses": [{"address": {"code": "151562", "location": "ICU^^Bed 1"}, "data_type": "float"}]})
            assert st == 200 and 8 < res["result"]["values"][0]["v"] < 30, res

            # patient identifiers, names and birth dates never reach the platform
            await asyncio.sleep(2)
            _, tags = await s.call("GET", f"{s.base}/api/tags", "t-view")
            _, events = await s.call("GET", f"{s.base}/api/events?limit=1000", "t-view")
            text = json.dumps(tags) + json.dumps(events)
            assert not [x for x in PATIENT_DATA if x in text]
            assert {m for m, _ in s.fhir.requests} <= {"GET", "POST"}               # POST only to /token (none with bearer)
    asyncio.run(run())


def test_screens_create_medical_sources_in_a_browser():
    pw = pytest.importorskip("playwright.async_api")

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1440, "height": 1000})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(f"{s.base}/?token=t-eng")
            await pg.wait_for_selector("#source-list")

            async def start(proto):
                await pg.goto(f"{s.base}/#new-source")
                await pg.click(".type:has-text('Medical')")
                await pg.click(f".proto:has-text('{proto}')")
                await pg.click("#next")

            # HL7: demo settings, port check, save; then edit, browse what arrived, add values
            await start("HL7 v2")
            await pg.locator(".demo-dev:has-text('ICU monitor gateway') button").click()
            assert await pg.locator("#f-privacy").input_value() == "pseudonymize"
            await pg.click("#test-btn")
            await pg.wait_for_selector(".test-results .q-good", timeout=15000)
            await pg.click("#next")
            assert await pg.locator("#discover").is_disabled()                    # pushed data: save first
            await pg.click("#add-tag")
            await pg.fill("#p-code-0", "147842")
            await pg.fill("#p-loc-0", "ICU^^Bed 1")
            await pg.click("#next")
            await pg.wait_for_selector(".ok-line", timeout=10000)
            assert "listening on TCP 127.0.0.1" in await pg.locator("dl.summary").inner_text()
            await pg.click("#save")
            await pg.wait_for_selector("#view-live:not([hidden])")
            await pg.wait_for_function("[...document.querySelectorAll('#tag-rows tr:not([hidden]) .q-good')].length === 1", timeout=20000)
            await pg.goto(f"{s.base}/#edit-icu-monitor-gateway-hl7-v2")
            await pg.wait_for_selector("#f-hl7-mode")
            await pg.click("#next")
            await pg.click("#discover")
            await pg.locator(".browse-list tr:has-text('Bed 2') button:has-text('Open')").click()
            await pg.wait_for_selector(".browse-list tr:has-text('MDC_PULS_OXIM_SAT_O2')", timeout=15000)
            await pg.locator(".browse-list tbody tr:has-text('MDC_PULS_OXIM_SAT_O2') button:has-text('Add')").first.click()
            assert await pg.locator(".tags-edit tbody tr").count() == 2
            assert await pg.locator("#p-loc-1").input_value() == "ICU^^Bed 2"

            # SDC: demo settings, test, browse the device's MDIB, add all, save
            await start("SDC")
            await pg.locator(".demo-dev:has-text('ICU Bed 1 monitor') button").click()
            await pg.click("#test-btn")
            await pg.wait_for_selector(".test-results .q-good", timeout=15000)
            assert "metric(s)" in await pg.locator(".test-results").inner_text()
            await pg.click("#next")
            await pg.click("#discover")
            await pg.locator(".browse-list tr:has-text('ICU Bed 1 monitor') button:has-text('Open')").first.click()
            await pg.wait_for_selector("#add-all", timeout=15000)
            await pg.click("#add-all")
            n = await pg.locator(".tags-edit tbody tr").count()
            assert n >= 8, n
            await pg.click("#next")
            await pg.wait_for_selector(".ok-line", timeout=10000)
            await pg.click("#save")
            await pg.wait_for_selector("#view-live:not([hidden])")
            await pg.wait_for_function("[...document.querySelectorAll('#tag-rows tr:not([hidden]) .q-good')].length >= 6", timeout=20000)

            # FHIR: demo settings, test, try a search, add a value from it (the search is added), save
            await start("FHIR")
            await pg.locator(".demo-dev:has-text('Hospital FHIR server') button").click()
            await pg.click("#test-btn")
            await pg.wait_for_selector(".test-results .q-good", timeout=15000)
            assert "FHIR 4.0" in await pg.locator(".test-results").inner_text()
            await pg.click("#next")
            assert await pg.locator("#fs-id-0").input_value() == "icu-vitals"
            await pg.fill("#try-search", "Observation?category=vital-signs&device=Device/monitor-2")
            await pg.click("#try-search-btn")
            await pg.wait_for_selector(".browse-list tr:has-text('Systolic blood pressure')", timeout=15000)
            await pg.locator(".browse-list tbody tr:has-text('Systolic blood pressure') button:has-text('Add')").first.click()
            assert await pg.locator("#fs-id-1").count() == 1                      # the tried search became a search
            await pg.click("#next")
            await pg.wait_for_selector(".ok-line", timeout=10000)
            await pg.click("#save")
            await pg.wait_for_selector("#view-live:not([hidden])")
            await pg.wait_for_function("[...document.querySelectorAll('#tag-rows tr:not([hidden]) .q-good')].length === 1", timeout=20000)

            # ASTM screens: the serial line shows its settings
            await start("ASTM")
            await pg.select_option("#f-astm-transport", "serial")
            assert await pg.locator("#f-baud").input_value() == "9600"
            assert await pg.locator("#add-sender").count() == 0
            await pg.goto(f"{s.base}/#sources")
            await pg.wait_for_selector("tr[data-source='hospital-fhir-server-vitals']")
            text = await pg.locator("#sources-table").inner_text()
            assert "HL7 v2 · port" in text and "SDC · 1 device(s)" in text and "FHIR · 127.0.0.1" in text
            assert errors == []
            await browser.close()
    asyncio.run(run())
