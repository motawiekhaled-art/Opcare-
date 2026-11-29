"""FHIR R4 connector tests against the simulated server (tools/simulators/fhir_server.py): latest and history
searches, paging, panel components, devices, statuses, SMART Backend Services (RS384 and ES384 assertions) and
OAuth client credentials, a server without _sort, patient references pseudonymized and Patient never read, only
GET sent; and interoperability with a HAPI FHIR server (Apache-2.0, test-only container in CI) when
OPCARE_FHIR_HAPI is set. Every published message is checked against the schemas.

Run from the repository root:  python -m pytest connectors/fhir/tests -q
"""
import asyncio
import json
import os
import pathlib
import sys
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/fhir", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))
os.environ["no_proxy"] = os.environ["NO_PROXY"] = ",".join(filter(None, [os.environ.get("NO_PROXY"), "127.0.0.1", "localhost"]))

import pytest  # noqa: E402

from fhir_connector import FhirConnector  # noqa: E402
from fhir_connector.connector import fhir_time  # noqa: E402
from fhir_server import FhirServer  # noqa: E402
from opcare_connector_sdk import ALLOW, ConnectorError, ReadOnlyGuard  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402

SITE = "hq-cairo"
LOINC = "http://loinc.org"


def cfg(base: str, conn=None, searches=None, points=None) -> dict:
    ss = searches or [{"id": "vitals", "params": {"category": "vital-signs", "device": "Device/monitor-1"}, "scan_ms": 1000, "max_pages": 10},
                      {"id": "hr-history", "params": {"code": f"{LOINC}|8867-4"}, "mode": "history", "scan_ms": 1000, "history_backfill_s": 900}]
    pts = points or [("mon1-hr", {"search": "vitals", "code": "8867-4"}, "float"),
                     ("mon1-spo2", {"search": "vitals", "code": "urn:iso:std:iso:11073:10101|150456"}, "float"),
                     ("mon1-sys", {"search": "vitals", "code": "85354-9", "component": f"{LOINC}|8480-6"}, "float"),
                     ("mon1-dia", {"search": "vitals", "code": "8462-4"}, "float"),
                     ("mon1-sys-interp", {"search": "vitals", "code": "85354-9", "component": "8480-6", "field": "interpretation"}, "string"),
                     ("mon1-status", {"search": "vitals", "code": "8867-4", "field": "status"}, "string"),
                     ("mon2-hr-hist", {"search": "hr-history", "code": "8867-4", "device": "monitor-2"}, "float"),
                     ("missing", {"search": "vitals", "code": "0000-0"}, "float")]
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "fhir", "name": "Hospital FHIR",
            "enabled": True, "connection": {"base_url": base, "time_zone": "UTC", **(conn or {})},
            "acquisition": {"batch_max_ms": 100, "default_scan_ms": 1000, "searches": ss},
            "points": [{"tag_id": f"hq-cairo.ward.{n}", "address": a, "data_type": d} for n, a, d in pts]}


def series(h, tag):
    return [x for b in h.mq.msgs("data") for x in b["values"] if x["t"] == f"hq-cairo.ward.{tag}"]


def keypair(kind: str):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec, rsa
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048) if kind == "rsa" else ec.generate_private_key(ec.SECP384R1())
    priv = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    pub = key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    return priv, pub


