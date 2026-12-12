"""Bluetooth LE advertisement decoders, Opcare's own code: advertising data structures (Core Specification Supplement
part A), BTHome v2 (plain and AES-CCM encrypted), Ruuvi data format 5 (RAWv2), Apple iBeacon and Eddystone (UID,
URL, TLM). `cryptography` provides AES-CCM; no BLE library.
"""
from __future__ import annotations

import struct

from cryptography.hazmat.primitives.ciphers.aead import AESCCM


class DecodeError(Exception):
    pass


BTHOME_UUID, EDDYSTONE_UUID, RUUVI_ID, APPLE_ID = 0xFCD2, 0xFEAA, 0x0499, 0x004C


def parse_ad(data: bytes) -> dict:
    """AD structures -> {'flags', 'name', 'tx_power', 'service_data': {uuid16: bytes}, 'manufacturer': {company: bytes}}."""
    out: dict = {"service_data": {}, "manufacturer": {}}
    i = 0
    while i < len(data):
        n = data[i]
        if n == 0:
            break
        if i + 1 + n > len(data):
            raise DecodeError("advertising data ends inside a structure")
        t, v = data[i + 1], data[i + 2:i + 1 + n]
        if t == 0x01 and v:
            out["flags"] = v[0]
        elif t in (0x08, 0x09):
            out["name"] = v.decode("utf-8", "replace")
        elif t == 0x0A and v:
            out["tx_power"] = struct.unpack("b", v[:1])[0]
        elif t == 0x16 and len(v) >= 2:
            out["service_data"][int.from_bytes(v[:2], "little")] = v[2:]
        elif t == 0xFF and len(v) >= 2:
            out["manufacturer"][int.from_bytes(v[:2], "little")] = v[2:]
        i += 1 + n
    return out


# --------------------------------------------------------------------------------------------------- BTHome v2
# object id -> (name, length in bytes, signed, factor); length 0 = text / raw with a length byte
BTHOME = {
    0x00: ("packet_id", 1, False, 1), 0x01: ("battery", 1, False, 1), 0x02: ("temperature", 2, True, 0.01), 0x03: ("humidity", 2, False, 0.01),
    0x04: ("pressure", 3, False, 0.01), 0x05: ("illuminance", 3, False, 0.01), 0x06: ("mass_kg", 2, False, 0.01), 0x07: ("mass_lb", 2, False, 0.01),
    0x08: ("dew_point", 2, True, 0.01), 0x09: ("count", 1, False, 1), 0x0A: ("energy", 3, False, 0.001), 0x0B: ("power", 3, False, 0.01),
    0x0C: ("voltage", 2, False, 0.001), 0x0D: ("pm2_5", 2, False, 1), 0x0E: ("pm10", 2, False, 1), 0x0F: ("generic_boolean", 1, False, 1),
    0x10: ("power_on", 1, False, 1), 0x11: ("opening", 1, False, 1), 0x12: ("co2", 2, False, 1), 0x13: ("tvoc", 2, False, 1),
    0x14: ("moisture", 2, False, 0.01), 0x15: ("battery_low", 1, False, 1), 0x16: ("battery_charging", 1, False, 1),
    0x17: ("carbon_monoxide", 1, False, 1), 0x18: ("cold", 1, False, 1), 0x19: ("connectivity", 1, False, 1), 0x1A: ("door", 1, False, 1),
    0x1B: ("garage_door", 1, False, 1), 0x1C: ("gas", 1, False, 1), 0x1D: ("heat", 1, False, 1), 0x1E: ("light", 1, False, 1),
    0x1F: ("lock", 1, False, 1), 0x20: ("moisture_detected", 1, False, 1), 0x21: ("motion", 1, False, 1), 0x22: ("moving", 1, False, 1),
    0x23: ("occupancy", 1, False, 1), 0x24: ("plug", 1, False, 1), 0x25: ("presence", 1, False, 1), 0x26: ("problem", 1, False, 1),
    0x27: ("running", 1, False, 1), 0x28: ("safety", 1, False, 1), 0x29: ("smoke", 1, False, 1), 0x2A: ("sound", 1, False, 1),
    0x2B: ("tamper", 1, False, 1), 0x2C: ("vibration", 1, False, 1), 0x2D: ("window", 1, False, 1), 0x2E: ("humidity", 1, False, 1),
    0x2F: ("moisture", 1, False, 1), 0x3A: ("button", 1, False, 1), 0x3C: ("dimmer", 2, False, 1), 0x3D: ("count", 2, False, 1),
    0x3E: ("count", 4, False, 1), 0x3F: ("rotation", 2, True, 0.1), 0x40: ("distance_mm", 2, False, 1), 0x41: ("distance_m", 2, False, 0.1),
    0x42: ("duration", 3, False, 0.001), 0x43: ("current", 2, False, 0.001), 0x44: ("speed", 2, False, 0.01), 0x45: ("temperature", 2, True, 0.1),
    0x46: ("uv_index", 1, False, 0.1), 0x47: ("volume_l", 2, False, 0.1), 0x48: ("volume_ml", 2, False, 1), 0x49: ("volume_flow_rate", 2, False, 0.001),
    0x4A: ("voltage", 2, False, 0.1), 0x4B: ("gas", 3, False, 0.001), 0x4C: ("gas", 4, False, 0.001), 0x4D: ("energy", 4, False, 0.001),
    0x4E: ("volume_l", 4, False, 0.001), 0x4F: ("water", 4, False, 0.001), 0x50: ("timestamp", 4, False, 1), 0x51: ("acceleration", 2, False, 0.001),
    0x52: ("gyroscope", 2, False, 0.001), 0x53: ("text", 0, False, 1), 0x54: ("raw", 0, False, 1), 0x55: ("volume_storage", 4, False, 0.001),
    0x56: ("conductivity", 2, False, 1), 0x57: ("temperature", 1, True, 1), 0x58: ("temperature", 1, True, 0.35), 0x59: ("count", 1, True, 1),
    0x5A: ("count", 2, True, 1), 0x5B: ("count", 4, True, 1), 0x5C: ("power", 4, True, 0.01), 0x5D: ("current", 2, True, 0.001),
    0x5E: ("direction", 2, False, 0.01), 0x5F: ("precipitation", 2, False, 0.1), 0x60: ("channel", 1, False, 1),
    0xF0: ("device_type_id", 2, False, 1), 0xF1: ("firmware_version", 4, False, 1), 0xF2: ("firmware_version", 3, False, 1),
}
BINARY = {k for k, (_, n, _, f) in BTHOME.items() if 0x0F <= k <= 0x2D and k not in (0x12, 0x13, 0x14)}
BUTTON = {0: "none", 1: "press", 2: "double_press", 3: "triple_press", 4: "long_press", 5: "long_double_press", 6: "long_triple_press",
          0x80: "hold_press"}


