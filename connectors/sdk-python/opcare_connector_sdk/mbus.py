"""M-Bus application layer (EN 13757-3) and wireless M-Bus frames (EN 13757-4, OMS 4), Opcare code: the variable
data structure (DIF / DIFE / VIF / VIFE records, BCD, integers, reals, dates, variable length), units scaled to
kWh, kW, m³, °C and friends, the fixed headers, wM-Bus link frames (format A / B, CRC), the extended link layer and
authentication-and-fragmentation layer, and AES-128 decryption in security modes 5 (CBC with IV) and 7 (CBC with
derived keys).

Used by the mbus (wired) and wmbus (wireless) connectors and their simulators.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field

MEDIUM = {0x00: "other", 0x01: "oil", 0x02: "electricity", 0x03: "gas", 0x04: "heat (outlet)", 0x05: "steam", 0x06: "warm water",
          0x07: "water", 0x08: "heat cost allocator", 0x09: "compressed air", 0x0A: "cooling (outlet)", 0x0B: "cooling (inlet)",
          0x0C: "heat (inlet)", 0x0D: "heat / cooling", 0x0E: "bus / system", 0x0F: "unknown", 0x15: "hot water", 0x16: "cold water",
          0x17: "dual water", 0x18: "pressure", 0x19: "A/D converter", 0x1A: "smoke detector", 0x1B: "room sensor",
          0x1C: "gas detector", 0x20: "breaker", 0x21: "valve", 0x25: "customer unit", 0x28: "waste water", 0x29: "garbage",
          0x31: "communication controller", 0x36: "radio converter (system)", 0x37: "radio converter (meter)"}
FUNCTION = {0: "instantaneous", 1: "maximum", 2: "minimum", 3: "error"}
_LEN = {0: 0, 1: 1, 2: 2, 3: 3, 4: 4, 5: 4, 6: 6, 7: 8, 8: 0, 9: 1, 10: 2, 11: 3, 12: 4, 14: 6}
_TIME_UNITS = {0: ("s", 1), 1: ("s", 60), 2: ("s", 3600), 3: ("s", 86400)}


class MbusError(ValueError):
    pass


@dataclass
class Record:
    index: int
    quantity: str               # energy, volume, power, flow_temperature, ...
    unit: str
    value: object               # number already scaled to the unit, text, or ISO date
    function: str = "instantaneous"
    storage: int = 0
    tariff: int = 0
    subunit: int = 0
    raw: bytes = b""
    vife: list[int] = field(default_factory=list)

    @property
    def key(self) -> str:
        """A stable name for the record: quantity, plus storage / tariff / subunit / function when not the default."""
        k = self.quantity
        for name, v, d in (("storage", self.storage, 0), ("tariff", self.tariff, 0), ("subunit", self.subunit, 0)):
            if v != d:
                k += f"/{name}{v}"
        if self.function != "instantaneous":
            k += f"/{self.function}"
        return k


@dataclass
class Telegram:
    id: str = ""                # 8-digit meter number
    manufacturer: str = ""
    version: int = 0
    medium: str = ""
    medium_code: int = 0
    access_no: int = 0
    status: int = 0
    records: list[Record] = field(default_factory=list)
    more: bool = False          # wired: more records follow in the next telegram
    encrypted: bool = False
    security_mode: int = 0
    manufacturer_data: bytes = b""


def manufacturer_text(code: int) -> str:
    return "".join(chr(((code >> s) & 0x1F) + 64) for s in (10, 5, 0))


def manufacturer_code(text: str) -> int:
    t = text.upper()
    return ((ord(t[0]) - 64) << 10) | ((ord(t[1]) - 64) << 5) | (ord(t[2]) - 64)


def bcd_id(b: bytes) -> str:
    """4 bytes BCD, least significant first -> '12345678'."""
    return "".join(f"{x:02X}" for x in reversed(b))


def id_bcd(text: str) -> bytes:
    return bytes(reversed(bytes.fromhex(text.zfill(8))))


def _bcd(b: bytes) -> int:
    digits = "".join(f"{x:02X}" for x in reversed(b))
    neg = digits[0] == "F"
    if neg:
        digits = digits[1:]
    if not digits.isdigit():
        raise MbusError(f"invalid BCD {b.hex()}")
    return -int(digits) if neg else int(digits)


def _date_g(b: bytes) -> str | None:
    day, month = b[0] & 0x1F, b[1] & 0x0F
    year = ((b[0] & 0xE0) >> 5) | ((b[1] & 0xF0) >> 1)
    if not day or not month or month > 12:
        return None
    return f"{2000 + year if year < 81 else 1900 + year:04d}-{month:02d}-{day:02d}"


def _date_f(b: bytes) -> str | None:
    if b[0] & 0x80:
        return None                                  # time invalid
    minute, hour, day, month = b[0] & 0x3F, b[1] & 0x1F, b[2] & 0x1F, b[3] & 0x0F
    year = ((b[2] & 0xE0) >> 5) | ((b[3] & 0xF0) >> 1)
    if not day or not month or month > 12:
        return None
    return f"{2000 + year if year < 81 else 1900 + year:04d}-{month:02d}-{day:02d}T{hour:02d}:{minute:02d}:00"


def _date_i(b: bytes) -> str | None:
    second, minute, hour = b[0] & 0x3F, b[1] & 0x3F, b[2] & 0x1F
    day, month = b[3] & 0x1F, b[4] & 0x0F
    year = ((b[3] & 0xE0) >> 5) | ((b[4] & 0xF0) >> 1)
    if not day or not month or month > 12:
        return None
    return f"{2000 + year if year < 81 else 1900 + year:04d}-{month:02d}-{day:02d}T{hour:02d}:{minute:02d}:{second:02d}"


def vif_meaning(vif: int, table: str = "") -> tuple[str, str, float]:
    """-> (quantity, unit, multiplier) for a VIF (without the extension bit). Energy in kWh, power in kW."""
    n = vif & 0x07
    if table == "FB":
        if vif <= 0x01:
            return "energy", "kWh", 10 ** (vif + 2)                                   # MWh 10^(n-1)
        if 0x08 <= vif <= 0x09:
            return "energy", "kWh", 10 ** (vif - 8 - 1) * 1e9 / 3.6e6                  # GJ 10^(n-1)
        if 0x10 <= vif <= 0x11:
            return "volume", "m³", 10 ** (vif - 0x10 + 2)
        if 0x18 <= vif <= 0x19:
            return "mass", "kg", 10 ** (vif - 0x18 + 5)
        if 0x28 <= vif <= 0x29:
            return "power", "kW", 10 ** (vif - 0x28 + 2)                               # MW 10^(n-1)
        if 0x30 <= vif <= 0x31:
            return "power", "kW", 10 ** (vif - 0x30 - 1) * 1e9 / 3.6e6
        if 0x58 <= vif <= 0x5B:
            return "flow_temperature_f", "°F", 10 ** ((vif & 3) - 3)
        if 0x5C <= vif <= 0x5F:
            return "return_temperature_f", "°F", 10 ** ((vif & 3) - 3)
        return f"fb_{vif:02x}", "", 1
    if table == "FD":
        if 0x40 <= vif <= 0x4F:
            return "voltage", "V", 10 ** ((vif & 0x0F) - 9)
        if 0x50 <= vif <= 0x5F:
            return "current", "A", 10 ** ((vif & 0x0F) - 12)
        named = {0x08: "access_number", 0x09: "medium", 0x0A: "manufacturer", 0x0B: "parameter_set", 0x0C: "model_version",
                 0x0D: "hardware_version", 0x0E: "firmware_version", 0x0F: "software_version", 0x10: "customer_location",
                 0x11: "customer", 0x17: "error_flags", 0x1A: "digital_output", 0x1B: "digital_input", 0x1C: "baud_rate",
                 0x3A: "dimensionless", 0x60: "reset_counter", 0x61: "cumulation_counter", 0x63: "day_of_week",
                 0x64: "week_number", 0x70: "battery_change_date", 0x74: "remaining_battery_days"}
        if vif in named:
            return named[vif], "d" if vif == 0x74 else "", 1
        if 0x6C <= vif <= 0x6F:
            u, m = _TIME_UNITS[vif & 3]
            return "battery_operating_time", u, m
        if 0x30 <= vif <= 0x33:
            u, m = _TIME_UNITS[vif & 3]
            return "time_since_readout", u, m
        return f"fd_{vif:02x}", "", 1
    if vif <= 0x07:
        return "energy", "kWh", 10 ** (n - 6)                                          # Wh 10^(n-3)
    if vif <= 0x0F:
        return "energy", "kWh", 10 ** n / 3.6e6                                        # J 10^n
    if vif <= 0x17:
        return "volume", "m³", 10 ** (n - 6)
    if vif <= 0x1F:
        return "mass", "kg", 10 ** (n - 3)
    if vif <= 0x23:
        u, m = _TIME_UNITS[vif & 3]
        return "on_time", u, m
    if vif <= 0x27:
        u, m = _TIME_UNITS[vif & 3]
        return "operating_time", u, m
    if vif <= 0x2F:
        return "power", "kW", 10 ** (n - 6)                                            # W 10^(n-3)
    if vif <= 0x37:
        return "power", "kW", 10 ** n / 3.6e6                                          # J/h 10^n
    if vif <= 0x3F:
        return "volume_flow", "m³/h", 10 ** (n - 6)
    if vif <= 0x47:
        return "volume_flow", "m³/h", 10 ** (n - 7) * 60
    if vif <= 0x4F:
        return "volume_flow", "m³/h", 10 ** (n - 9) * 3600
    if vif <= 0x57:
        return "mass_flow", "kg/h", 10 ** (n - 3)
    m = 10 ** ((vif & 3) - 3)
    if vif <= 0x5B:
        return "flow_temperature", "°C", m
    if vif <= 0x5F:
        return "return_temperature", "°C", m
    if vif <= 0x63:
        return "temperature_difference", "K", m
    if vif <= 0x67:
        return "external_temperature", "°C", m
    if vif <= 0x6B:
        return "pressure", "bar", m
    if vif == 0x6C:
        return "date", "", 1
    if vif == 0x6D:
        return "datetime", "", 1
    if vif == 0x6E:
        return "hca_units", "", 1
    if vif <= 0x73:
        u, mm = _TIME_UNITS[vif & 3]
        return "averaging_duration", u, mm
    if vif <= 0x77:
        u, mm = _TIME_UNITS[vif & 3]
        return "actuality_duration", u, mm
    return {0x78: ("fabrication_no", "", 1), 0x79: ("enhanced_id", "", 1), 0x7A: ("bus_address", "", 1)}.get(vif, (f"vif_{vif:02x}", "", 1))


def parse_records(b: bytes) -> tuple[list[Record], bool, bytes]:
    """The variable data records -> (records, more records follow, manufacturer specific data)."""
    out, i, more = [], 0, False
    while i < len(b):
        dif = b[i]
        i += 1
        if dif == 0x2F:                                       # idle filler
            continue
        if dif in (0x0F, 0x1F):
            return out, dif == 0x1F, b[i:]
        storage = (dif >> 6) & 1
        function = (dif >> 4) & 3
        coding = dif & 0x0F
        tariff = subunit = 0
        shift = 1
        tshift = sshift = 0
        ext = dif & 0x80
        while ext:
            if i >= len(b):
                raise MbusError("truncated DIFE")
            dife = b[i]
            i += 1
            storage |= (dife & 0x0F) << shift
            tariff |= ((dife >> 4) & 3) << tshift
            subunit |= ((dife >> 6) & 1) << sshift
            shift, tshift, sshift = shift + 4, tshift + 2, sshift + 1
            ext = dife & 0x80
        if i >= len(b):
            raise MbusError("truncated VIF")
        vif = b[i]
        i += 1
        table, text_unit, vifes = "", None, []
        if vif in (0xFB, 0xFD):
            table = "FB" if vif == 0xFB else "FD"
            if i >= len(b):
                raise MbusError("truncated VIF")
            vif = b[i]
            i += 1
        base_vif, ext = vif & 0x7F, vif & 0x80
        while ext:
            if i >= len(b):
                raise MbusError("truncated VIFE")
            vifes.append(b[i])
            ext = b[i] & 0x80
            i += 1
        if base_vif == 0x7C and not table:                    # plain-text unit, after the VIFEs
            n = b[i]
            text_unit = b[i + 1:i + 1 + n][::-1].decode("ascii", "replace")
            i += 1 + n
        quantity, unit, mult = vif_meaning(base_vif, table) if text_unit is None else ("text_unit", text_unit, 1)
        if base_vif == 0x7F and not table:
            quantity, unit, mult = "manufacturer_specific", "", 1
        if coding == 0x0D:
            if i >= len(b):
                raise MbusError("truncated LVAR")
            lvar = b[i]
            i += 1
            if lvar < 0xC0:
                raw = b[i:i + lvar]
                i += lvar
                value = raw[::-1].decode("latin-1", "replace")
            elif lvar < 0xE0:
                n = lvar & 0x0F
                raw = b[i:i + n]
                i += n
                value = _bcd(raw) * (-1 if lvar >= 0xD0 else 1) * mult
            else:
                n = lvar & 0x0F
                raw = b[i:i + n]
                i += n
                value = int.from_bytes(raw, "little")
        else:
            n = _LEN.get(coding, 0)
            raw = b[i:i + n]
            if len(raw) < n:
                raise MbusError("truncated record")
            i += n
            if coding == 0x08 or n == 0:
                value = None
            elif quantity == "date" and n == 2:
                value = _date_g(raw)
            elif quantity in ("datetime", "date", "battery_change_date") and n == 4:
                value = _date_f(raw)
            elif quantity == "datetime" and n == 6:
                value = _date_i(raw)
            elif coding in (0x09, 0x0A, 0x0B, 0x0C, 0x0E):
                v = _bcd(raw)
                value = _scaled(v, mult) if quantity not in ("fabrication_no", "enhanced_id") else str(v)
            elif coding == 0x05:
                value = _scaled(struct.unpack("<f", raw)[0], mult)
            else:
                v = int.from_bytes(raw, "little", signed=True)
                value = _scaled(v, mult) if quantity not in ("error_flags", "digital_input", "digital_output") else \
                    int.from_bytes(raw, "little")
        out.append(Record(len(out), quantity, unit, value, FUNCTION[function], storage, tariff, subunit, bytes(raw), vifes))
    return out, more, b""


def _scaled(v, mult):
    if mult == 1:
        return v
    r = v * mult
    return round(r, 9) if isinstance(r, float) else r


def parse_header_long(b: bytes) -> tuple[Telegram, bytes]:
    """12-byte header of CI 0x72: id, manufacturer, version, medium, access number, status, configuration."""
    if len(b) < 12:
        raise MbusError("truncated long header")
    t = Telegram(id=bcd_id(b[0:4]), manufacturer=manufacturer_text(struct.unpack("<H", b[4:6])[0]), version=b[6],
                 medium_code=b[7], medium=MEDIUM.get(b[7], f"0x{b[7]:02x}"), access_no=b[8], status=b[9])
    cfg = struct.unpack("<H", b[10:12])[0]
    t.security_mode = (cfg >> 8) & 0x1F
    return t, b[12:]


def parse_application(ci: int, data: bytes, link: Telegram | None = None) -> Telegram:
    """CI + application data (unencrypted) -> Telegram. Wired RSP_UD uses CI 0x72; wireless 0x72, 0x7A or 0x78."""
    if ci == 0x72:
        t, rest = parse_header_long(data)
    elif ci == 0x7A:
        t = Telegram(**{k: getattr(link, k) for k in ("id", "manufacturer", "version", "medium", "medium_code")}) if link else Telegram()
        t.access_no, t.status = data[0], data[1]
        t.security_mode = (struct.unpack("<H", data[2:4])[0] >> 8) & 0x1F
        rest = data[4:]
    elif ci == 0x78:
        t = Telegram(**{k: getattr(link, k) for k in ("id", "manufacturer", "version", "medium", "medium_code")}) if link else Telegram()
        rest = data
    else:
        raise MbusError(f"CI 0x{ci:02x} is not a variable data response")
    t.records, t.more, t.manufacturer_data = parse_records(rest)
    return t


# ---------------------------------------------------------------- wireless M-Bus
def crc_en13757(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x3D65) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc ^ 0xFFFF


def strip_format_a(frame: bytes) -> bytes | None:
    """A format A frame with its CRCs (first block 10 bytes, then 16-byte blocks) -> the frame without them, or None
    when the CRCs do not check (it is probably already without CRCs)."""
    if len(frame) < 12:
        return None
    out, i = b"", 0
    first = frame[0:10]
    if crc_en13757(first) != struct.unpack(">H", frame[10:12])[0]:
        return None
    out, i = first, 12
    while i < len(frame):
        block = frame[i:min(i + 16, len(frame) - 2)]
        if i + len(block) + 2 > len(frame):
            return None
        if crc_en13757(block) != struct.unpack(">H", frame[i + len(block):i + len(block) + 2])[0]:
            return None
        out += block
        i += len(block) + 2
    return out


def add_format_a(frame: bytes) -> bytes:
    """For simulators: insert the format A CRCs."""
    out = frame[:10] + struct.pack(">H", crc_en13757(frame[:10]))
    for k in range(10, len(frame), 16):
        block = frame[k:k + 16]
        out += block + struct.pack(">H", crc_en13757(block))
    return out


@dataclass
class Frame:
    c: int
    manufacturer: str
    id: str
    version: int
    medium_code: int
    ci: int
    payload: bytes              # after the CI
    raw: bytes

    @property
    def medium(self) -> str:
        return MEDIUM.get(self.medium_code, f"0x{self.medium_code:02x}")

    @property
    def address(self) -> bytes:
        return self.raw[2:10]   # M(2) + A(6), for the mode 5 IV


def parse_frame(raw: bytes) -> Frame:
    """L C M A CI ... (without CRCs). A frame with format A CRCs is accepted too."""
    if len(raw) >= 12 and raw[0] + 1 != len(raw):
        stripped = strip_format_a(raw)
        if stripped is not None:
            raw = stripped
    if len(raw) < 11:
        raise MbusError("wM-Bus frame too short")
    if raw[0] + 1 != len(raw):
        raw = raw[:raw[0] + 1] if raw[0] + 1 < len(raw) else raw
    m = struct.unpack("<H", raw[2:4])[0]
    return Frame(raw[1], manufacturer_text(m), bcd_id(raw[4:8]), raw[8], raw[9], raw[10], raw[11:], raw)


def _aes_cbc_decrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    d = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    return d.update(data) + d.finalize()


def _aes_cbc_encrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    e = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    return e.update(data) + e.finalize()


def cmac(key: bytes, data: bytes) -> bytes:
    from cryptography.hazmat.primitives import cmac as _cmac
    from cryptography.hazmat.primitives.ciphers import algorithms
    c = _cmac.CMAC(algorithms.AES(key))
    c.update(data)
    return c.finalize()


def kdf(key: bytes, purpose: int, counter: int, meter_id: str) -> bytes:
    """OMS 4 key derivation: CMAC(K, D || C || ID || 0x07 * 7); purpose 0x00 = encryption (meter to other), 0x01 = MAC."""
    return cmac(key, bytes([purpose]) + struct.pack("<I", counter) + id_bcd(meter_id) + b"\x07" * 7)


def decode_wireless(f: Frame, key: bytes | None = None) -> Telegram:
    """A wM-Bus frame -> Telegram, through ELL / AFL and AES modes 5 and 7. Raises MbusError("key...") when the
    payload is encrypted and the key is missing or wrong."""
    ci, data = f.ci, f.payload
    link = Telegram(id=f.id, manufacturer=f.manufacturer, version=f.version, medium_code=f.medium_code, medium=f.medium)
    afl_counter = None
    if ci in (0x8C, 0x8D):                                  # extended link layer: CC, ACC (+ session number, CRC for 0x8D)
        if ci == 0x8D:
            if data[6:7] and data[2:6] and (data[2] & 0x1F):
                raise MbusError("ELL encryption (session key) is not supported")
            data = data[8:]
        else:
            data = data[2:]
        ci, data = data[0], data[1:]
    afl_mac = afl_mcl = None
    if ci == 0x90:                                          # authentication and fragmentation layer (OMS 4)
        afll = data[0]
        afl = data[1:1 + afll]
        fcl = struct.unpack("<H", afl[0:2])[0]
        k = 2
        if fcl & 0x4000:
            raise MbusError("fragmented AFL messages are not supported")
        if fcl & 0x2000:                                    # MCL present: the authentication type gives the MAC length
            afl_mcl = afl[k]
            k += 1
        if fcl & 0x0200:                                    # key information present
            k += 2
        if fcl & 0x0800:                                    # message counter present
            afl_counter = struct.unpack("<I", afl[k:k + 4])[0]
            k += 4
        if fcl & 0x0400:                                    # MAC present
            n = {3: 2, 4: 4, 5: 8, 6: 12, 7: 16}.get((afl_mcl or 0) & 0x0F, 0)
            afl_mac = afl[k:k + n]
            k += n
        ci, data = data[1 + afll], data[2 + afll:]
    if ci == 0x72:
        head, body = parse_header_long(data)
        cfg = struct.unpack("<H", data[10:12])[0]
        acc, meter_id = head.access_no, head.id
        iv_addr = struct.pack("<H", manufacturer_code(head.manufacturer)) + id_bcd(head.id) + bytes([head.version, head.medium_code])
        header_len = 12
    elif ci == 0x7A:
        cfg = struct.unpack("<H", data[2:4])[0]
        acc, meter_id = data[0], f.id
        iv_addr = f.address
        header_len = 4
    elif ci == 0x78:
        return parse_application(0x78, data, link)
    else:
        raise MbusError(f"CI 0x{ci:02x} is not supported")
    mode = (cfg >> 8) & 0x1F
    if mode == 0:
        t = parse_application(ci, data, link)
        return t
    blocks = (cfg >> 4) & 0x0F
    if mode == 7:
        header_len += 1                                     # the configuration field extension
    body = data[header_len:]
    enc_len = blocks * 16 if blocks else len(body) - len(body) % 16
    if key is None:
        raise MbusError("key: the meter's data is encrypted (security mode %d) and no key is configured" % mode)
    if mode == 5:
        iv = iv_addr + bytes([acc]) * 8
        plain = _aes_cbc_decrypt(key, iv, body[:enc_len])
    elif mode == 7:
        if afl_counter is None:
            raise MbusError("security mode 7 needs the message counter of the AFL")
        if afl_mac:                                         # AFL.MAC = CMAC(Kmac, MCL || MCR || TPL ... end)
            mac_input = bytes([afl_mcl]) + struct.pack("<I", afl_counter) + bytes([ci]) + data
            if cmac(kdf(key, 0x01, afl_counter, meter_id), mac_input)[:len(afl_mac)] != afl_mac:
                raise MbusError("key: the message authentication code does not verify (wrong key?)")
        plain = _aes_cbc_decrypt(kdf(key, 0x00, afl_counter, meter_id), b"\0" * 16, body[:enc_len])
    else:
        raise MbusError(f"security mode {mode} is not supported")
    if plain[:2] != b"\x2F\x2F":
        raise MbusError("key: decryption did not give 2F 2F (wrong key?)")
    clear = data[:header_len - (1 if mode == 7 else 0)] if ci == 0x72 else data[:4]
    if ci == 0x72:
        t, _ = parse_header_long(clear)
    else:
        t = Telegram(**{k: getattr(link, k) for k in ("id", "manufacturer", "version", "medium", "medium_code")})
        t.access_no, t.status = data[0], data[1]
    t.security_mode, t.encrypted = mode, True
    t.records, t.more, t.manufacturer_data = parse_records(plain + body[enc_len:])
    return t


def encrypt_mode5(key: bytes, iv_addr: bytes, acc: int, plain: bytes) -> bytes:
    """For simulators: 2F 2F + records, padded with 2F to 16-byte blocks, AES-CBC with the mode 5 IV."""
    p = b"\x2F\x2F" + plain
    p += b"\x2F" * (-len(p) % 16)
    return _aes_cbc_encrypt(key, iv_addr + bytes([acc]) * 8, p)


def afl_with_mac(key: bytes, counter: int, meter_id: str, tpl_and_payload: bytes) -> bytes:
    """For simulators: the AFL (CI 0x90 ...) with message counter and an 8-byte CMAC over CI + TPL + payload."""
    mcl = 0x05                                              # AES-CMAC-128, 8 bytes
    mac = cmac(kdf(key, 0x01, counter, meter_id), bytes([mcl]) + struct.pack("<I", counter) + tpl_and_payload)[:8]
    afl = struct.pack("<H", 0x2000 | 0x0800 | 0x0400) + bytes([mcl]) + struct.pack("<I", counter) + mac
    return bytes([0x90, len(afl)]) + afl


def encrypt_mode7(key: bytes, counter: int, meter_id: str, plain: bytes) -> bytes:
    p = b"\x2F\x2F" + plain
    p += b"\x2F" * (-len(p) % 16)
    return _aes_cbc_encrypt(kdf(key, 0x00, counter, meter_id), b"\0" * 16, p)


def find_record(records: list[Record], a: dict) -> Record | None:
    """A point address -> its record: by index ("record"), or the first record with that quantity and the given
    storage / tariff / subunit / function (defaults 0, 0, 0, instantaneous)."""
    if a.get("record") is not None:
        k = a["record"]
        return records[k] if 0 <= k < len(records) else None
    for r in records:
        if r.quantity == a.get("quantity") and r.storage == a.get("storage", 0) and r.tariff == a.get("tariff", 0) \
                and r.subunit == a.get("subunit", 0) and r.function == a.get("function", "instantaneous"):
            return r
    return None


def record_address(r: Record) -> dict:
    """The point address that finds this record again (by meaning, not position)."""
    a = {"quantity": r.quantity}
    for k, d in (("storage", 0), ("tariff", 0), ("subunit", 0), ("function", "instantaneous")):
        if getattr(r, k) != d:
            a[k] = getattr(r, k)
    return a


QUANTITIES = ["energy", "volume", "mass", "power", "volume_flow", "mass_flow", "flow_temperature", "return_temperature",
              "temperature_difference", "external_temperature", "pressure", "voltage", "current", "on_time", "operating_time",
              "date", "datetime", "hca_units", "fabrication_no", "error_flags", "remaining_battery_days", "dimensionless",
              "averaging_duration", "actuality_duration", "access_number", "firmware_version", "software_version",
              "digital_input", "digital_output", "time_since_readout", "battery_operating_time", "battery_change_date"]


def record_items(device: str, records: list[Record]) -> list[dict]:
    """Browse items for the records of one meter, addressed by meaning."""
    items = []
    for r in records:
        if r.quantity == "manufacturer_specific":
            continue
        v = r.value
        dt = "string" if isinstance(v, str) or v is None else "int" if isinstance(v, int) and r.unit in ("", "d", "s") else "float"
        items.append({"path": f"{device}/{r.index}", "name": f"{r.key.replace('_', ' ')}", "kind": "variable", "has_children": False,
                      "data_type": dt, "address": {"device": device, **record_address(r)},
                      "info": {"record": r.index, "sample": str(v)[:60], **({"unit": r.unit} if r.unit else {})}})
    return items
