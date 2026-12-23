"""Simulated IO-Link master for the IO-Link connector's tests and the demo: four ports and two HTTP interfaces.

    port 1  OP-DT35 distance sensor     PD 32 bit: Distance (16 bit, mm) @16, Signal level @8, OUT1 @0, OUT2 @1
    port 2  OP-TT20 temperature sensor  PD 32 bit: Temperature (signed 16 bit, 0.1 °C) @16, Status (OK / Warning / Fault) @8, OUT1 @0
    port 3  OP-PT10 pressure sensor     PD 32 bit: Pressure (Float32, bar) — one value, no record
    port 4  empty (deactivated); `unplug(port)` makes a port lose its device

    IoTCoreMaster   — ifm IoT Core: POST {"code": "request", "adr": …}: getdata, getdatamulti, gettree, iolreadacyclic;
                      setdata / iolwriteacyclic / reboot … answer 403 and are recorded in `writes`.
    JsonRestMaster  — IO-Link Community JSON REST API under /iolink/v2 (or legacy /iolink/v1 with /processdata/value):
                      gateway identification, masters, ports, port status, devices, identification, process data and
                      parameters (format=byteArray or iodd); POST / DELETE answer 403 and are recorded in `writes`.

The devices' IODDs (Opcare's own, IODD 1.1) come from `iodd(port)`. Optional Basic authentication (user / password).
"""
from __future__ import annotations

import asyncio
import base64
import json
import math
import struct
import sys
import time
import urllib.parse

VENDOR_ID, VENDOR = 1999, "Opcare Smart Services"
DEVICES = {
    1: {"device_id": 101, "product": "OP-DT35", "name": "Distance sensor OP-DT35", "serial": "DT35-000417", "alias": "Distance_Sensor",
        "items": [(1, 16, "Distance", "UIntegerT", 16, 1013, None), (2, 8, "Signal level", "UIntegerT", 8, 1342, None),
                  (3, 0, "OUT1", "BooleanT", 1, None, None), (4, 1, "OUT2", "BooleanT", 1, None, None)]},
    2: {"device_id": 102, "product": "OP-TT20", "name": "Temperature sensor OP-TT20", "serial": "TT20-118802", "alias": "Temperature_Sensor",
        "items": [(1, 16, "Temperature", "IntegerT", 16, 1001, 0.1), (2, 8, "Device status", "UIntegerT", 8, None, None), (3, 0, "OUT1", "BooleanT", 1, None, None)]},
    3: {"device_id": 103, "product": "OP-PT10", "name": "Pressure sensor OP-PT10", "serial": "PT10-552310", "alias": "Pressure_Sensor", "float": True},
}
STATUS_VALUES = {0: "OK", 1: "Warning", 2: "Fault"}


