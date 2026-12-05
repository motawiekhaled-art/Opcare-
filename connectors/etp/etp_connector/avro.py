"""Avro binary encoding (Apache Avro 1.x specification), Opcare's own code, driven by the ETP 1.2 schemas in
etp12.avsc.json (named types from the Energistics ETP 1.2 Avro schema, Apache License 2.0, © Energistics).

Values: records are dicts (missing fields take their schema default), arrays are lists, maps are dicts with string
keys, enums are their symbol, fixed and bytes are bytes. A union value is either a plain Python value (the branch is
inferred: None, bool, int -> long, float -> double, str, bytes, dict -> the first record branch) or an explicit
(branch_type, value) tuple, e.g. ("int", 5) or ("Energistics.Etp.v12.Datatypes.ArrayOfDouble", {"values": [..]}).
Decoding returns unions as their plain value, or (branch, value) when `tag_unions` is set.
"""
from __future__ import annotations

import json
import pathlib
import struct

SCHEMAS: dict[str, dict] = json.loads((pathlib.Path(__file__).with_name("etp12.avsc.json")).read_text())
PRIMITIVES = {"null", "boolean", "int", "long", "float", "double", "bytes", "string"}


class AvroError(ValueError):
    pass


# ------------------------------------------------------------------------------------------------------ encoding
def _zigzag(n: int) -> bytes:
    n = (n << 1) ^ (n >> 63)
    out = bytearray()
    while n & ~0x7F:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    out.append(n)
    return bytes(out)


def _type_name(t) -> str:
    if isinstance(t, str):
        return t
    if isinstance(t, dict):
        return t.get("type") if t.get("type") in ("array", "map") else t.get("name", t.get("type"))
    return "union"


def _resolve(t):
    if isinstance(t, str) and t not in PRIMITIVES:
        try:
            return SCHEMAS[t]
        except KeyError:
            raise AvroError(f"unknown Avro type {t}") from None
    return t


def _branch(union: list, v):
    if isinstance(v, tuple) and len(v) == 2 and isinstance(v[0], str):
        for i, b in enumerate(union):
            if _type_name(b) == v[0] or (isinstance(b, str) and b.rsplit(".", 1)[-1] == v[0]):
                return i, v[1]
        raise AvroError(f"no union branch {v[0]} in {union}")
    order = []
    if v is None:
        order = ["null"]
    elif isinstance(v, bool):
        order = ["boolean"]
    elif isinstance(v, int):
        order = ["long", "int", "double", "float"]
    elif isinstance(v, float):
        order = ["double", "float"]
    elif isinstance(v, str):
        order = ["string"]
    elif isinstance(v, (bytes, bytearray)):
        order = ["bytes"]
    names = [_type_name(b) for b in union]
    for o in order:
        if o in names:
            return names.index(o), v
    if isinstance(v, dict):
        for i, b in enumerate(union):
            r = _resolve(b)
            if isinstance(r, dict) and r.get("type") == "record":
                return i, v
    raise AvroError(f"cannot place {v!r} in union {names}")


def encode(t, v, out: bytearray) -> None:
    if isinstance(t, list):
        i, val = _branch(t, v)
        out += _zigzag(i)
        encode(t[i], val, out)
        return
    t = _resolve(t)
    kind = t if isinstance(t, str) else t["type"]
    if kind == "null":
        return
    if kind == "boolean":
        out.append(1 if v else 0)
    elif kind in ("int", "long"):
        out += _zigzag(int(v))
    elif kind == "float":
        out += struct.pack("<f", v)
    elif kind == "double":
        out += struct.pack("<d", v)
    elif kind == "bytes":
        out += _zigzag(len(v)) + bytes(v)
    elif kind == "string":
        b = v.encode("utf-8")
        out += _zigzag(len(b)) + b
    elif kind == "fixed":
        if len(v) != t["size"]:
            raise AvroError(f"{t['name']}: {t['size']} bytes expected")
        out += bytes(v)
    elif kind == "enum":
        try:
            out += _zigzag(t["symbols"].index(v))
        except ValueError:
            raise AvroError(f"{t['name']}: no symbol {v!r}") from None
    elif kind == "array":
        if v:
            out += _zigzag(len(v))
            for x in v:
                encode(t["items"], x, out)
        out.append(0)
    elif kind == "map":
        if v:
            out += _zigzag(len(v))
            for k, x in v.items():
                encode("string", k, out)
                encode(t["values"], x, out)
        out.append(0)
    elif kind in ("record", "error"):
        for f in t["fields"]:
            if f["name"] in v:
                val = v[f["name"]]
            elif "default" in f:
                val = f["default"]
            elif isinstance(f["type"], list) and "null" in f["type"]:
                val = None
            else:
                raise AvroError(f"{t['name']}: field {f['name']} is required")
            try:
                encode(f["type"], val, out)
            except AvroError as exc:
                raise AvroError(f"{t['name']}.{f['name']}: {exc}") from None
    else:
        raise AvroError(f"unsupported Avro type {kind}")


