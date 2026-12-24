"""Redfish connector tests (spec 15.51): a simulated BMC over HTTPS with a self-signed certificate — session login and
logout, sensors from the older Thermal / Power resources and from the Sensors collection ($expand), summaries, a JSON
pointer, a fan that fails (health and log events), browse, errors, and GET-only traffic.

Independent implementations, when present (CI): the connector reads the DMTF's public-rackmount1 mockup served by
the DMTF Redfish Mockup Server (OPCARE_REDFISH_MOCKUP=http://host:port); the DMTF's python-redfish-library logs in to
our simulator and reads it (OPCARE_REDFISH_LIBRARY=1).

Run from the repository root:  python -m pytest connectors/redfish/tests -q
"""
import asyncio
import os
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/redfish", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk.testing import Harness  # noqa: E402
from redfish_bmc import RedfishBmc  # noqa: E402
from redfish_connector import RedfishConnector  # noqa: E402

SITE = "site-a"


def config(devices: list[dict], points: list, extra: dict | None = None, scan: int = 1000) -> dict:
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "redfish", "name": "Redfish", "enabled": True,
            "connection": {"devices": devices, "username": "root", "password_ref": "bmc-pw", "timeout_ms": 5000, **(extra or {})},
            "acquisition": {"default_scan_ms": scan, "batch_max_ms": 100, "integrity_s": 0},
            "points": [{"tag_id": f"{SITE}.{t}", "address": a, "data_type": dt} for t, a, dt in points]}


def test_legacy_bmc_over_https_with_sessions():
    async def run():
        bmc = await RedfishBmc(style="legacy", fan_fails_after=4).start(tls=True)
        D = "r740"
        pts = [("cpu1", {"device": D, "sensor": "CPU1 Temp"}, "float"), ("cpu1-crit", {"device": D, "sensor": "cpu1 temp", "field": "upper_critical"}, "float"),
               ("fan3", {"device": D, "sensor": "Fan 3"}, "int"), ("fan3-health", {"device": D, "sensor": "Fan 3", "field": "health"}, "string"),
               ("psu1", {"device": D, "sensor": "PS1 Status"}, "float"), ("v12", {"device": D, "sensor": "PS1 Voltage 12V"}, "float"),
               ("health", {"device": D, "summary": "rollup_health"}, "string"), ("health-n", {"device": D, "summary": "rollup_health"}, "int"),
               ("power-state", {"device": D, "summary": "power_state"}, "string"), ("watts", {"device": D, "summary": "power_watts"}, "float"),
               ("capacity", {"device": D, "summary": "power_capacity_watts"}, "float"), ("model", {"device": D, "summary": "model"}, "string"),
               ("fw", {"device": D, "summary": "firmware_version"}, "string"), ("log", {"device": D, "summary": "log_entries"}, "int"),
               ("bios", {"device": D, "resource": "/redfish/v1/Systems/System.Embedded.1", "pointer": "/BiosVersion"}, "string"),
               ("missing", {"device": D, "sensor": "No Such Sensor"}, "float")]
        cfg = config([{"id": D, "url": bmc.url}], pts, {"tls": {"insecure_skip_verify": True}, "log_scan_ms": 5000})
        async with Harness(RedfishConnector(), site=SITE, secrets={"bmc-pw": "calvin\n"}) as h:
            h.config(cfg)
            await h.wait_for(lambda: len(h.mq.latest()) == len(pts), timeout=10, what="all values")
            v = {k.split(".", 1)[1]: x for k, x in h.mq.latest().items()}
            assert 40 < v["cpu1"]["v"] < 60 and v["cpu1"]["q"] == 192 and v["cpu1-crit"]["v"] == 95
            assert v["fan3"]["v"] > 6000 and v["fan3-health"]["v"] == "OK" and 190 < v["psu1"]["v"] < 230 and 12 < v["v12"]["v"] < 12.2
            assert v["health"]["v"] == "OK" and v["health-n"]["v"] == 0 and v["power-state"]["v"] == "On"
            assert 380 < v["watts"]["v"] < 460 and v["capacity"]["v"] == 1100 and v["model"]["v"] == "OPC R740 (simulated)"
            assert v["fw"]["v"] == "7.10.30.00" and v["log"]["v"] == 2 and v["bios"]["v"] == "2.19.1"
            assert v["missing"]["q"] == 4 and v["missing"]["f"] == ["SENSOR_NOT_FOUND"]
            # fan 3 fails: reading uncertain, health Warning, a health event and a new SEL entry as an event
            await h.wait_for(lambda: h.mq.latest()[f"{SITE}.fan3-health"]["v"] == "Warning" and h.mq.latest()[f"{SITE}.health"]["v"] == "Warning",
                             timeout=10, what="fan failure")
            assert h.mq.latest()[f"{SITE}.fan3"]["q"] == 64 and h.mq.latest()[f"{SITE}.fan3"]["f"] == ["HEALTH_WARNING"]
            await h.wait_for(lambda: any(e["type"] == "redfish.log" for e in h.mq.msgs("event")), timeout=10, what="log event")
            ev = {e["type"]: e for e in h.mq.msgs("event") if e["type"].startswith("redfish.")}
            assert ev["redfish.log"]["severity"] == "medium" and "Fan 3" in ev["redfish.log"]["message"]
            assert ev["redfish.health"]["severity"] == "medium" and ev["redfish.health"]["attrs"]["to"] == "Warning"
            assert len([e for e in h.mq.msgs("event") if e["type"] == "redfish.log"]) == 1      # history is not replayed
            # browse: summaries and chassis, then sensors
            top = {i["name"]: i for i in (await h.admin("browse", {"path": D}))["result"]["items"]}
            assert top["Power state"]["address"] == {"device": D, "summary": "power_state"} and "Chassis System.Embedded.1 · Computer System Chassis" in top
            sens = {i["name"]: i for i in (await h.admin("browse", {"path": f"{D}/System.Embedded.1"}))["result"]["items"]}
            assert sens["CPU1 Temp (°C)"]["address"] == {"device": D, "sensor": "CPU1 Temp"} and sens["Fan 1 (rpm)"]["info"]["from"] == "Thermal"
            assert sens["Fan 3 health"]["address"] == {"device": D, "sensor": "Fan 3", "field": "health"}
            t = (await h.admin("test_connection", timeout_ms=20000))["result"]["devices"][0]
            assert t["ok"] and t["info"]["redfish"] == "1.17.0" and t["info"]["sensors"] == 12 and t["info"]["points_found"] == "15 of 16"
            assert h.schema_errors() == []
        assert bmc.writes == [] and bmc.logins >= 1 and bmc.logouts >= 1 and not bmc.sessions             # sessions closed again
        assert {m for m, _ in bmc.requests} <= {"GET", "POST", "DELETE"}
        bmc.stop()
    asyncio.run(run())