def iodd(port: int) -> str:
    """The device's IODD 1.1 (Opcare's own example devices)."""
    d = DEVICES[port]
    texts = {"TI_VendorText": "Opcare simulated sensors", "TI_VendorUrl": "www.opcareservices.com", "TI_DeviceName": d["name"],
             "TI_DeviceFamily": "Simulated sensors", "TI_Desc": d["name"], "TI_PdIn": "Process data in", "TI_OpHours": "Operating hours",
             "TI_Ok": "OK", "TI_Warn": "Warning", "TI_Fault": "Fault", "TI_Inactive": "Inactive", "TI_Active": "Active"}
    if d.get("float"):
        pd = '<ProcessDataIn id="PD_In" bitLength="32"><Datatype xsi:type="Float32T"/><Name textId="TI_Pressure"/></ProcessDataIn>'
        texts["TI_Pressure"] = "Pressure"
        refs = '<ProcessDataRef processDataId="PD_In"><ProcessDataItemInfo subindex="0" gradient="1" offset="0" unitCode="1137" displayFormat="Dec.3"/></ProcessDataRef>'
        refs = refs.replace("ProcessDataItemInfo", "ProcessDataRecordItemInfo")
    else:
        items, infos = "", ""
        for sub, off, name, typ, bits, unit, grad in d["items"]:
            tid = "TI_" + name.replace(" ", "")
            texts[tid] = name
            if typ == "BooleanT":
                sd = ('<SimpleDatatype xsi:type="BooleanT"><SingleValue value="false"><Name textId="TI_Inactive"/></SingleValue>'
                      '<SingleValue value="true"><Name textId="TI_Active"/></SingleValue></SimpleDatatype>')
            elif name == "Device status":
                sd = (f'<SimpleDatatype xsi:type="UIntegerT" bitLength="{bits}">' + "".join(
                    f'<SingleValue value="{k}"><Name textId="{t}"/></SingleValue>' for k, t in ((0, "TI_Ok"), (1, "TI_Warn"), (2, "TI_Fault"))) + "</SimpleDatatype>")
            else:
                sd = f'<SimpleDatatype xsi:type="{typ}" bitLength="{bits}"/>'
            items += f'<RecordItem subindex="{sub}" bitOffset="{off}">{sd}<Name textId="{tid}"/></RecordItem>'
            if unit or grad:
                infos += f'<ProcessDataRecordItemInfo subindex="{sub}" gradient="{grad or 1}" offset="0"' + (f' unitCode="{unit}"' if unit else "") + "/>"
        pd = (f'<ProcessDataIn id="PD_In" bitLength="32"><Datatype xsi:type="RecordT" bitLength="32" subindexAccessSupported="false">{items}'
              '</Datatype><Name textId="TI_PdIn"/></ProcessDataIn>')
        refs = f'<ProcessDataRef processDataId="PD_In">{infos}</ProcessDataRef>'
    text_xml = "".join(f'<Text id="{k}" value="{v}"/>' for k, v in texts.items())
    return f"""<?xml version="1.0" encoding="utf-8"?>
<IODevice xmlns="http://www.io-link.com/IODD/2010/10" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<DocumentInfo version="V1.0" releaseDate="2026-12-01" copyright="Opcare Smart Services"/>
<ProfileHeader><ProfileIdentification>IO Device Profile</ProfileIdentification><ProfileRevision>1.1</ProfileRevision>
<ProfileName>Device Profile for IO Devices</ProfileName><ProfileSource>IO-Link Consortium</ProfileSource><ProfileClassID>Device</ProfileClassID>
<ISO15745Reference><ISO15745Part>1</ISO15745Part><ISO15745Edition>1</ISO15745Edition><ProfileTechnology>IODD</ProfileTechnology></ISO15745Reference></ProfileHeader>
<ProfileBody>
<DeviceIdentity vendorId="{VENDOR_ID}" vendorName="{VENDOR}" deviceId="{d['device_id']}"><VendorText textId="TI_VendorText"/><VendorUrl textId="TI_VendorUrl"/>
<VendorLogo name="opcare-logo.png"/><DeviceName textId="TI_DeviceName"/><DeviceFamily textId="TI_DeviceFamily"/>
<DeviceVariantCollection><DeviceVariant productId="{d['product']}"><Name textId="TI_DeviceName"/><Description textId="TI_Desc"/></DeviceVariant></DeviceVariantCollection></DeviceIdentity>
<DeviceFunction>
<Features blockParameter="false" dataStorage="false"><SupportedAccessLocks localUserInterface="false" dataStorage="false" parameter="false" localParameterization="false"/></Features>
<VariableCollection><StdVariableRef id="V_DirectParameters_1"/><StdVariableRef id="V_SystemCommand"/><StdVariableRef id="V_VendorName" defaultValue="{VENDOR}"/>
<StdVariableRef id="V_ProductName" defaultValue="{d['name']}"/><StdVariableRef id="V_SerialNumber"/><StdVariableRef id="V_ApplicationSpecificTag"/>
<Variable id="V_OperatingHours" index="80" accessRights="ro"><Datatype xsi:type="UIntegerT" bitLength="32"/><Name textId="TI_OpHours"/></Variable></VariableCollection>
<ProcessDataCollection><ProcessData id="PD">{pd}</ProcessData></ProcessDataCollection>
<UserInterface><ProcessDataRefCollection>{refs}</ProcessDataRefCollection>
<MenuCollection><Menu id="M_Ident"><Name textId="TI_DeviceName"/><VariableRef variableId="V_VendorName"/></Menu></MenuCollection>
<ObserverRoleMenuSet><IdentificationMenu menuId="M_Ident"/></ObserverRoleMenuSet><MaintenanceRoleMenuSet><IdentificationMenu menuId="M_Ident"/></MaintenanceRoleMenuSet>
<SpecialistRoleMenuSet><IdentificationMenu menuId="M_Ident"/></SpecialistRoleMenuSet></UserInterface>
</DeviceFunction></ProfileBody>
<CommNetworkProfile xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:type="IOLinkCommNetworkProfileT" iolinkRevision="V1.1">
<TransportLayers><PhysicalLayer bitrate="COM2" minCycleTime="2300" sioSupported="true" mSequenceCapability="11"/></TransportLayers>
<Test><Config1 index="24" testValue="0x00"/><Config2 index="24" testValue="0x00"/><Config3 index="24" testValue="0x00"/><Config7 index="24"><EventTrigger appearValue="1" disappearValue="1"/></Config7></Test>
</CommNetworkProfile>
<ExternalTextCollection><PrimaryLanguage xml:lang="en">{text_xml}</PrimaryLanguage></ExternalTextCollection>
<Stamp crc="0"><Checker name="Opcare" version="V1.0"/></Stamp>
</IODevice>
"""