def dumps(type_name: str, value: dict) -> bytes:
    out = bytearray()
    encode(type_name, value, out)
    return bytes(out)


# ------------------------------------------------------------------------------------------------------ decoding
class Reader:
    def __init__(self, data: bytes, tag_unions: bool = False):
        self.d, self.i, self.tag = memoryview(data), 0, tag_unions

    def long(self) -> int:
        shift = n = 0
        while True:
            if self.i >= len(self.d):
                raise AvroError("truncated Avro data")
            b = self.d[self.i]
            self.i += 1
            n |= (b & 0x7F) << shift
            if not b & 0x80:
                break
            shift += 7
            if shift > 70:
                raise AvroError("bad varint")
        return (n >> 1) ^ -(n & 1)

    def take(self, n: int) -> bytes:
        if n < 0 or self.i + n > len(self.d):
            raise AvroError("truncated Avro data")
        b = bytes(self.d[self.i:self.i + n])
        self.i += n
        return b

    def read(self, t):
        if isinstance(t, list):
            i = self.long()
            if not 0 <= i < len(t):
                raise AvroError("bad union index")
            v = self.read(t[i])
            return (_type_name(t[i]), v) if self.tag else v
        t = _resolve(t)
        kind = t if isinstance(t, str) else t["type"]
        if kind == "null":
            return None
        if kind == "boolean":
            return self.take(1) != b"\x00"
        if kind in ("int", "long"):
            return self.long()
        if kind == "float":
            return struct.unpack("<f", self.take(4))[0]
        if kind == "double":
            return struct.unpack("<d", self.take(8))[0]
        if kind == "bytes":
            return self.take(self.long())
        if kind == "string":
            return self.take(self.long()).decode("utf-8")
        if kind == "fixed":
            return self.take(t["size"])
        if kind == "enum":
            i = self.long()
            if not 0 <= i < len(t["symbols"]):
                raise AvroError(f"{t['name']}: bad enum index {i}")
            return t["symbols"][i]
        if kind in ("array", "map"):
            out = [] if kind == "array" else {}
            while True:
                n = self.long()
                if n == 0:
                    return out
                if n < 0:
                    n = -n
                    self.long()                       # block size in bytes
                for _ in range(n):
                    if kind == "array":
                        out.append(self.read(t["items"]))
                    else:
                        k = self.read("string")
                        out[k] = self.read(t["values"])
        if kind in ("record", "error"):
            return {f["name"]: self.read(f["type"]) for f in t["fields"]}
        raise AvroError(f"unsupported Avro type {kind}")


def loads(type_name: str, data: bytes, offset: int = 0, tag_unions: bool = False) -> tuple[dict, int]:
    r = Reader(data, tag_unions)
    r.i = offset
    return r.read(type_name), r.i


# ------------------------------------------------------------------------------------------------------ ETP messages
HEADER = "Energistics.Etp.v12.Datatypes.MessageHeader"
BY_ID: dict[tuple[int, int], str] = {(s["protocol"], s["messageType"]): n for n, s in SCHEMAS.items() if "protocol" in s}
BY_NAME: dict[str, str] = {n.rsplit(".", 1)[-1]: n for n in BY_ID.values()}


def message(name: str, body: dict, message_id: int, correlation_id: int = 0, flags: int = 0x2) -> bytes:
    full = BY_NAME[name]
    s = SCHEMAS[full]
    return dumps(HEADER, {"protocol": s["protocol"], "messageType": s["messageType"], "correlationId": correlation_id,
                          "messageId": message_id, "messageFlags": flags}) + dumps(full, body)


def parse_message(data: bytes, tag_unions: bool = False) -> tuple[dict, str | None, dict | None]:
    """-> (header, message name or None if unknown, body or None)."""
    header, i = loads(HEADER, data)
    if header["messageFlags"] & 0x20:                       # a header extension follows (not used by ETP 1.2 stores)
        raise AvroError("ETP header extensions are not supported")
    name = BY_ID.get((header["protocol"], header["messageType"]))
    if name is None:
        return header, None, None
    body, _ = loads(name, data, i, tag_unions)
    return header, name.rsplit(".", 1)[-1], body
