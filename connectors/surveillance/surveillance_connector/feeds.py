"""Receiver output formats: Beast binary (TCP 30005), AVR raw hex (TCP 30002) and SBS-1 BaseStation (TCP 30003), as
published by dump1090, readsb, dump1090-fa, Radarcape, Mode-S Beast and most ADS-B receivers.
"""
from __future__ import annotations

from datetime import datetime, timezone

ESC = 0x1A
BEAST_LEN = {0x31: 2, 0x32: 7, 0x33: 14}         # '1' Mode A/C, '2' Mode S short, '3' Mode S long


class BeastParser:
    """Incremental Beast binary framing: 0x1a <type> <6-byte 12 MHz timestamp> <signal> <message>, 0x1a doubled inside."""

    def __init__(self):
        self.buf = bytearray()
        self.bad = 0

    def feed(self, data: bytes) -> list[tuple[int, int, bytes]]:
        """-> [(type, signal level 0-255, message bytes)] of the complete frames received so far."""
        self.buf += data
        out, i, b = [], 0, self.buf
        while True:
            start = b.find(ESC, i)
            if start < 0 or start + 2 > len(b):
                i = start if start >= 0 else len(b)
                break
            typ = b[start + 1]
            if typ == ESC:                                 # an escaped 0x1a outside a frame: resynchronise
                i = start + 2
                continue
            if typ not in BEAST_LEN and typ != 0x34:
                self.bad += 1
                i = start + 1
                continue
            need = 7 + (BEAST_LEN.get(typ, 14))
            frame, j = bytearray(), start + 2
            while len(frame) < need and j < len(b):
                c = b[j]
                if c == ESC:
                    if j + 1 >= len(b):
                        break
                    if b[j + 1] != ESC:                    # a new frame began: this one was cut
                        self.bad += 1
                        frame = None
                        break
                    j += 1
                frame.append(c)
                j += 1
            if frame is None:
                i = j
                continue
            if len(frame) < need:
                i = start                                  # wait for more bytes
                break
            if typ != 0x34:
                out.append((typ, frame[6], bytes(frame[7:])))
            i = j
        del self.buf[:i]
        if len(self.buf) > 1 << 16:
            self.buf.clear()
        return out


def avr(line: str) -> bytes | None:
    """'*8D4840D6202CC371C32CE0576098;' or '@<12 hex MLAT>8D…;' -> message bytes."""
    s = line.strip()
    if not s or s[0] not in "*@:" or not s.endswith(";"):
        return None
    h = s[1:-1]
    if s[0] in "@:" and len(h) in (12 + 14, 12 + 28):
        h = h[12:]
    if len(h) not in (14, 28):
        return None
    try:
        return bytes.fromhex(h)
    except ValueError:
        return None


def sbs(line: str) -> dict | None:
    """One BaseStation 'MSG,…' line -> the fields it carries (ft, kt, deg, ft/min), or None."""
    f = line.strip().split(",")
    if len(f) < 22 or f[0] != "MSG" or len(f[4]) != 6:
        return None
    out: dict = {"icao": f[4].upper(), "msg_type": f[1]}

    def num(s):
        try:
            return float(s)
        except ValueError:
            return None
    if f[10].strip():
        out["callsign"] = f[10].strip()
    for k, idx in (("altitude", 11), ("ground_speed", 12), ("track", 13), ("lat", 14), ("lon", 15), ("vertical_rate", 16)):
        v = num(f[idx])
        if v is not None:
            out[k] = int(v) if k in ("altitude", "vertical_rate") else v
    if f[17].strip():
        out["squawk"] = f[17].strip().zfill(4)
    if f[19].strip() in ("-1", "1"):
        out["emergency"] = "squawk emergency"
    if f[21].strip() in ("-1", "1", "0"):
        out["on_ground"] = f[21].strip() in ("-1", "1")
    try:
        out["ts"] = datetime.strptime(f"{f[6]} {f[7]}", "%Y/%m/%d %H:%M:%S.%f").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        pass
    return out
