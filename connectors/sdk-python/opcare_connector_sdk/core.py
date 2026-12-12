"""Protocol-independent building blocks of an Opcare DAQ connector (spec OSS-DAQ-CON-001, 1.0).

Contents: quality codes (section 8), error codes (14.1), time and id helpers, point table with
scaling and deadband (6.2, 8a), value pipeline with report-by-exception, integrity refresh and
communication-loss handling (7.2), batcher with boot/seq (7.1) and the read-only guard (12).
"""
from __future__ import annotations

import json
import math
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

SPEC = "1.0"


# ------------------------------------------------------------------ quality (section 8)
class Q:
    GOOD = 192
    GOOD_LOCAL_OVERRIDE = 216
    UNCERTAIN = 64
    UNCERTAIN_LAST_USABLE = 68
    UNCERTAIN_SENSOR_NOT_ACCURATE = 80
    UNCERTAIN_EU_EXCEEDED = 84
    BAD = 0
    BAD_CONFIG_ERROR = 4
    BAD_DEVICE_FAILURE = 12
    BAD_COMM_FAILURE = 24
    BAD_OUT_OF_SERVICE = 28

    ALL = frozenset({192, 216, 64, 68, 80, 84, 0, 4, 12, 24, 28})

    @staticmethod
    def is_bad(q: int) -> bool:
        return q < 64

    @staticmethod
    def combine(*codes: int) -> int:
        """Several conditions apply: the lowest code wins (Bad < Uncertain < Good)."""
        return min(codes) if codes else Q.GOOD


# ------------------------------------------------------------------ errors (section 14.1)
ERROR_CODES = frozenset({
    "CFG_INVALID", "CFG_UNSUPPORTED_SPEC", "SECRET_MISSING", "CONN_REFUSED", "CONN_TIMEOUT", "CONN_CLOSED",
    "TLS_FAILED", "AUTH_FAILED", "ADDR_INVALID", "POINT_NOT_FOUND", "TYPE_MISMATCH", "DEVICE_BUSY",
    "OP_UNSUPPORTED", "OP_FORBIDDEN", "TIMEOUT", "PROTOCOL_ERROR", "INTERNAL"})


class ConnectorError(Exception):
    def __init__(self, code: str, message: str):
        if code not in ERROR_CODES:
            raise ValueError(f"unknown error code {code}")
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message

    def as_dict(self, with_ts: bool = False) -> dict:
        d = {"code": self.code, "message": self.message[:1000]}
        if with_ts:
            d["ts"] = now_iso()
        return d


# ------------------------------------------------------------------ time and ids
def iso(dt: datetime) -> str:
    dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def now_iso() -> str:
    return iso(datetime.now(timezone.utc))


_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def ulid() -> str:
    """26-character ULID: 48-bit millisecond time + 80 random bits, Crockford base32."""
    n = (int(time.time() * 1000) << 80) | int.from_bytes(os.urandom(10), "big")
    return "".join(_CROCKFORD[(n >> (5 * i)) & 31] for i in range(25, -1, -1))


# ------------------------------------------------------------------ points (section 6.2, 8a)
INT_LIMIT = 2 ** 53 - 1


@dataclass
class Point:
    tag_id: str
    address: dict
    data_type: str
    gain: float = 1.0
    offset: float = 0.0
    unit: str | None = None
    deadband_mode: str | None = None
    deadband_value: float = 0.0
    scan_ms: int = 1000
    enabled: bool = True
    device: str = "main"

    @classmethod
    def from_config(cls, p: dict, default_scan_ms: int, device_of: Callable[[dict], str]) -> "Point":
        sc, db = p.get("scaling") or {}, p.get("deadband") or {}
        return cls(tag_id=p["tag_id"], address=p["address"], data_type=p["data_type"],
                   gain=sc.get("gain", 1.0), offset=sc.get("offset", 0.0), unit=p.get("unit"),
                   deadband_mode=db.get("mode"), deadband_value=db.get("value", 0.0),
                   scan_ms=p.get("scan_ms", default_scan_ms), enabled=p.get("enabled", True),
                   device=device_of(p["address"]))

    def convert(self, raw: Any) -> tuple[Any, int | None, list[str]]:
        """Raw device value -> (published value, forced quality or None, flags)."""
        if raw is None:
            return None, None, []
        dt = self.data_type
        if dt == "bool":
            return bool(raw), None, []
        if dt == "string":
            return str(raw).rstrip("\x00")[:1024], None, []
        if dt == "enum":
            return int(raw), None, []
        v = raw
        if self.gain != 1 or self.offset != 0:
            v = float(raw) * self.gain + self.offset
            if math.isfinite(v):
                v = float(f"{v:.12g}")          # drop binary noise from scaling (4998 x 0.01 -> 49.98)
        if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
            return None, Q.BAD, ["NAN"]
        if dt == "int":
            if isinstance(v, float) and v.is_integer():
                v = int(v)
            if isinstance(v, int) and abs(v) > INT_LIMIT:
                return float(v), None, []
            return v, None, []
        return float(v), None, []

    def changed(self, old: Any, new: Any) -> bool:
        if old is None or new is None or not isinstance(new, (int, float)) or isinstance(new, bool):
            return old != new
        if self.deadband_mode == "abs":
            return abs(new - old) > self.deadband_value
        if self.deadband_mode == "pct":
            return abs(new - old) > abs(old) * self.deadband_value / 100.0
        return new != old


