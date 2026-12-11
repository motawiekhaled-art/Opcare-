"""DICOM data sets (PS3.5): Implicit and Explicit VR Little Endian encoding and decoding of the elements a monitoring
client needs, sequences of defined and undefined length, and a stop before pixel data. Opcare's own code."""
from __future__ import annotations

import struct
import zlib

IMPLICIT_LE, EXPLICIT_LE, EXPLICIT_BE, DEFLATED_LE = "1.2.840.10008.1.2", "1.2.840.10008.1.2.1", "1.2.840.10008.1.2.2", "1.2.840.10008.1.2.1.99"
LONG_VR = {"OB", "OD", "OF", "OL", "OV", "OW", "SQ", "SV", "UC", "UN", "UR", "UT", "UV"}
PIXEL_DATA = 0x7FE00010
ITEM, ITEM_END, SEQ_END = 0xFFFEE000, 0xFFFEE00D, 0xFFFEE0DD

# the VRs of the elements used here (for Implicit VR data sets); unknown elements decode as raw bytes ("UN")
DICT = {
    0x00000000: "UL", 0x00000002: "UI", 0x00000100: "US", 0x00000110: "US", 0x00000120: "US", 0x00000600: "AE", 0x00000700: "US",
    0x00000800: "US", 0x00000900: "US", 0x00000901: "AT", 0x00000902: "LO", 0x00001000: "UI", 0x00001020: "US", 0x00001021: "US",
    0x00001022: "US", 0x00001023: "US", 0x00001030: "AE", 0x00001031: "US",
    0x00020001: "OB", 0x00020002: "UI", 0x00020003: "UI", 0x00020010: "UI", 0x00020012: "UI", 0x00020013: "SH",
    0x00080005: "CS", 0x00080008: "CS", 0x00080016: "UI", 0x00080018: "UI", 0x00080020: "DA", 0x00080021: "DA", 0x00080030: "TM",
    0x00080031: "TM", 0x00080050: "SH", 0x00080052: "CS", 0x00080060: "CS", 0x00080061: "CS", 0x00080070: "LO", 0x00080080: "LO",
    0x00080090: "PN", 0x00081010: "SH", 0x00081030: "LO", 0x0008103E: "LO", 0x00081040: "LO", 0x00081090: "LO",
    0x00100010: "PN", 0x00100020: "LO", 0x00100030: "DA", 0x00100040: "CS",
    0x00180015: "CS", 0x00181000: "LO", 0x00181020: "LO",
    0x0020000D: "UI", 0x0020000E: "UI", 0x00200010: "SH", 0x00200011: "IS", 0x00200013: "IS",
    0x00201206: "IS", 0x00201208: "IS", 0x00201209: "IS",
    0x00280002: "US", 0x00280004: "CS", 0x00280010: "US", 0x00280011: "US", 0x00280100: "US", 0x00280101: "US",
    0x00321060: "LO", 0x00380010: "LO",
    0x00400001: "AE", 0x00400002: "DA", 0x00400003: "TM", 0x00400006: "PN", 0x00400007: "LO", 0x00400009: "SH", 0x00400010: "SH",
    0x00400020: "CS", 0x00400100: "SQ", 0x00400241: "AE", 0x00400244: "DA", 0x00400245: "TM", 0x00400252: "CS", 0x00401001: "SH",
    0x7FE00010: "OB",
}
NAMES = {"Modality": 0x00080060, "ModalitiesInStudy": 0x00080061, "StudyDate": 0x00080020, "StudyTime": 0x00080030,
         "SeriesDate": 0x00080021, "SeriesTime": 0x00080031, "AccessionNumber": 0x00080050, "QueryRetrieveLevel": 0x00080052,
         "SOPClassUID": 0x00080016, "SOPInstanceUID": 0x00080018, "StationName": 0x00081010, "InstitutionName": 0x00080080,
         "Manufacturer": 0x00080070, "StudyDescription": 0x00081030, "SeriesDescription": 0x0008103E, "BodyPartExamined": 0x00180015,
         "StudyInstanceUID": 0x0020000D, "SeriesInstanceUID": 0x0020000E, "StudyID": 0x00200010, "SeriesNumber": 0x00200011,
         "NumberOfStudyRelatedSeries": 0x00201206, "NumberOfStudyRelatedInstances": 0x00201208, "NumberOfSeriesRelatedInstances": 0x00201209,
         "ScheduledProcedureStepSequence": 0x00400100, "ScheduledStationAETitle": 0x00400001, "ScheduledProcedureStepStartDate": 0x00400002,
         "ScheduledProcedureStepStartTime": 0x00400003, "ScheduledPerformingPhysicianName": 0x00400006, "ScheduledProcedureStepDescription": 0x00400007,
         "ScheduledStationName": 0x00400010, "ScheduledProcedureStepID": 0x00400009, "ScheduledProcedureStepStatus": 0x00400020,
         "RequestedProcedureID": 0x00401001, "PerformedStationAETitle": 0x00400241, "PerformedProcedureStepStatus": 0x00400252,
         "PatientName": 0x00100010, "PatientID": 0x00100020, "PatientBirthDate": 0x00100030, "PatientSex": 0x00100040,
         "ReferringPhysicianName": 0x00080090}