class Sensors:
    def __init__(self):
        self.t0 = time.time()
        self.unplugged: set[int] = set()
        self.app_tags = {1: "TANK-1 LEVEL", 2: "OVEN ZONE 2", 3: "AIR SUPPLY"}

    def distance(self, t):
        return int(520 + 180 * math.sin(t / 8))

    def temperature(self, t):
        return 21.5 + 3 * math.sin(t / 20)

    def pressure(self, t):
        return 6.2 + 0.3 * math.sin(t / 5)

    def pd(self, port: int) -> bytes:
        t = time.time() - self.t0
        if port == 1:
            dist = self.distance(t)
            return struct.pack(">HBB", dist, 87, (1 if dist < 600 else 0) | (2 if dist < 400 else 0))
        if port == 2:
            temp = self.temperature(t)
            status = 1 if temp > 24 else 0
            return struct.pack(">hBB", int(round(temp * 10)), status, 1 if temp > 23 else 0)
        if port == 3:
            return struct.pack(">f", self.pressure(t))
        return b""

    def online(self, port: int) -> bool:
        return port in DEVICES and port not in self.unplugged

    def parameter(self, port: int, index: int, sub: int = 0) -> bytes | None:
        d = DEVICES[port]
        val = {16: VENDOR, 17: "Opcare simulated sensors", 18: d["name"], 19: d["product"], 21: d["serial"], 22: "HW 2", 23: "FW 1.4.0",
               24: self.app_tags.get(port, ""), 80: struct.pack(">I", 17520 + port)}.get(index)
        if val is None:
            return None
        return val if isinstance(val, bytes) else val.encode()


class _Http:
    def __init__(self, sensors: Sensors | None, username: str | None, password: str | None):
        self.sensors = sensors or Sensors()
        self.auth = f"Basic {base64.b64encode(f'{username}:{password}'.encode()).decode()}" if username else None
        self.requests: list[tuple[str, str, bytes]] = []
        self.writes: list[tuple[str, str, bytes]] = []
        self.server = None
        self.port = 0

    def unplug(self, port: int, gone: bool = True) -> None:
        (self.sensors.unplugged.add if gone else self.sensors.unplugged.discard)(port)

    async def _conn(self, r, w) -> None:
        try:
            line = await asyncio.wait_for(r.readline(), 10)
            method, target, _ = line.decode("latin-1").split(" ", 2)
            hdrs = {}
            while (h := await r.readline()) not in (b"\r\n", b"\n", b""):
                k, _, v = h.decode("latin-1").partition(":")
                hdrs[k.strip().lower()] = v.strip()
            body = await r.readexactly(int(hdrs.get("content-length", 0) or 0))
            self.requests.append((method, target, body))
            if self.auth and hdrs.get("authorization") != self.auth:
                status, doc = 401, {"code": 401, "message": "Unauthorized"}
            else:
                status, doc = self.handle(method, target, body)
            b = json.dumps(doc).encode()
            w.write(f"HTTP/1.1 {status} {'OK' if status == 200 else 'Error'}\r\nContent-Type: application/json\r\nContent-Length: {len(b)}\r\nConnection: close\r\n\r\n".encode() + b)
            await w.drain()
        except (ConnectionError, OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, ValueError):
            pass
        finally:
            w.close()

    def handle(self, method, target, body) -> tuple[int, object]:
        raise NotImplementedError

    async def start(self, host: str = "127.0.0.1", port: int = 0):
        self.server = await asyncio.start_server(self._conn, host, port)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    def stop(self) -> None:
        if self.server:
            self.server.close()


