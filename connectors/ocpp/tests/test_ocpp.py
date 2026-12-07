"""OCPP connector tests: OCPP-J framing and the 1.6J / 2.0.1 message reading (units, multipliers, phases, transactions),
and the proxy end to end with tools/simulators/ocpp_sim.py — a CSMS and chargers of both versions connecting through
the connector: frames arrive at the CSMS unchanged (and its answers and own requests at the chargers), values carry
the chargers' times, Basic authentication passes through, the CSMS being down refuses the charger (502) instead of
answering, unknown chargers are forwarded but not published (or refused), ID tags never appear in values or events.
With the `ocpp` (MIT) and `websockets` (BSD) libraries installed (CI), independent 1.6 and 2.0.1 charge points and a
central system built on them talk through the proxy.

Run from the repository root:  python -m pytest connectors/ocpp/tests -q
"""
import asyncio
import json
import os
import pathlib
import socket
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/ocpp", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from ocpp_connector import OcppConnector  # noqa: E402
from ocpp_connector import ocpp as O  # noqa: E402
from ocpp_sim import Charger, Csms  # noqa: E402
from opcare_connector_sdk import ALLOW, ConnectorError, ReadOnlyGuard  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402

SITE = "hq-cairo"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def cfg(port, upstream, points, devices=None, **conn):
    devices = devices or [{"id": "ac-1", "name": "Car park AC 1", "charge_point_id": "CP-AC-1"}, {"id": "dc-1", "charge_point_id": "CP DC 1", "silence_s": 3}]
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "ocpp", "name": "Chargers", "enabled": True,
            "connection": {"bind_address": "127.0.0.1", "bind_port": port, "path_prefix": "/ocpp", "upstream": {"url": upstream},
                           "devices": devices, "test_listen_s": 5, **conn},
            "acquisition": {"batch_max_ms": 100, "integrity_s": 0},
            "points": [{"tag_id": f"{SITE}.chargers.{n}", "address": a, "data_type": dt} for n, a, dt in points]}


POINTS = [("ac-energy", {"device": "ac-1", "connector": 1, "measurand": "Energy.Active.Import.Register"}, "float"),
          ("ac-power", {"device": "ac-1", "connector": 1, "measurand": "Power.Active.Import"}, "float"),
          ("ac-l2-amps", {"device": "ac-1", "connector": 1, "measurand": "Current.Import", "phase": "L2"}, "float"),
          ("ac-temp", {"device": "ac-1", "connector": 1, "measurand": "Temperature", "location": "Body"}, "float"),
          ("ac-status-1", {"device": "ac-1", "connector": 1, "field": "status"}, "string"),
          ("ac-status-2", {"device": "ac-1", "connector": 2, "field": "status"}, "string"),
          ("ac-charging", {"device": "ac-1", "connector": 1, "field": "charging"}, "bool"),
          ("ac-session", {"device": "ac-1", "connector": 1, "field": "session_energy"}, "float"),
          ("ac-model", {"device": "ac-1", "field": "model"}, "string"), ("ac-online", {"device": "ac-1", "field": "online"}, "bool"),
          ("dc-energy-kwh", {"device": "dc-1", "connector": 1, "measurand": "Energy.Active.Import.Register", "factor": 0.001}, "float"),
          ("dc-status", {"device": "dc-1", "connector": 1, "field": "status"}, "string"),
          ("dc-tx", {"device": "dc-1", "connector": 1, "field": "transaction_id"}, "string"),
          ("dc-firmware", {"device": "dc-1", "field": "firmware"}, "string")]


