"""NTCIP profiles of the SNMP connector (spec 15.9, draft.19): a signal controller (1202), a message sign (1203),
a road weather station (1204) and a radar detector (1209) on tools/simulators/ntcip_devices.py, polled and browsed
over real UDP; every published message checked against the schemas.

CI also checks the connector's NTCIP object table against the published MIBs with net-snmp
(OPCARE_NTCIP_MIBS: a folder with the ITE NTCIP-1201/1203/1204/1209 MIB files; test_table_matches_published_mibs).

Run from the repository root:  python -m pytest connectors/snmp/tests/test_ntcip.py -q
"""
import asyncio
import os
import pathlib
import re
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/snmp", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk.testing import Harness  # noqa: E402
from snmp_connector import SnmpConnector, ntcip  # noqa: E402
from ntcip_devices import ASC, DMS, ESS, TSS, Intersection, detector, message_sign, signal_controller, weather_station  # noqa: E402
from snmp_sim import SnmpAgent  # noqa: E402

SITE = "site-a"


def config(port: int, points: list) -> dict:
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "snmp", "name": "NTCIP",
            "enabled": True,
            "connection": {"version": "1", "port": port, "retries": 0, "community_ref": "community",
                           "devices": [{"id": "int-12", "host": "127.0.0.1", "name": "Main St / 5th Ave"}]},
            "acquisition": {"default_scan_ms": 500, "batch_max_ms": 100, "integrity_s": 0, "request_timeout_ms": 500},
            "points": [{"tag_id": f"{SITE}.{t}", "address": {"device": "int-12", **a}, "data_type": dt, **extra}
                       for t, a, dt, extra in points]}


def test_multi_and_message_id_and_names():
    assert ntcip.multi_to_text("[jl3][fo2]SNOW[nl]USE CAUTION[np]SPEED [[50]][sc3]") == "SNOW / USE CAUTION || SPEED [50]"
    assert ntcip.message_id(bytes([3, 0, 7, 0x12, 0x34])) == "changeable 7"
    assert ntcip.name_of(ASC + ".1.4.1.4.1") == "phaseStatusGroupGreens.1"
    assert ntcip.name_of(ESS + ".2.9.2.1.8.2") == "essSurfaceTemperature.2"
    assert ntcip.name_of(DMS + ".5.8.1.3.5.1") == "dmsMessageMultiString.5.1"
    assert ntcip.name_of(TSS + ".3.1.1.4.3") == "speedData.3"
    assert ntcip.group_member("phaseStatusGroupGreens", "2", 3) == "phase 12 green"
    assert ntcip.group_member("vehicleDetectorStatusGroupActive", "1", 0) == "detector 1 active"
    # every object lies below its profile's root, and no two objects share an OID
    for oid, obj in ntcip.OBJECTS.items():
        assert oid.startswith(ntcip.PROFILES[obj.profile][1] + "."), (oid, obj.name)
    assert len({o.name for o in ntcip.OBJECTS.values()}) == len(ntcip.OBJECTS)


