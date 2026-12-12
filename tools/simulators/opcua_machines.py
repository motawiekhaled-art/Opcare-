"""Machines that follow OPC UA companion specifications, for the OPC UA connector's profile tests and the demo, built on
tools/simulators/opcua_server.py (Opcare's own OPC UA server):

    Objects/Machines (OPC 40001 Machinery folder)
      IMM-07      EUROMAP 77 injection moulding machine     IMM_MES_InterfaceType (IMM2MES namespace)
      DMU-50      umati machine tool                        DMU50Type (vendor namespace) ⊂ MachineToolType (MachineTool namespace)
      Filler-1    PackML filler                             PackMLBaseObjectType (PackML namespace)
      Labeller-3  Weihenstephan labeller                    WSMachineType (Weihenstephan namespace)
    Objects/Utilities/Compressor-2                          a plain object (not a machine of any profile)

The browse names and namespace URIs are those of the published NodeSet2 files; `tick()` moves the values.
"""
from __future__ import annotations

import math
import time

from opcua_server import OpcUaServer
from opcua_connector.uabin import NodeId

NS = {"machinery": "http://opcfoundation.org/UA/Machinery/", "di": "http://opcfoundation.org/UA/DI/",
      "imm": "http://opcfoundation.org/UA/PlasticsRubber/IMM2MES/", "mt": "http://opcfoundation.org/UA/MachineTool/",
      "packml": "http://opcfoundation.org/UA/PackML/", "ws": "http://opcfoundation.org/UA/Weihenstephan/", "vendor": "urn:opcare:sim:vendor"}


