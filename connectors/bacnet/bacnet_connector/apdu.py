"""BACnet/IP framing and the services a read-only client uses (ASHRAE 135): BVLC (Annex J), NPDU (clause 6, with
DNET/DADR for devices behind routers), APDU headers (clause 20.1) with segmentation, ReadProperty,
ReadPropertyMultiple, SubscribeCOV and COV notifications.

Client builders exist only for the requests of the read-only guard (spec 15.10): ReadProperty, ReadPropertyMultiple,
SubscribeCOV, SimpleACK and SegmentACK. The answer encoders further down are used by the test device
(tools/simulators/bacnet_device.py) only.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field

from . import tags as T

# ------------------------------------------------------------------ enumerations (ASHRAE 135 clause 21)
OBJECT_TYPES = {"analog-input": 0, "analog-output": 1, "analog-value": 2, "binary-input": 3, "binary-output": 4,
                "binary-value": 5, "calendar": 6, "command": 7, "device": 8, "event-enrollment": 9, "file": 10,
                "group": 11, "loop": 12, "multi-state-input": 13, "multi-state-output": 14, "notification-class": 15,
                "program": 16, "schedule": 17, "averaging": 18, "multi-state-value": 19, "trend-log": 20,
                "life-safety-point": 21, "life-safety-zone": 22, "accumulator": 23, "pulse-converter": 24,
                "event-log": 25, "global-group": 26, "trend-log-multiple": 27, "load-control": 28,
                "structured-view": 29, "access-door": 30, "bitstring-value": 39, "characterstring-value": 40,
                "integer-value": 45, "large-analog-value": 46, "octetstring-value": 47, "positive-integer-value": 48,
                "network-port": 56}
OBJECT_NAMES = {v: k for k, v in OBJECT_TYPES.items()}
PROPERTIES = {"active-text": 4, "application-software-version": 12, "cov-increment": 22, "description": 28,
              "event-state": 36, "firmware-revision": 44, "inactive-text": 46, "max-apdu-length-accepted": 62,
              "model-name": 70, "number-of-states": 74, "object-identifier": 75, "object-list": 76,
              "object-name": 77, "object-type": 79, "out-of-service": 81, "present-value": 85,
              "priority-array": 87, "reliability": 103, "relinquish-default": 104, "segmentation-supported": 107,
              "state-text": 110, "status-flags": 111, "system-status": 112, "units": 117, "vendor-identifier": 120,
              "vendor-name": 121, "protocol-revision": 139, "database-revision": 155}
PROPERTY_NAMES = {v: k for k, v in PROPERTIES.items()}
ERROR_CLASSES = {0: "device", 1: "object", 2: "property", 3: "resources", 4: "security", 5: "services",
                 7: "communication"}
ERROR_CODES = {0: "other", 9: "invalid-data-type", 27: "read-access-denied", 29: "service-request-denied",
               31: "unknown-object", 32: "unknown-property", 36: "unsupported-object-type",
               42: "invalid-array-index", 43: "cov-subscription-failed", 44: "not-cov-property",
               45: "optional-functionality-not-supported", 50: "property-is-not-an-array",
               54: "abort-segmentation-not-supported"}
REJECT_REASONS = {0: "other", 1: "buffer-overflow", 2: "inconsistent-parameters", 3: "invalid-parameter-data-type",
                  4: "invalid-tag", 5: "missing-required-parameter", 6: "parameter-out-of-range",
                  7: "too-many-arguments", 8: "undefined-enumeration", 9: "unrecognized-service"}
ABORT_REASONS = {0: "other", 1: "buffer-overflow", 2: "invalid-apdu-in-this-state", 3: "preempted-by-higher-priority-task",
                 4: "segmentation-not-supported", 5: "security-error", 6: "insufficient-security",
                 7: "window-size-out-of-range", 8: "application-exceeded-reply-time", 9: "out-of-resources",
                 10: "tsm-timeout", 11: "apdu-too-long"}
UNITS = {62: "°C", 64: "°F", 98: "%", 29: "%RH", 47: "W", 48: "kW", 49: "MW", 18: "Wh", 19: "kWh", 146: "MWh",
         2: "mA", 3: "A", 5: "V", 6: "kV", 27: "Hz", 53: "Pa", 54: "kPa", 55: "bar", 96: "ppm", 135: "m³/h",
         87: "l/s", 80: "m³", 82: "l", 73: "s", 72: "min", 71: "h", 104: "rpm", 9: "kVA", 12: "kvar", 74: "m/s",
         90: "°", 39: "kg", 52: "TR"}

# confirmed service choices; only the first three are ever sent (spec 15.10)
READ_PROPERTY, READ_PROPERTY_MULTIPLE, SUBSCRIBE_COV, CONFIRMED_COV_NOTIFICATION = 12, 14, 5, 1
CONFIRMED_SERVICES = {0: "AcknowledgeAlarm", 1: "ConfirmedCOVNotification", 2: "ConfirmedEventNotification",
                      5: "SubscribeCOV", 7: "AtomicWriteFile", 8: "AddListElement", 9: "RemoveListElement",
                      10: "CreateObject", 11: "DeleteObject", 12: "ReadProperty", 14: "ReadPropertyMultiple",
                      15: "WriteProperty", 16: "WritePropertyMultiple", 17: "DeviceCommunicationControl",
                      18: "ConfirmedPrivateTransfer", 20: "ReinitializeDevice", 26: "ReadRange",
                      28: "SubscribeCOVProperty"}
UNCONFIRMED_COV_NOTIFICATION, WHO_IS, I_AM = 2, 8, 0
UNCONFIRMED_SERVICES = {0: "I-Am", 1: "I-Have", 2: "UnconfirmedCOVNotification", 3: "UnconfirmedEventNotification",
                        4: "UnconfirmedPrivateTransfer", 5: "UnconfirmedTextMessage", 6: "TimeSynchronization",
                        7: "Who-Has", 8: "Who-Is", 9: "UTCTimeSynchronization"}

CONFIRMED, UNCONFIRMED, SIMPLE_ACK, COMPLEX_ACK, SEGMENT_ACK, ERROR, REJECT, ABORT = range(8)
MAX_APDU = {0: 50, 1: 128, 2: 206, 3: 480, 4: 1024, 5: 1476}


def max_apdu_code(size: int) -> int:
    return max(c for c, n in MAX_APDU.items() if n <= max(size, 50))


class ApduError(ValueError):
    pass


def object_type(name_or_number) -> int:
    if isinstance(name_or_number, int):
        return name_or_number
    if name_or_number not in OBJECT_TYPES:
        raise ApduError(f"unknown object type '{name_or_number}'")
    return OBJECT_TYPES[name_or_number]


def property_id(name_or_number) -> int:
    if isinstance(name_or_number, int):
        return name_or_number
    if name_or_number not in PROPERTIES:
        raise ApduError(f"unknown property '{name_or_number}' (use its number)")
    return PROPERTIES[name_or_number]


def object_name(t: int) -> str:
    return OBJECT_NAMES.get(t, f"object-type-{t}")


def property_name(p: int) -> str:
    return PROPERTY_NAMES.get(p, str(p))


# ------------------------------------------------------------------ BVLC and NPDU
@dataclass
class Npdu:
    apdu: bytes
    dnet: int | None = None
    dadr: bytes | None = None
    snet: int | None = None
    sadr: bytes | None = None
    expecting_reply: bool = False
    network_message: int | None = None


def bvlc(npdu: bytes, broadcast: bool = False) -> bytes:
    return bytes([0x81, 0x0B if broadcast else 0x0A]) + struct.pack(">H", 4 + len(npdu)) + npdu


def parse_bvlc(data: bytes) -> tuple[int, bytes, tuple | None]:
    """-> (function, NPDU octets, original source (host, port) of a Forwarded-NPDU or None)."""
    if len(data) < 4 or data[0] != 0x81:
        raise ApduError("not a BACnet/IP (BVLC) datagram")
    fn, length = data[1], struct.unpack_from(">H", data, 2)[0]
    if length != len(data):
        raise ApduError("BVLC length does not match the datagram")
    if fn == 0x04:                                    # Forwarded-NPDU: original B/IP address follows
        ip = ".".join(str(b) for b in data[4:8])
        return fn, data[10:], (ip, struct.unpack_from(">H", data, 8)[0])
    return fn, data[4:], None


def npdu(apdu: bytes, dnet: int | None = None, dadr: bytes | None = None, expecting_reply: bool = False,
         snet: int | None = None, sadr: bytes | None = None) -> bytes:
    control = (0x20 if dnet is not None else 0) | (0x08 if snet is not None else 0) | (0x04 if expecting_reply else 0)
    out = bytearray([0x01, control])
    if dnet is not None:
        out += struct.pack(">HB", dnet, len(dadr or b"")) + (dadr or b"")
    if snet is not None:
        out += struct.pack(">HB", snet, len(sadr or b"")) + (sadr or b"")
    if dnet is not None:
        out.append(255)                               # hop count
    return bytes(out) + apdu


def parse_npdu(data: bytes) -> Npdu:
    if len(data) < 2 or data[0] != 0x01:
        raise ApduError("NPDU version is not 1")
    control, pos = data[1], 2
    n = Npdu(b"", expecting_reply=bool(control & 0x04))
    if control & 0x20:
        n.dnet, dlen = struct.unpack_from(">HB", data, pos)
        n.dadr = data[pos + 3:pos + 3 + dlen]
        pos += 3 + dlen
    if control & 0x08:
        n.snet, slen = struct.unpack_from(">HB", data, pos)
        n.sadr = data[pos + 3:pos + 3 + slen]
        pos += 3 + slen
    if control & 0x20:
        pos += 1                                      # hop count
    if control & 0x80:
        n.network_message = data[pos]
        return n
    n.apdu = data[pos:]
    return n


# ------------------------------------------------------------------ APDU
@dataclass
class Apdu:
    type: int
    invoke: int | None = None
    service: int | None = None
    data: bytes = b""
    segmented: bool = False
    more: bool = False
    seq: int = 0
    window: int = 0
    seg_accepted: bool = False
    max_segments: int = 0
    max_apdu: int = 1476
    reason: int | None = None                         # Reject / Abort
    error: tuple | None = None                        # (class, code) of an Error PDU
    nak: bool = False
    server: bool = False

    @property
    def name(self) -> str:
        if self.type == CONFIRMED:
            return CONFIRMED_SERVICES.get(self.service, f"ConfirmedService{self.service}")
        if self.type == UNCONFIRMED:
            return UNCONFIRMED_SERVICES.get(self.service, f"UnconfirmedService{self.service}")
        return ["", "", "SimpleACK", "ComplexACK", "SegmentACK", "Error", "Reject", "Abort"][self.type]


def parse_apdu(data: bytes) -> Apdu:
    if not data:
        raise ApduError("empty APDU")
    t, b0 = data[0] >> 4, data[0]
    try:
        if t == CONFIRMED:
            a = Apdu(t, segmented=bool(b0 & 0x08), more=bool(b0 & 0x04), seg_accepted=bool(b0 & 0x02),
                     max_segments=(data[1] >> 4) & 0x07, max_apdu=MAX_APDU.get(data[1] & 0x0F, 1476), invoke=data[2])
            pos = 3
            if a.segmented:
                a.seq, a.window = data[3], data[4]
                pos = 5
            a.service, a.data = data[pos], data[pos + 1:]
            return a
        if t == UNCONFIRMED:
            return Apdu(t, service=data[1], data=data[2:])
        if t == SIMPLE_ACK:
            return Apdu(t, invoke=data[1], service=data[2])
        if t == COMPLEX_ACK:
            a = Apdu(t, invoke=data[1], segmented=bool(b0 & 0x08), more=bool(b0 & 0x04))
            pos = 2
            if a.segmented:
                a.seq, a.window = data[2], data[3]
                pos = 4
            a.service, a.data = data[pos], data[pos + 1:]
            return a
        if t == SEGMENT_ACK:
            return Apdu(t, invoke=data[1], seq=data[2], window=data[3], nak=bool(b0 & 0x02), server=bool(b0 & 0x01))
        if t == ERROR:
            r = T.Reader(data[3:])
            return Apdu(t, invoke=data[1], service=data[2], error=(int(r.app_value()), int(r.app_value())))
        if t == REJECT:
            return Apdu(t, invoke=data[1], reason=data[2])
        if t == ABORT:
            return Apdu(t, invoke=data[1], reason=data[2], server=bool(b0 & 0x01))
    except (IndexError, T.TagError) as exc:
        raise ApduError(f"truncated or malformed APDU: {exc}") from None
    raise ApduError(f"unknown APDU type {t}")


def confirmed_request(invoke: int, service: int, data: bytes, max_apdu: int = 1476) -> bytes:
    """Unsegmented confirmed request that accepts segmented answers (up to 64 segments of max_apdu octets)."""
    return bytes([0x02, (6 << 4) | max_apdu_code(max_apdu), invoke, service]) + data


def simple_ack(invoke: int, service: int) -> bytes:
    return bytes([0x20, invoke, service])


def segment_ack(invoke: int, seq: int, window: int = 1, nak: bool = False, server: bool = False) -> bytes:
    return bytes([0x40 | (0x02 if nak else 0) | (0x01 if server else 0), invoke, seq, window])


def guard_name(apdu: bytes) -> str:
    """Request name the read-only guard checks for an outgoing APDU (spec 15.10)."""
    a = parse_apdu(apdu)
    return a.name if a.type in (CONFIRMED, UNCONFIRMED, SIMPLE_ACK, SEGMENT_ACK) else \
        ["", "", "", "ComplexACK", "", "Error", "Reject", "Abort"][a.type]


# ------------------------------------------------------------------ the requests of the read-only guard
def read_property(obj_type: int, instance: int, prop: int, index: int | None = None) -> bytes:
    out = T.ctx_objid(0, obj_type, instance) + T.ctx_enum(1, prop)
    return out + (T.ctx_unsigned(2, index) if index is not None else b"")


def read_property_multiple(specs: list[tuple[int, int, list[tuple[int, int | None]]]]) -> bytes:
    """specs: [(object type, instance, [(property, index or None)])]"""
    out = b""
    for t, i, props in specs:
        out += T.ctx_objid(0, t, i) + T.opening(1)
        for p, idx in props:
            out += T.ctx_enum(0, p) + (T.ctx_unsigned(1, idx) if idx is not None else b"")
        out += T.closing(1)
    return out


def subscribe_cov(pid: int, obj_type: int, instance: int, confirmed: bool | None = None,
                  lifetime: int | None = None) -> bytes:
    """Subscribe or renew (confirmed and lifetime given) or cancel (both None)."""
    out = T.ctx_unsigned(0, pid) + T.ctx_objid(1, obj_type, instance)
    if confirmed is not None:
        out += T.ctx_bool(2, confirmed) + T.ctx_unsigned(3, lifetime or 0)
    return out


# ------------------------------------------------------------------ answers (client side)
@dataclass
class PropertyError:
    error_class: int
    error_code: int

    @property
    def text(self) -> str:
        return f"{ERROR_CLASSES.get(self.error_class, self.error_class)}:{ERROR_CODES.get(self.error_code, self.error_code)}"


@dataclass
class PropertyResult:
    prop: int
    index: int | None
    values: list | None = None
    error: PropertyError | None = None


@dataclass
class ObjectResult:
    object: T.ObjectId
    results: list = field(default_factory=list)       # [PropertyResult]


def parse_read_property_ack(data: bytes) -> PropertyResult:
    r = T.Reader(data)
    r.ctx_objid(0)
    prop = r.ctx_unsigned(1)
    index = r.ctx_unsigned(2) if r.is_context(2) else None
    r.open(3)
    return PropertyResult(prop, index, r.values_until_close(3))


def parse_read_property_multiple_ack(data: bytes) -> list[ObjectResult]:
    r, out = T.Reader(data), []
    while not r.done():
        obj = ObjectResult(r.ctx_objid(0))
        r.open(1)
        while not r.is_context(1, "close"):
            prop = r.ctx_unsigned(2)
            index = r.ctx_unsigned(3) if r.is_context(3) else None
            if r.is_context(4, "open"):
                r.open(4)
                obj.results.append(PropertyResult(prop, index, r.values_until_close(4)))
            else:
                r.open(5)
                err = PropertyError(int(r.app_value()), int(r.app_value()))
                r.close(5)
                obj.results.append(PropertyResult(prop, index, error=err))
        r.close(1)
        out.append(obj)
    return out


@dataclass
class CovNotification:
    pid: int
    device: T.ObjectId
    object: T.ObjectId
    time_remaining: int
    values: list                                      # [PropertyResult]


def parse_cov_notification(data: bytes) -> CovNotification:
    r = T.Reader(data)
    n = CovNotification(r.ctx_unsigned(0), r.ctx_objid(1), r.ctx_objid(2), r.ctx_unsigned(3), [])
    r.open(4)
    while not r.is_context(4, "close"):
        prop = r.ctx_unsigned(0)
        index = r.ctx_unsigned(1) if r.is_context(1) else None
        r.open(2)
        values = r.values_until_close(2)
        if r.is_context(3):
            r.context(3)                              # priority
        n.values.append(PropertyResult(prop, index, values))
    r.close(4)
    return n


# ------------------------------------------------------------------ test device side
def complex_ack(invoke: int, service: int, data: bytes, seq: int | None = None, more: bool = False,
                window: int = 1) -> bytes:
    if seq is None:
        return bytes([0x30, invoke, service]) + data
    return bytes([0x38 | (0x04 if more else 0), invoke, seq, window, service]) + data


def error_pdu(invoke: int, service: int, error_class: int, error_code: int) -> bytes:
    return bytes([0x50, invoke, service]) + T.app(T.Enumerated(error_class)) + T.app(T.Enumerated(error_code))


def reject(invoke: int, reason: int) -> bytes:
    return bytes([0x60, invoke, reason])


def abort(invoke: int, reason: int, server: bool = True) -> bytes:
    return bytes([0x70 | (1 if server else 0), invoke, reason])


def unconfirmed(service: int, data: bytes) -> bytes:
    return bytes([0x10, service]) + data


def confirmed_cov_notification(invoke: int, data: bytes) -> bytes:
    return bytes([0x00, 0x05, invoke, CONFIRMED_COV_NOTIFICATION]) + data


def read_property_ack(obj: T.ObjectId, prop: int, index: int | None, encoded_value: bytes) -> bytes:
    out = T.ctx_objid(0, obj.type, obj.instance) + T.ctx_enum(1, prop)
    if index is not None:
        out += T.ctx_unsigned(2, index)
    return out + T.opening(3) + encoded_value + T.closing(3)


def rpm_ack(results: list[tuple[T.ObjectId, list[tuple[int, int | None, bytes | tuple]]]]) -> bytes:
    """results: [(object, [(property, index, encoded value octets or (error class, error code))])]"""
    out = b""
    for obj, props in results:
        out += T.ctx_objid(0, obj.type, obj.instance) + T.opening(1)
        for p, idx, v in props:
            out += T.ctx_enum(2, p) + (T.ctx_unsigned(3, idx) if idx is not None else b"")
            if isinstance(v, tuple):
                out += T.opening(5) + T.app(T.Enumerated(v[0])) + T.app(T.Enumerated(v[1])) + T.closing(5)
            else:
                out += T.opening(4) + v + T.closing(4)
        out += T.closing(1)
    return out


def cov_notification_data(pid: int, device: int, obj: T.ObjectId, time_remaining: int,
                          values: list[tuple[int, bytes]]) -> bytes:
    out = (T.ctx_unsigned(0, pid) + T.ctx_objid(1, 8, device) + T.ctx_objid(2, obj.type, obj.instance)
           + T.ctx_unsigned(3, time_remaining) + T.opening(4))
    for p, v in values:
        out += T.ctx_enum(0, p) + T.opening(2) + v + T.closing(2)
    return out + T.closing(4)


def parse_read_property(data: bytes) -> tuple[T.ObjectId, int, int | None]:
    r = T.Reader(data)
    obj, prop = r.ctx_objid(0), r.ctx_unsigned(1)
    return obj, prop, (r.ctx_unsigned(2) if r.is_context(2) else None)


def parse_read_property_multiple(data: bytes) -> list[tuple[T.ObjectId, list[tuple[int, int | None]]]]:
    r, out = T.Reader(data), []
    while not r.done():
        obj = r.ctx_objid(0)
        r.open(1)
        props = []
        while not r.is_context(1, "close"):
            p = r.ctx_unsigned(0)
            props.append((p, r.ctx_unsigned(1) if r.is_context(1) else None))
        r.close(1)
        out.append((obj, props))
    return out


def parse_subscribe_cov(data: bytes) -> tuple[int, T.ObjectId, bool | None, int | None]:
    r = T.Reader(data)
    pid, obj = r.ctx_unsigned(0), r.ctx_objid(1)
    confirmed = bool(r.ctx_unsigned(2)) if r.is_context(2) else None
    lifetime = r.ctx_unsigned(3) if r.is_context(3) else None
    return pid, obj, confirmed, lifetime
