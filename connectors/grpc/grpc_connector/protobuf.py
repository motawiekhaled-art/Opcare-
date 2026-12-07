"""Protocol Buffers (proto3 wire format), Opcare's own code: varints, zigzag, fixed32/64, length-delimited fields,
packed repeated scalars, maps; messages described by a Registry of message and enum types — written by hand for
gNMI and gRPC reflection, or built from FileDescriptorProto bytes a server sends by reflection (descriptor.proto's
own layout is the hand-written schema below). Decoding gives plain dicts (field names as in the .proto file; enums
as names; bytes as base64 text in `to_json`), encoding takes the same dicts.
"""
from __future__ import annotations

import base64
import struct

VARINT, I64, LEN, I32 = 0, 1, 2, 5
SCALARS = {"double": I64, "float": I32, "int64": VARINT, "uint64": VARINT, "int32": VARINT, "fixed64": I64, "fixed32": I32,
           "bool": VARINT, "string": LEN, "bytes": LEN, "uint32": VARINT, "enum": VARINT, "sfixed32": I32, "sfixed64": I64,
           "sint32": VARINT, "sint64": VARINT}
DESCRIPTOR_TYPES = {1: "double", 2: "float", 3: "int64", 4: "uint64", 5: "int32", 6: "fixed64", 7: "fixed32", 8: "bool", 9: "string",
                    10: "group", 11: "message", 12: "bytes", 13: "uint32", 14: "enum", 15: "sfixed32", 16: "sfixed64", 17: "sint32", 18: "sint64"}


class ProtoError(ValueError):
    pass


class Field:
    __slots__ = ("number", "name", "type", "repeated", "type_name", "oneof")

    def __init__(self, number: int, name: str, type_: str, repeated: bool = False, type_name: str | None = None, oneof: str | None = None):
        self.number, self.name, self.type, self.repeated, self.type_name, self.oneof = number, name, type_, repeated, type_name, oneof


class Message:
    def __init__(self, name: str, fields: list[Field], map_entry: bool = False):
        self.name, self.fields, self.map_entry = name, {f.number: f for f in fields}, map_entry
        self.by_name = {f.name: f for f in fields}


