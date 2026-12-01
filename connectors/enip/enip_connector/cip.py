"""EtherNet/IP encapsulation and CIP (ODVA CIP Networks Library vol. 1 and 2; Logix data access as Rockwell
publishes it in 1756-PM020), Opcare code on the standard library. Everything is little-endian.

Read-only by construction: the request builders are List Identity, Register / Unregister Session, Read Tag (0x4C),
Read Tag Fragmented (0x52), Multiple Service Packet (0x0A) holding only those reads, Get Instance Attribute List
(0x55), Get Attribute List (0x03), Get Attribute Single (0x0E), Read Template (0x4C on class 0x6C), Unconnected
Send (0x52 on the Connection Manager) wrapping one of these, and PCCC protected typed logical read (FNC 0xA2).
There is no builder for Write Tag, Read-Modify-Write, Set Attribute, Forward Open, Reset or any PCCC write.
"""
from __future__ import annotations

import re
import struct
from dataclasses import dataclass

PORT = 44818

# encapsulation commands
LIST_IDENTITY, REGISTER_SESSION, UNREGISTER_SESSION, SEND_RR_DATA = 0x0063, 0x0065, 0x0066, 0x006F
ENCAP_STATUS = {0x0001: "invalid or unsupported command", 0x0002: "insufficient memory in the target",
                0x0003: "poorly formed data", 0x0064: "invalid session handle", 0x0065: "invalid length",
                0x0069: "unsupported protocol version"}

# CIP services
GET_ATTRIBUTES_ALL, GET_ATTRIBUTE_LIST, MULTIPLE_SERVICE, GET_ATTRIBUTE_SINGLE = 0x01, 0x03, 0x0A, 0x0E
READ_TAG, READ_TAG_FRAGMENTED, GET_INSTANCE_ATTRIBUTE_LIST, EXECUTE_PCCC = 0x4C, 0x52, 0x55, 0x4B
UNCONNECTED_SEND = 0x52                   # on the Connection Manager (class 0x06)
READ_TEMPLATE = 0x4C                      # on a Template instance (class 0x6C)

GENERAL_STATUS = {0x00: "success", 0x01: "connection failure", 0x02: "resource unavailable", 0x03: "invalid parameter value",
                  0x04: "path segment error (no such tag or object)", 0x05: "path destination unknown",
                  0x06: "partial transfer", 0x08: "service not supported", 0x09: "invalid attribute value",
                  0x0A: "attribute list error", 0x0C: "object state conflict", 0x0E: "attribute not settable",
                  0x0F: "privilege violation", 0x10: "device state conflict", 0x11: "reply data too large",
                  0x13: "not enough data", 0x14: "attribute not supported", 0x15: "too much data",
                  0x16: "object does not exist", 0x1E: "embedded service error", 0x1F: "vendor specific error",
                  0x20: "invalid parameter", 0x26: "path size invalid"}

# CIP elementary data types (vol. 1 appendix C) -> (name, size, struct format)
TYPES = {0xC1: ("BOOL", 1, "<B"), 0xC2: ("SINT", 1, "<b"), 0xC3: ("INT", 2, "<h"), 0xC4: ("DINT", 4, "<i"),
         0xC5: ("LINT", 8, "<q"), 0xC6: ("USINT", 1, "<B"), 0xC7: ("UINT", 2, "<H"), 0xC8: ("UDINT", 4, "<I"),
         0xC9: ("ULINT", 8, "<Q"), 0xCA: ("REAL", 4, "<f"), 0xCB: ("LREAL", 8, "<d"), 0xD1: ("BYTE", 1, "<B"),
         0xD2: ("WORD", 2, "<H"), 0xD3: ("DWORD", 4, "<I"), 0xD4: ("LWORD", 8, "<Q")}
BY_NAME = {v[0]: k for k, v in TYPES.items()}
STRUCT, STRING_HANDLE = 0x02A0, 0x0FCE   # abbreviated structure type; Logix STRING (LEN DINT + DATA SINT[82])