@pytest.mark.parametrize("kind", ["rsa", "ec"])
def test_end_to_end_with_smart_backend_services(kind):
    priv, pub = keypair(kind)
    srv = FhirServer(auth="smart", public_key_pem=pub, period_s=1).start()
    srv.sort_supported = kind == "rsa"                               # the EC run also covers a server without _sort

    async def run():
        conn = {"auth": "smart_backend", "token_url": f"{srv.base_url}/token", "client_id": "opcare-daq", "private_key_ref": "smart-key",
                "key_id": "k1", "scope": "system/Observation.rs"}
        async with Harness(FhirConnector(), site=SITE, secrets={"smart-key": priv}) as h:
            h.config(cfg(srv.base_url, conn))
            await h.wait_for(lambda: h.rt.state == "running", timeout=10, what="running")
            await h.wait_for(lambda: len(h.mq.latest()) == 8, timeout=15, what="8 tags")
            v = h.mq.latest()
            assert 60 < v["hq-cairo.ward.mon1-hr"]["v"] < 90 and v["hq-cairo.ward.mon1-hr"]["q"] == 192
            assert 90 < v["hq-cairo.ward.mon1-spo2"]["v"] <= 100 and 100 < v["hq-cairo.ward.mon1-sys"]["v"] < 140
            assert 60 < v["hq-cairo.ward.mon1-dia"]["v"] < 90 and v["hq-cairo.ward.mon1-sys-interp"]["v"] in ("H", "N")
            assert v["hq-cairo.ward.mon1-status"]["v"] == "final" and v["hq-cairo.ward.missing"]["f"] == ["NOT_FOUND"]
            # latest takes the newest; a new set arrives every second
            first = v["hq-cairo.ward.mon1-hr"]["ts"]
            srv.override[(1, "8867-4")] = 131
            await h.wait_for(lambda: h.mq.latest()["hq-cairo.ward.mon1-hr"]["v"] == 131, timeout=10, what="new reading")
            assert h.mq.latest()["hq-cairo.ward.mon1-hr"]["ts"] > first
            # history: every reading of monitor 2 since the backfill, in time order, each once
            hist = series(h, "mon2-hr-hist")
            stamps = [x["ts"] for x in hist]
            assert len(hist) >= 4 and stamps == sorted(stamps) and len(set(stamps)) == len(stamps)
            await asyncio.sleep(2.5)
            stamps = [x["ts"] for x in series(h, "mon2-hr-hist")]
            assert len(set(stamps)) == len(stamps) and len(stamps) > len(hist)
            text = json.dumps([h.mq.msgs(k) for k in ("data", "event", "status")])
            assert "pat-1001" not in text and "pat-1002" not in text
            searches = (await h.admin("browse", {}))["result"]["items"]
            assert [s["name"] for s in searches] == ["vitals", "hr-history"]
            items = (await h.admin("browse", {"path": "vitals"}))["result"]["items"]
            sys_ = next(i for i in items if i["name"] == "Blood pressure panel › Systolic blood pressure")
            assert sys_["address"] == {"search": "vitals", "code": f"{LOINC}|85354-9", "component": f"{LOINC}|8480-6", "device": "Device/monitor-1"}
            assert sys_["info"]["unit"] == "mm[Hg]" and sys_["info"]["patient"].startswith("p-") and sys_["data_type"] == "float"
            adhoc = (await h.admin("browse", {"address": "Observation?code=http://loinc.org|9279-1"}))["result"]["items"]
            assert adhoc[0]["search_entry"]["params"] == {"code": f"{LOINC}|9279-1"} and len(adhoc) == 2           # two devices
            res = (await h.admin("read_now", {"tag_ids": ["hq-cairo.ward.mon1-hr"],
                                              "addresses": [{"address": {"search": "vitals", "code": "8310-5"}, "data_type": "float"}]}))["result"]
            assert res["values"][0]["v"] == 131 and 36 < res["values"][1]["v"] < 38
            t = (await h.admin("test_connection", {}))["result"]["devices"][0]
            assert t["ok"] and t["info"]["fhir_version"] == "4.0.1" and t["info"]["searches"][0].startswith("vitals: ")
            assert h.schema_errors() == []
        assert {m for m, _ in srv.requests} <= {"GET", "POST"} and {p for m, p in srv.requests if m == "POST"} == {"/token"}
        assert not any(p.startswith("/Patient") for _, p in srv.requests)
    try:
        asyncio.run(run())
    finally:
        srv.stop()