class Registry:
    def __init__(self):
        self.messages: dict[str, Message] = {}
        self.enums: dict[str, dict[int, str]] = {}
        self.services: dict[str, list[dict]] = {}

    def message(self, name: str, *fields, map_entry: bool = False) -> None:
        self.messages[name] = Message(name, [Field(*f) for f in fields], map_entry)

    def enum(self, name: str, values: dict[int, str]) -> None:
        self.enums[name] = values

    # ------------------------------------------------------------ wire
    def decode(self, name: str, data: bytes, defaults: bool = False):
        """A message as a dict. defaults: absent singular scalars as their zero values (proto3 leaves them out of the
        wire); well-known types become plain values (Timestamp as ISO 8601 text, wrappers as their value)."""
        m = self.messages.get(name)
        if m is None:
            raise ProtoError(f"unknown message type {name}")
        out = self._decode(m, data, defaults)
        return _well_known(name, out)

    def _decode(self, m: "Message", data: bytes, defaults: bool) -> dict:
        out: dict = {}
        pos, n = 0, len(data)
        while pos < n:
            key, pos = _varint(data, pos)
            num, wt = key >> 3, key & 7
            if num == 0:
                raise ProtoError("field number 0")
            if wt == VARINT:
                raw, pos = _varint(data, pos)
            elif wt == I64:
                raw, pos = data[pos:pos + 8], pos + 8
            elif wt == I32:
                raw, pos = data[pos:pos + 4], pos + 4
            elif wt == LEN:
                ln, pos = _varint(data, pos)
                raw, pos = data[pos:pos + ln], pos + ln
                if pos > n:
                    raise ProtoError("length-delimited field cut short")
            else:
                raise ProtoError(f"wire type {wt} not supported")
            f = m.fields.get(num)
            if f is None:
                continue                                                  # unknown field: skipped
            if f.repeated and wt == LEN and SCALARS.get(f.type, LEN) != LEN:
                vals, p = [], 0
                while p < len(raw):                                       # packed
                    if SCALARS[f.type] == VARINT:
                        v, p = _varint(raw, p)
                    elif SCALARS[f.type] == I64:
                        v, p = raw[p:p + 8], p + 8
                    else:
                        v, p = raw[p:p + 4], p + 4
                    vals.append(self._scalar(f, v))
                out.setdefault(f.name, []).extend(vals)
                continue
            v = self.decode(f.type_name, raw, defaults) if f.type == "message" else self._scalar(f, raw)
            if f.repeated:
                out.setdefault(f.name, []).append(v)
            else:
                out[f.name] = v
                if f.oneof:
                    out.setdefault("_oneof", {})[f.oneof] = f.name
        for f in m.fields.values():                                       # maps as dicts
            if f.type == "message" and f.repeated and f.name in out and self.messages.get(f.type_name) and self.messages[f.type_name].map_entry:
                out[f.name] = {e.get("key", ""): e.get("value") for e in out[f.name]}
        if defaults:
            for f in m.fields.values():
                if f.name not in out and not f.repeated and not f.oneof and f.type != "message":
                    out[f.name] = ZERO.get(f.type, 0) if f.type != "enum" else self.enums.get(f.type_name, {}).get(0, 0)
        return out

    def _scalar(self, f: Field, raw):
        t = f.type
        if t in ("string",):
            return raw.decode("utf-8", "replace")
        if t == "bytes":
            return bytes(raw)
        if t == "bool":
            return bool(raw)
        if t == "double":
            return struct.unpack("<d", raw)[0]
        if t == "float":
            return struct.unpack("<f", raw)[0]
        if t in ("fixed64",):
            return struct.unpack("<Q", raw)[0]
        if t == "sfixed64":
            return struct.unpack("<q", raw)[0]
        if t == "fixed32":
            return struct.unpack("<I", raw)[0]
        if t == "sfixed32":
            return struct.unpack("<i", raw)[0]
        if t in ("sint32", "sint64"):
            return (raw >> 1) ^ -(raw & 1)
        if t in ("int64", "int32"):
            return raw - (1 << 64) if raw >= 1 << 63 else raw
        if t == "uint32":
            return raw & 0xFFFFFFFF
        if t == "enum":
            v = raw - (1 << 64) if raw >= 1 << 63 else raw
            return self.enums.get(f.type_name, {}).get(v, v)
        return raw

    def encode(self, name: str, obj: dict) -> bytes:
        m = self.messages.get(name)
        if m is None:
            raise ProtoError(f"unknown message type {name}")
        out = bytearray()
        for f in sorted(m.fields.values(), key=lambda x: x.number):
            if f.name not in obj or obj[f.name] is None:
                continue
            v = obj[f.name]
            if f.type == "message" and isinstance(v, dict) and f.repeated and self.messages.get(f.type_name) and self.messages[f.type_name].map_entry:
                v = [{"key": k, "value": x} for k, x in v.items()]
            for x in (v if f.repeated else [v]):
                out += self._field(f, x)
        return bytes(out)

    def _field(self, f: Field, v) -> bytes:
        t = f.type
        if t == "message":
            if f.type_name == ".google.protobuf.Timestamp" and isinstance(v, str):
                from datetime import datetime
                ts = datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
                v = {"seconds": int(ts), "nanos": int(round((ts - int(ts)) * 1e9))}
            elif f.type_name in WRAPPERS and not isinstance(v, dict):
                v = {"value": v}
            body = self.encode(f.type_name, v)
            return _key(f.number, LEN) + _uvarint(len(body)) + body
        if t in ("string", "bytes"):
            b = v.encode() if isinstance(v, str) else base64.b64decode(v) if t == "bytes" and isinstance(v, str) else bytes(v)
            return _key(f.number, LEN) + _uvarint(len(b)) + b
        if t == "double":
            return _key(f.number, I64) + struct.pack("<d", float(v))
        if t == "float":
            return _key(f.number, I32) + struct.pack("<f", float(v))
        if t in ("fixed64", "sfixed64"):
            return _key(f.number, I64) + struct.pack("<Q" if t == "fixed64" else "<q", int(v))
        if t in ("fixed32", "sfixed32"):
            return _key(f.number, I32) + struct.pack("<I" if t == "fixed32" else "<i", int(v))
        if t == "enum" and isinstance(v, str):
            v = next((k for k, n in self.enums.get(f.type_name, {}).items() if n == v), None)
            if v is None:
                raise ProtoError(f"{f.name}: unknown enum value")
        if t in ("sint32", "sint64"):
            v = int(v)
            v = (v << 1) ^ (v >> 63)
        if t == "bool":
            v = 1 if v else 0
        v = int(v)
        if v < 0:
            v += 1 << 64
        return _key(f.number, VARINT) + _uvarint(v)

    # ------------------------------------------------------------ descriptors (reflection)
    def add_file_descriptor(self, data: bytes) -> str:
        fd = DESCRIPTOR.decode(".google.protobuf.FileDescriptorProto", data)
        pkg = fd.get("package", "")
        prefix = f".{pkg}" if pkg else ""
        for e in fd.get("enum_type", []):
            self._enum(prefix, e)
        for mt in fd.get("message_type", []):
            self._msg(prefix, mt)
        for s in fd.get("service", []):
            full = f"{pkg}.{s['name']}" if pkg else s["name"]
            self.services[full] = [{"name": mm["name"], "input": mm.get("input_type", ""), "output": mm.get("output_type", ""),
                                    "client_streaming": bool(mm.get("client_streaming")), "server_streaming": bool(mm.get("server_streaming"))}
                                   for mm in s.get("method", [])]
        return fd.get("name", "")

    def _enum(self, prefix: str, e: dict) -> None:
        self.enums[f"{prefix}.{e['name']}"] = {v.get("number", 0): v["name"] for v in e.get("value", [])}

    def _msg(self, prefix: str, mt: dict) -> None:
        full = f"{prefix}.{mt['name']}"
        oneofs = [o.get("name", "") for o in mt.get("oneof_decl", [])]
        fields = []
        for f in mt.get("field", []):
            t = DESCRIPTOR_TYPES.get(f.get("type", 9), "bytes")
            oi = f.get("oneof_index")
            fields.append(Field(f["number"], f["name"], t, f.get("label") == 3, f.get("type_name"),
                                oneofs[oi] if oi is not None and oi < len(oneofs) and not f.get("proto3_optional") else None))
        self.messages[full] = Message(full, fields, bool((mt.get("options") or {}).get("map_entry")))
        for n in mt.get("nested_type", []):
            self._msg(full, n)
        for e in mt.get("enum_type", []):
            self._enum(full, e)