class CipError(Exception):
    def __init__(self, status: int, message: str, ext: list[int] | None = None):
        super().__init__(message)
        self.status, self.ext = status, ext or []


# ---------------------------------------------------------------- encapsulation
@dataclass
class Encap:
    command: int
    session: int
    status: int
    context: bytes
    data: bytes


def encap(command: int, session: int, data: bytes = b"", context: bytes = b"opcare\x00\x00") -> bytes:
    return struct.pack("<HHII8sI", command, len(data), session, 0, context[:8].ljust(8, b"\x00"), 0) + data


def parse_encap(b: bytes) -> Encap:
    if len(b) < 24:
        raise CipError(-1, "short encapsulation header")
    cmd, length, session, status, ctx, _ = struct.unpack_from("<HHII8sI", b)
    if len(b) < 24 + length:
        raise CipError(-1, "truncated encapsulation packet")
    return Encap(cmd, session, status, ctx, b[24:24 + length])


def register_session() -> bytes:
    return encap(REGISTER_SESSION, 0, struct.pack("<HH", 1, 0))


def send_rr_data(session: int, mr: bytes, timeout_s: int = 10) -> bytes:
    """Unconnected message (UCMM): CPF with a Null address item and an Unconnected Data item."""
    cpf = struct.pack("<HH", 2, 0x0000) + struct.pack("<H", 0) + struct.pack("<HH", 0x00B2, len(mr)) + mr
    return encap(SEND_RR_DATA, session, struct.pack("<IH", 0, timeout_s) + cpf)


def parse_rr_data(data: bytes) -> bytes:
    """SendRRData reply -> the message router reply in its Unconnected Data item."""
    if len(data) < 8:
        raise CipError(-1, "short SendRRData reply")
    count = struct.unpack_from("<H", data, 6)[0]
    i = 8
    for _ in range(count):
        typ, ln = struct.unpack_from("<HH", data, i)
        if typ == 0x00B2:
            return data[i + 4:i + 4 + ln]
        i += 4 + ln
    raise CipError(-1, "the reply has no unconnected data item")


@dataclass
class Identity:
    vendor: int
    device_type: int
    product_code: int
    revision: str
    status: int
    serial: str
    product_name: str
    address: str = ""
    state: int = 0


VENDORS = {1: "Rockwell Automation / Allen-Bradley", 5: "Omron", 8: "Molex", 26: "Festo", 40: "WAGO", 44: "Bosch Rexroth",
           47: "Turck", 50: "Hilscher", 57: "Pepperl+Fuchs", 90: "HMS Industrial Networks", 108: "Beckhoff",
           161: "Phoenix Contact", 252: "Siemens", 283: "Schneider Electric", 674: "Moxa", 678: "Cognex", 1037: "ODVA"}
DEVICE_TYPES = {0x00: "generic device", 0x02: "AC drive", 0x07: "general purpose discrete I/O", 0x0C: "communications adapter",
                0x0E: "programmable logic controller", 0x18: "human-machine interface", 0x1B: "managed switch", 0x2B: "generic device (keyable)"}


def parse_identity_item(b: bytes) -> Identity:
    """CIP Identity item (type 0x0C): protocol version, socket address (big-endian sockaddr_in), then the
    Identity object's vendor, device type, product code, revision, status, serial number, name and state."""
    addr = b[6:10]
    vendor, dtype, code, major, minor, status, serial = struct.unpack_from("<HHHBBHI", b, 18)
    n = b[32]
    name = b[33:33 + n].decode("latin-1", "replace")
    state = b[33 + n] if len(b) > 33 + n else 0
    return Identity(vendor, dtype, code, f"{major}.{minor:03d}", status, f"{serial:08x}", name,
                    ".".join(str(x) for x in addr), state)