class PointTable:
    def __init__(self, config: dict, device_of: Callable[[dict], str] | None = None):
        default_scan = (config.get("acquisition") or {}).get("default_scan_ms", 1000)
        device_of = device_of or (lambda a: str(a.get("device", "main")))
        self.points: dict[str, Point] = {}
        for p in config["points"]:
            pt = Point.from_config(p, default_scan, device_of)
            if pt.enabled:
                self.points[pt.tag_id] = pt

    def by_device(self, device: str) -> list[Point]:
        return [p for p in self.points.values() if p.device == device]

    def scan_classes(self) -> dict[int, list[Point]]:
        out: dict[int, list[Point]] = {}
        for p in self.points.values():
            out.setdefault(p.scan_ms, []).append(p)
        return out


# ------------------------------------------------------------------ value pipeline (section 7.2)
@dataclass
class _Last:
    v: Any
    q: int
    f: tuple = ()


class ValuePipeline:
    """Report by exception, integrity refresh and communication-loss values. Emits value dicts."""

    def __init__(self, table: PointTable, integrity_s: int, emit: Callable[[dict], None],
                 clock: Callable[[], float] = time.monotonic):
        self.table, self.integrity_s, self.emit, self.clock = table, integrity_s, emit, clock
        self.last: dict[str, _Last] = {}
        self.next_integrity = clock() + integrity_s if integrity_s else math.inf

    def offer(self, tag_id: str, raw: Any, q: int = Q.GOOD, ts: str | None = None,
              flags: Iterable[str] = (), rx: str | None = None, record: bool = False) -> bool:
        """record=True: a stored record (history row, log line, buffered event — 7.2 rule 6), published even when
        it repeats the last value."""
        pt = self.table.points.get(tag_id)
        if pt is None:
            return False
        if q not in Q.ALL:
            raise ValueError(f"quality {q} not in spec")
        v, forced_q, extra = pt.convert(raw)
        if forced_q is not None:
            q = Q.combine(q, forced_q)
        if v is None and not Q.is_bad(q):
            q = Q.BAD
        rx = rx or now_iso()
        f = list(flags) + extra
        prev = self.last.get(tag_id)
        if not record and prev is not None and prev.q == q and not pt.changed(prev.v, v) \
                and not (Q.is_bad(q) and prev.f != tuple(f)):      # a bad value whose reason changed is news
            return False
        self.last[tag_id] = _Last(v, q, tuple(f))
        val = {"t": tag_id, "v": v, "q": q, "ts": ts or rx, "rx": rx}
        if f:
            val["f"] = f[:16]
        self.emit(val)
        return True

    def device_lost(self, device: str) -> int:
        """Publish every point of the device once with q=24 (rule 7.2.4)."""
        n, now = 0, now_iso()
        for pt in self.table.by_device(device):
            prev = self.last.get(pt.tag_id)
            if prev and prev.q == Q.BAD_COMM_FAILURE:
                continue
            self.last[pt.tag_id] = _Last(None, Q.BAD_COMM_FAILURE)
            self.emit({"t": pt.tag_id, "v": None, "q": Q.BAD_COMM_FAILURE, "ts": now, "rx": now})
            n += 1
        return n

    def tick(self) -> int:
        """Call about once per second. Publishes the integrity refresh when due (rule 7.2.2)."""
        if self.clock() < self.next_integrity:
            return 0
        self.next_integrity = self.clock() + self.integrity_s
        n, now = 0, now_iso()
        for tag, last in self.last.items():
            if last.q == Q.BAD_COMM_FAILURE:
                continue
            self.emit({"t": tag, "v": last.v, "q": last.q, "ts": now, "rx": now, "f": ["INTEGRITY"]})
            n += 1
        return n