def test_ntcip_devices_polled_and_browsed():
    async def run():
        agent = SnmpAgent("public")
        x = signal_controller(agent, Intersection(t0=0))
        message_sign(agent)
        weather_station(agent)
        detector(agent)
        await agent.start()
        pts = [("phase-2-green", {"oid": ASC + ".1.4.1.4.1", "bit": 1}, "bool", {}),
               ("greens", {"oid": ASC + ".1.4.1.4.1"}, "int", {}),
               ("control", {"oid": ASC + ".3.5.0"}, "string", {}),
               ("flash", {"oid": ASC + ".3.6.0"}, "string", {}),
               ("det-1-occ", {"oid": ASC + ".2.5.4.1.2.1"}, "float", {"scaling": {"gain": 0.5, "offset": 0}, "unit": "%"}),
               ("det-4-occ", {"oid": ASC + ".2.5.4.1.2.4"}, "float", {}),
               ("sign-text", {"oid": DMS + ".5.8.1.3.5.1", "transform": "multi"}, "string", {}),
               ("sign-source", {"oid": DMS + ".6.5.0", "transform": "message_id"}, "string", {}),
               ("sign-lamp-error", {"oid": DMS + ".9.7.1.0", "bit": 4}, "bool", {}),
               ("air-temp", {"oid": ESS + ".2.5.2.1.3.1"}, "float", {"scaling": {"gain": 0.1, "offset": 0}, "unit": "°C"}),
               ("surface-2-temp", {"oid": ESS + ".2.9.2.1.8.2"}, "float", {}),
               ("surface-1-status", {"oid": ESS + ".2.9.2.1.7.1"}, "string", {}),
               ("wind", {"oid": ESS + ".1.11.2.0"}, "float", {"scaling": {"gain": 0.1, "offset": 0}, "unit": "m/s"}),
               ("zone-1-speed", {"oid": TSS + ".3.1.1.4.1"}, "float", {"scaling": {"gain": 0.1, "offset": 0}, "unit": "km/h"}),
               ("zone-4-speed", {"oid": TSS + ".3.1.1.4.4"}, "float", {}),
               ("zone-4-status", {"oid": TSS + ".3.1.1.5.4"}, "string", {})]
        async with Harness(SnmpConnector(), site=SITE, secrets={"community": "public"}) as h:
            h.config(config(agent.port, pts))
            await h.wait_for(lambda: len(h.mq.latest()) == len(pts), timeout=8, what="all NTCIP values")
            v = {k.split(".", 1)[1]: x for k, x in h.mq.latest().items()}
            greens = v["greens"]["v"]
            assert v["phase-2-green"]["v"] is bool(greens & 2)
            assert v["control"]["v"] == "systemControl" and v["flash"]["v"] == "notFlash"
            assert v["det-1-occ"]["v"] == 17.0 and v["det-1-occ"]["q"] == 192
            assert v["det-4-occ"]["q"] == 0 and v["det-4-occ"]["f"] == ["NOT_AVAILABLE"]     # 211: no-activity fault
            assert v["sign-text"]["v"] == "ACCIDENT AHEAD / LEFT LANE CLOSED || USE EXIT 14 / EXPECT DELAYS"
            assert v["sign-source"]["v"] == "changeable 7" and v["sign-lamp-error"]["v"] is True
            assert 1.0 <= v["air-temp"]["v"] <= 6.5
            assert v["surface-2-temp"]["q"] == 0 and v["surface-2-temp"]["f"] == ["NOT_AVAILABLE"]          # 1001
            assert v["surface-1-status"]["v"] in ("dry", "dew")
            assert 3.0 <= v["wind"]["v"] <= 5.3
            assert 82 <= v["zone-1-speed"]["v"] <= 96
            assert v["zone-4-speed"]["q"] == 0 and v["zone-4-status"]["v"] == "noActivity"

            # browse: the NTCIP folder at the top, the profiles found on the device, then named objects with units
            top = (await h.admin("browse", {"path": "int-12"}))["result"]["items"]
            assert top[0]["path"] == "int-12/ntcip:"
            profs = {i["path"].split(":")[-1]: i["info"]["supported"] for i in
                     (await h.admin("browse", {"path": "int-12/ntcip:"}))["result"]["items"]}
            assert profs == {"ntcip1202": True, "ntcip1203": True, "ntcip1204": True, "ntcip1209": True, "ntcip1201": True}
            asc = {i["name"]: i for i in (await h.admin("browse", {"path": "int-12/ntcip:ntcip1202"}))["result"]["items"]}
            assert asc["phase 4 green"]["address"] == {"device": "int-12", "oid": ASC + ".1.4.1.4.1", "bit": 3}
            assert asc["unitControlStatus.0"]["info"]["sample"] == "systemControl" and asc["unitControlStatus.0"]["data_type"] == "string"
            assert asc["detectorOccupancy.1 (%)"]["info"]["scale"] == 0.5
            assert asc["shortAlarmStatus.0"]["info"]["bits"] == "5 detectorFault"
            assert "shortAlarmStatus.0: detectorFault" in asc
            ess = {i["name"]: i for i in (await h.admin("browse", {"path": "int-12/ntcip:ntcip1204"}))["result"]["items"]}
            assert ess["essSurfaceTemperature.2 (°C)"]["info"]["sample"] == "missing / error"
            assert ess["essLatitude.0 (°)"]["info"]["sample"] == "30.04442"
            dms = {i["name"]: i for i in (await h.admin("browse", {"path": "int-12/ntcip:ntcip1203"}))["result"]["items"]}
            assert dms["dmsMessageMultiString.5.1"]["address"]["transform"] == "multi"
            assert dms["dmsMessageMultiString.5.1"]["info"]["sample"].startswith("ACCIDENT AHEAD")
            assert h.schema_errors() == []
        assert set(agent.log) <= {"GetRequest", "GetNextRequest"}           # v1: Get and GetNext only, never Set
        agent.stop()
        assert x.length == sum(g + 6 for _, _, g in [(1, 5, 8), (2, 6, 25), (3, 7, 8), (4, 8, 20)])
    asyncio.run(run())