def parse_list_identity(data: bytes) -> list[Identity]:
    count = struct.unpack_from("<H", data, 0)[0]
    out, i = [], 2
    for _ in range(count):
        typ, ln = struct.unpack_from("<HH", data, i)
        if typ == 0x000C:
            out.append(parse_identity_item(data[i + 4:i + 4 + ln]))
        i += 4 + ln
    return out


# ---------------------------------------------------------------- paths
def logical(kind: int, value: int) -> bytes:
    """kind: 0x20 class, 0x24 instance, 0x30 attribute, 0x2C connection point (8/16/32-bit forms)."""
    if value <= 0xFF:
        return bytes([kind, value])
    if value <= 0xFFFF:
        return bytes([kind | 1, 0]) + struct.pack("<H", value)
    return bytes([kind | 2, 0]) + struct.pack("<I", value)


def class_path(cls: int, inst: int, attr: int | None = None) -> bytes:
    return logical(0x20, cls) + logical(0x24, inst) + (logical(0x30, attr) if attr is not None else b"")


def symbolic(name: str) -> bytes:
    b = name.encode("ascii")
    if not b or len(b) > 255:
        raise CipError(-1, f"'{name}' is not a tag name")
    return bytes([0x91, len(b)]) + b + (b"\x00" if len(b) % 2 else b"")


def element(i: int) -> bytes:
    if i <= 0xFF:
        return bytes([0x28, i])
    if i <= 0xFFFF:
        return bytes([0x29, 0]) + struct.pack("<H", i)
    return bytes([0x2A, 0]) + struct.pack("<I", i)


def split_tag(tag: str) -> list:
    """'Program:Main.Motor[3].Speed' -> ['Program:Main', 'Motor', 3, 'Speed']; 'Arr[1,2]' -> ['Arr', 1, 2]."""
    s = tag.strip()
    out: list = []
    if s.lower().startswith("program:"):
        head, dot, s = s.partition(".")
        out.append(head)
        if not dot:
            raise CipError(-1, f"'{tag}': a program tag is Program:Name.Tag")
    for part in s.split("."):
        m = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)((?:\[[0-9, ]+\])?)", part)
        if not m:
            if part.isdigit() and out:                      # Tag.5 : a bit of an integer
                out.append(("bit", int(part)))
                continue
            raise CipError(-1, f"'{tag}' is not a tag name")
        out.append(m.group(1))
        if m.group(2):
            out.extend(int(x) for x in m.group(2)[1:-1].split(","))
    return out


def bit_of(tag: str) -> tuple[str, int | None]:
    """'Flags.5' -> ('Flags', 5); 'Motor.Speed' -> ('Motor.Speed', None)."""
    parts = split_tag(tag)
    if parts and isinstance(parts[-1], tuple):
        return tag.rsplit(".", 1)[0], parts[-1][1]
    return tag, None


def tag_path(tag: str) -> bytes:
    parts = split_tag(tag)
    if any(isinstance(p, tuple) for p in parts):
        raise CipError(-1, f"'{tag}': read the integer, the bit is taken from it")
    return b"".join(symbolic(p) if isinstance(p, str) else element(p) for p in parts)


def route(slot: int | None, backplane_port: int = 1) -> bytes:
    """Port segment to a module in a chassis (ControlLogix slot); None: the target itself (CompactLogix, Micro800)."""
    return b"" if slot is None else bytes([backplane_port, slot])