ZERO = {"string": "", "bytes": b"", "bool": False, "double": 0.0, "float": 0.0}
WRAPPERS = {f".google.protobuf.{n}Value" for n in ("Double", "Float", "Int64", "UInt64", "Int32", "UInt32", "Bool", "String", "Bytes")}


def _well_known(name: str, v: dict):
    if name == ".google.protobuf.Timestamp":
        from datetime import datetime, timezone
        t = datetime.fromtimestamp(v.get("seconds", 0), timezone.utc)
        return t.strftime("%Y-%m-%dT%H:%M:%S") + f".{v.get('nanos', 0) // 1000000:03d}Z"
    if name == ".google.protobuf.Duration":
        return v.get("seconds", 0) + v.get("nanos", 0) / 1e9
    if name in WRAPPERS:
        return v.get("value", ZERO.get(name[17:-5].lower(), 0))
    return v


def _varint(data: bytes, pos: int) -> tuple[int, int]:
    v = shift = 0
    while True:
        if pos >= len(data):
            raise ProtoError("varint cut short")
        b = data[pos]
        pos += 1
        v |= (b & 0x7F) << shift
        if not b & 0x80:
            return v, pos
        shift += 7
        if shift > 63:
            raise ProtoError("varint too long")


def _uvarint(v: int) -> bytes:
    out = bytearray()
    while v >= 0x80:
        out.append((v & 0x7F) | 0x80)
        v >>= 7
    out.append(v)
    return bytes(out)


