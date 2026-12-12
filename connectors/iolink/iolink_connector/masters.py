"""IO-Link master access, Opcare's own code on the SDK's HTTP client, behind one interface:

- JsonMaster — the IO-Link Community's JSON REST API ("JSON Integration for IO-Link", basePath iolink/v1 or iolink/v2):
  GET /gateway/identification, /devices, /masters/{m}/ports/{p}/status, /devices/{alias}/identification,
  /devices/{alias}/processdata/getdata/value (or v1's /processdata/value), /devices/{alias}/parameters/{i}[/subindices/{s}]/value,
  always with format=byteArray so the decoding is the connector's (IODD) and not the master's.
- IotCoreMaster — ifm's IoT Core (AL13xx, AL19xx, AL20xx …): POST {"code": "request", "adr": …} with the read
  services getdata, getdatamulti (all ports in one request), gettree and iolreadacyclic.

Both are read-only (spec 12 rule 11): JSON masters get GET requests only; IoT Core requests are checked against the
read services by name before they are sent (setdata, iolwriteacyclic, reboot … are refused).
"""
from __future__ import annotations

import base64
import json
import re
import ssl
import urllib.parse

from opcare_connector_sdk import ConnectorError
from opcare_connector_sdk import http

ONLINE = "DEVICE_ONLINE"
# IoT Core: iolinkdevice/status 0 not connected, 1 preoperate, 2 operate, 3 communication error; port mode 0 inactive,
# 1 digital input, 2 digital output, 3 IO-Link
IOTCORE_STATUS = {0: "NOT_AVAILABLE", 1: "DEVICE_STARTING", 2: ONLINE, 3: "COMMUNICATION_LOST"}
IOTCORE_MODE = {0: "DEACTIVATED", 1: "DIGITAL_INPUT_C/Q", 2: "DIGITAL_OUTPUT_C/Q"}
IOTCORE_READ = ("getdata", "getdatamulti", "gettree", "iolreadacyclic")


class Master:
    def __init__(self, url: str, headers: dict, ssl_context: ssl.SSLContext | None, timeout: float, guard):
        self.url, self.headers, self.ssl, self.timeout, self.guard = url.rstrip("/"), headers, ssl_context, timeout, guard

    async def identification(self) -> dict: ...
    async def ports(self, master: int = 1) -> list[dict]: ...
    async def process_data(self, ports: list[tuple[int, int]]) -> dict[tuple[int, int], dict]: ...
    async def parameter(self, master: int, port: int, index: int, subindex: int = 0) -> bytes: ...
    async def device_identification(self, master: int, port: int) -> dict: ...


def auth_headers(username: str | None, password: str | None) -> dict:
    if username:
        return {"Authorization": "Basic " + base64.b64encode(f"{username}:{password or ''}".encode()).decode()}
    return {}


def _hex(v) -> bytes:
    if isinstance(v, list):
        return bytes(int(x) & 0xFF for x in v)
    s = str(v or "").strip()
    try:
        return bytes.fromhex(s)
    except ValueError:
        raise ConnectorError("PROTOCOL_ERROR", f"'{s[:40]}' is not process data in hex") from None