def bthome(service_data: bytes, mac: str | None = None, key: bytes | None = None) -> dict:
    """BTHome v2 service data (after the 0xFCD2 UUID) -> {name: value}; '_encrypted', '_trigger' describe the frame."""
    if not service_data:
        raise DecodeError("empty BTHome data")
    info = service_data[0]
    if (info >> 5) != 2:
        raise DecodeError(f"BTHome version {(info >> 5)} (only v2)")
    body = service_data[1:]
    out: dict = {"_encrypted": bool(info & 1), "_trigger": bool(info & 4)}
    if info & 1:
        if key is None:
            raise DecodeError("encrypted BTHome advertisement: the device needs bindkey_ref")
        if mac is None or len(body) < 9:
            raise DecodeError("encrypted BTHome advertisement too short")
        counter, mic, ct = body[-8:-4], body[-4:], body[:-8]
        nonce = bytes.fromhex(mac.replace(":", "")) + struct.pack("<H", BTHOME_UUID) + bytes([info]) + counter
        try:
            body = AESCCM(key, tag_length=4).decrypt(nonce, ct + mic, None)
        except Exception as e:                                 # noqa: BLE001 - InvalidTag
            raise DecodeError("BTHome decryption failed (wrong bindkey?)") from e
        out["_counter"] = int.from_bytes(counter, "little")
    i = 0
    while i < len(body):
        oid = body[i]
        if oid not in BTHOME:
            raise DecodeError(f"unknown BTHome object 0x{oid:02x}")
        name, n, signed, factor = BTHOME[oid]
        i += 1
        if n == 0:
            ln = body[i]
            raw = body[i + 1:i + 1 + ln]
            i += 1 + ln
            v = raw.decode("utf-8", "replace") if oid == 0x53 else raw.hex()
        else:
            if i + n > len(body):
                raise DecodeError("BTHome data ends inside an object")
            v = int.from_bytes(body[i:i + n], "little", signed=signed)
            i += n
            if oid in BINARY:
                v = bool(v)
            elif oid == 0x3A:
                v = BUTTON.get(v, str(v))
            elif oid == 0x3C:
                v = {"event": {0: "none", 1: "rotate_left", 2: "rotate_right"}.get(v & 0xFF, str(v & 0xFF)), "steps": v >> 8}
            elif factor != 1:
                v = round(v * factor, 6)
        key_ = name
        k = 2
        while key_ in out:
            key_ = f"{name}_{k}"
            k += 1
        out[key_] = v
    return out


