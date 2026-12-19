"""DNP3 control objects (IEEE 1815-2012 11.9.4 and 11.9.6): CROB g12v1 and analog output block g41v1 / v2 / v3, with
qualifier 0x28 (2-octet count, 2-octet index prefix), and the status codes outstations answer with."""
from __future__ import annotations

import struct

from dnp3_connector import app as A

FC_SELECT, FC_OPERATE, FC_DIRECT_OPERATE = 3, 4, 5
# CROB operation types and trip/close codes (11.9.4.2)
PULSE_ON, LATCH_ON, LATCH_OFF = 1, 3, 4
CLOSE, TRIP = 0x40, 0x80
STATUS = {0: "SUCCESS", 1: "TIMEOUT", 2: "NO_SELECT", 3: "FORMAT_ERROR", 4: "NOT_SUPPORTED", 5: "ALREADY_ACTIVE",
          6: "HARDWARE_ERROR", 7: "LOCAL", 8: "TOO_MANY_OPS", 9: "NOT_AUTHORIZED", 10: "AUTOMATION_INHIBIT",
          11: "PROCESSING_LIMITED", 12: "OUT_OF_RANGE", 126: "NON_PARTICIPATING", 127: "UNDEFINED"}
AO = {1: ("<iB", 5), 2: ("<hB", 3), 3: ("<fB", 5)}


def crob(code: int, on_ms: int = 0, off_ms: int = 0, count: int = 1) -> bytes:
    return struct.pack("<BBIIB", code, count, on_ms, off_ms, 0)


def request(fc: int, seq: int, group: int, variation: int, index: int, obj: bytes) -> bytes:
    return bytes([A.AC_FIR | A.AC_FIN | (seq & 0x0F), fc, group, variation, 0x28]) + struct.pack("<HH", 1, index) + obj


def analog(variation: int, value) -> bytes:
    fmt, _ = AO[variation]
    v = float(value) if variation == 3 else int(round(float(value)))
    if variation == 2 and not -32768 <= v <= 32767 or variation == 1 and not -2**31 <= v < 2**31:
        raise ValueError(f"{value} does not fit g41v{variation}")
    return struct.pack(fmt, v, 0)


def echo_status(fragment: bytes) -> tuple[int, int, int, int]:
    """(iin, group, index, status) of a response echoing one control object (status = last octet of the object)."""
    if len(fragment) < 4 + 3 + 4:
        raise ValueError("response without the echoed object")
    iin = fragment[2] | fragment[3] << 8
    g, v, qual = fragment[4], fragment[5], fragment[6]
    if qual != 0x28:
        raise ValueError(f"echo with qualifier {qual:#x}")
    index = struct.unpack("<H", fragment[9:11])[0]
    size = 11 if g == 12 else AO[v][1]
    obj = fragment[11:11 + size]
    if len(obj) < size:
        raise ValueError("truncated echo")
    return iin, g, index, obj[-1]