# ---------------------------------------------------------------- message router requests
def mr_request(service: int, path: bytes, data: bytes = b"") -> bytes:
    if len(path) % 2:
        raise CipError(-1, "odd path length")
    return bytes([service, len(path) // 2]) + path + data


def read_tag(tag: str, count: int = 1) -> bytes:
    return mr_request(READ_TAG, tag_path(tag), struct.pack("<H", count))


def read_tag_fragmented(tag: str, count: int, offset: int) -> bytes:
    return mr_request(READ_TAG_FRAGMENTED, tag_path(tag), struct.pack("<HI", count, offset))


def get_attribute_single(cls: int, inst: int, attr: int) -> bytes:
    return mr_request(GET_ATTRIBUTE_SINGLE, class_path(cls, inst, attr))


def get_attribute_list(cls: int, inst: int, attrs: list[int]) -> bytes:
    return mr_request(GET_ATTRIBUTE_LIST, class_path(cls, inst), struct.pack("<H", len(attrs)) + b"".join(struct.pack("<H", a) for a in attrs))


def symbol_list(start: int, program: str | None = None) -> bytes:
    """Get Instance Attribute List on the Symbol class 0x6B: attributes 1 (name), 2 (type), 8 (array dimensions)."""
    path = (symbolic(program) if program else b"") + logical(0x20, 0x6B) + logical(0x24, start)
    return mr_request(GET_INSTANCE_ATTRIBUTE_LIST, path, struct.pack("<HHHH", 3, 1, 2, 8))


def read_template(instance: int, offset: int, size: int) -> bytes:
    return mr_request(READ_TEMPLATE, class_path(0x6C, instance), struct.pack("<IH", offset, size))


def multiple(requests: list[bytes]) -> bytes:
    count = len(requests)
    offsets, pos = [], 2 + 2 * count
    for r in requests:
        offsets.append(pos)
        pos += len(r)
    return mr_request(MULTIPLE_SERVICE, class_path(0x02, 1),
                      struct.pack("<H", count) + b"".join(struct.pack("<H", o) for o in offsets) + b"".join(requests))


def unconnected_send(embedded: bytes, route_path: bytes, tick: int = 0x0A, ticks: int = 0x0E) -> bytes:
    """Connection Manager Unconnected Send: route the request to a module (ControlLogix backplane slot)."""
    pad = b"\x00" if len(embedded) % 2 else b""
    return mr_request(UNCONNECTED_SEND, class_path(0x06, 1),
                      bytes([tick, ticks]) + struct.pack("<H", len(embedded)) + embedded + pad
                      + bytes([len(route_path) // 2, 0]) + route_path)


@dataclass
class Reply:
    service: int
    status: int
    ext: list[int]
    data: bytes

    def check(self, what: str) -> "Reply":
        if self.status not in (0x00, 0x06):
            raise CipError(self.status, f"{what}: {GENERAL_STATUS.get(self.status, f'status 0x{self.status:02x}')}", self.ext)
        return self


def parse_reply(b: bytes) -> Reply:
    if len(b) < 4:
        raise CipError(-1, "short CIP reply")
    service, _, status, n = b[0], b[1], b[2], b[3]
    ext = list(struct.unpack_from(f"<{n}H", b, 4)) if n else []
    return Reply(service & 0x7F, status, ext, b[4 + 2 * n:])


def parse_multiple(data: bytes) -> list[Reply]:
    count = struct.unpack_from("<H", data, 0)[0]
    offs = list(struct.unpack_from(f"<{count}H", data, 2))
    ends = offs[1:] + [len(data)]
    return [parse_reply(data[a:b]) for a, b in zip(offs, ends)]


# ---------------------------------------------------------------- tag data
def parse_typed(data: bytes) -> tuple[int, int | None, bytes]:
    """Read Tag reply data -> (type code, structure handle or None, value bytes)."""
    if len(data) < 2:
        raise CipError(-1, "reply has no data type")
    t = struct.unpack_from("<H", data)[0]
    if t == STRUCT:
        return t, struct.unpack_from("<H", data, 2)[0], data[4:]
    return t, None, data[2:]


def decode(type_code: int, handle: int | None, raw: bytes, count: int = 1):
    """Elementary values (one or an array) and Logix STRING. Structures other than STRING raise CipError."""
    if type_code == STRUCT:
        if handle == STRING_HANDLE and len(raw) >= 4:
            n = struct.unpack_from("<i", raw)[0]
            return raw[4:4 + max(0, min(n, 82))].decode("latin-1", "replace")
        raise CipError(-1, f"structure (handle 0x{handle:04x}): read a member, e.g. Tag.Member")
    info = TYPES.get(type_code)
    if info is None:
        raise CipError(-1, f"data type 0x{type_code:04x} is not supported")
    name, size, fmt = info
    vals = [struct.unpack_from(fmt, raw, k * size)[0] for k in range(min(count, len(raw) // size))]
    if not vals:
        raise CipError(-1, "the reply has no value")
    if name == "BOOL":
        vals = [bool(v) for v in vals]
    if name in ("REAL",):
        vals = [round(v, 7) for v in vals]
    return vals[0] if count == 1 else vals


# ---------------------------------------------------------------- symbol and template lists
@dataclass
class Symbol:
    instance: int
    name: str
    type_code: int
    dims: tuple[int, ...]

    @property
    def is_struct(self) -> bool:
        return bool(self.type_code & 0x8000)

    @property
    def is_system(self) -> bool:
        return bool(self.type_code & 0x1000) or self.name.startswith("__") or ":" in self.name and not self.name.startswith("Program:")

    @property
    def template(self) -> int | None:
        return self.type_code & 0x0FFF if self.is_struct else None

    @property
    def atomic(self) -> int | None:
        return None if self.is_struct else self.type_code & 0x00FF

    @property
    def ndims(self) -> int:
        return (self.type_code >> 13) & 3


def parse_symbols(data: bytes) -> list[Symbol]:
    out, i = [], 0
    while i + 6 <= len(data):
        inst = struct.unpack_from("<I", data, i)[0]
        n = struct.unpack_from("<H", data, i + 4)[0]
        name = data[i + 6:i + 6 + n].decode("ascii", "replace")
        i += 6 + n
        t = struct.unpack_from("<H", data, i)[0]
        dims = struct.unpack_from("<III", data, i + 2)
        i += 14
        out.append(Symbol(inst, name, t, tuple(d for d in dims if d)))
    return out


@dataclass
class Member:
    name: str
    type_code: int
    info: int
    offset: int


def parse_template(raw: bytes, member_count: int) -> tuple[str, list[Member]]:
    """Read Template data: member_count x (info u16, type u16, offset u32), then 'Name;...' and member names."""
    defs = [struct.unpack_from("<HHI", raw, 8 * k) for k in range(member_count)]
    names = raw[8 * member_count:].split(b"\x00")
    tname = names[0].decode("ascii", "replace").split(";")[0]
    members = [Member(names[k + 1].decode("ascii", "replace") if k + 1 < len(names) else f"m{k}", t, info, off)
               for k, (info, t, off) in enumerate(defs)]
    return tname, members


# ---------------------------------------------------------------- PCCC (SLC 500 / MicroLogix data files)
PCCC_FILES = {"N": (0x89, 2, "<h"), "F": (0x8A, 4, "<f"), "B": (0x85, 2, "<H"), "T": (0x86, 6, None), "C": (0x87, 6, None),
              "S": (0x84, 2, "<H"), "O": (0x82, 2, "<H"), "I": (0x83, 2, "<H"), "L": (0x91, 4, "<i"), "ST": (0x8D, 84, None),
              "R": (0x88, 6, None)}
SUB = {"PRE": 1, "ACC": 2, "LEN": 1, "POS": 2}
STS = {0x10: "illegal command or format", 0x20: "host has a problem", 0x30: "remote node is missing or shut down",
       0x40: "hardware fault", 0x50: "addressing problem or memory protect", 0x60: "function not allowed by command protection",
       0x70: "processor in program mode", 0x80: "compatibility mode file missing", 0xF0: "error code in the EXT STS byte"}
EXT_STS = {0x06: "address does not point to something usable (no such file or element)", 0x07: "file is wrong size",
           0x0A: "data or file too large", 0x0F: "no access (privilege violation)"}


@dataclass
class PcccAddress:
    file_type: str
    file_number: int
    element: int
    sub: int
    bit: int | None
    text: str


def parse_pccc_address(text: str) -> PcccAddress:
    """'N7:10', 'F8:0', 'B3:2/5', 'T4:0.ACC', 'C5:1.PRE', 'ST9:0', 'L10:3', 'I:0/3' (I1:0), 'O:2' (O0:2), 'S:1/5' (S2:1)."""
    s = text.strip().upper()
    m = re.fullmatch(r"(ST|[NFBTCSOILR])(\d*):(\d+)(?:\.(PRE|ACC|LEN|POS))?(?:/(\d+))?", s)
    if not m:
        raise CipError(-1, f"'{text}' is not an SLC / MicroLogix address (e.g. N7:0, F8:1, B3:0/5, T4:0.ACC)")
    ft, fn, el, sub, bit = m.groups()
    default_file = {"O": 0, "I": 1, "S": 2}
    if fn == "":
        if ft not in default_file:
            raise CipError(-1, f"'{text}' needs a file number (e.g. N7:0)")
        fnum = default_file[ft]
    else:
        fnum = int(fn)
    if ft in ("T", "C", "R") and not sub:
        sub = "ACC" if ft != "R" else "POS"
    if fnum > 255 or int(el) > 255:
        raise CipError(-1, f"'{text}': file and element numbers go up to 255")
    return PcccAddress(ft, fnum, int(el), SUB.get(sub or "", 0), int(bit) if bit is not None else None, s)


def pccc_read(addr: PcccAddress, tns: int, vendor: int = 0x1337, serial: int = 0x0DA0CA5E) -> bytes:
    """Execute PCCC on class 0x67: protected typed logical read with three address fields (CMD 0x0F, FNC 0xA2)."""
    code, size, _ = PCCC_FILES[addr.file_type]
    nbytes = 2 if addr.file_type in ("T", "C", "R") else size
    req_id = struct.pack("<BHI", 7, vendor, serial)
    pccc = struct.pack("<BBHBBBBBB", 0x0F, 0x00, tns, 0xA2, nbytes, addr.file_number, code, addr.element, addr.sub)
    return mr_request(EXECUTE_PCCC, class_path(0x67, 1), req_id + pccc)


def parse_pccc_reply(data: bytes, addr: PcccAddress, tns: int):
    if len(data) < 7:
        raise CipError(-1, "short PCCC reply")
    n = data[0]
    p = data[n:]
    if len(p) < 4:
        raise CipError(-1, "short PCCC reply")
    cmd, sts, rtns = p[0], p[1], struct.unpack_from("<H", p, 2)[0]
    if cmd != 0x4F or rtns != tns:
        raise CipError(-1, "PCCC reply does not match the request")
    if sts:
        ext = p[4] if sts == 0xF0 and len(p) > 4 else None
        msg = EXT_STS.get(ext, f"EXT STS 0x{ext:02x}") if ext is not None else STS.get(sts & 0xF0, f"STS 0x{sts:02x}")
        raise CipError(0x100 | sts, f"{addr.text}: {msg}")
    raw = p[4:]
    if addr.file_type == "ST":
        n = struct.unpack_from("<H", raw)[0]
        b = bytearray(raw[2:2 + ((min(n, 82) + 1) & ~1)])
        b[0::2], b[1::2] = b[1::2], b[0::2]                                     # SLC strings store each word byte-swapped
        return bytes(b[:min(n, 82)]).decode("latin-1", "replace")
    if addr.file_type in ("T", "C", "R"):
        v = struct.unpack_from("<h", raw)[0]
    else:
        v = struct.unpack_from(PCCC_FILES[addr.file_type][2], raw)[0]
    if addr.bit is not None:
        return bool((int(v) >> addr.bit) & 1)
    return round(v, 7) if isinstance(v, float) else v