# ------------------------------------------------------------------ batcher (section 7.1, 7.2.3)
class Batcher:
    MAX_BYTES = 240 * 1024  # stay below the 256 KiB payload limit

    def __init__(self, src: str, boot: str, publish: Callable[[dict], None], max_values: int = 500,
                 max_ms: int = 1000, clock: Callable[[], float] = time.monotonic):
        self.src, self.boot, self.publish = src, boot, publish
        self.max_values, self.max_ms, self.clock = max_values, max_ms, clock
        self.seq = 0
        self.values: list[dict] = []
        self.bytes = 0
        self.oldest: float | None = None
        self.values_total = 0
        self.batches_total = 0

    def add(self, value: dict) -> None:
        size = len(json.dumps(value, separators=(",", ":"))) + 1
        if self.values and self.bytes + size > self.MAX_BYTES:
            self.flush()
        if not self.values:
            self.oldest = self.clock()
        self.values.append(value)
        self.bytes += size
        if len(self.values) >= self.max_values:
            self.flush()

    def poll(self) -> None:
        if self.values and (self.clock() - self.oldest) * 1000 >= self.max_ms:
            self.flush()

    def flush(self) -> None:
        if not self.values:
            return
        self.seq += 1
        msg = {"spec": SPEC, "src": self.src, "boot": self.boot, "seq": self.seq, "sent": now_iso(),
               "values": self.values}
        self.values_total += len(self.values)
        self.batches_total += 1
        self.values, self.bytes, self.oldest = [], 0, None
        self.publish(msg)


# ------------------------------------------------------------------ read-only guard (section 12)
@dataclass
class ReadOnlyGuard:
    """Allow-list of outgoing request types. Call check() in the lowest send layer."""

    protocol: str
    allowed: frozenset
    on_block: Callable[[str], None] = field(default=lambda request: None)
    blocked_total: int = 0

    def check(self, request: str) -> None:
        if request in self.allowed:
            return
        self.blocked_total += 1
        self.on_block(request)
        raise ConnectorError("OP_FORBIDDEN", f"{self.protocol} request '{request}' is not on the read-only allow-list")