class Machines:
    def __init__(self, server: OpcUaServer):
        self.s = server
        self.t0 = time.time()
        idx = {k: server.namespace(v) for k, v in NS.items()}
        self.idx = idx
        s, n = server, NodeId
        machines = s.add_object(n(1001, idx["machinery"]), "Machines", type_definition=n(61), ref_type=35)
        # types (the standard ones carry their published numeric ids)
        imm_t = s.add_object_type(n(1007, idx["imm"]), "IMM_MES_InterfaceType")
        mt_t = s.add_object_type(n(13, idx["mt"]), "MachineToolType")
        dmu_t = s.add_object_type(n("DMU50Type", idx["vendor"]), "DMU50Type", supertype=mt_t)
        pml_t = s.add_object_type(n(6, idx["packml"]), "PackMLBaseObjectType")
        ws_t = s.add_object_type(n(1000, idx["ws"]), "WSMachineType")
        v = idx["vendor"]
        self.vars: dict[str, NodeId] = {}

        def obj(path: str, root: NodeId, td: NodeId | None = None) -> NodeId:
            parent = root
            for i, part in enumerate(path.split("/")):
                nid = n(f"{root.identifier}/{'/'.join(path.split('/')[:i + 1])}", v)
                if nid not in s.nodes:
                    s.add_object(nid, part, parent, td if i == len(path.split("/")) - 1 and td else n(58))
                parent = nid
            return parent

        def var(root: NodeId, path: str, value, key: str | None = None):
            folder, _, name = path.rpartition("/")
            parent = obj(folder, root) if folder else root
            nid = s.add_variable(n(f"{root.identifier}/{path}", v), value, name=name, parent=parent)
            s.nodes[nid].ref_type = 47
            self.vars[key or f"{root.identifier}/{path}"] = nid
            return nid

        imm = s.add_object(n("IMM-07", v), "IMM-07", machines, imm_t)
        for path, val in [("MachineInformation/Manufacturer", "Opcare Plastics"), ("MachineInformation/Model", "OPI-250"),
                          ("MachineInformation/SerialNumber", "IMM-07-2026-0042"), ("MachineStatus/MachineMode", 2),
                          ("MachineMESStatus/ProductionControl/ProductionStatus", 1), ("Jobs/ActiveJob/JobName", "JOB-4711"),
                          ("Jobs/ActiveJob/ProductName", "Cap 28mm blue"), ("Jobs/ActiveJob/NominalParts", 20000),
                          ("Jobs/ActiveJobValues/JobStatus", 2), ("Jobs/ActiveJobValues/JobCycleCounter", 0),
                          ("Jobs/ActiveJobValues/JobPartsCounter", 0), ("Jobs/ActiveJobValues/JobGoodPartsCounter", 0),
                          ("Jobs/ActiveJobValues/JobBadPartsCounter", 0), ("Jobs/ActiveJobValues/LastCycleTime", 12.4),
                          ("InjectionUnits/InjectionUnit_1/BarrelId", "B-01")]:
            var(imm, path, val)
        dmu = s.add_object(n("DMU-50", v), "DMU-50", machines, dmu_t)
        for path, val in [("Identification/Manufacturer", "Opcare Machine Tools"), ("Identification/SerialNumber", "DMU50-118"),
                          ("Identification/Model", "DMU 50"), ("Monitoring/MachineTool/OperationMode", 2),
                          ("Monitoring/MachineTool/PowerOnDuration", 17520), ("Monitoring/MachineTool/FeedOverride", 100.0),
                          ("Monitoring/Stacklight/StacklightMode", 0), ("Production/ActiveProgram/Name", "O4711-HOUSING"),
                          ("Production/ActiveProgram/NumberInList", 0), ("Production/ActiveProgram/State/CurrentState", "Running"),
                          ("Production/Statistics/PartsProducedInLifetime", 81234), ("Equipment/Tools/T12/Name", "End mill 12")]:
            var(dmu, path, val)
        filler = s.add_object(n("Filler-1", v), "Filler-1", machines, pml_t)
        for path, val in [("Status/UnitModeCurrent", 1), ("Status/CurMachSpeed", 0.0), ("Status/MachSpeed", 600.0),
                          ("Status/EquipmentBlocked", False), ("Status/EquipmentStarved", False), ("BaseStateMachine/CurrentState", "Execute"),
                          ("Admin/ProdProcessedCount", 0), ("Admin/ProdDefectiveCount", 0), ("Admin/MachDesignSpeed", 720.0)]:
            var(filler, path, val)
        lab = s.add_object(n("Labeller-3", v), "Labeller-3", machines, ws_t)
        for path, val in [("OperatingStates/WS_Cur_State", 128), ("OperatingModes/WS_Cur_Mode", 2), ("Programs/WS_Cur_Prog", 5),
                          ("Counters/WS_Tot_Bottles", 0), ("Counters/WS_Good_Bottles", 0), ("MeasuredValues/WS_Label_Reel_Remaining", 100.0)]:
            var(lab, path, val)
        util = obj("Utilities", n(85))
        comp = s.add_object(n("Compressor-2", v), "Compressor-2", util, n(58))
        var(comp, "Pressure", 7.1)

    def tick(self) -> None:
        t = time.time() - self.t0
        cycles = int(t / 2)
        s, g = self.s, self.vars
        s.set(g["IMM-07/Jobs/ActiveJobValues/JobCycleCounter"], cycles)
        s.set(g["IMM-07/Jobs/ActiveJobValues/JobPartsCounter"], cycles * 4)
        s.set(g["IMM-07/Jobs/ActiveJobValues/JobGoodPartsCounter"], cycles * 4 - cycles // 25)
        s.set(g["IMM-07/Jobs/ActiveJobValues/JobBadPartsCounter"], cycles // 25)
        s.set(g["IMM-07/Jobs/ActiveJobValues/LastCycleTime"], round(12.4 + 0.3 * math.sin(t), 2))
        s.set(g["DMU-50/Monitoring/MachineTool/PowerOnDuration"], 17520 + int(t))
        s.set(g["DMU-50/Production/Statistics/PartsProducedInLifetime"], 81234 + int(t / 30))
        s.set(g["Filler-1/Status/CurMachSpeed"], round(580 + 15 * math.sin(t / 3), 1))
        s.set(g["Filler-1/Admin/ProdProcessedCount"], int(t * 10))
        s.set(g["Filler-1/Admin/ProdDefectiveCount"], int(t / 7))
        s.set(g["Labeller-3/Counters/WS_Tot_Bottles"], int(t * 8))
        s.set(g["Labeller-3/Counters/WS_Good_Bottles"], int(t * 8) - int(t / 9))
        s.set(g["Labeller-3/MeasuredValues/WS_Label_Reel_Remaining"], round(max(0.0, 100 - t / 6), 1))
