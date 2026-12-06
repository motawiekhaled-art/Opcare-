"""WITSML 1.4.1.1 (and 1.3.1.1) Store API client, Opcare's own code on the standard library: SOAP 1.1 over HTTP(S),
Basic authentication, run in a worker thread.

Only the read functions of the Store interface go out: WMLS_GetVersion, WMLS_GetCap and WMLS_GetFromStore.
AddToStore, UpdateInStore and DeleteFromStore are never built.

    store = Store(url, username, password, guard)
    xml_out = store.get_from_store("log", query_xml, "returnElements=data-only")
"""
from __future__ import annotations

import base64
import datetime as dt
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from xml.sax.saxutils import escape

from opcare_connector_sdk import ConnectorError

NS = "http://www.witsml.org/schemas/1series"
NS131 = "http://www.witsml.org/schemas/131"
MSG = "http://www.witsml.org/message/120"
ACTION = "http://www.witsml.org/action/120/Store."
SOAP = "http://schemas.xmlsoap.org/soap/envelope/"
USER_AGENT = "Opcare-DAQ-WITSML/1.0"
MAX_BODY = 64 * 1024 * 1024
RESULT_TEXT = {1: "success", 2: "partial success: more data is available", -401: "missing plural root element",
               -402: "unsupported option", -403: "no WITSML object type", -405: "the data object already exists",
               -407: "missing WMLtypeIn", -408: "missing QueryIn", -409: "the query does not conform to the schema",
               -411: "OptionsIn is not encoded correctly", -416: "empty and non-empty selection", -425: "invalid unit",
               -427: "unsupported requested data", -428: "too many data objects in the query", -429: "no data to return",
               -430: "the requested object is not supported", -433: "the object does not exist", -438: "recurring node",
               -458: "mixed structural range indices", -475: "no subset of data in a growing object", -999: "server error"}


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def find(el: ET.Element, name: str) -> ET.Element | None:
    for c in el:
        if local(c.tag) == name:
            return c
    return None


def findall(el: ET.Element, name: str) -> list[ET.Element]:
    return [c for c in el if local(c.tag) == name]


def text(el: ET.Element | None, name: str | None = None, default: str = "") -> str:
    if el is not None and name:
        el = find(el, name)
    return (el.text or "").strip() if el is not None and el.text else default


def parse_time(s: str) -> dt.datetime | None:
    s = s.strip()
    if not s:
        return None
    try:
        t = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


@dataclass
class Curve:
    mnemonic: str
    unit: str = ""
    description: str = ""
    type_log_data: str = "double"
    min_index: str = ""
    max_index: str = ""


@dataclass
class LogHeader:
    uid_well: str
    uid_wellbore: str
    uid: str
    name: str = ""
    name_well: str = ""
    name_wellbore: str = ""
    index_type: str = "date time"
    index_curve: str = ""
    start: str = ""
    end: str = ""
    direction: str = "increasing"
    curves: list[Curve] = field(default_factory=list)
    status: str = ""

    @property
    def time_indexed(self) -> bool:
        return self.index_type == "date time"


@dataclass
class LogData:
    mnemonics: list[str]
    units: list[str]
    rows: list[list[str]]