class JsonMaster(Master):
    """The IO-Link Community JSON REST API."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.aliases: dict[tuple[int, int], str] = {}
        self.legacy_pd = False                                    # v1 masters: /processdata/value

    async def _get(self, path: str, what: str = "GET", **params):
        self.guard.check("GET")
        q = urllib.parse.urlencode(params)
        r = await http.request("GET", f"{self.url}{path}" + (f"?{q}" if q else ""), {"Accept": "application/json", **self.headers},
                               ssl_context=self.ssl, timeout=self.timeout)
        if r.status in (401, 403):
            raise ConnectorError("AUTH_FAILED", f"HTTP {r.status} from the IO-Link master")
        if r.status >= 400:
            try:
                err = r.json() or {}
            except ConnectorError:
                err = {}
            text = f"{err.get('code', r.status)} {err.get('message', r.reason)}".strip() if isinstance(err, dict) else str(r.status)
            raise ConnectorError("POINT_NOT_FOUND" if r.status == 404 else "PROTOCOL_ERROR", f"{path}: HTTP {r.status} ({text})")
        return r.json()

    async def identification(self) -> dict:
        g = await self._get("/gateway/identification")
        return {"vendor": g.get("vendorName", ""), "product": g.get("productName", ""), "serial": g.get("serialNumber", ""),
                "firmware": g.get("firmwareRevision", ""), "api": "JSON REST"}

    async def _aliases(self) -> None:
        devs = await self._get("/devices")
        self.aliases = {(int(d["masterNumber"]), int(d["portNumber"])): d["deviceAlias"] for d in devs}

    async def alias(self, master: int, port: int) -> str:
        if (master, port) not in self.aliases:
            await self._aliases()
        a = self.aliases.get((master, port))
        if a is None:
            raise ConnectorError("POINT_NOT_FOUND", f"no IO-Link device on master {master} port {port}")
        return a

    async def ports(self, master: int = 1) -> list[dict]:
        ps = await self._get(f"/masters/{master}/ports")
        return [{"port": int(p["portNumber"]), "status": p.get("statusInfo", ""), "alias": p.get("deviceAlias", "")} for p in ps]

    async def status(self, master: int, port: int) -> str:
        return (await self._get(f"/masters/{master}/ports/{port}/status")).get("statusInfo", "")

    async def process_data(self, ports: list[tuple[int, int]]) -> dict[tuple[int, int], dict]:
        out = {}
        for m, p in ports:
            try:
                a = await self.alias(m, p)
                if not self.legacy_pd:
                    try:
                        doc = await self._get(f"/devices/{urllib.parse.quote(a)}/processdata/getdata/value", format="byteArray")
                    except ConnectorError as exc:
                        if exc.code != "POINT_NOT_FOUND" or "processdata" not in exc.message:
                            raise
                        self.legacy_pd = True
                if self.legacy_pd:
                    doc = await self._get(f"/devices/{urllib.parse.quote(a)}/processdata/value", format="byteArray")
                    doc = doc.get("getData", doc.get("getdata", doc))
                io = doc.get("iolink") or {}
                if not io:
                    out[(m, p)] = {"status": await self.status(m, p), "valid": False, "pd": b""}
                    continue
                out[(m, p)] = {"status": ONLINE, "valid": bool(io.get("valid", True)), "pd": _hex(io.get("value", []))}
            except ConnectorError as exc:
                if exc.code != "POINT_NOT_FOUND":
                    raise
                try:
                    st = await self.status(m, p)
                except ConnectorError:
                    st = "NOT_AVAILABLE"
                out[(m, p)] = {"status": st if st != ONLINE else "NOT_AVAILABLE", "valid": False, "pd": b"", "error": exc.message}
        return out

    async def parameter(self, master: int, port: int, index: int, subindex: int = 0) -> bytes:
        a = urllib.parse.quote(await self.alias(master, port))
        path = f"/devices/{a}/parameters/{index}" + (f"/subindices/{subindex}" if subindex else "") + "/value"
        return _hex((await self._get(path, format="byteArray")).get("value", []))

    async def device_identification(self, master: int, port: int) -> dict:
        d = await self._get(f"/devices/{urllib.parse.quote(await self.alias(master, port))}/identification")
        return {"vendor_id": d.get("vendorId"), "device_id": d.get("deviceId"), "vendor": d.get("vendorName", ""), "product": d.get("productName", ""),
                "serial": d.get("serialNumber", ""), "revision": d.get("iolinkRevision", "")}


class IotCoreMaster(Master):
    """ifm IoT Core."""

    cid = 0

    async def _req(self, adr: str, data: dict | None = None):
        service = adr.rstrip("/").rsplit("/", 1)[-1]
        if service not in IOTCORE_READ:
            raise ConnectorError("OP_FORBIDDEN", f"IoT Core service '{service}' is not a read service")
        self.guard.check(service.upper())
        IotCoreMaster.cid += 1
        body = {"code": "request", "cid": IotCoreMaster.cid, "adr": adr, **({"data": data} if data else {})}
        r = await http.request("POST", self.url + "/", {"Content-Type": "application/json", "Accept": "application/json", **self.headers},
                               json.dumps(body).encode(), ssl_context=self.ssl, timeout=self.timeout)
        if r.status in (401, 403):
            raise ConnectorError("AUTH_FAILED", f"HTTP {r.status} from the IO-Link master")
        if r.status >= 400:
            raise ConnectorError("PROTOCOL_ERROR", f"{adr}: HTTP {r.status} {r.reason}")
        doc = r.json() or {}
        code = int(doc.get("code", 200))
        if code in (401, 403):
            raise ConnectorError("AUTH_FAILED", f"{adr}: IoT Core code {code}")
        if code != 200:
            raise ConnectorError("POINT_NOT_FOUND" if code == 404 else "PROTOCOL_ERROR", f"{adr}: IoT Core code {code}")
        return doc.get("data") or {}

    async def _multi(self, addrs: list[str]) -> dict:
        res = await self._req("/getdatamulti", {"datatosend": addrs})
        return {k: (v.get("data", {}) or {}).get("value") if int(v.get("code", 200)) == 200 else None for k, v in res.items()}

    async def identification(self) -> dict:
        r = await self._multi(["/deviceinfo/vendor", "/deviceinfo/productcode", "/deviceinfo/serialnumber", "/deviceinfo/swrevision"])
        return {"vendor": r.get("/deviceinfo/vendor") or "", "product": r.get("/deviceinfo/productcode") or "", "serial": r.get("/deviceinfo/serialnumber") or "",
                "firmware": r.get("/deviceinfo/swrevision") or "", "api": "IoT Core"}

    def _status(self, mode, status) -> str:
        if mode is None:
            return "NOT_AVAILABLE"
        if int(mode) != 3:
            return IOTCORE_MODE.get(int(mode), "NOT_AVAILABLE")
        return IOTCORE_STATUS.get(int(status if status is not None else 0), "NOT_AVAILABLE")

    async def ports(self, master: int = 1, count: int | None = None) -> list[dict]:
        tree = await self._req("/gettree")
        n = count or len([x for x in _walk(tree) if re.fullmatch(r"port\[\d+\]", x)]) or 8
        addrs = []
        for p in range(1, n + 1):
            addrs += [f"/iolinkmaster/port[{p}]/mode", f"/iolinkmaster/port[{p}]/iolinkdevice/status", f"/iolinkmaster/port[{p}]/iolinkdevice/productname"]
        r = await self._multi(addrs)
        return [{"port": p, "status": self._status(r.get(f"/iolinkmaster/port[{p}]/mode"), r.get(f"/iolinkmaster/port[{p}]/iolinkdevice/status")),
                 "alias": r.get(f"/iolinkmaster/port[{p}]/iolinkdevice/productname") or ""} for p in range(1, n + 1)]

    async def process_data(self, ports: list[tuple[int, int]]) -> dict[tuple[int, int], dict]:
        addrs = []
        for _, p in ports:
            addrs += [f"/iolinkmaster/port[{p}]/mode", f"/iolinkmaster/port[{p}]/iolinkdevice/status", f"/iolinkmaster/port[{p}]/iolinkdevice/pdin"]
        r = await self._multi(addrs)
        out = {}
        for m, p in ports:
            st = self._status(r.get(f"/iolinkmaster/port[{p}]/mode"), r.get(f"/iolinkmaster/port[{p}]/iolinkdevice/status"))
            pd = r.get(f"/iolinkmaster/port[{p}]/iolinkdevice/pdin")
            out[(m, p)] = {"status": st, "valid": st == ONLINE and pd is not None, "pd": _hex(pd) if st == ONLINE and pd is not None else b""}
        return out

    async def parameter(self, master: int, port: int, index: int, subindex: int = 0) -> bytes:
        return _hex((await self._req(f"/iolinkmaster/port[{port}]/iolinkdevice/iolreadacyclic", {"index": index, "subindex": subindex})).get("value", ""))

    async def device_identification(self, master: int, port: int) -> dict:
        b = f"/iolinkmaster/port[{port}]/iolinkdevice"
        r = await self._multi([f"{b}/vendorid", f"{b}/deviceid", f"{b}/productname", f"{b}/serial", f"{b}/iolinkrevision"])
        return {"vendor_id": r.get(f"{b}/vendorid"), "device_id": r.get(f"{b}/deviceid"), "vendor": "", "product": r.get(f"{b}/productname") or "",
                "serial": r.get(f"{b}/serial") or "", "revision": r.get(f"{b}/iolinkrevision") or ""}


def _walk(tree) -> list[str]:
    out = []
    if isinstance(tree, dict):
        if "identifier" in tree:
            out.append(tree["identifier"])
        for v in tree.values():
            out += _walk(v)
    elif isinstance(tree, list):
        for v in tree:
            out += _walk(v)
    return out