def test_sensors_collection_with_expand_and_basic_auth():
    async def run():
        bmc = await RedfishBmc(style="sensors").start()
        pts = [("cpu1", {"device": "a", "sensor": "CPU1Temp"}, "float"), ("inlet", {"device": "a", "sensor": "System Board Inlet Temp"}, "float"),
               ("fan1", {"device": "a", "sensor": "Fan1"}, "int"), ("watts", {"device": "a", "summary": "power_watts"}, "float"),
               ("inlet-warn", {"device": "a", "sensor": "InletTemp", "field": "upper_warning"}, "float")]
        async with Harness(RedfishConnector(), site=SITE, secrets={"bmc-pw": "calvin"}) as h:
            h.config(config([{"id": "a", "url": bmc.url}], pts, {"auth": "basic"}))
            await h.wait_for(lambda: len(h.mq.latest()) == len(pts), timeout=10, what="values")
            v = {k.split(".", 1)[1]: x["v"] for k, x in h.mq.latest().items()}
            assert 40 < v["cpu1"] < 60 and 22 < v["inlet"] < 25 and v["fan1"] > 7000 and 380 < v["watts"] < 460 and v["inlet-warn"] == 38
            assert any("$expand" in t for _, t in bmc.requests)                                         # one request for all sensors
            assert bmc.logins == 0
        assert bmc.writes == []
        bmc.stop()
    asyncio.run(run())