def test_framing_and_message_reading():
    assert O.parse('[2,"19223201","BootNotification",{"chargePointVendor":"VendorX","chargePointModel":"SingleSocketCharger"}]')[2] == "BootNotification"
    assert O.parse('[3,"19223201",{"status":"Accepted","currentTime":"2013-02-01T20:53:32.486Z","interval":300}]')[0] == O.RESULT
    assert O.parse('[4,"162376037","NotSupported","SetDisplayMessageRequest not implemented",{}]')[2] == "NotSupported"
    for bad in ("{}", "[2,1,2]", "nope", '[2,"1","X"]'):
        with pytest.raises(O.OcppError):
            O.parse(bad)
    # 1.6: string values, kWh, default measurand and unit
    assert O.sampled("1.6", {"value": "12.5", "unit": "kWh"})[3:] == (12500.0, "Wh")
    assert O.sampled("1.6", {"value": "7.2", "measurand": "Power.Active.Import", "unit": "kW", "phase": "L1"})[:4] == ("Power.Active.Import", "L1", "Outlet", 7200.0)
    assert O.sampled("1.6", {"value": "x"}) is None and O.sampled("1.6", {"value": "ab", "format": "SignedData"}) is None
    # 2.0.1: numbers with a multiplier
    assert O.sampled("2.0.1", {"value": 152.34, "measurand": "Energy.Active.Import.Register", "unitOfMeasure": {"unit": "Wh", "multiplier": 3}})[3] == pytest.approx(152340)
    st = O.ChargerState(version="1.6")
    st.from_charger((O.CALL, "1", "StartTransaction", {"connectorId": 2, "idTag": "SECRET", "meterStart": 1000, "timestamp": "2026-12-06T10:00:00Z"}), "2026-12-06T10:00:00Z")
    _, ev = st.from_csms((O.RESULT, "1", {"transactionId": 77, "idTagInfo": {"status": "Accepted"}}), "2026-12-06T10:00:01Z")
    assert ev[0][0] == "ocpp.transaction_started" and "SECRET" not in json.dumps(ev)
    st.from_charger((O.CALL, "2", "MeterValues", {"connectorId": 2, "transactionId": 77, "meterValue": [
        {"timestamp": "2026-12-06T10:10:00Z", "sampledValue": [{"value": "2.5", "unit": "kWh"}]}]}), "2026-12-06T10:10:00Z")
    assert st.values[(2, "session_energy")].value == 1500 and st.values[(2, "session_duration")].value == 600
    _, ev = st.from_charger((O.CALL, "3", "StopTransaction", {"transactionId": 77, "meterStop": 3000, "timestamp": "2026-12-06T10:20:00Z", "idTag": "SECRET"}), "x")
    assert st.values[(2, "session_energy")].value == 2000 and ev[0][3]["energy_wh"] == 2000 and "SECRET" not in json.dumps(ev)
    _, ev = st.from_csms((O.CALL, "c1", "ChangeConfiguration", {"key": "AuthorizationKey", "value": "hunter2"}), "x")
    assert ev[0][3] == {"action": "ChangeConfiguration", "key": "AuthorizationKey"}
    g = ReadOnlyGuard("ocpp", ALLOW["ocpp"])
    for req in ("CALL", "RemoteStartTransaction", "BootNotificationConf"):
        with pytest.raises(ConnectorError, match="read-only"):
            g.check(req)