TAG_NAMES = {v: k for k, v in NAMES.items()}
# never published (spec 14a): elements that identify a patient or a person
PERSONAL = {0x00100010, 0x00100020, 0x00100030, 0x00100040, 0x00080090, 0x00400006, 0x00321060, 0x00080050, 0x00401001}
INT_VR = {"US": "H", "UL": "I", "SS": "h", "SL": "i", "FL": "f", "FD": "d"}


class DicomError(Exception):
    pass


def vr_of(tag: int) -> str:
    if tag & 0xFFFF == 0x0000:
        return "UL"                                       # group length
    return DICT.get(tag, "UN")


def _pad(b: bytes, vr: str) -> bytes:
    return b + (b"\x00" if vr in ("UI", "OB", "UN") else b" ") if len(b) % 2 else b


def encode_value(vr: str, value, explicit: bool) -> bytes:
    if vr == "SQ":
        out = b""
        for item in value:
            body = encode(item, explicit)
            out += struct.pack("<HHI", 0xFFFE, 0xE000, len(body)) + body
        return out
    if vr in INT_VR:
        vals = value if isinstance(value, (list, tuple)) else [value]
        return b"".join(struct.pack("<" + INT_VR[vr], v) for v in vals)
    if vr == "AT":
        return struct.pack("<HH", value >> 16, value & 0xFFFF)
    if isinstance(value, bytes):
        return _pad(value, vr)
    if value is None:
        return b""
    return _pad(str(value).encode("utf-8" if vr in ("PN", "LO", "SH", "LT", "ST", "UT", "UC") else "ascii"), vr)


def encode(elements: dict, explicit: bool = True) -> bytes:
    """{tag: value} or {tag: (vr, value)} in tag order -> bytes (Little Endian)."""
    out = b""
    for tag in sorted(elements):
        v = elements[tag]
        vr, val = v if isinstance(v, tuple) and len(v) == 2 and isinstance(v[0], str) and len(v[0]) == 2 and v[0].isupper() else (vr_of(tag), v)
        body = encode_value(vr, val, explicit)
        g, e = tag >> 16, tag & 0xFFFF
        if not explicit:
            out += struct.pack("<HHI", g, e, len(body)) + body
        elif vr in LONG_VR:
            out += struct.pack("<HH2sHI", g, e, vr.encode(), 0, len(body)) + body
        else:
            out += struct.pack("<HH2sH", g, e, vr.encode(), len(body)) + body
    return out


def command(elements: dict) -> bytes:
    """A DIMSE command set: Implicit VR Little Endian with its group length first."""
    body = encode({t: v for t, v in elements.items() if t != 0x00000000}, explicit=False)
    return struct.pack("<HHI", 0, 0, 4) + struct.pack("<I", len(body)) + body


def _value(vr: str, raw: bytes, little: bool = True):
    if vr in INT_VR:
        n = struct.calcsize(INT_VR[vr])
        vals = [struct.unpack(("<" if little else ">") + INT_VR[vr], raw[k:k + n])[0] for k in range(0, len(raw) - n + 1, n)]
        return vals[0] if len(vals) == 1 else vals
    if vr == "AT" and len(raw) >= 4:
        g, e = struct.unpack("<HH" if little else ">HH", raw[:4])
        return (g << 16) | e
    if vr in ("OB", "OW", "UN", "OF", "OD", "OL", "OV", "SV", "UV"):
        return raw
    return raw.decode("utf-8", "replace").rstrip("\x00 ").strip()


