"""IEC 60870-5-104 command ASDUs (IEC 60870-5-101 7.3.2): single command 45, double command 46, set-point normalised
48, scaled 49 and short floating point 50, with the select/execute bit; and their parsing (station side and the
station's answers)."""
from __future__ import annotations

import struct

from iec104_connector import asdu as A

C_SC_NA_1, C_DC_NA_1, C_SE_NA_1, C_SE_NB_1, C_SE_NC_1 = 45, 46, 48, 49, 50
NAMES = {45: "C_SC_NA_1", 46: "C_DC_NA_1", 48: "C_SE_NA_1", 49: "C_SE_NB_1", 50: "C_SE_NC_1"}
IDS = {v: k for k, v in NAMES.items()}
SIZE = {45: 1, 46: 1, 48: 3, 49: 3, 50: 5}
FOR_FAMILY = {"SP": 45, "DP": 46, "NA": 48, "NB": 49, "NC": 50}     # the command that sets a monitored family


def build(tid: int, ca: int, ioa: int, value, select: bool, qu: int = 0, oa: int = 0, cot: int = A.ACT) -> bytes:
    se = 0x80 if select else 0
    if tid == C_SC_NA_1:
        el = bytes([(1 if value else 0) | (qu & 0x1F) << 2 | se])
    elif tid == C_DC_NA_1:
        el = bytes([(2 if value else 1) | (qu & 0x1F) << 2 | se])
    elif tid == C_SE_NA_1:
        if not -1.0 <= float(value) <= 32767 / 32768:
            raise ValueError("a normalised set-point is between -1 and +1")
        el = struct.pack("<hB", round(float(value) * 32768), se)
    elif tid == C_SE_NB_1:
        if not -32768 <= int(value) <= 32767:
            raise ValueError("a scaled set-point is a 16-bit integer")
        el = struct.pack("<hB", int(value), se)
    elif tid == C_SE_NC_1:
        el = struct.pack("<fB", float(value), se)
    else:
        raise ValueError(f"type {tid} is not a command this connector sends")
    return A.header(tid, 1, cot, ca, oa) + A.ioa_bytes(ioa) + el


def parse(raw: bytes) -> dict:
    """{type, cot, negative, ca, ioa, value, select, qu}"""
    tid, cot = raw[0], raw[2]
    ca, ioa = raw[4] | raw[5] << 8, raw[6] | raw[7] << 8 | raw[8] << 16
    el = raw[9:9 + SIZE[tid]]
    if tid == C_SC_NA_1:
        v, q = bool(el[0] & 1), el[0]
    elif tid == C_DC_NA_1:
        v, q = (el[0] & 3) == 2, el[0]
    elif tid == C_SE_NA_1:
        v, q = struct.unpack("<h", el[:2])[0] / 32768, el[2]
    elif tid == C_SE_NB_1:
        v, q = struct.unpack("<h", el[:2])[0], el[2]
    else:
        v, q = struct.unpack("<f", el[:4])[0], el[4]
    return {"type": tid, "cot": cot & 0x3F, "negative": bool(cot & 0x40), "ca": ca, "ioa": ioa, "value": v,
            "select": bool(q & 0x80), "qu": (q >> 2) & 0x1F if tid in (45, 46) else None}
