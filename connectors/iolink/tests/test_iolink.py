"""IO-Link connector tests with tools/simulators/iolink_master.py: both master interfaces (IoT Core, JSON REST v2 and
legacy v1), IODD decoding (records with bit offsets, signed values with gradients and units, single values, a Float32
process data), raw decoding without an IODD, acyclic parameters, port status, a device unplugged and plugged back,
Basic authentication, browse with an unconfigured device, test_connection with the IODD check, and the read-only rule.

Interoperability (installed in CI, skipped locally when missing):
  iodd-parser (MIT, built on the IO-Link Community's official IODD 1.1 XSDs): the simulator's IODDs are accepted by it
  and our reader gives the same items, bit offsets and names; with OPCARE_IODD_SAMPLES=1 the same check runs on real
  vendor IODDs (ifm, Balluff) fetched from public repositories.
  The IO-Link Community's OpenAPI description of the JSON REST API (OPCARE_IOLINK_OPENAPI=<path to a clone of
  iolinkcommunity/JSON_for_IO-Link>): every answer the simulator gives the connector is validated against its schemas.

Run from the repository root:  python -m pytest connectors/iolink/tests -q
"""
import asyncio
import functools
import importlib.util
import os
import pathlib
import struct
import sys
import tempfile
import urllib.error
import urllib.request
import warnings
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/iolink", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from iolink_connector import IoLinkConnector  # noqa: E402
from iolink_connector import iodd as I  # noqa: E402
from iolink_master import DEVICES, IoTCoreMaster, JsonRestMaster, Sensors, iodd  # noqa: E402
from opcare_connector_sdk import Q  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402

SITE = "plant-a"
SECRETS = {"iodd-dt35": iodd(1), "iodd-tt20": iodd(2), "iodd-pt10": iodd(3), "master-pass": "iol-2026"}
DEVS = [{"id": "level-sensor", "port": 1, "iodd_ref": "iodd-dt35", "name": "Tank 1 level"},
        {"id": "oven-temp", "port": 2, "iodd_ref": "iodd-tt20"},
        {"id": "air-pressure", "port": 3}]                                     # no IODD: decoded by bit offset and type
POINTS = [
    ("distance", {"device": "level-sensor", "item": "Distance"}, "float"),
    ("signal", {"device": "level-sensor", "item": "Signal level"}, "float"),
    ("out1", {"device": "level-sensor", "item": "OUT1"}, "bool"),
    ("temp", {"device": "oven-temp", "item": "Temperature"}, "float"),
    ("temp_status", {"device": "oven-temp", "item": "Device status"}, "string"),
    ("pressure", {"device": "air-pressure", "bit_offset": 0, "bit_length": 32, "type": "float32"}, "float"),
    ("raw_temp", {"device": "oven-temp", "bit_offset": 16, "bit_length": 16, "type": "int", "gradient": 0.1}, "float"),
    ("port_status", {"device": "level-sensor", "status": True}, "string"),
    ("serial", {"device": "level-sensor", "index": 21}, "string"),
    ("op_hours", {"device": "oven-temp", "index": 80}, "float"),
    ("app_tag", {"device": "air-pressure", "index": 24}, "string"),
]


def sync(f):
    @functools.wraps(f)
    def run():
        asyncio.run(asyncio.wait_for(f(), 120))
    return run


def have(mod):
    return importlib.util.find_spec(mod) is not None


def cfg(conn, points, rev=1, scan=300):
    return {"spec": "1.0", "revision": rev, "site": SITE, "source_id": "src-test", "type": "iolink", "name": "Line 1 IO-Link", "enabled": True,
            "connection": conn, "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "default_scan_ms": scan},
            "points": [{"tag_id": f"{SITE}.iol.{n.replace('_', '-')}", "address": a, "data_type": dt} for n, a, dt in points]}


def latest(h):
    return {k.split(".")[-1].replace("-", "_"): v for k, v in h.mq.latest().items()}


