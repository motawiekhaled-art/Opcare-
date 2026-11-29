"""IEEE 11073 SDC connector tests: the simulated monitor (tools/simulators/sdc_monitor.py) found by WS-Discovery
Resolve or by address — metrics, validity, alert conditions as tags and events, the patient context never read,
only Get operations sent, browse and read_now — and interoperability with an sdc11073 provider (Dräger's Python
SDC stack, MIT, test-only) serving the same MDIB. Every published message is checked against the schemas.

Run from the repository root:  python -m pytest connectors/sdc/tests -q
"""
import asyncio
import json
import pathlib
import sys
import uuid
from decimal import Decimal

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/sdc", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import ALLOW, ConnectorError, ReadOnlyGuard  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from sdc_connector import SdcConnector  # noqa: E402
from sdc_connector import soap  # noqa: E402
from sdc_monitor import SdcMonitor  # noqa: E402

SITE = "hq-cairo"


def cfg(device: dict, scan_ms: int = 500) -> dict:
    pts = [("hr", {"device": "mon1", "handle": "hr"}, "float"), ("spo2", {"device": "mon1", "handle": "spo2"}, "float"),
           ("rhythm", {"device": "mon1", "handle": "rhythm"}, "string"), ("nibp-dia", {"device": "mon1", "handle": "nibp.dia"}, "float"),
           ("hr-high", {"device": "mon1", "handle": "ac.hr.hi", "field": "presence"}, "bool"),
           ("spo2-validity", {"device": "mon1", "handle": "spo2", "field": "validity"}, "string"),
           ("missing", {"device": "mon1", "handle": "no.such.handle"}, "float")]
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "sdc", "name": "ICU monitors",
            "enabled": True, "connection": {"devices": [{"id": "mon1", **device}], "discovery_timeout_s": 2},
            "acquisition": {"batch_max_ms": 100, "default_scan_ms": scan_ms, "request_timeout_ms": 3000},
            "points": [{"tag_id": f"hq-cairo.icu.{n}", "address": a, "data_type": d} for n, a, d in pts]}


def test_against_the_simulated_monitor(monkeypatch):
    async def run():
        mon = await SdcMonitor().start()
        monkeypatch.setattr(soap, "DISCOVERY", ("127.0.0.1", mon.discovery_port))
        try:
            async with Harness(SdcConnector(), site=SITE) as h:
                h.config(cfg({"epr": mon.epr}))                                  # found by WS-Discovery Resolve
                await h.wait_for(lambda: h.rt.state == "running", timeout=10, what="running")
                await h.wait_for(lambda: len(h.mq.latest()) == 7, timeout=10, what="7 tags")
                v = h.mq.latest()
                assert 60 < v["hq-cairo.icu.hr"]["v"] < 85 and v["hq-cairo.icu.hr"]["q"] == 192 and v["hq-cairo.icu.hr"]["ts"].endswith("Z")
                assert v["hq-cairo.icu.rhythm"]["v"] == "Sinus rhythm" and v["hq-cairo.icu.spo2-validity"]["v"] == "Vld"
                assert v["hq-cairo.icu.nibp-dia"]["q"] == 64 and v["hq-cairo.icu.nibp-dia"]["f"] == ["VALIDITY:Qst"]
                assert v["hq-cairo.icu.hr-high"]["v"] is False and v["hq-cairo.icu.missing"]["f"] == ["NOT_FOUND"]
                mon.override["hr"] = 135
                await h.wait_for(lambda: h.mq.latest()["hq-cairo.icu.hr-high"]["v"] is True, timeout=5, what="alert present")
                ev = next(e for e in h.mq.msgs("event") if e["type"] == "medical.alarm")
                assert ev["severity"] == "high" and ev["attrs"]["text"] == "Heart rate high" and ev["attrs"]["phase"] == "start"
                assert h.mq.latest()["hq-cairo.icu.rhythm"]["v"] == "Sinus tachycardia"
                mon.override.pop("hr")
                await h.wait_for(lambda: any(e["type"] == "medical.alarm" and e["attrs"]["phase"] == "end" for e in h.mq.msgs("event")),
                                 timeout=5, what="alert end")
                items = (await h.admin("browse", {"listen_s": 1}))["result"]["items"]
                assert items[0]["path"] == "mon1"
                metrics = (await h.admin("browse", {"path": "mon1"}))["result"]["items"]
                hr = next(i for i in metrics if i["name"] == "Heart rate")
                assert hr["address"] == {"device": "mon1", "handle": "hr"} and hr["info"]["unit"] == "/min" and hr["info"]["code"] == "147842"
                assert hr["info"]["where"] == "Patient monitor › ECG › Cardiac" and hr["data_type"] == "float"
                al = next(i for i in metrics if i["name"] == "SpO2 low")
                assert al["address"]["field"] == "presence" and al["data_type"] == "bool"
                res = (await h.admin("read_now", {"tag_ids": ["hq-cairo.icu.spo2"],
                                                  "addresses": [{"address": {"device": "mon1", "handle": "nibp.sys"}, "data_type": "float"}]}))["result"]
                assert 90 < res["values"][0]["v"] <= 100 and 110 < res["values"][1]["v"] < 130
                t = (await h.admin("test_connection", {}))["result"]["devices"][0]
                assert t["ok"] and t["info"]["model"] == "SIM-MON-1" and t["info"]["metrics"] == 6 and t["info"]["alert_conditions"] == 2
                text = json.dumps([h.mq.msgs(k) for k in ("data", "event", "status")])
                for secret in ("MRN1001", "Jane", "Doe"):
                    assert secret not in text and secret not in json.dumps(metrics)
                assert h.schema_errors() == []
            sent = {a.rsplit("/", 1)[-1] for a in mon.actions}
            assert sent <= {"Resolve", "Probe", "Get", "GetMdib", "GetMdState"}, sent
        finally:
            mon.stop()
    asyncio.run(run())


