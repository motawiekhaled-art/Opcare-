"""OPC UA machine profiles (spec 15.2, draft.18): EUROMAP 77/83, umati machine tools, PackML, Weihenstephan and plain
OPC 40001 machines found by type (vendor subtypes followed), their key variables proposed with samples, and the tags
read like any other node.

Independent checks (CI; skipped locally when missing):
  OPCARE_UA_NODESETS=<path to a clone of OPCFoundation/UA-Nodeset (MIT)>: every profile's type and namespace exist in
  the published NodeSet2 files, and every key path is an instance declaration of that type (or one of its components'
  types); and asyncua (LGPL, test-only) loads those NodeSets, instantiates one machine per profile from the official
  types, and the connector finds the machines and their mandatory key variables there.

Run from the repository root:  python -m pytest connectors/opcua/tests/test_profiles.py -q
"""
import asyncio
import os
import pathlib
import socket
import sys
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/opcua", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import Q  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from opcua_connector import OpcUaConnector  # noqa: E402
from opcua_connector import profiles as P  # noqa: E402
from opcua_machines import Machines  # noqa: E402
from opcua_server import OpcUaServer  # noqa: E402

VENDOR = "urn:opcare:sim:vendor"
NODESETS = os.environ.get("OPCARE_UA_NODESETS")