class IoTCoreMaster(_Http):
    PORTS = 4

    def __init__(self, sensors: Sensors | None = None, username: str | None = None, password: str | None = None):
        super().__init__(sensors, username, password)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def _value(self, adr: str):
        s = self.sensors
        info = {"/deviceinfo/vendor": "ifm electronic gmbh", "/deviceinfo/productcode": "AL1350", "/deviceinfo/serialnumber": "000174210147",
                "/deviceinfo/swrevision": "AL1350_cn_ng_v2.2.33"}
        if adr in info:
            return 200, info[adr]
        import re
        m = re.fullmatch(r"/iolinkmaster/port\[(\d)\](/.*)", adr)
        if not m or not 1 <= int(m.group(1)) <= self.PORTS:
            return 404, None
        p, rest = int(m.group(1)), m.group(2)
        online = s.online(p)
        if rest == "/mode":
            return 200, 3 if p in DEVICES else 0
        if rest == "/iolinkdevice/status":
            return 200, 2 if online else 0
        if not online:
            return 503, None
        d = DEVICES[p]
        vals = {"/iolinkdevice/pdin": s.pd(p).hex().upper(), "/iolinkdevice/vendorid": VENDOR_ID, "/iolinkdevice/deviceid": d["device_id"],
                "/iolinkdevice/productname": d["product"], "/iolinkdevice/serial": d["serial"], "/iolinkdevice/iolinkrevision": "1.1"}
        return (200, vals[rest]) if rest in vals else (404, None)

    def handle(self, method, target, body):
        if method != "POST":
            return 405, {"code": 405}
        try:
            req = json.loads(body or b"{}")
        except ValueError:
            return 400, {"code": 400}
        adr, cid = req.get("adr", ""), req.get("cid", 0)
        service = adr.rstrip("/").rsplit("/", 1)[-1]
        if service not in ("getdata", "getdatamulti", "gettree", "iolreadacyclic"):
            self.writes.append((method, adr, body))
            return 200, {"cid": cid, "code": 403}
        if service == "gettree":
            return 200, {"cid": cid, "code": 200, "data": {"identifier": "/", "subs": [{"identifier": "iolinkmaster", "subs": [
                {"identifier": f"port[{p}]", "subs": [{"identifier": "mode"}, {"identifier": "iolinkdevice"}]} for p in range(1, self.PORTS + 1)]}]}}
        if service == "getdatamulti":
            out = {}
            for a in (req.get("data") or {}).get("datatosend", []):
                code, v = self._value(a)
                out[a] = {"code": code, **({"data": {"value": v}} if code == 200 else {})}
            return 200, {"cid": cid, "code": 200, "data": out}
        if service == "iolreadacyclic":
            import re
            m = re.fullmatch(r"/iolinkmaster/port\[(\d)\]/iolinkdevice/iolreadacyclic", adr)
            p = int(m.group(1)) if m else 0
            if not self.sensors.online(p):
                return 200, {"cid": cid, "code": 503}
            d = req.get("data") or {}
            v = self.sensors.parameter(p, int(d.get("index", 0)), int(d.get("subindex", 0)))
            return 200, ({"cid": cid, "code": 200, "data": {"value": v.hex().upper()}} if v is not None else {"cid": cid, "code": 404})
        code, v = self._value(adr[: -len("/getdata")])
        return 200, ({"cid": cid, "code": 200, "data": {"value": v}} if code == 200 else {"cid": cid, "code": code})