class Store:
    def __init__(self, url: str, username: str | None, password: str | None, guard, verify_tls: bool = True,
                 ca_file: str | None = None, timeout: float = 30.0, version: str = "1.4.1.1"):
        self.url, self.username, self.password, self.guard = url, username, password, guard
        self.verify_tls, self.ca_file, self.timeout, self.version = verify_tls, ca_file, timeout, version
        self.stats = {"requests": 0, "errors": 0, "bytes": 0, "ms": 0.0}
        self.host = urllib.parse.urlsplit(url).hostname or url

    def _ssl(self) -> ssl.SSLContext | None:
        if not self.url.lower().startswith("https"):
            return None
        ctx = ssl.create_default_context(cafile=self.ca_file) if self.ca_file else ssl.create_default_context()
        if not self.verify_tls:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        return ctx

    def call(self, function: str, params: list[tuple[str, str]]) -> ET.Element:
        """POST one SOAP request (rpc/encoded as the WITSML WSDL defines it) -> the response element."""
        self.guard.check(function)
        body = "".join(f"<{k}>{escape(v)}</{k}>" for k, v in params)
        env = (f'<?xml version="1.0" encoding="utf-8"?><soap:Envelope xmlns:soap="{SOAP}" '
               f'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:xsd="http://www.w3.org/2001/XMLSchema">'
               f'<soap:Body><ns:{function} xmlns:ns="{MSG}">{body}</ns:{function}></soap:Body></soap:Envelope>').encode()
        headers = {"Content-Type": "text/xml; charset=utf-8", "SOAPAction": f'"{ACTION}{function}"', "User-Agent": USER_AGENT}
        if self.username:
            tok = base64.b64encode(f"{self.username}:{self.password or ''}".encode()).decode()
            headers["Authorization"] = f"Basic {tok}"
        req = urllib.request.Request(self.url, data=env, method="POST", headers=headers)
        t0 = time.monotonic()
        self.stats["requests"] += 1
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self._ssl()) as r:
                raw = r.read(MAX_BODY + 1)
        except urllib.error.HTTPError as exc:
            self.stats["errors"] += 1
            raw = exc.read(MAX_BODY) if exc.fp else b""
            if exc.code in (401, 403):
                raise ConnectorError("AUTH_FAILED", f"{self.host}: HTTP {exc.code} (user name or password refused)") from None
            fault = _fault(raw)
            raise ConnectorError("PROTOCOL_ERROR", f"{self.host}: HTTP {exc.code}{': ' + fault if fault else ''}") from None
        except urllib.error.URLError as exc:
            self.stats["errors"] += 1
            reason = exc.reason
            if isinstance(reason, ssl.SSLError):
                raise ConnectorError("TLS_FAILED", f"{self.host}: {reason}") from None
            if isinstance(reason, TimeoutError) or "timed out" in str(reason):
                raise ConnectorError("CONN_TIMEOUT", f"{self.host}: no answer") from None
            raise ConnectorError("CONN_REFUSED", f"{self.host}: {getattr(reason, 'strerror', None) or reason}") from None
        except TimeoutError:
            self.stats["errors"] += 1
            raise ConnectorError("CONN_TIMEOUT", f"{self.host}: no answer") from None
        except OSError as exc:                       # connection reset or closed mid-request (http.client.RemoteDisconnected …)
            self.stats["errors"] += 1
            raise ConnectorError("CONN_CLOSED", f"{self.host}: {exc.__class__.__name__}: {exc}") from None
        finally:
            self.stats["ms"] += (time.monotonic() - t0) * 1000
        self.stats["bytes"] += len(raw)
        if len(raw) > MAX_BODY:
            raise ConnectorError("PROTOCOL_ERROR", f"{self.host}: answer larger than {MAX_BODY // 1048576} MiB")
        try:
            root = ET.fromstring(raw)
        except ET.ParseError as exc:
            raise ConnectorError("PROTOCOL_ERROR", f"{self.host}: the answer is not XML ({exc})") from None
        b = next((e for e in root.iter() if local(e.tag) == "Body"), None)
        if b is None or not len(b):
            raise ConnectorError("PROTOCOL_ERROR", f"{self.host}: not a SOAP answer")
        resp = b[0]
        if local(resp.tag) == "Fault":
            raise ConnectorError("PROTOCOL_ERROR", f"{self.host}: SOAP fault: {text(resp, 'faultstring')}")
        return resp

    def get_version(self) -> str:
        return text(self.call("WMLS_GetVersion", []), "Result")

    def get_cap(self) -> dict:
        r = self.call("WMLS_GetCap", [("OptionsIn", f"dataVersion={self.version}")])
        code = int(text(r, "Result", "0") or 0)
        if code < 1:
            raise ConnectorError("PROTOCOL_ERROR", f"WMLS_GetCap: {text(r, 'SuppMsgOut') or RESULT_TEXT.get(code, code)}")
        xml = text(r, "CapabilitiesOut")
        out = {"functions": []}
        try:
            caps = ET.fromstring(xml)
            cs = next((e for e in caps.iter() if local(e.tag) == "capServer"), None)
            if cs is not None:
                out.update(name=text(cs, "name"), vendor=text(cs, "vendor"), version=text(cs, "version"),
                           schema_version=text(cs, "schemaVersion"))
                fns = [e for e in cs.iter() if local(e.tag) == "function"]
                out["functions"] = [f.get("name", "") for f in fns]
                out["objects"] = sorted({text(o) for f in fns for o in f.iter() if local(o.tag) == "dataObject"})
        except ET.ParseError:
            pass
        return out

    def get_from_store(self, wml_type: str, query: str, options: str = "") -> tuple[int, ET.Element | None, str]:
        """-> (result code 1 or 2, the plural root element of XMLout, SuppMsgOut). Raises on a negative result."""
        r = self.call("WMLS_GetFromStore", [("WMLtypeIn", wml_type), ("QueryIn", query), ("OptionsIn", options), ("CapabilitiesIn", "")])
        code = int(text(r, "Result", "0") or 0)
        msg = text(r, "SuppMsgOut")
        if code < 1:
            if code == -433:
                raise ConnectorError("POINT_NOT_FOUND", f"{wml_type}: {msg or RESULT_TEXT[code]}")
            raise ConnectorError("PROTOCOL_ERROR", f"WMLS_GetFromStore {wml_type}: {msg or RESULT_TEXT.get(code, f'result {code}')}")
        xml = text(r, "XMLout")
        if not xml:
            return code, None, msg
        try:
            return code, ET.fromstring(xml), msg
        except ET.ParseError as exc:
            raise ConnectorError("PROTOCOL_ERROR", f"{wml_type}: XMLout is not XML ({exc})") from None


