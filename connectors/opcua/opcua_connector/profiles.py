"""OPC UA machine profiles (spec 15.2, draft.18): companion specifications whose machines the connector finds by type,
and whose key variables it proposes as tags.

    machine_tool   umati / OPC 40501-1 Machine Tools (on OPC 40001-1 Machinery)  MachineToolType
    euromap77      EUROMAP 77 / OPC 40077 injection moulding machines (with the EUROMAP 83 / OPC 40083 general types)
                                                                                 IMM_MES_InterfaceType
    packml         PackML / OPC 30050 packaging machines                         PackMLBaseObjectType
    weihenstephan  Weihenstephan Standards / OPC 40600 food & beverage lines     WSMachineType
    machinery      any OPC 40001-1 machine in the Machines folder                (any type)

A machine is an Object whose type definition is the profile's type in the profile's namespace, or a subtype of it
(vendor types are followed up the HasSubtype chain). Key variables are browse paths relative to the machine, by
BrowseName (the namespace is not compared, as servers place instance children in their own namespaces); `*` takes
every variable in that folder (Weihenstephan's tag folders, whose contents each machine defines). The paths come from
the published NodeSet2 files and are checked against them in the tests.

Everything here uses Browse and Read only.
"""
from __future__ import annotations

from .uabin import NodeId

MACHINES_FOLDER_NS = "http://opcfoundation.org/UA/Machinery/"
PROFILES = {
    "machine_tool": {
        "title": "umati machine tools (OPC 40501)", "ns": "http://opcfoundation.org/UA/MachineTool/", "type": "MachineToolType",
        "key": ["Identification/Manufacturer", "Identification/SerialNumber", "Identification/Model",
                "Monitoring/MachineTool/OperationMode", "Monitoring/MachineTool/PowerOnDuration", "Monitoring/MachineTool/FeedOverride",
                "Monitoring/MachineTool/IsWarmUp", "Monitoring/Stacklight/StacklightMode",
                "Production/ActiveProgram/Name", "Production/ActiveProgram/NumberInList", "Production/ActiveProgram/State/CurrentState",
                "Production/Statistics/PartsProducedInLifetime",
                "MachineryBuildingBlocks/MachineryItemState/CurrentState", "MachineryBuildingBlocks/MachineryOperationMode/CurrentState"]},
    "euromap77": {
        "title": "EUROMAP 77 / 83 injection moulding (OPC 40077 / 40083)", "ns": "http://opcfoundation.org/UA/PlasticsRubber/IMM2MES/",
        "type": "IMM_MES_InterfaceType",
        "key": ["MachineInformation/Manufacturer", "MachineInformation/Model", "MachineInformation/SerialNumber",
                "MachineStatus/MachineMode", "MachineMESStatus/ProductionControl/ProductionStatus", "MachineMESStatus/StandstillReasonId",
                "Jobs/ActiveJob/JobName", "Jobs/ActiveJob/ProductName", "Jobs/ActiveJob/NominalParts",
                "Jobs/ActiveJobValues/JobStatus", "Jobs/ActiveJobValues/JobCycleCounter", "Jobs/ActiveJobValues/JobPartsCounter",
                "Jobs/ActiveJobValues/JobGoodPartsCounter", "Jobs/ActiveJobValues/JobBadPartsCounter", "Jobs/ActiveJobValues/LastCycleTime",
                "Jobs/ActiveJobValues/AverageCycleTime", "Jobs/ActiveJobValues/MachineCycleCounter"]},
    "packml": {
        "title": "PackML packaging machines (OPC 30050)", "ns": "http://opcfoundation.org/UA/PackML/", "type": "PackMLBaseObjectType",
        "key": ["Status/UnitModeCurrent", "Status/CurMachSpeed", "Status/MachSpeed", "Status/EquipmentBlocked", "Status/EquipmentStarved",
                "BaseStateMachine/CurrentState", "Admin/ProdProcessedCount", "Admin/ProdDefectiveCount", "Admin/ProdConsumedCount",
                "Admin/AccTimeSinceReset", "Admin/MachDesignSpeed"]},
    "weihenstephan": {
        "title": "Weihenstephan Standards (OPC 40600)", "ns": "http://opcfoundation.org/UA/Weihenstephan/", "type": "WSMachineType",
        "key": ["OperatingStates/*", "OperatingModes/*", "Programs/*", "Counters/*", "MeasuredValues/*", "ComputedValues/*",
                "Alarms/*", "Warnings/*", "BatchAndArticleTracing/*"]},
    "machinery": {
        "title": "OPC UA Machinery (OPC 40001)", "ns": MACHINES_FOLDER_NS, "type": None,
        "key": ["Identification/Manufacturer", "Identification/Model", "Identification/SerialNumber", "Identification/YearOfConstruction",
                "MachineryBuildingBlocks/MachineryItemState/CurrentState", "MachineryBuildingBlocks/MachineryOperationMode/CurrentState",
                "MachineryBuildingBlocks/OperationCounters/PowerOnDuration", "MachineryBuildingBlocks/OperationCounters/OperationDuration"]},
}
HAS_SUBTYPE, ORGANIZES = 45, 35