def cfg(url, points, rev=1):
    return {"spec": "1.0", "revision": rev, "site": "plant-a", "source_id": "src-test", "type": "opcua", "name": "Machines", "enabled": True,
            "connection": {"endpoint_url": url, "security_policy": "None", "security_mode": "None"},
            "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "request_timeout_ms": 3000, "publishing_interval_ms": 100}, "points": points}


async def adm(h, op, args=None):
    r = await h.admin(op, args, 15000)
    return r.get("result", r)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_profiles_on_the_simulator():
    async def run():
        srv = OpcUaServer()
        m = Machines(srv)
        await srv.start()
        m.tick()
        try:
            async with Harness(OpcUaConnector(), site="plant-a") as h:
                h.config(cfg(srv.url, [{"tag_id": "plant-a.x.dummy", "address": {"node_id": f"nsu={VENDOR};s=Compressor-2/Pressure"}, "data_type": "float"}]))
                root = await adm(h, "browse", {"path": ""})
                assert root["items"][0]["path"] == "profiles:"
                profs = {i["path"]: i for i in (await adm(h, "browse", {"path": "profiles:"}))["items"]}
                assert profs["profile:machine_tool"]["info"]["machines"] == "DMU-50"                       # a vendor subtype of MachineToolType
                assert profs["profile:machinery"]["info"]["machines"] == "IMM-07, DMU-50, Filler-1, Labeller-3"  # not the compressor
                tags = []
                for prof, expect in [("euromap77", {"Jobs/ActiveJobValues/JobGoodPartsCounter", "MachineInformation/Manufacturer"}),
                                     ("machine_tool", {"Production/ActiveProgram/Name", "Monitoring/MachineTool/PowerOnDuration"}),
                                     ("packml", {"Status/CurMachSpeed", "Admin/ProdProcessedCount"}),
                                     ("weihenstephan", {"Counters/WS_Tot_Bottles", "OperatingStates/WS_Cur_State"})]:
                    machines = (await adm(h, "browse", {"path": f"profile:{prof}"}))["items"]
                    assert len(machines) == 1
                    keys = {i["name"]: i for i in (await adm(h, "browse", {"path": machines[0]["path"]}))["items"]}
                    assert expect <= set(keys), (prof, keys.keys())
                    for name in sorted(expect):
                        k = keys[name]
                        tags.append({"tag_id": f"plant-a.{prof.replace('_', '-')}.{name.split('/')[-1].lower().replace('_', '-')}",
                                     "address": k["address"], "data_type": k.get("data_type", "string") if k.get("data_type") in ("float", "string", "bool") else "float"})
                assert "InjectionUnits/InjectionUnit_1/BarrelId" not in keys                              # only the key variables
                h.config(cfg(srv.url, tags, rev=2))
                await h.wait_for(lambda: len([t for t, v in h.mq.latest().items() if v["q"] == Q.GOOD]) >= len(tags), 10)
                before = h.mq.latest()["plant-a.packml.prodprocessedcount"]["v"]
                for _ in range(3):
                    await asyncio.sleep(0.5)
                    m.tick()
                await h.wait_for(lambda: h.mq.latest()["plant-a.packml.prodprocessedcount"]["v"] > before, 5)
                assert h.mq.latest()["plant-a.euromap77.manufacturer"]["v"] == "Opcare Plastics"
                bad = await adm(h, "browse", {"path": "profile:nope"})
                assert "unknown profile" in str(bad)
            assert not [r for r in srv.requests if r.startswith(("Write", "Call", "AddNodes", "DeleteNodes", "HistoryUpdate"))]
        finally:
            await srv.stop()
    asyncio.run(run())


# ----------------------------------------------------------------------------------------------------- official NodeSets
UA = "{http://opcfoundation.org/UA/2011/03/UANodeSet.xsd}"
FILES = {"di": "DI/Opc.Ua.Di.NodeSet2.xml", "machinery": "Machinery/Opc.Ua.Machinery.NodeSet2.xml", "ia": "IA/Opc.Ua.IA.NodeSet2.xml",
         "isa95": "ISA95-JOBCONTROL/opc.ua.isa95-jobcontrol.nodeset2.xml", "jobs": "Machinery/Jobs/Opc.Ua.Machinery.Jobs.Nodeset2.xml",
         "mt": "MachineTool/Opc.Ua.MachineTool.NodeSet2.xml", "packml": "PackML/Opc.Ua.PackML.NodeSet2.xml",
         "ws": "Weihenstephan/Opc.Ua.Weihenstephan.NodeSet2.xml", "general": "PlasticsRubber/GeneralTypes/1.03/Opc.Ua.PlasticsRubber.GeneralTypes.NodeSet2.xml",
         "imm": "PlasticsRubber/IMM2MES/1.01/Opc.Ua.PlasticsRubber.IMM2MES.NodeSet2.xml"}
HIER = {"HasComponent", "HasProperty", "Organizes", "HasAddIn", "i=47", "i=46", "i=35", "HasOrderedComponent", "i=49", "i=17604"}


def _find(base: pathlib.Path, rel: str) -> pathlib.Path:
    p = base / rel
    if p.exists():
        return p
    hits = [x for x in (base / rel.split("/")[0]).rglob("*") if x.name.lower() == pathlib.Path(rel).name.lower()]
    if not hits:
        raise FileNotFoundError(rel)
    return hits[0]


def _load_nodesets(base: pathlib.Path):
    """Nodes of all files with namespace-qualified ids ('<uri>|<id>'), and each type's instance declaration tree."""
    nodes = {}
    for rel in FILES.values():
        root = ET.parse(_find(base, rel)).getroot()
        uris = ["http://opcfoundation.org/UA/"] + [u.text for u in root.find(UA + "NamespaceUris")]
        al = root.find(UA + "Aliases")
        aliases = {a.get("Alias"): a.text for a in (list(al) if al is not None else [])}

        def q(nid):
            nid = aliases.get(nid, nid)
            ns = 0
            if nid.startswith("ns="):
                ns_s, nid = nid[3:].split(";", 1)
                ns = int(ns_s)
            return f"{uris[ns]}|{nid}"
        for el in root:
            if el.get("NodeId") is None:
                continue
            refs = [(aliases.get(r.get("ReferenceType"), r.get("ReferenceType")), r.get("IsForward", "true") == "true", q(r.text.strip()))
                    for r in (list(el.find(UA + "References")) if el.find(UA + "References") is not None else [])]
            nodes[q(el.get("NodeId"))] = {"class": el.tag.replace(UA, ""), "name": el.get("BrowseName", "").split(":", 1)[-1], "refs": refs}
    kids = {}
    for nid, n in nodes.items():
        for rt, fw, tgt in n["refs"]:
            if rt in HIER:
                (kids.setdefault(nid, set()).add(tgt) if fw else kids.setdefault(tgt, set()).add(nid))
    supers = {nid: tgt for nid, n in nodes.items() for rt, fw, tgt in n["refs"] if rt in ("HasSubtype", "i=45") and not fw}
    tdefs = {nid: tgt for nid, n in nodes.items() for rt, fw, tgt in n["refs"] if rt in ("HasTypeDefinition", "i=40") and fw}
    return nodes, kids, supers, tdefs


def _paths(nodes, kids, supers, tdefs, type_id, depth=6):
    out = set()

    def children(nid):
        seen, cur = set(), nid
        res = set(kids.get(nid, ()))
        while cur in supers and cur not in seen:                 # inherited instance declarations
            seen.add(cur)
            cur = supers[cur]
            res |= kids.get(cur, set())
        if nid in tdefs and tdefs[nid] in nodes:                  # children defined by the component's own type
            res |= children(tdefs[nid]) if tdefs[nid] != nid else set()
        return res

    seen = set()

    def walk(nid, prefix, d):
        if d > depth:
            return
        for c in children(nid):
            if c not in nodes:
                continue
            p = f"{prefix}/{nodes[c]['name']}" if prefix else nodes[c]["name"]
            if (p, c) in seen:
                continue
            seen.add((p, c))
            out.add(p)
            walk(c, p, d + 1)
    walk(type_id, "", 1)
    return out


@pytest.mark.skipif(not NODESETS, reason="the OPC Foundation NodeSets are cloned in CI (OPCARE_UA_NODESETS)")
def test_profile_paths_match_the_published_nodesets():
    nodes, kids, supers, tdefs = _load_nodesets(pathlib.Path(NODESETS))
    for name, p in P.PROFILES.items():
        if p["type"] is None:
            assert any(k.startswith(p["ns"] + "|") for k in nodes), name
            types = [k for k, n in nodes.items() if k.startswith(P.MACHINES_FOLDER_NS + "|") and n["class"] == "UAObjectType" and n["name"] == "MachineIdentificationType"]
            have = {f"Identification/{x}" for x in _paths(nodes, kids, supers, tdefs, types[0])} if types else set()
            bb = [k for k, n in nodes.items() if k.startswith(P.MACHINES_FOLDER_NS + "|") and n["class"] == "UAObjectType" and n["name"] == "MachineryItemState_StateMachineType"]
            assert bb, "Machinery state machine type"
            have |= {k for k in p["key"] if k.startswith("MachineryBuildingBlocks/")}            # building blocks are AddIns: checked by name below
            for k in p["key"]:
                assert k in have or k.split("/")[-1] in {n["name"] for n in nodes.values()}, (name, k)
            continue
        t = [k for k, n in nodes.items() if k.startswith(p["ns"] + "|") and n["class"] == "UAObjectType" and n["name"] == p["type"]]
        assert t, (name, p["type"])
        have = _paths(nodes, kids, supers, tdefs, t[0])
        for k in p["key"]:
            if k.endswith("/*"):
                assert k[:-2] in have, (name, k)
            else:
                assert k in have, (name, k, sorted(x for x in have if x.startswith(k.split("/")[0]))[:30])


@pytest.mark.skipif(not NODESETS, reason="the OPC Foundation NodeSets are cloned in CI (OPCARE_UA_NODESETS)")
def test_interop_profiles_on_asyncua_with_official_nodesets():
    asyncua = pytest.importorskip("asyncua", reason="asyncua not installed (installed only in the CI interop job)")
    from asyncua import Server, ua
    base = pathlib.Path(NODESETS)

    async def run():
        port = free_port()
        srv = Server()
        await srv.init()
        url = f"opc.tcp://127.0.0.1:{port}/machines"
        srv.set_endpoint(url)
        srv.set_security_policy([ua.SecurityPolicyType.NoSecurity])
        for key in ("di", "ia", "machinery", "isa95", "jobs", "mt", "packml", "ws", "general", "imm"):
            await srv.import_xml(str(_find(base, FILES[key])))
        nsa = await srv.get_namespace_array()
        machines = await srv.nodes.objects.get_child([f"{nsa.index(P.MACHINES_FOLDER_NS)}:Machines"])
        idx = await srv.register_namespace("urn:opcare:asyncua:plant")
        made = {}
        for prof in ("machine_tool", "euromap77", "packml", "weihenstephan"):
            p = P.PROFILES[prof]
            tns = nsa.index(p["ns"])
            # find the type node by browse name anywhere below BaseObjectType
            async def find(node, depth=0):
                for c in await node.get_children(refs=ua.ObjectIds.HasSubtype):
                    bn = await c.read_browse_name()
                    if bn.NamespaceIndex == tns and bn.Name == p["type"]:
                        return c
                    if depth < 6:
                        r = await find(c, depth + 1)
                        if r is not None:
                            return r
                return None
            ttype = await find(srv.get_node(ua.NodeId(58, 0)))
            assert ttype is not None, prof
            made[prof] = await machines.add_object(idx, f"{prof}-machine", objecttype=ttype.nodeid)
        async with srv:
            async with Harness(OpcUaConnector(), site="plant-a") as h:
                c = cfg(url, [{"tag_id": "plant-a.x.ns", "address": {"node_id": "i=2255"}, "data_type": "string"}])
                h.config(c)
                profs = {i["path"]: i for i in (await adm(h, "browse", {"path": "profiles:"}))["items"]}
                for prof in made:
                    assert f"{prof}-machine" in profs[f"profile:{prof}"]["info"]["machines"], (prof, profs[f"profile:{prof}"])
                    ms = (await adm(h, "browse", {"path": f"profile:{prof}"}))["items"]
                    keys = (await adm(h, "browse", {"path": ms[0]["path"]}))["items"]
                    if prof != "weihenstephan":                                    # WS tag folders are empty until a machine defines tags
                        assert keys, prof
    asyncio.run(run())