def test_proxy_end_to_end_both_versions_auth_outage_and_read_only():
    async def run():
        csms = await Csms(passwords={"CP DC 1": "dc-secret"}).start()
        port = free_port()
        proxy = f"ws://127.0.0.1:{port}/ocpp"
        ac = dc = stranger = None
        try:
            async with Harness(OcppConnector(), site=SITE) as h:
                h.config(cfg(port, csms.url, POINTS))
                await asyncio.sleep(0.3)
                ac = Charger("CP-AC-1", "1.6", period_s=0.2, session_every=8, session_len=5).start(proxy)
                dc = Charger("CP DC 1", "2.0.1", connectors=1, period_s=0.2, password="dc-secret", model="DC50-Sim", power_kw=50, session_every=6, session_len=4).start(proxy)
                stranger = Charger("CP-UNKNOWN", "1.6", connectors=1, period_s=0.3).start(proxy)
                await h.wait_for(lambda: len(h.mq.latest()) == len(POINTS), 15, "values")
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.chargers.ac-charging"]["v"] is True, 10, "charging")
                await h.wait_for(lambda: (h.mq.latest()[f"{SITE}.chargers.ac-session"]["v"] or 0) > 0, 10, "session energy")
                v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
                assert v["ac-energy"]["v"] > 153_000 and 10_000 < v["ac-power"]["v"] < 11_100 and 14 < v["ac-l2-amps"]["v"] < 17
                assert v["ac-temp"]["v"] == 34.5 and v["ac-status-1"]["v"] == "Charging" and v["ac-status-2"]["v"] == "Available"
                assert v["ac-model"]["v"] == "AC22-Sim" and v["ac-online"]["v"] is True
                assert v["dc-energy-kwh"]["v"] > 153 and v["dc-firmware"]["v"] == "2.0.7" and v["dc-status"]["v"] in ("Occupied", "Available")
                await h.wait_for(lambda: (h.mq.latest()[f"{SITE}.chargers.dc-tx"]["v"] or "").startswith("TX-"), 10, "2.0.1 transaction")
                # the chargers' own times, and records (meter values buffered by a charger are published as such)
                await h.wait_for(lambda: len([m for m in h.mq.values() if m["t"].endswith("ac-energy")]) >= 3, 10, "meter values")
                energy = [m for m in h.mq.values() if m["t"].endswith("ac-energy")]
                assert len(energy) >= 3 and len({m["ts"] for m in energy}) == len(energy)
                # the CSMS got everything unchanged: same actions, same payloads (ID tags included: they are the CSMS's business)
                assert ("CP-AC-1", "StartTransaction") in {(c[0], c[1]) for c in csms.calls}
                starts = [c[2] for c in csms.calls if c[1] == "StartTransaction"]
                assert starts[0]["idTag"] == "04A1B2C3D4" and dict(ac.sent)["StartTransaction"]["idTag"] == "04A1B2C3D4"
                assert ("CP DC 1", "ocpp2.0.1") in {(s[0], s[1]) for s in csms.sessions} and ("CP-AC-1", "ocpp1.6") in {(s[0], s[1]) for s in csms.sessions}
                dc_auth = next(s[2] for s in csms.sessions if s[0] == "CP DC 1")
                assert dc_auth["authorization"].startswith("Basic ")
                # every frame a charger received came from the CSMS: the proxy answered nothing itself
                ac_results = [m for m in ac.received if m[0] == 3]
                assert ac_results and all(m[1] in {str(i) for i in range(1, 10_000)} for m in ac_results)
                assert len([c for c in csms.calls if c[0] == "CP-AC-1"]) >= len(ac_results) - 1
                # a request of the CSMS reaches the charger, the answer comes back, and it is reported as an event
                ans = await csms.send_call("CP-AC-1", "ChangeAvailability", {"connectorId": 2, "type": "Inoperative"})
                assert ans[0] == 3 and ans[2] == {"status": "Accepted"}
                await h.wait_for(lambda: any(e["type"] == "ocpp.csms_request" for e in h.mq.msgs("event")), 5, "csms request event")
                await ac.fault(2)
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.chargers.ac-status-2"]["v"] == "Faulted", 5, "fault")
                fault = next(e for e in h.mq.msgs("event") if e["type"] == "ocpp.fault")
                assert fault["severity"] == "high" and "GroundFailure" in fault["message"]
                await h.wait_for(lambda: any(e["type"] == "ocpp.transaction_ended" for e in h.mq.msgs("event")), 15, "transaction ended")
                assert "04A1B2C3D4" not in json.dumps(h.mq.msgs("event")) + json.dumps(h.mq.values())
                # an unknown charger is forwarded (the CSMS decides) but not published; browse offers it
                assert any(c[0] == "CP-UNKNOWN" for c in csms.calls)
                top = (await h.admin("browse", {"path": ""}))["result"]["items"]
                assert any(i.get("device_entry", {}).get("charge_point_id") == "CP-UNKNOWN" for i in top)
                items = {i["path"]: i for i in (await h.admin("browse", {"path": "ac-1"}))["result"]["items"]}
                assert items["ac-1/1/Current.Import/L3/Outlet"]["address"] == {"device": "ac-1", "connector": 1, "measurand": "Current.Import", "phase": "L3"}
                assert items["ac-1/model"]["info"]["sample"] == "AC22-Sim"
                res = {d["id"]: d for d in (await h.admin("test_connection", {"config": cfg(port, csms.url, POINTS)}))["result"]["devices"]}
                assert res["ac-1"]["ok"] and res["ac-1"]["info"]["ocpp"] == "1.6" and res["dc-1"]["info"]["ocpp"] == "2.0.1"
                got = (await h.admin("read_now", {"addresses": [{"address": {"device": "ac-1", "field": "vendor"}, "data_type": "string"}]}))["result"]["values"]
                assert got[0]["v"] == "Opcare"
                # the CSMS goes down: chargers are refused (502), nothing is answered on its behalf; back up, they reconnect
                csms.stop()
                for link in list(csms.links.values()):
                    link.w.close()
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.chargers.ac-online"]["q"] == 24, 8, "offline")   # disconnected: unreachable
                await h.wait_for(lambda: "PROTOCOL_ERROR" in ac.refusals, 10, "502 to the charger")
                assert "PROTOCOL_ERROR" in ac.refusals                              # HTTP 502 from the proxy
                assert any(e["type"] == "ocpp.upstream_failed" for e in h.mq.msgs("event"))
                csms2 = await Csms(passwords={"CP DC 1": "dc-secret"}).start(port=csms.port)
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.chargers.ac-online"]["v"] is True, 10, "back online")
                # wrong password: the CSMS's 401 reaches the charger
                bad = Charger("CP DC 1", "2.0.1", connectors=1, password="wrong").start(proxy)
                await h.wait_for(lambda: "AUTH_FAILED" in bad.refusals, 10, "credentials refused")
                bad.stop()
                assert "AUTH_FAILED" in bad.refusals and ("CP DC 1", "auth") in csms2.refused
                csms2.stop()
                assert h.schema_errors() == []
        finally:
            for c in (ac, dc, stranger):
                if c:
                    c.stop()
            csms.stop()
    asyncio.run(run())