def test_by_address_unreachable_and_validation():
    async def run():
        mon = await SdcMonitor().start()
        try:
            c = SdcConnector()
            ok = (await c.test_connection(cfg({"address": mon.xaddr})))["devices"][0]
            assert ok["ok"] and ok["info"]["epr"] == mon.epr and "GetService" in ok["info"]["services"]
            wrong = (await c.test_connection(cfg({"address": mon.xaddr, "epr": f"urn:uuid:{uuid.uuid4()}"})))["devices"][0]
            assert wrong["error"]["code"] == "ADDR_INVALID"
        finally:
            mon.stop()
        down = (await SdcConnector().test_connection(cfg({"address": "http://127.0.0.1:1/x"})))["devices"][0]
        assert down["error"]["code"] == "CONN_REFUSED"
    asyncio.run(run())
    blocked = []
    g = ReadOnlyGuard("sdc", ALLOW["sdc"], on_block=blocked.append)
    for op in ("SET_VALUE", "ACTIVATE", "SET_CONTEXT_STATE", "SUBSCRIBE"):
        with pytest.raises(ConnectorError):
            g.check(op)
    assert blocked == ["SET_VALUE", "ACTIVATE", "SET_CONTEXT_STATE", "SUBSCRIBE"]
    bad = cfg({"epr": "urn:uuid:00000000-0000-0000-0000-000000000000"})
    bad["connection"]["devices"].append({"id": "mon1"})
    bad["points"] += [{"tag_id": "hq-cairo.icu.a", "address": {"device": "zz", "handle": "x"}, "data_type": "float"},
                      {"tag_id": "hq-cairo.icu.b", "address": {"device": "mon1", "handle": "ac", "field": "presence"}, "data_type": "float"}]
    errs = asyncio.run(SdcConnector().validate(bad))
    for frag in ("used twice", "epr) or the address", "unknown device 'zz'", "use data_type bool"):
        assert any(frag in e for e in errs), (frag, errs)
    with pytest.raises(ConnectorError):
        soap.parse_xml(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>')


def test_interop_with_an_sdc11073_provider():
    pytest.importorskip("sdc11073")
    import sdc11073.definitions_sdc  # noqa: F401
    from sdc11073.location import SdcLocation
    from sdc11073.mdib import ProviderMdib
    from sdc11073.provider import SdcProvider
    from sdc11073.wsdiscovery import WSDiscovery
    from sdc11073.xml_types import dpws_types
    from sdc11073.xml_types.pm_types import InstanceIdentifier

    mdib = ProviderMdib.from_mdib_file(str(ROOT / "tools/simulators/sdc_monitor_mdib.xml"))
    wsd = WSDiscovery("127.0.0.1")
    wsd.start()
    model = dpws_types.ThisModelType(manufacturer="Test", manufacturer_url="www.example.com", model_name="InteropMonitor",
                                     model_number="1", model_url="www.example.com", presentation_url="www.example.com")
    device = dpws_types.ThisDeviceType(friendly_name="sdc11073 provider", firmware_version="1", serial_number="42")
    epr = uuid.uuid4()
    provider = SdcProvider(wsd, model, device, mdib, epr=epr)
    provider.start_all(start_rtsample_loop=False)
    provider.set_location(SdcLocation(fac="CAIRO", poc="ICU", bed="Bed 1"), [InstanceIdentifier("urn:oid:1.2.3", extension_string="sys")])
    try:
        xaddr = provider.get_xaddrs()[0]

        async def run():
            async with Harness(SdcConnector(), site=SITE) as h:
                h.config(cfg({"address": xaddr, "epr": f"urn:uuid:{epr}"}))
                await h.wait_for(lambda: h.mq.latest().get("hq-cairo.icu.hr", {}).get("q") == 192, timeout=20, what="heart rate")
                assert h.mq.latest()["hq-cairo.icu.hr"]["v"] == 72
                with mdib.metric_state_transaction() as tr:                       # the provider changes a value
                    st = tr.get_state("hr")
                    st.MetricValue.Value = Decimal(101)
                await h.wait_for(lambda: h.mq.latest()["hq-cairo.icu.hr"]["v"] == 101, timeout=10, what="new value")
                with mdib.alert_state_transaction() as tr:
                    tr.get_state("ac.hr.hi").Presence = True
                await h.wait_for(lambda: h.mq.latest()["hq-cairo.icu.hr-high"]["v"] is True, timeout=10, what="alert")
                metrics = (await h.admin("browse", {"path": "mon1"}))["result"]["items"]
                assert {"Heart rate", "SpO2", "Pulse rate", "NIBP systolic", "NIBP diastolic", "ECG rhythm"} <= {m["name"] for m in metrics}
                t = (await h.admin("test_connection", {}))["result"]["devices"][0]
                assert t["ok"] and t["info"]["model"] == "InteropMonitor" and t["info"]["friendly_name"] == "sdc11073 provider"
                assert h.schema_errors() == []
        asyncio.run(run())
    finally:
        provider.stop_all()
        wsd.stop()