async def adm(h, op, args=None):
    r = await h.admin(op, args, 15000)
    return r.get("result", r)


def test_iodd_decoding():
    s = Sensors()
    dt = I.parse(iodd(1))
    assert (dt.vendor_id, dt.device_id, dt.product_name) == (1999, 101, "Distance sensor OP-DT35")
    assert [(i.name, i.bit_offset, i.unit) for i in dt.items()] == [("Distance", 16, "mm"), ("Signal level", 8, "%"), ("OUT1", 0, None), ("OUT2", 1, None)]
    assert I.decode(struct.pack(">HBB", 400, 87, 3), dt) == {"Distance": 400, "Signal level": 87, "OUT1": True, "OUT2": True}
    tt = I.parse(iodd(2))
    v = I.decode(struct.pack(">hBB", -125, 2, 0), tt)
    assert v["Temperature"] == pytest.approx(-12.5) and v["Device status"] == 2
    assert I.decode_item(struct.pack(">hBB", -125, 2, 0), tt.item("Device status"), names=True) == "Fault"
    assert tt.item("Temperature").unit == "°C" and tt.item(1).name == "Temperature"
    pt = I.parse(iodd(3))
    assert I.decode(struct.pack(">f", 6.5), pt) == {"Pressure": 6.5} and pt.items()[0].unit == "bar"
    assert dt.variables["V_OperatingHours"].index == 80 and dt.variables["V_SerialNumber"].index == 21
    with pytest.raises(I.IoddError):
        I.extract(b"\x01", 4, I.Datatype("UIntegerT", 8))
    with pytest.raises(I.IoddError):
        I.parse("<Device/>")
    assert len(s.pd(1)) == 4


@sync
async def test_iot_core_master():
    sensors = Sensors()
    m = await IoTCoreMaster(sensors).start()
    try:
        h = Harness(IoLinkConnector(), site=SITE, secrets=SECRETS)
        async with h:
            h.config(cfg({"api": "iotcore", "url": m.url, "devices": DEVS}, POINTS))
            want = {n for n, _, _ in POINTS}
            await h.wait_for(lambda: want <= set(latest(h)), 10)
            v = latest(h)
            assert 300 <= v["distance"]["v"] <= 720 and v["signal"]["v"] == 87 and isinstance(v["out1"]["v"], bool)
            assert 18 <= v["temp"]["v"] <= 25 and v["temp_status"]["v"] in ("OK", "Warning") and 5.8 < v["pressure"]["v"] < 6.6
            assert v["raw_temp"]["v"] == pytest.approx(v["temp"]["v"], abs=0.2) and v["port_status"]["v"] == "DEVICE_ONLINE"
            assert v["serial"]["v"] == "DT35-000417" and v["op_hours"]["v"] == 17522 and v["app_tag"]["v"] == "AIR SUPPLY"
            m.unplug(3)                                                                                       # a device unplugged
            await h.wait_for(lambda: latest(h)["pressure"]["q"] == Q.BAD_COMM_FAILURE, 5)
            assert any(e["type"] == "conn.lost" and e.get("device") == "air-pressure" for e in h.mq.msgs("event"))
            m.unplug(3, False)
            await h.wait_for(lambda: latest(h)["pressure"]["q"] == Q.GOOD, 5)
            res = await adm(h, "test_connection", {"config": cfg({"api": "iotcore", "url": m.url, "devices": DEVS}, POINTS)})
            d = {x["id"]: x for x in res["devices"]}
            assert d["level-sensor"]["ok"] and "matches the device" in d["level-sensor"]["info"]["iodd"] and "Distance=" in d["level-sensor"]["info"]["decoded"]
            assert d["level-sensor"]["info"]["master"].startswith("ifm") and d["air-pressure"]["info"]["pd_bytes"] == 4
            top = await adm(h, "browse", {"path": ""})
            names = {i["name"] for i in top["items"]}
            assert "Tank 1 level" in names and any("Port 4" in n for n in names)
            dev = await adm(h, "browse", {"path": "oven-temp"})
            t = next(i for i in dev["items"] if i["name"] == "Temperature")
            assert t["address"] == {"device": "oven-temp", "item": "Temperature"} and t["info"]["unit"] == "°C"
            assert any(i["address"].get("index") == 80 for i in dev["items"])
            raw = await adm(h, "browse", {"path": "air-pressure"})
            assert any(i["address"].get("bit_offset") == 24 for i in raw["items"])
            rn = await adm(h, "read_now", {"addresses": [{"address": {"device": "level-sensor", "index": 18}, "data_type": "string"}]})
            assert rn["values"][0]["v"] == "Distance sensor OP-DT35"
        assert m.writes == [] and {r[2] and __import__("json").loads(r[2])["adr"].rsplit("/", 1)[-1] for r in m.requests} <= {"getdata", "getdatamulti", "gettree", "iolreadacyclic"}
        assert h.schema_errors() == []
    finally:
        m.stop()