def test_refusing_unknown_chargers_allowed_networks_and_validation():
    async def run():
        csms = await Csms().start()
        port = free_port()
        stranger = None
        try:
            async with Harness(OcppConnector(), site=SITE) as h:
                h.config(cfg(port, csms.url, POINTS[:1], unknown_chargers="refuse"))
                await asyncio.sleep(0.3)
                stranger = Charger("CP-UNKNOWN", "1.6", connectors=1).start(f"ws://127.0.0.1:{port}/ocpp")
                await h.wait_for(lambda: stranger.refusals, 10, "refused")
                assert "PROTOCOL_ERROR" in stranger.refusals and not any(c[0] == "CP-UNKNOWN" for c in csms.calls)
                errs = await OcppConnector().validate(cfg(port, csms.url, [("x", {"device": "nope", "field": "status"}, "string"),
                                                                           ("y", {"device": "ac-1", "connector": 2, "field": "model"}, "string"),
                                                                           ("z", {"device": "ac-1", "measurand": "Voltage"}, "string")],
                                                          allowed_networks=["10.0.0.0/33"]))
                assert any("unknown device" in e for e in errs) and any("belongs to the charger" in e for e in errs)
                assert any("does not fit" in e for e in errs) and any("allowed_networks" in e for e in errs)
                assert h.schema_errors() == []
        finally:
            if stranger:
                stranger.stop()
            csms.stop()
    asyncio.run(run())


@pytest.mark.skipif(not os.environ.get("OPCARE_OCPP_INTEROP") and not all(
    __import__("importlib").util.find_spec(m) for m in ("ocpp", "websockets")), reason="needs the ocpp and websockets libraries (CI)")