def _fault(raw: bytes) -> str:
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return ""
    fs = next((e for e in root.iter() if local(e.tag) == "faultstring"), None)
    return (fs.text or "").strip() if fs is not None else ""


# ------------------------------------------------------------------------------------------------ queries
def ns_for(version: str) -> str:
    return NS131 if version.startswith("1.3") else NS


def q_wells(version: str) -> str:
    return f'<wells xmlns="{ns_for(version)}" version="{version}"><well uid=""><name/><field/><country/><operator/><statusWell/></well></wells>'


def q_wellbores(uid_well: str, version: str) -> str:
    return (f'<wellbores xmlns="{ns_for(version)}" version="{version}"><wellbore uidWell="{escape(uid_well)}" uid="">'
            f'<nameWell/><name/><statusWellbore/><isActive/></wellbore></wellbores>')


def q_log_headers(uid_well: str, uid_wellbore: str, version: str, uid: str = "") -> str:
    return (f'<logs xmlns="{ns_for(version)}" version="{version}"><log uidWell="{escape(uid_well)}" uidWellbore="{escape(uid_wellbore)}" '
            f'uid="{escape(uid)}"/></logs>')


def q_log_data(h: "LogHeader", mnemonics: list[str], start: str | None, version: str, end: str | None = None) -> str:
    """The data rows of the wanted curves (plus the index curve) from `start` (inclusive) on."""
    mn = [h.index_curve] + [m for m in mnemonics if m != h.index_curve]
    rng = ""
    if start:
        rng += f"<startDateTimeIndex>{start}</startDateTimeIndex>" if h.time_indexed else f'<startIndex uom="{_index_uom(h)}">{start}</startIndex>'
    if end:
        rng += f"<endDateTimeIndex>{end}</endDateTimeIndex>" if h.time_indexed else f'<endIndex uom="{_index_uom(h)}">{end}</endIndex>'
    return (f'<logs xmlns="{ns_for(version)}" version="{version}"><log uidWell="{escape(h.uid_well)}" uidWellbore="{escape(h.uid_wellbore)}" '
            f'uid="{escape(h.uid)}">{rng}<logData><mnemonicList>{escape(",".join(mn))}</mnemonicList><unitList/><data/></logData></log></logs>')


def _index_uom(h: LogHeader) -> str:
    c = next((c for c in h.curves if c.mnemonic == h.index_curve), None)
    return c.unit if c and c.unit else "m"


def parse_log_headers(root: ET.Element | None) -> list[LogHeader]:
    out = []
    for lg in (root if root is not None else []):
        if local(lg.tag) != "log":
            continue
        h = LogHeader(uid_well=lg.get("uidWell", ""), uid_wellbore=lg.get("uidWellbore", ""), uid=lg.get("uid", ""),
                      name=text(lg, "name"), name_well=text(lg, "nameWell"), name_wellbore=text(lg, "nameWellbore"),
                      index_type=text(lg, "indexType", "date time"), index_curve=text(lg, "indexCurve"),
                      direction=text(lg, "direction", "increasing"), status=text(lg, "objectGrowing"))
        if h.time_indexed:
            h.start, h.end = text(lg, "startDateTimeIndex"), text(lg, "endDateTimeIndex")
        else:
            h.start, h.end = text(lg, "startIndex"), text(lg, "endIndex")
        for ci in findall(lg, "logCurveInfo"):
            h.curves.append(Curve(mnemonic=text(ci, "mnemonic"), unit=text(ci, "unit"), description=text(ci, "curveDescription"),
                                  type_log_data=text(ci, "typeLogData", "double"),
                                  min_index=text(ci, "minDateTimeIndex") or text(ci, "minIndex"),
                                  max_index=text(ci, "maxDateTimeIndex") or text(ci, "maxIndex")))
        if not h.index_curve and h.curves:
            h.index_curve = h.curves[0].mnemonic
        out.append(h)
    return out


def parse_log_data(root: ET.Element | None) -> LogData:
    lg = next((e for e in (root if root is not None else []) if local(e.tag) == "log"), None)
    ld = find(lg, "logData") if lg is not None else None
    if ld is None:
        return LogData([], [], [])
    mn = [m.strip() for m in text(ld, "mnemonicList").split(",")]
    units = [u.strip() for u in text(ld, "unitList").split(",")]
    rows = [[x.strip() for x in (d.text or "").split(",")] for d in findall(ld, "data") if d.text]
    return LogData(mn, units, rows)