def test_oauth_bearer_errors_and_restart():
    srv = FhirServer(auth="oauth2", period_s=0).start()
    try:
        async def run():
            conn = {"auth": "oauth2", "token_url": f"{srv.base_url}/token", "client_id": "opcare-daq", "client_secret_ref": "cs"}
            c = FhirConnector()
            c.secret = lambda ref: "fhir-secret"
            ok = (await c.test_connection(cfg(srv.base_url, conn)))["devices"][0]
            assert ok["ok"], ok
            c.secret = lambda ref: "wrong"
            bad = (await c.test_connection(cfg(srv.base_url, conn)))["devices"][0]
            assert bad["error"]["code"] == "AUTH_FAILED"
            c.secret = lambda ref: "fhir-secret"
            wrong = cfg(srv.base_url, conn, searches=[{"id": "x", "params": {"colour": "blue"}}], points=[("x", {"search": "x", "code": "1"}, "float")])
            res = (await c.test_connection(wrong))["devices"][0]
            assert not res["ok"] and "unknown search parameter colour" in res["error"]["message"]
            # history marks survive a restart: nothing is published twice
            hist_cfg = cfg(srv.base_url, conn, searches=[{"id": "h", "params": {"code": "8867-4"}, "mode": "history", "history_backfill_s": 3600}],
                           points=[("h", {"search": "h", "code": "8867-4", "device": "monitor-1"}, "float")])
            h1 = Harness(FhirConnector(), site=SITE, secrets={"cs": "fhir-secret"})
            async with h1:
                h1.config(hist_cfg)
                await h1.wait_for(lambda: len(series(h1, "h")) >= 7, timeout=10, what="history")
            n1 = len(series(h1, "h"))
            srv.add_set()
            h2 = Harness(FhirConnector(), site=SITE, secrets={"cs": "fhir-secret"})
            import shutil
            shutil.copytree(h1.tmp / "data", h2.tmp / "data")
            async with h2:
                h2.config(hist_cfg)
                await h2.wait_for(lambda: series(h2, "h"), timeout=10, what="after restart")
                await asyncio.sleep(1.5)
                assert len(series(h2, "h")) == 1 and n1 >= 7
                assert h2.schema_errors() == []
        asyncio.run(run())
    finally:
        srv.stop()
    blocked = []
    g = ReadOnlyGuard("fhir", ALLOW["fhir"], on_block=blocked.append)
    for op in ("POST", "PUT", "DELETE", "PATCH"):
        with pytest.raises(ConnectorError):
            g.check(op)
    assert blocked == ["POST", "PUT", "DELETE", "PATCH"] and ALLOW["fhir"] == {"GET", "OAUTH_TOKEN"}
    bad = cfg("http://x", {"auth": "smart_backend", "time_zone": "Mars/Base"},
              searches=[{"id": "a", "params": {"_include": "Observation:subject"}}, {"id": "a", "mode": "history", "params": {"_lastUpdated": "gt2020"}}],
              points=[("p", {"search": "zz", "code": "1"}, "float"), ("q", {"search": "a", "code": "1", "field": "status"}, "float")])
    errs = asyncio.run(FhirConnector().validate(bad))
    for frag in ("IANA", "token_url", "private_key_ref", "used twice", "_include", "_lastUpdated itself", "unknown search 'zz'", "use data_type string"):
        assert any(frag in e for e in errs), (frag, errs)
    assert fhir_time("2026-11-29T10:15:00+02:00") == "2026-11-29T08:15:00.000Z" and fhir_time("2026-11") == "2026-11-01T00:00:00.000Z"


HAPI = os.environ.get("OPCARE_FHIR_HAPI")


@pytest.mark.skipif(not HAPI, reason="OPCARE_FHIR_HAPI not set (CI job medical-interop starts HAPI FHIR)")
def test_interop_with_hapi_fhir():
    # the test (not the connector) loads a device and observations into the HAPI test server
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    run_id = str(int(time.time()))
    bundle = {"resourceType": "Bundle", "type": "transaction", "entry": [
        {"fullUrl": "urn:uuid:dev", "resource": {"resourceType": "Device", "identifier": [{"value": f"opcare-{run_id}"}]},
         "request": {"method": "POST", "url": "Device"}},
        *[{"resource": {"resourceType": "Observation", "status": "final", "code": {"coding": [{"system": LOINC, "code": "8867-4", "display": "Heart rate"}]},
                        "device": {"reference": "urn:uuid:dev"}, "effectiveDateTime": stamp.replace("Z", f".{i:03d}Z"),
                        "valueQuantity": {"value": 70 + i, "unit": "/min"}}, "request": {"method": "POST", "url": "Observation"}} for i in range(3)]]}
    req = urllib.request.Request(HAPI, data=json.dumps(bundle).encode(), method="POST", headers={"Content-Type": "application/fhir+json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        answer = json.loads(r.read())
    device = answer["entry"][0]["response"]["location"].split("/_history")[0]

    async def run():
        conf = cfg(HAPI, searches=[{"id": "hr", "params": {"code": f"{LOINC}|8867-4", "device": device}, "scan_ms": 2000}],
                   points=[("hr", {"search": "hr", "code": "8867-4"}, "float")])
        async with Harness(FhirConnector(), site=SITE) as h:
            h.config(conf)
            await h.wait_for(lambda: h.mq.latest().get("hq-cairo.ward.hr", {}).get("v") == 72, timeout=60, what="newest heart rate from HAPI")
            t = (await h.admin("test_connection", {}))["result"]["devices"][0]
            assert t["ok"] and t["info"]["fhir_version"].startswith("4.0") and "HAPI" in t["info"]["software"]
            items = (await h.admin("browse", {"path": "hr"}))["result"]["items"]
            assert items and items[0]["address"]["code"] == f"{LOINC}|8867-4"
            assert h.schema_errors() == []
    asyncio.run(run())