def test_errors():
    async def run():
        bmc = await RedfishBmc().start(tls=True)
        c = RedfishConnector()
        c.secret = lambda ref: {"good": "calvin", "bad": "wrong", "bmc-pw": "calvin"}[ref]
        res = await c.test_connection(config([{"id": "a", "url": bmc.url}], []))                  # self-signed, not trusted
        assert res["devices"][0]["error"]["code"] == "TLS_FAILED"
        cfg = config([{"id": "a", "url": bmc.url, "password_ref": "bad"}, {"id": "b", "url": "https://127.0.0.1:9"}], [],
                     {"tls": {"insecure_skip_verify": True}, "password_ref": "good"})
        res = await c.test_connection(cfg)
        assert [d["error"]["code"] for d in res["devices"]] == ["AUTH_FAILED", "CONN_REFUSED"]
        assert bmc.writes == []
        bmc.stop()
    asyncio.run(run())


@pytest.mark.skipif(not os.environ.get("OPCARE_REDFISH_MOCKUP"), reason="needs the DMTF Redfish Mockup Server (OPCARE_REDFISH_MOCKUP=url, CI)")
def test_dmtf_public_rackmount1_mockup():
    async def run():
        url = os.environ["OPCARE_REDFISH_MOCKUP"]
        pts = [("cpu1-legacy", {"device": "m", "sensor": "CPU1 Temp"}, "float"), ("cpu1", {"device": "m", "sensor": "CPU1Temp"}, "float"),
               ("intake", {"device": "m", "sensor": "Chassis Intake Temp"}, "float"), ("state", {"device": "m", "summary": "power_state"}, "string"),
               ("health", {"device": "m", "summary": "system_health"}, "string"), ("serial", {"device": "m", "summary": "serial"}, "string"),
               ("watts", {"device": "m", "summary": "power_watts"}, "float"), ("cpu2", {"device": "m", "sensor": "CPU2 Temp"}, "float")]
        async with Harness(RedfishConnector(), site=SITE, secrets={"bmc-pw": "x"}) as h:
            h.config(config([{"id": "m", "url": url}], pts, {"auth": "basic", "health_events": False}, scan=2000))
            await h.wait_for(lambda: len(h.mq.latest()) == len(pts), timeout=30, what="mockup values")
            v = {k.split(".", 1)[1]: x for k, x in h.mq.latest().items()}
            assert v["cpu1-legacy"]["v"] == 41 and v["cpu1"]["v"] == 37 and v["intake"]["v"] == 25
            assert v["state"]["v"] == "On" and v["health"]["v"] == "OK" and v["serial"]["v"] == "437XR1138R2" and v["watts"]["v"] > 0
            assert v["cpu2"]["q"] == 0 and v["cpu2"]["f"] == ["NOT_PRESENT"]                      # the mockup's CPU2 Temp is Disabled
            t = (await h.admin("test_connection", timeout_ms=20000))["result"]["devices"][0]
            assert t["ok"] and t["info"]["model"] and t["info"]["sensors"] > 30
    asyncio.run(run())


@pytest.mark.skipif(not os.environ.get("OPCARE_REDFISH_LIBRARY"), reason="needs DMTF python-redfish-library (OPCARE_REDFISH_LIBRARY=1, CI)")
def test_simulator_against_the_dmtf_redfish_library():
    import threading

    import redfish
    loop = asyncio.new_event_loop()
    bmc = loop.run_until_complete(RedfishBmc(style="both").start())
    th = threading.Thread(target=loop.run_forever, daemon=True)
    th.start()
    try:
        cli = redfish.redfish_client(base_url=bmc.url, username="root", password="calvin")
        cli.login(auth="session")
        sysd = cli.get("/redfish/v1/Systems/System.Embedded.1").dict
        assert sysd["PowerState"] == "On" and sysd["Model"].startswith("OPC")
        th_ = cli.get("/redfish/v1/Chassis/System.Embedded.1/Thermal").dict
        assert {t["Name"] for t in th_["Temperatures"]} >= {"CPU1 Temp", "System Board Inlet Temp"}
        sens = cli.get("/redfish/v1/Chassis/System.Embedded.1/Sensors?$expand=.($levels=1)").dict
        assert len(sens["Members"]) == 10 and all("Reading" in m for m in sens["Members"])
        cli.logout()
        time.sleep(0.2)
        assert bmc.logins == 1 and bmc.logouts == 1 and bmc.writes == []
    finally:
        loop.call_soon_threadsafe(loop.stop)
        th.join(2)