# Allow-lists from spec section 15. Keep in sync with CONNECTOR_SPEC.md.
ALLOW = {
    "modbus": frozenset({"FC1", "FC2", "FC3", "FC4"}),
    "opcua": frozenset({"GetEndpoints", "FindServers", "OpenSecureChannel", "CloseSecureChannel", "CreateSession",
                        "ActivateSession", "CloseSession", "Browse", "BrowseNext", "TranslateBrowsePathsToNodeIds",
                        "Read", "RegisterNodes", "UnregisterNodes", "CreateSubscription", "ModifySubscription",
                        "DeleteSubscriptions", "SetPublishingMode", "CreateMonitoredItems", "ModifyMonitoredItems",
                        "DeleteMonitoredItems", "Publish", "Republish", "HistoryRead"}),
    "mqtt": frozenset({"CONNECT", "SUBSCRIBE", "UNSUBSCRIBE", "PINGREQ", "PUBACK", "PUBREC", "PUBREL", "PUBCOMP",
                       "DISCONNECT"}),
    "camera": frozenset({"GetSystemDateAndTime", "GetCapabilities", "GetServices", "GetDeviceInformation",
                         "GetNetworkInterfaces", "GetProfiles", "GetStreamUri", "GetSnapshotUri", "GetVideoSources",
                         "GetEventProperties", "CreatePullPointSubscription", "PullMessages", "Renew", "Unsubscribe",
                         "Probe", "RTSP_OPTIONS", "RTSP_DESCRIBE", "RTSP_SETUP", "RTSP_PLAY", "RTSP_TEARDOWN",
                         "RTSP_GET_PARAMETER"}),
    # iec61850: MMS services plus writes to these report-control-block attributes only (WRITE_RCB:<attr>)
    "iec61850": frozenset({"Initiate", "Conclude", "Abort", "GetNameList", "GetVariableAccessAttributes",
                           "GetNamedVariableListAttributes", "Read"}
                          | {f"WRITE_RCB:{a}" for a in ("Resv", "ResvTms", "RptEna", "GI", "TrgOps", "IntgPd",
                                                        "BufTm", "OptFlds", "EntryID")}),
    # dnp3: function codes; FC2 only for clearing IIN1.7 (request name 'FC2_CLEAR_RESTART'); link-layer keep-alive
    # and answers to the outstation's link requests (spec 15.6, draft.3)
    "dnp3": frozenset({"FC0", "FC1", "FC20", "FC21", "FC2_CLEAR_RESTART", "LINK_STATUS_REQUEST", "LINK_STATUS",
                       "LINK_ACK"}),
    # bacnet: reads, COV subscription setup (subscribe / renew / cancel), the SimpleACK of a received confirmed COV
    # notification and SegmentACKs for segmented answers (spec 15.10, draft.5)
    "bacnet": frozenset({"ReadProperty", "ReadPropertyMultiple", "SubscribeCOV", "SimpleACK", "SegmentACK"}),
    "knx": frozenset({"DESCRIPTION", "CONNECT", "CONNECTIONSTATE", "DISCONNECT", "TUNNEL_ACK", "GROUP_READ"}),
    "lon": frozenset({"NV_FETCH", "QUERY_STATUS"}),
    "enip": frozenset({"LIST_IDENTITY", "REGISTER_SESSION", "UNREGISTER_SESSION", "UNCONNECTED_SEND", "READ_TAG", "READ_TAG_FRAGMENTED",
                       "MULTIPLE_SERVICE", "GET_ATTRIBUTE_SINGLE", "GET_ATTRIBUTE_LIST", "GET_INSTANCE_ATTRIBUTE_LIST", "PCCC_READ"}),
    "profinet": frozenset({"DCP_IDENTIFY", "DCP_GET", "RPC_READ_IMPLICIT"}),
    "s7": frozenset({"COTP_CONNECT", "SETUP_COMMUNICATION", "READ_VAR", "READ_SZL", "LIST_BLOCKS"}),
    "melsec": frozenset({"READ_CPU_MODEL", "BATCH_READ"}),
    "fins": frozenset({"NODE_ADDRESS", "MEMORY_AREA_READ", "CONTROLLER_DATA_READ", "CONTROLLER_STATUS_READ"}),
    "coap": frozenset({"GET", "OBSERVE"}),
    "lwm2m": frozenset({"REGISTER_RESPONSE", "READ", "OBSERVE"}),
    "amqp": frozenset({"CONNECT", "CONSUME", "ACKNOWLEDGE"}),
    "dlms": frozenset({"ASSOCIATE", "GET", "HLS_REPLY", "RELEASE"}),
    "iec62056": frozenset({"SIGN_ON", "READOUT", "BREAK"}),
    "mbus": frozenset({"SND_NKE", "REQ_UD2", "SELECT", "DESELECT"}),
    "wmbus": frozenset({"RECEIVER_SETUP", "RECEIVE"}),
    # HART (15.32): the HART-IP session messages and the read commands only (hart_connector.hart.READ_COMMANDS)
    "hart": frozenset({"SESSION_INITIATE", "SESSION_CLOSE", "KEEP_ALIVE"} | {f"CMD_{c}" for c in (
        0, 1, 2, 3, 7, 8, 9, 11, 12, 13, 14, 15, 16, 20, 21, 48, 74, 77, 84)}),
    "wits0": frozenset({"CONNECT", "RECEIVE", "HEARTBEAT"}),
    "witsml": frozenset({"WMLS_GetVersion", "WMLS_GetCap", "WMLS_GetFromStore"}),
    "etp": frozenset({"RequestSession", "CloseSession", "Ping", "Pong", "Acknowledge", "GetResources", "GetChannelMetadata",
                      "SubscribeChannels", "UnsubscribeChannels", "GetRanges", "CancelGetRanges"}),
    # OPC Classic (15.36): DA groups, items, synchronous reads, browsing, properties, status; HDA handles, ReadRaw, browsing
    "opcda": frozenset({"CONNECT", "STATUS", "ADD_GROUP", "ADD_ITEMS", "REMOVE_ITEMS", "REMOVE_GROUP", "SYNC_READ", "BROWSE",
                        "PROPERTIES", "HDA_CONNECT", "HDA_STATUS", "HDA_HANDLES", "HDA_RELEASE", "HDA_READ_RAW", "HDA_BROWSE"}),
    # CAN (15.37): the J1939 request and its address claim, CANopen SDO upload; everything else is received
    "can": frozenset({"REQUEST_PGN", "ADDRESS_CLAIM", "SDO_UPLOAD"}),
    # NMEA 2000 (15.38): ISO request for product information and address claims (browse), with our own address claim;
    # setting an Actisense gateway to pass every PGN; everything else is received
    "nmea2000": frozenset({"ISO_REQUEST", "ADDRESS_CLAIM", "RECEIVER_SETUP"}),
    "ais": frozenset({"CONNECT", "RECEIVE"}),
    # Teltonika (15.40): accepting a tracker's IMEI (or refusing it) and acknowledging its records
    "teltonika": frozenset({"IMEI_REPLY", "RECORDS_ACK"}),
    # OCPP proxy (spec 12 rule 8): it opens the charger's own WebSocket to the central system and forwards frames
    # unchanged; it never builds an OCPP message of its own
    "ocpp": frozenset({"UPSTREAM_CONNECT", "FORWARD"}),
    # SunSpec (15.42): Modbus holding-register reads only, as the SunSpec specification defines its maps
    "sunspec": frozenset({"FC3"}),
    # flow collector (15.43): receives NetFlow / IPFIX / sFlow datagrams; sends nothing
    "flow": frozenset({"RECEIVE"}),
    # WebSocket APIs (15.44, 12 rule 9): the handshake, the configured subscribe messages once per connection, pings
    "websocket": frozenset({"CONNECT", "SUBSCRIBE", "PING"}),
    # gRPC (15.45, 12 rule 10): reflection, gNMI Capabilities / Get / Subscribe, and generic methods that pass the read
    # check (a read verb and no client streaming) — READ_METHOD is asked only after that check
    "grpc": frozenset({"REFLECTION", "GNMI_CAPABILITIES", "GNMI_GET", "GNMI_SUBSCRIBE", "READ_METHOD"}),
    # MTConnect (15.46): HTTP GET of an agent's probe, current and sample; an SHDR adapter is only sent "* PING"
    "mtconnect": frozenset({"PROBE", "CURRENT", "SAMPLE", "CONNECT", "PING"}),
    # IO-Link masters (15.47, 12 rule 11): GET on the JSON REST API; IoT Core read services only
    "iolink": frozenset({"GET", "GETDATA", "GETDATAMULTI", "GETTREE", "IOLREADACYCLIC"}),
    "datex2": frozenset({"GET"}),
    "transit": frozenset({"GET", "SIRI_REQUEST"}),
    "surveillance": frozenset({"CONNECT", "LISTEN"}),
    "redfish": frozenset({"GET", "SESSION_LOGIN", "SESSION_LOGOUT"}),
    "ipmi": frozenset({"GET_CHANNEL_AUTH_CAPABILITIES", "OPEN_SESSION", "RAKP", "SET_SESSION_PRIVILEGE", "CLOSE_SESSION", "GET_DEVICE_ID",
                       "GET_SDR_REPOSITORY_INFO", "RESERVE_SDR_REPOSITORY", "GET_SDR", "GET_SENSOR_READING", "GET_CHASSIS_STATUS",
                       "GET_SEL_INFO", "GET_SEL_ENTRY", "GET_POWER_READING"}),
    "prometheus": frozenset({"GET"}),
    "netconf": frozenset({"CONNECT", "HELLO", "get", "get-config", "get-schema", "create-subscription", "close-session"}),
    # Video and imaging (draft.21, 12 rules 17-20). srt: a receiver's control packets only, never a data packet
    "srt": frozenset({"HANDSHAKE", "LISTEN", "ACK", "NAK", "KEEPALIVE", "SHUTDOWN"}),
    # gigevision: monitor access only - no WRITEREG / WRITEMEM (so no control privilege), no PACKETRESEND, no ACTION
    "gigevision": frozenset({"DISCOVERY", "READREG", "READMEM", "LISTEN"}),
    # dicom: C-ECHO and C-FIND (with C-CANCEL) as SCU; as storage receiver it accepts associations and answers
    # C-ECHO and C-STORE (12 rule 19). Never C-STORE / C-MOVE / C-GET as SCU or any N-service
    "dicom": frozenset({"ASSOCIATE", "C-ECHO", "C-FIND", "C-CANCEL", "RELEASE", "ABORT", "LISTEN", "ASSOCIATE_AC", "C-ECHO-RSP",
                        "C-STORE-RSP", "DIMSE-RSP"}),
    # webrtc: the WHEP offer and the DELETE of that session; STUN checks / answers and the DTLS handshake. No RTP or
    # RTCP is ever sent (12 rule 20)
    # Wireless IoT (draft.22, 12 rules 21-24). lorawan: MQTT subscribe side (never PUBLISH: no downlink) and the packet
    # forwarder's PUSH_ACK / PULL_ACK (never PULL_RESP)
    "lorawan": frozenset({"CONNECT", "SUBSCRIBE", "UNSUBSCRIBE", "PINGREQ", "PUBACK", "PUBREC", "PUBCOMP", "DISCONNECT", "LISTEN",
                          "PUSH_ACK", "PULL_ACK"}),
    # zigbee: Zigbee2MQTT's topics subscribed (never PUBLISH: no /set, /get or bridge/request), deCONZ REST GET and its
    # event WebSocket (nothing sent on it)
    "zigbee": frozenset({"CONNECT", "SUBSCRIBE", "UNSUBSCRIBE", "PINGREQ", "PUBACK", "PUBREC", "PUBCOMP", "DISCONNECT", "GET", "WS_CONNECT"}),
    # ble: gateways' MQTT topics subscribed (never PUBLISH: no gateway command, never a connection to a device)
    "ble": frozenset({"CONNECT", "SUBSCRIBE", "UNSUBSCRIBE", "PINGREQ", "PUBACK", "PUBREC", "PUBCOMP", "DISCONNECT"}),
    # matter: python-matter-server WebSocket commands that only return the server's node cache (never device_command,
    # write_attribute, commissioning, credentials, ACL or node removal) and the OpenThread Border Router REST API by GET
    "matter": frozenset({"WS_CONNECT", "start_listening", "get_nodes", "get_node", "GET"}),
    "webrtc": frozenset({"POST_OFFER", "DELETE_SESSION", "STUN_BINDING", "STUN_RESPONSE", "CLIENT_HELLO", "CLIENT_KEY_EXCHANGE", "SERVER_HELLO", "ALERT"}),
    # sql: connecting, the read-only session setup, checked SELECT queries, the connector's own catalog queries and
    # rollbacks (spec 15.11)
    "sql": frozenset({"CONNECT", "SESSION_READ_ONLY", "SELECT", "CATALOG", "ROLLBACK"}),
    # rest: GET (and HEAD) requests to the API, and fetching an OAuth 2.0 access token (spec 15.12)
    "rest": frozenset({"GET", "HEAD", "OAUTH_TOKEN"}),
    # file: listing folders, file details and reading files; never write, rename or delete (spec 15.13)
    "file": frozenset({"CONNECT", "LIST", "STAT", "READ"}),
    # clinical receivers: they only listen (or connect) and acknowledge what the device sends (spec 12 rule 5)
    "hl7": frozenset({"LISTEN", "CONNECT", "ACK"}),
    "astm": frozenset({"LISTEN", "CONNECT", "OPEN_SERIAL", "ACK", "NAK"}),
    "sdc": frozenset({"PROBE", "RESOLVE", "GET_METADATA", "GET_MDIB", "GET_MD_STATE"}),
    "fhir": frozenset({"GET", "OAUTH_TOKEN"}),
    # udp: receive-only listener; nothing may ever be sent (spec 15.8)
    "udp": frozenset(),
    # snmp: reads only; "Response(Inform)" is the acknowledgement of a received InformRequest (spec 15.9)
    "snmp": frozenset({"GetRequest", "GetNextRequest", "GetBulkRequest", "Response(Inform)"}),
    # iec104: U-frames (STARTDT/STOPDT act, TESTFR act and con), S-frames and three I-frame types: general
    # interrogation, counter interrogation without freeze or reset (FRZ 0; "C_CI_NA_1:FREEZE" is blocked) and the read
    # command (spec 15.5, draft.4)
    "iec104": frozenset({"STARTDT_ACT", "STOPDT_ACT", "TESTFR_ACT", "TESTFR_CON", "S", "C_IC_NA_1", "C_CI_NA_1",
                         "C_RD_NA_1"}),
}