# --------------------------------------------------------------------------------------------------- Ruuvi
def ruuvi_v5(m: bytes) -> dict:
    """Ruuvi data format 5 (manufacturer data after the 0x0499 company id)."""
    if len(m) < 24 or m[0] != 5:
        raise DecodeError("not Ruuvi data format 5")
    t, h, p, ax, ay, az, power, move, seq = struct.unpack(">hHHhhhHBH", m[1:18])
    out: dict = {"data_format": 5, "mac": ":".join(f"{b:02x}" for b in m[18:24])}
    out["temperature"] = None if t == -32768 else round(t * 0.005, 3)
    out["humidity"] = None if h == 0xFFFF else round(h * 0.0025, 4)
    out["pressure"] = None if p == 0xFFFF else round((p + 50000) / 100, 2)               # hPa
    for k, v in (("acceleration_x", ax), ("acceleration_y", ay), ("acceleration_z", az)):
        out[k] = None if v == -32768 else round(v / 1000, 3)                            # g
    out["battery_voltage"] = None if (power >> 5) == 0x7FF else round(((power >> 5) + 1600) / 1000, 3)
    out["tx_power"] = None if (power & 0x1F) == 0x1F else (power & 0x1F) * 2 - 40
    out["movement_counter"] = None if move == 0xFF else move
    out["measurement_sequence"] = None if seq == 0xFFFF else seq
    return {k: v for k, v in out.items() if v is not None}


# --------------------------------------------------------------------------------------------------- beacons
def ibeacon(m: bytes) -> dict:
    """Apple manufacturer data -> iBeacon {uuid, major, minor, tx_power} (tx power = RSSI at 1 m)."""
    if len(m) < 23 or m[0] != 0x02 or m[1] != 0x15:
        raise DecodeError("not an iBeacon")
    u = m[2:18].hex()
    major, minor, tx = struct.unpack(">HHb", m[18:23])
    return {"uuid": f"{u[:8]}-{u[8:12]}-{u[12:16]}-{u[16:20]}-{u[20:]}", "major": major, "minor": minor, "tx_power": tx}


URL_SCHEMES = ["http://www.", "https://www.", "http://", "https://"]
URL_CODES = [".com/", ".org/", ".edu/", ".net/", ".info/", ".biz/", ".gov/", ".com", ".org", ".edu", ".net", ".info", ".biz", ".gov"]


def eddystone(s: bytes) -> dict:
    """Eddystone service data (after the 0xFEAA UUID): UID, URL or unencrypted TLM."""
    if not s:
        raise DecodeError("empty Eddystone frame")
    ft = s[0]
    if ft == 0x00 and len(s) >= 18:
        return {"frame": "uid", "tx_power": struct.unpack("b", s[1:2])[0] - 41, "namespace": s[2:12].hex(), "instance": s[12:18].hex()}
    if ft == 0x10 and len(s) >= 3:
        url = URL_SCHEMES[s[2]] if s[2] < len(URL_SCHEMES) else ""
        url += "".join(URL_CODES[b] if b < len(URL_CODES) else chr(b) for b in s[3:])
        return {"frame": "url", "tx_power": struct.unpack("b", s[1:2])[0] - 41, "url": url}
    if ft == 0x20 and len(s) >= 14 and s[1] == 0:
        vbatt, temp, adv, sec = struct.unpack(">HhII", s[2:14])
        out = {"frame": "tlm", "adv_count": adv, "uptime_s": round(sec / 10, 1)}
        if vbatt:
            out["battery_voltage"] = vbatt / 1000
        if temp != -32768:
            out["temperature"] = round(temp / 256, 3)
        return out
    raise DecodeError(f"Eddystone frame type 0x{ft:02x} not read")


def decode(ad: dict, mac: str | None, key: bytes | None = None, want: str = "auto") -> tuple[str | None, dict]:
    """(format, fields) from parsed advertising data: the first known format (or the one asked for)."""
    sd, mf = ad["service_data"], ad["manufacturer"]
    if want in ("auto", "bthome") and BTHOME_UUID in sd:
        return "bthome", bthome(sd[BTHOME_UUID], mac, key)
    if want in ("auto", "ruuvi") and RUUVI_ID in mf and mf[RUUVI_ID][:1] == b"\x05":
        return "ruuvi", ruuvi_v5(mf[RUUVI_ID])
    if want in ("auto", "ibeacon") and APPLE_ID in mf and mf[APPLE_ID][:2] == b"\x02\x15":
        return "ibeacon", ibeacon(mf[APPLE_ID])
    if want in ("auto", "eddystone") and EDDYSTONE_UUID in sd:
        return "eddystone", eddystone(sd[EDDYSTONE_UUID])
    if want != "auto":
        raise DecodeError(f"no {want} data in the advertisement")
    return None, {}


def build_ad(*, name: str | None = None, service_data: dict | None = None, manufacturer: dict | None = None, flags: int | None = 0x06) -> bytes:
    """Advertising data from parts (simulators and tests)."""
    out = b""
    if flags is not None:
        out += bytes([2, 0x01, flags])
    for uuid, d in (service_data or {}).items():
        out += bytes([len(d) + 3, 0x16]) + struct.pack("<H", uuid) + d
    for cid, d in (manufacturer or {}).items():
        out += bytes([len(d) + 3, 0xFF]) + struct.pack("<H", cid) + d
    if name:
        n = name.encode()
        out += bytes([len(n) + 1, 0x09]) + n
    return out