def _key(num: int, wt: int) -> bytes:
    return _uvarint(num << 3 | wt)


def to_json(v):
    """Decoded values as JSON-friendly data: bytes as base64 text, internal keys dropped."""
    if isinstance(v, dict):
        return {k: to_json(x) for k, x in v.items() if k != "_oneof"}
    if isinstance(v, list):
        return [to_json(x) for x in v]
    if isinstance(v, bytes):
        return base64.b64encode(v).decode()
    return v


# descriptor.proto, the parts reflection needs (field numbers from google/protobuf/descriptor.proto)
DESCRIPTOR = Registry()
_D = ".google.protobuf."
DESCRIPTOR.message(_D + "FileDescriptorProto", (1, "name", "string"), (2, "package", "string"), (3, "dependency", "string", True),
                   (4, "message_type", "message", True, _D + "DescriptorProto"), (5, "enum_type", "message", True, _D + "EnumDescriptorProto"),
                   (6, "service", "message", True, _D + "ServiceDescriptorProto"), (12, "syntax", "string"))
DESCRIPTOR.message(_D + "DescriptorProto", (1, "name", "string"), (2, "field", "message", True, _D + "FieldDescriptorProto"),
                   (3, "nested_type", "message", True, _D + "DescriptorProto"), (4, "enum_type", "message", True, _D + "EnumDescriptorProto"),
                   (7, "options", "message", False, _D + "MessageOptions"), (8, "oneof_decl", "message", True, _D + "OneofDescriptorProto"))
DESCRIPTOR.message(_D + "MessageOptions", (7, "map_entry", "bool"))
DESCRIPTOR.message(_D + "OneofDescriptorProto", (1, "name", "string"))
DESCRIPTOR.message(_D + "FieldDescriptorProto", (1, "name", "string"), (3, "number", "int32"), (4, "label", "int32"), (5, "type", "int32"),
                   (6, "type_name", "string"), (9, "oneof_index", "int32"), (10, "json_name", "string"), (17, "proto3_optional", "bool"))
DESCRIPTOR.message(_D + "EnumDescriptorProto", (1, "name", "string"), (2, "value", "message", True, _D + "EnumValueDescriptorProto"))
DESCRIPTOR.message(_D + "EnumValueDescriptorProto", (1, "name", "string"), (2, "number", "int32"))
DESCRIPTOR.message(_D + "ServiceDescriptorProto", (1, "name", "string"), (2, "method", "message", True, _D + "MethodDescriptorProto"))
DESCRIPTOR.message(_D + "MethodDescriptorProto", (1, "name", "string"), (2, "input_type", "string"), (3, "output_type", "string"),
                   (5, "client_streaming", "bool"), (6, "server_streaming", "bool"))


def file_descriptor(name: str, package: str, messages: list[dict], services: list[dict], enums: list[dict] | None = None,
                    dependencies: list[str] | None = None) -> bytes:
    """A FileDescriptorProto (for the simulators' reflection service), from plain dicts."""
    return DESCRIPTOR.encode(_D + "FileDescriptorProto", {"name": name, "package": package, "syntax": "proto3", "dependency": dependencies or [],
                                                         "message_type": messages, "service": services, "enum_type": enums or []})