@pytest.mark.skipif(not os.environ.get("OPCARE_NTCIP_MIBS") or not shutil.which("snmptranslate"),
                    reason="needs OPCARE_NTCIP_MIBS (the ITE NTCIP MIB files) and net-snmp's snmptranslate (CI)")
def test_table_matches_published_mibs():
    """net-snmp parses the published MIBs (1201, 1203, 1204, 1209) and resolves every object name of our table.
    The device-type arc (1.3.6.1.4.1.1206.4.2.N) comes from NTCIP 8004, which the MIBs import, so the comparison is
    on the part below it (the 1203 v04 draft file itself registers its module under the wrong arc); NTCIP 1202 v03's
    MIB is not published openly and is checked against the v02 standard text instead."""
    stubs = pathlib.Path(__file__).with_name("ntcip_mib_stubs")
    mibpath = f"+{os.environ['OPCARE_NTCIP_MIBS']}:{stubs}:{os.environ.get('OPCARE_IETF_MIBS', '/var/lib/mibs/ietf')}"
    objs = [(oid, o) for oid, o in ntcip.OBJECTS.items() if o.profile != "ntcip1202"]
    out = subprocess.run(["snmptranslate", "-M", mibpath, "-m", "ALL", "-Pu", "-Le", "-On", "-IR", *[o.name for _, o in objs]],
                         capture_output=True, text=True).stdout.split()
    assert len(out) == len(objs), out
    for (oid, obj), theirs in zip(objs, out):
        below = lambda x: x.strip(".").split(".")[10:]                     # noqa: E731
        assert below(theirs) == below(oid), (obj.name, oid, theirs)
    assert len(objs) > 80


V02_ONLY = {"ringStatus"}            # in NTCIP 1202 v02 and later, not in the openly published v01 MIB nor in IRIS


@pytest.mark.skipif(not os.environ.get("OPCARE_NTCIP_1202_SOURCES"), reason="needs NTCIP 1202 object definitions (OPCARE_NTCIP_1202_SOURCES, CI)")
def test_1202_objects_match_published_definitions():
    """NTCIP 1202 OIDs rebuilt from independent spellings (CI, never committed): a published NTCIP 1202 v01 MIB file
    ('name OBJECT-TYPE ... ::= { parent n }'), MnDOT IRIS's MIB1202.java ('name (parent, n),', GPL, test-only) and,
    when ntcip.org lets the runner download it, the v02.19 standard as text. Every object must be found in at least
    one source and no two sources may disagree."""
    reg, standard_text = {}, False
    for f in os.environ["OPCARE_NTCIP_1202_SOURCES"].split(os.pathsep):
        raw = pathlib.Path(f).read_text(errors="replace")
        text = re.sub(r"\s+", " ", raw)
        if f.endswith(".java"):
            found = re.findall(r"\b([a-z][A-Za-z0-9]+)\s*\(\s*(?:MIB1201\.)?([a-zA-Z0-9]+)\s*,\s*(\d+)\s*\)", text)
        else:
            standard_text |= f.endswith(".txt")
            found = re.findall(r"\b([a-z][A-Za-z0-9]+) (?:OBJECT-TYPE|OBJECT IDENTIFIER)\b(?:(?!OBJECT-TYPE|OBJECT IDENTIFIER).){0,4000}?::= ?\{ ?([a-zA-Z0-9]+) (\d+) ?\}", text)
        for name, parent, n in found:
            if name in reg and reg[name] != (parent, n):
                raise AssertionError(f"{f}: {name} is {{ {parent} {n} }}, another source says {reg[name]}")
            reg[name] = (parent, n)
    reg.setdefault("asc", ("devices", "1"))

    def oid(name):
        if name == "devices":
            return ntcip.DEVICES
        if name not in reg:
            raise LookupError(f"{name}: no definition found")
        parent, n = reg[name]
        return f"{oid(parent)}.{n}"
    problems, checked = [], 0
    for o, obj in ntcip.OBJECTS.items():
        if obj.profile == "ntcip1202":
            try:
                if oid(obj.name) != o:
                    problems.append((obj.name, o, oid(obj.name)))
                checked += 1
            except LookupError as exc:
                if obj.name not in V02_ONLY or standard_text:
                    problems.append(str(exc))
    assert not problems, problems
    assert checked > 40