def test_interop_with_the_ocpp_library():
    """Charge points and a central system built on mobilityhouse/ocpp (MIT) talk through the proxy."""
    import websockets
    from ocpp.routing import on
    from ocpp.v16 import ChargePoint as Cp16, call as call16, call_result as res16
    from ocpp.v16.enums import RegistrationStatus as Reg16
    from ocpp.v201 import ChargePoint as Cp201, call as call201, call_result as res201

    class Central16(Cp16):
        @on("BootNotification")
        async def boot(self, charge_point_vendor, charge_point_model, **kw):
            return res16.BootNotification(current_time="2026-12-06T10:00:00Z", interval=60, status=Reg16.accepted)

        @on("MeterValues")
        async def mv(self, connector_id, meter_value, **kw):
            return res16.MeterValues()

        @on("StatusNotification")
        async def status(self, connector_id, error_code, status, **kw):
            return res16.StatusNotification()

    class Central201(Cp201):
        @on("BootNotification")
        async def boot(self, charging_station, reason, **kw):
            return res201.BootNotification(current_time="2026-12-06T10:00:00Z", interval=60, status="Accepted")

        @on("MeterValues")
        async def mv(self, evse_id, meter_value, **kw):
            return res201.MeterValues()

    async def central(ws, *args):
        path = getattr(getattr(ws, "request", None), "path", None) or (args[0] if args else ws.path)
        cp_id = path.rstrip("/").rsplit("/", 1)[-1]
        cls = Central16 if ws.subprotocol == "ocpp1.6" else Central201
        try:
            await cls(cp_id, ws).start()
        except websockets.exceptions.ConnectionClosed:
            pass

    async def run():
        server = await websockets.serve(central, "127.0.0.1", 0, subprotocols=["ocpp1.6", "ocpp2.0.1"])
        up = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        port = free_port()
        pts = [("a", {"device": "lib16", "connector": 1, "measurand": "Energy.Active.Import.Register"}, "float"),
               ("b", {"device": "lib201", "connector": 1, "measurand": "Power.Active.Import"}, "float"),
               ("c", {"device": "lib16", "field": "model"}, "string"), ("d", {"device": "lib201", "field": "vendor"}, "string")]
        devs = [{"id": "lib16", "charge_point_id": "LIB-16"}, {"id": "lib201", "charge_point_id": "LIB-201"}]
        async with Harness(OcppConnector(), site=SITE) as h:
            h.config(cfg(port, up, pts, devices=devs))
            await asyncio.sleep(0.3)
            async with websockets.connect(f"ws://127.0.0.1:{port}/ocpp/LIB-16", subprotocols=["ocpp1.6"]) as w16, \
                    websockets.connect(f"ws://127.0.0.1:{port}/ocpp/LIB-201", subprotocols=["ocpp2.0.1"]) as w201:
                cp16, cp201 = Cp16("LIB-16", w16), Cp201("LIB-201", w201)
                t = [asyncio.create_task(cp16.start()), asyncio.create_task(cp201.start())]
                r1 = await cp16.call(call16.BootNotification(charge_point_model="LibModel", charge_point_vendor="LibVendor"))
                r2 = await cp201.call(call201.BootNotification(charging_station={"model": "LibModel201", "vendor_name": "LibVendor201"}, reason="PowerUp"))
                assert r1.status == "Accepted" and r2.status == "Accepted" and w16.subprotocol == "ocpp1.6" and w201.subprotocol == "ocpp2.0.1"
                await cp16.call(call16.StatusNotification(connector_id=1, error_code="NoError", status="Available"))
                await cp16.call(call16.MeterValues(connector_id=1, meter_value=[{"timestamp": "2026-12-06T10:00:00Z", "sampled_value": [{"value": "4321.5", "unit": "Wh"}]}]))
                await cp201.call(call201.MeterValues(evse_id=1, meter_value=[{"timestamp": "2026-12-06T10:00:00Z", "sampled_value": [
                    {"value": 7.4, "measurand": "Power.Active.Import", "unit_of_measure": {"unit": "kW"}}]}]))
                await h.wait_for(lambda: len(h.mq.latest()) == 4, 10, "values via the library")
                v = {k.split(".")[-1]: x["v"] for k, x in h.mq.latest().items()}
                assert v == {"a": 4321.5, "b": 7400.0, "c": "LibModel", "d": "LibVendor201"}
                for x in t:
                    x.cancel()
        server.close()
    asyncio.run(run())