def decode(data: bytes, explicit: bool = True, little: bool = True, stop_at: int = PIXEL_DATA) -> dict:
    """bytes -> {tag: value}; sequences -> list of dicts. Stops before stop_at (pixel data)."""
    ds, _ = _decode(memoryview(data), 0, len(data), explicit, little, stop_at)
    return ds


def _decode(m: memoryview, pos: int, end: int, explicit: bool, little: bool, stop_at: int) -> tuple[dict, int]:
    ds: dict = {}
    e16, e32 = ("<H", "<I") if little else (">H", ">I")
    while pos + 8 <= end:
        g, el = struct.unpack_from(e16, m, pos)[0], struct.unpack_from(e16, m, pos + 2)[0]
        tag = (g << 16) | el
        if tag == ITEM_END:
            return ds, pos + 8
        if tag >= stop_at and stop_at:
            return ds, end
        if tag in (ITEM, SEQ_END):
            raise DicomError("item tag outside a sequence")
        if g == 0x0002:                                      # file meta information is always explicit little endian
            ex, le = True, True
        else:
            ex, le = explicit, little
        if ex:
            vr = bytes(m[pos + 4:pos + 6]).decode("ascii", "replace")
            if vr in LONG_VR:
                length = struct.unpack_from("<I" if le else ">I", m, pos + 8)[0]
                pos += 12
            else:
                length = struct.unpack_from("<H" if le else ">H", m, pos + 6)[0]
                pos += 8
        else:
            vr = vr_of(tag)
            length = struct.unpack_from(e32, m, pos + 4)[0]
            pos += 8
        if vr == "SQ" or (length == 0xFFFFFFFF and vr in ("UN", "OB", "OW")):
            items, pos = _sequence(m, pos, end, length, ex, le, stop_at)
            ds[tag] = items
            continue
        if length == 0xFFFFFFFF:
            raise DicomError(f"undefined length for ({g:04X},{el:04X})")
        if pos + length > end:
            raise DicomError("element runs past the end of the data")
        ds[tag] = _value(vr, bytes(m[pos:pos + length]), le)
        pos += length
    return ds, pos


def _sequence(m: memoryview, pos: int, end: int, length: int, ex: bool, le: bool, stop_at: int) -> tuple[list, int]:
    items = []
    stop = end if length == 0xFFFFFFFF else pos + length
    e32 = "<I" if le else ">I"
    while pos + 8 <= stop:
        g, el = struct.unpack_from("<HH" if le else ">HH", m, pos)
        tag = (g << 16) | el
        ilen = struct.unpack_from(e32, m, pos + 4)[0]
        pos += 8
        if tag == SEQ_END:
            return items, pos
        if tag != ITEM:
            raise DicomError("bad sequence item")
        if ilen == 0xFFFFFFFF:
            item, pos = _decode(m, pos, stop, ex, le, 0)
        else:
            item, _ = _decode(m, pos, pos + ilen, ex, le, 0)
            pos += ilen
        items.append(item)
    return items, pos


def decode_ts(data: bytes, ts: str, stop_at: int = PIXEL_DATA) -> dict:
    if ts == IMPLICIT_LE:
        return decode(data, False, True, stop_at)
    if ts == EXPLICIT_BE:
        return decode(data, True, False, stop_at)
    if ts == DEFLATED_LE:
        try:
            data = zlib.decompressobj(-15).decompress(data, 64 * 1024 * 1024)
        except zlib.error as e:
            raise DicomError(f"bad deflated data set: {e}") from None
    return decode(data, True, True, stop_at)


def scrub(ds: dict) -> dict:
    """The data set without anything that identifies a person (spec 14a)."""
    out = {}
    for t, v in ds.items():
        if t in PERSONAL:
            continue
        out[t] = [scrub(i) for i in v] if isinstance(v, list) and v and isinstance(v[0], dict) else v
    return out