@sync
async def test_json_rest_master_and_auth():
    sensors = Sensors()
    m2 = await JsonRestMaster(sensors, username="opcare", password="iol-2026").start()
    m1 = await JsonRestMaster(sensors, version=1).start()
    try:
        h = Harness(IoLinkConnector(), site=SITE, secrets=SECRETS)
        async with h:
            conn = {"url": m2.url, "auth": "basic", "username": "opcare", "password_ref": "master-pass", "devices": DEVS}
            h.config(cfg(conn, POINTS))
            want = {n for n, _, _ in POINTS}
            await h.wait_for(lambda: want <= set(latest(h)) and latest(h)["distance"]["q"] == Q.GOOD, 10)
            v = latest(h)
            assert v["temp_status"]["v"] in ("OK", "Warning") and v["serial"]["v"] == "DT35-000417" and v["port_status"]["v"] == "DEVICE_ONLINE"
            bad = await adm(h, "test_connection", {"config": cfg({"url": m2.url, "devices": DEVS}, POINTS)})
            assert bad["devices"][0]["error"]["code"] == "AUTH_FAILED"
            v1 = await adm(h, "test_connection", {"config": cfg({"url": m1.url, "devices": DEVS}, POINTS)})
            assert all(x["ok"] for x in v1["devices"]) and v1["devices"][0]["info"]["api"] == "JSON REST"
            h.config(cfg({"url": m1.url, "devices": DEVS}, POINTS, rev=2))                                   # a v1 master (/processdata/value)
            await asyncio.sleep(1)
            await h.wait_for(lambda: latest(h)["pressure"]["q"] == Q.GOOD, 5)
            top = await adm(h, "browse", {"path": ""})
            assert {i["info"]["port"] for i in top["items"]} == {1, 2, 3, 4}
        assert m1.writes == [] and m2.writes == [] and {r[0] for r in m1.requests + m2.requests} == {"GET"}
        assert h.schema_errors() == []
    finally:
        m1.stop()
        m2.stop()


def fetch_sample(url: str, tries: int = 4):
    """A public sample file, with retries: raw.githubusercontent.com answers 503 "Backend.max_conn reached" when busy."""
    import time
    for i in range(tries):
        try:
            return urllib.request.urlopen(url, timeout=30).read()
        except urllib.error.HTTPError as e:
            if e.code < 500 and e.code != 429:
                raise
        except (urllib.error.URLError, TimeoutError, OSError):
            pass
        time.sleep(5 * (i + 1))
    return None