def _nid(ref) -> NodeId:
    return NodeId(ref.identifier, ref.ns)


async def _type_chain(client, tnode: NodeId, cache: dict, limit: int = 8) -> list[tuple[int, str]]:
    """(namespace index, BrowseName) of a type and its supertypes."""
    key = (tnode.ns, tnode.identifier)
    if key in cache:
        return cache[key]
    chain, cur = [], tnode
    for _ in range(limit):
        if cur.ns == 0:
            break
        dv = (await client.read([cur], 3))[0]
        name = dv.value.value.name if dv.value and dv.value.value is not None else ""
        chain.append((cur.ns, name))
        sup = await client.browse_refs(cur, direction=1, ref_type=HAS_SUBTYPE)
        if not sup:
            break
        cur = _nid(sup[0]["node_id"])
    cache[key] = chain
    return chain


async def find_machines(client, profile: str, max_depth: int = 4, limit: int = 200) -> list[dict]:
    """Machines of a profile under Objects (the Machines folder first)."""
    p = PROFILES[profile]
    nss = client.namespaces or await client.read_namespaces()
    ns_idx = nss.index(p["ns"]) if p["ns"] in nss else None
    if ns_idx is None and p["type"] is not None:
        return []
    found, seen, cache = [], set(), {}

    async def walk(node: NodeId, depth: int, path: str, in_machines: bool):
        if depth > max_depth or len(found) >= limit:
            return
        for r in await client.browse(node):
            if r["node_class"] != 1:
                continue
            nid = _nid(r["node_id"])
            k = (nid.ns, nid.identifier)
            if k in seen:
                continue
            seen.add(k)
            name = r["browse_name"].name
            here = f"{path}/{name}" if path else name
            td = r["type_definition"]
            is_machine = False
            if p["type"] is None:
                is_machine = in_machines and not (td.ns == 0 and td.identifier == 61)
            elif td is not None and td.ns != 0:
                chain = await _type_chain(client, _nid(td), cache)
                is_machine = any(ns == ns_idx and nm == p["type"] for ns, nm in chain)
            if is_machine:
                chain = await _type_chain(client, _nid(td), cache) if td is not None and td.ns != 0 else []
                found.append({"node_id": client.with_uri(nid), "name": r["display_name"].text or name, "path": here,
                              "type": chain[0][1] if chain else "", "standard_type": p["type"] or "Machine"})
                continue
            entering = name == "Machines" and nid.ns < len(nss) and nss[nid.ns] == MACHINES_FOLDER_NS
            await walk(nid, depth + 1, here, in_machines or entering)
    await walk(NodeId(85), 1, "", False)
    return found


async def key_variables(client, machine: NodeId, profile: str) -> list[dict]:
    """The profile's key variables that this machine has: [{path, node_id, name}]."""
    out = []
    cache: dict[tuple, list] = {}

    async def children(node: NodeId):
        k = (node.ns, node.identifier)
        if k not in cache:
            cache[k] = await client.browse(node)
        return cache[k]

    for path in PROFILES[profile]["key"]:
        parts = path.split("/")
        nodes = [(machine, [])]
        for i, part in enumerate(parts):
            nxt = []
            for node, trail in nodes:
                for r in await children(node):
                    if part == "*":
                        if r["node_class"] == 2:
                            nxt.append((_nid(r["node_id"]), trail + [r["browse_name"].name]))
                    elif r["browse_name"].name == part:
                        nxt.append((_nid(r["node_id"]), trail + [part]))
                        break
            nodes = nxt
            if not nodes:
                break
        for node, trail in nodes:
            if len(trail) == len(parts):
                out.append({"path": "/".join(trail), "node_id": client.with_uri(node), "name": trail[-1]})
    return out