class JsonRestMaster(_Http):
    def __init__(self, sensors: Sensors | None = None, username: str | None = None, password: str | None = None, version: int = 2):
        super().__init__(sensors, username, password)
        self.version = version

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/iolink/v{self.version}"

    @staticmethod
    def err(status, code, msg):
        return status, {"code": code, "message": msg}

    def handle(self, method, target, body):
        u = urllib.parse.urlsplit(target)
        q = dict(urllib.parse.parse_qsl(u.query))
        base = f"/iolink/v{self.version}"
        if not u.path.startswith(base):
            return self.err(404, 101, "Resource not found")
        parts = [urllib.parse.unquote(x) for x in u.path[len(base):].split("/") if x]
        if method != "GET":
            self.writes.append((method, target, body))
            return self.err(403, 103, "Forbidden: this master is read-only for Opcare")
        s = self.sensors
        aliases = {d["alias"]: p for p, d in DEVICES.items()}
        if parts == ["gateway", "identification"]:
            return 200, {"macAddress": "00:02:01:AB:CD:EF", "serialNumber": "PF-ICE2-0042", "productName": "ICE2-8IOL-K45S-RJ45",
                         "vendorName": "Pepperl+Fuchs", "firmwareRevision": "2.0.1", "hardwareRevision": "A"}
        if parts == ["masters"]:
            return 200, [{"masterNumber": 1, "serialNumber": "PF-ICE2-0042", "locationTag": "Line 1 cabinet"}]
        if parts == ["devices"]:
            return 200, [{"deviceAlias": d["alias"], "masterNumber": 1, "portNumber": p} for p, d in DEVICES.items() if s.online(p)]
        if len(parts) >= 3 and parts[0] == "masters" and parts[1] == "1" and parts[2] == "ports":
            if len(parts) == 3:
                return 200, [{"portNumber": p, "statusInfo": "DEVICE_ONLINE" if s.online(p) else "DEACTIVATED" if p not in DEVICES else "COMMUNICATION_LOST",
                              "deviceAlias": DEVICES[p]["alias"] if p in DEVICES else f"Port_{p}"} for p in range(1, 5)]
            if len(parts) == 5 and parts[4] == "status" and parts[3].isdigit():
                p = int(parts[3])
                if not 1 <= p <= 4:
                    return self.err(404, 101, "Port not found")
                if not s.online(p):
                    return 200, {"statusInfo": "DEACTIVATED" if p not in DEVICES else "COMMUNICATION_LOST"}
                return 200, {"statusInfo": "DEVICE_ONLINE", "iolinkRevision": "1.1", "transmissionRate": "COM2", "masterCycleTime": {"value": 2.3, "unit": "ms"}}
        if len(parts) >= 3 and parts[0] == "devices":
            p = aliases.get(parts[1])
            if p is None or not s.online(p):
                return self.err(404, 201, f"Device '{parts[1]}' not found")
            d = DEVICES[p]
            rest = parts[2:]
            if rest == ["identification"]:
                return 200, {"vendorId": VENDOR_ID, "deviceId": d["device_id"], "iolinkRevision": "1.1", "vendorName": VENDOR, "productName": d["name"],
                             "serialNumber": d["serial"], "productId": d["product"]}
            pd_paths = (["processdata", "getdata", "value"],) if self.version == 2 else (["processdata", "value"],)
            if rest in [list(x) for x in pd_paths]:
                pd = list(s.pd(p))
                if q.get("format", "byteArray") == "iodd" and self.version == 2:
                    val = {"Pressure": {"value": round(struct.unpack(">f", bytes(pd))[0], 3), "unit": "bar"}} if p == 3 else {"raw": {"value": pd}}
                    doc = {"iolink": {"valid": True, "value": val}}
                else:
                    doc = {"iolink": {"valid": True, "value": pd}, "iqValue": False}
                return 200, (doc if self.version == 2 else {"getData": doc})
            if len(rest) >= 3 and rest[0] == "parameters" and rest[-1] == "value":
                idx, sub = rest[1], int(rest[3]) if len(rest) == 5 and rest[2] == "subindices" else 0
                idx = {"VendorName": "16", "ProductName": "18", "SerialNumber": "21", "ApplicationSpecificTag": "24"}.get(idx, idx)
                v = s.parameter(p, int(idx), sub) if idx.isdigit() else None
                return (200, {"value": list(v)}) if v is not None else self.err(404, 301, f"Parameter {rest[1]} not available")
            if rest == ["events"]:
                return 200, []
        return self.err(404, 101, "Resource not found")


if __name__ == "__main__":
    async def _main():
        sensors = Sensors()
        a = await IoTCoreMaster(sensors).start("0.0.0.0", int(sys.argv[1]) if len(sys.argv) > 1 else 8080)
        b = await JsonRestMaster(sensors).start("0.0.0.0", int(sys.argv[2]) if len(sys.argv) > 2 else 8081)
        print(f"IoT Core master on :{a.port}, JSON REST master on :{b.port}{'/iolink/v2'}")
        await asyncio.Event().wait()
    asyncio.run(_main())