@pytest.mark.skipif(not have("iodd_parser"), reason="iodd-parser (the official IODD XSDs) is installed in CI")
def test_interop_iodd_parser():
    from iodd_parser import IODDParser
    files = [(f"Opcare-{DEVICES[p]['product']}-IODD1.1.xml", iodd(p).encode()) for p in (1, 2, 3)]
    if os.environ.get("OPCARE_IODD_SAMPLES"):
        for url in ("https://raw.githubusercontent.com/united-manufacturing-hub/umh-archive/main/sensorconnect/src/iodd_files/ifm-000174-20150804-IODD1.1.xml",
                    "https://raw.githubusercontent.com/domdeger/IOLink.NET/main/samples/iodds/Balluff-BISM4A308240107S4-CCM-20210928-IODD1.1.xml"):
            data = fetch_sample(url)
            if data is None:                           # GitHub's raw file server busy: our own IODDs are still checked
                warnings.warn(f"sample IODD not downloaded (server busy): {url}")
                continue
            files.append((url.rsplit("/", 1)[-1], data))
    d = tempfile.mkdtemp()
    for name, data in files:
        z = os.path.join(d, name + ".zip")
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr(name, data)
        ref = IODDParser().parse_and_resolve(z)
        ours = I.parse(data)
        assert ours.product_name == ref.device_name, name
        pin = next(iter(ref.process_data.values())).process_data_in
        assert ours.layout().bit_length == pin.bit_length, name
        if hasattr(pin.datatype, "items"):
            assert [(i.subindex, i.bit_offset, i.name) for i in ours.items()] == [(i.subindex, i.bit_offset, i.name) for i in pin.datatype.items], name
        for code, unit in I.UNITS.items():
            if code in ref.units:
                assert ref.units[code].abbreviation == unit, (code, unit)


@pytest.mark.skipif(not os.environ.get("OPCARE_IOLINK_OPENAPI"), reason="the IO-Link Community's OpenAPI files are cloned in CI")
@sync
async def test_interop_openapi_schemas():
    """Every JSON answer the connector gets from the simulated master is valid against the official OpenAPI schemas."""
    import json

    import jsonschema
    import yaml
    from referencing import Registry, Resource
    from referencing.jsonschema import DRAFT202012
    base = pathlib.Path(os.environ["OPCARE_IOLINK_OPENAPI"])
    api = yaml.safe_load((base / "JSON_for_IO-Link_unmerged.yaml").read_text())
    schemas = yaml.safe_load((base / "schemas.yaml").read_text())
    reg = Registry().with_resource("schemas.yaml", Resource.from_contents(schemas, default_specification=DRAFT202012))

    def fix(node):
        if isinstance(node, dict):
            return {k: (v.replace("./schemas.yaml#", "schemas.yaml#") if k == "$ref" and isinstance(v, str) else fix(v)) for k, v in node.items()}
        if isinstance(node, list):
            return [fix(x) for x in node]
        return node
    templates = []
    for path, ops in api["paths"].items():
        r = ((ops.get("get") or {}).get("responses") or {}).get("200") or ((ops.get("get") or {}).get("responses") or {}).get(200)
        if r and "application/json" in r.get("content", {}):
            import re
            templates.append((re.compile("^/iolink/v2" + re.sub(r"\{[^}]+\}", "[^/]+", path) + "$"), fix(r["content"]["application/json"]["schema"]), path))
    m = await JsonRestMaster(Sensors()).start()
    try:
        h = Harness(IoLinkConnector(), site=SITE, secrets=SECRETS)
        async with h:
            h.config(cfg({"url": m.url, "devices": DEVS}, POINTS))
            await h.wait_for(lambda: {n for n, _, _ in POINTS} <= set(latest(h)), 10)
            await adm(h, "test_connection", {"config": cfg({"url": m.url, "devices": DEVS}, POINTS)})
            await adm(h, "browse", {"path": ""})
        checked = set()
        for method, target, _ in m.requests:
            path = target.split("?")[0]
            status, doc = m.handle(method, target, b"")
            for rx, schema, name in templates:
                if rx.match(path) and status == 200:
                    jsonschema.Draft202012Validator(schema, registry=reg).validate(json.loads(json.dumps(doc)))
                    checked.add(name)
        assert {"/gateway/identification", "/devices", "/devices/{deviceAlias}/processdata/getdata/value",
                "/devices/{deviceAlias}/parameters/{parameterIdent}/value", "/masters/{masterNumber}/ports"} <= checked, checked
    finally:
        m.stop()
