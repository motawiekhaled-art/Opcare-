"""GenICam GenApi node map (a reading subset): registers (IntReg, MaskedIntReg, FloatReg, StringReg, StructReg) and the
value nodes built on them (Integer, Float, Boolean, Enumeration, String, Converter, IntConverter, SwissKnife,
IntSwissKnife), with the GenApi formula language. Values are only read: nothing here writes to the device.

Opcare's own implementation, standard library only (XML parsed with entity and DTD declarations refused).
"""
from __future__ import annotations

import math
import re
import struct
import xml.etree.ElementTree as ET

REGISTER = {"IntReg", "MaskedIntReg", "FloatReg", "StringReg", "Register", "StructEntry"}
VALUE = {"Integer", "Float", "Boolean", "Enumeration", "String", "Converter", "IntConverter", "SwissKnife", "IntSwissKnife"}
FEATURE = REGISTER | VALUE | {"Command", "Category"}


class GenicamError(Exception):
    pass


# ------------------------------------------------------------------ formulas
TOKEN = re.compile(r"\s*(?:(0[xX][0-9a-fA-F]+)|(\d+\.\d*(?:[eE][-+]?\d+)?|\.\d+(?:[eE][-+]?\d+)?|\d+[eE][-+]?\d+|\d+)|"
                   r"([A-Za-z_][A-Za-z0-9_.]*)|(\*\*|<<|>>|<=|>=|<>|&&|\|\||[-+*/%&|^~!=<>?:(),]))")
BINARY = [("?",), ("||",), ("&&",), ("|",), ("^",), ("&",), ("=", "<>"), ("<", ">", "<=", ">="), ("<<", ">>"), ("+", "-"), ("*", "/", "%"), ("**",)]
FUNCS = {"SGN": lambda x: (x > 0) - (x < 0), "NEG": lambda x: -x, "ATAN": math.atan, "COS": math.cos, "SIN": math.sin, "TAN": math.tan,
         "ABS": abs, "EXP": math.exp, "LN": math.log, "LG": math.log10, "SQRT": math.sqrt, "TRUNC": math.trunc, "FLOOR": math.floor,
         "CEIL": math.ceil, "ASIN": math.asin, "ACOS": math.acos, "ROUND": lambda x, n=0: round(x, int(n))}


def tokens(text: str) -> list:
    out, i = [], 0
    text = text.strip()
    while i < len(text):
        m = TOKEN.match(text, i)
        if not m or m.end() == i:
            raise GenicamError(f"bad formula near '{text[i:i + 10]}'")
        hexn, num, name, op = m.groups()
        out.append(("n", int(hexn, 16)) if hexn else ("n", float(num) if any(c in num for c in ".eE") else int(num)) if num else
                   ("v", name) if name else ("o", op))
        i = m.end()
    return out


def evaluate(formula: str, variables: dict, integer: bool = False):
    """GenApi formula: C-like operators with '=' and '<>' for comparison, '**' for power, functions and PI / E."""
    toks = tokens(formula)
    pos = 0

    def peek():
        return toks[pos] if pos < len(toks) else ("e", None)

    def take():
        nonlocal pos
        if pos >= len(toks):
            raise GenicamError(f"formula ends early: {formula}")
        pos += 1
        return toks[pos - 1]

    def primary():
        k, v = take()
        if k == "n":
            return v
        if k == "v":
            up = v.upper()
            if up in FUNCS and peek() == ("o", "("):
                take()
                args = [expr(0)]
                while peek() == ("o", ","):
                    take()
                    args.append(expr(0))
                if take() != ("o", ")"):
                    raise GenicamError("missing ')'")
                return FUNCS[up](*args)
            if v in variables:
                return variables[v]
            if up == "PI":
                return math.pi
            if up == "E":
                return math.e
            raise GenicamError(f"unknown variable {v}")
        if (k, v) == ("o", "("):
            x = expr(0)
            if take() != ("o", ")"):
                raise GenicamError("missing ')'")
            return x
        if k == "o" and v in ("-", "+", "~", "!"):
            x = unary_operand()
            return -x if v == "-" else x if v == "+" else ~int(x) if v == "~" else int(not x)
        raise GenicamError(f"unexpected {v}")

    def unary_operand():
        x = primary()
        if peek() == ("o", "**"):                                         # ** binds tighter than unary minus
            take()
            x = x ** unary_operand()
        return x

    def binop(op, a, b):
        if op == "+":
            return a + b
        if op == "-":
            return a - b
        if op == "*":
            return a * b
        if op == "/":
            if b == 0:
                raise GenicamError("division by zero")
            return int(a / b) if integer and isinstance(a, int) and isinstance(b, int) else a / b
        if op == "%":
            return math.fmod(a, b) if isinstance(a, float) or isinstance(b, float) else int(math.fmod(a, b))
        if op == "**":
            return a ** b
        if op == "&":
            return int(a) & int(b)
        if op == "|":
            return int(a) | int(b)
        if op == "^":
            return int(a) ^ int(b)
        if op == "<<":
            return int(a) << int(b)
        if op == ">>":
            return int(a) >> int(b)
        if op == "&&":
            return int(bool(a) and bool(b))
        if op == "||":
            return int(bool(a) or bool(b))
        return int({"=": a == b, "<>": a != b, "<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op])

    def expr(level):
        if level >= len(BINARY):
            return unary_operand()
        ops = BINARY[level]
        if ops == ("?",):
            c = expr(level + 1)
            if peek() == ("o", "?"):
                take()
                a = expr(0)
                if take() != ("o", ":"):
                    raise GenicamError("missing ':'")
                b = expr(0)
                return a if c else b
            return c
        x = expr(level + 1)
        while peek()[0] == "o" and peek()[1] in ops:
            op = take()[1]
            y = expr(level + 1) if op != "**" else expr(level)
            x = binop(op, x, y)
        return x

    v = expr(0)
    if pos != len(toks):
        raise GenicamError(f"unexpected '{toks[pos][1]}'")
    return int(v) if integer else v


# ------------------------------------------------------------------ node map
def _num(text: str | None):
    if text is None:
        return None
    t = text.strip()
    return int(t, 16) if t.lower().startswith("0x") else float(t) if any(c in t for c in ".eE") and not t.lower().startswith("0x") else int(t)


class Node:
    def __init__(self, el: ET.Element, kind: str, name: str):
        self.kind, self.name = kind, name
        self.el = el
        self.display = el.findtext("{*}DisplayName") or name
        self.description = el.findtext("{*}Description") or el.findtext("{*}ToolTip") or ""
        self.visibility = el.findtext("{*}Visibility") or "Beginner"
        self.unit = el.findtext("{*}Unit") or ""
        self.access = el.findtext("{*}AccessMode") or ""
        self.parent: Node | None = None                                      # StructReg for a StructEntry

    def text(self, tag: str) -> str | None:
        v = self.el.findtext("{*}" + tag)
        if v is None and self.parent is not None:
            v = self.parent.el.findtext("{*}" + tag)
        return v.strip() if v is not None else None

    def all(self, tag: str) -> list[ET.Element]:
        out = self.el.findall("{*}" + tag)
        if not out and self.parent is not None:
            out = self.parent.el.findall("{*}" + tag)
        return out


def parse_xml(data: bytes) -> ET.Element:
    head = data[:4096].upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in data.upper():
        raise GenicamError("GenICam XML with DOCTYPE or ENTITY declarations is refused")
    try:
        return ET.fromstring(data)
    except ET.ParseError as e:
        raise GenicamError(f"bad GenICam XML: {e}") from None


class NodeMap:
    def __init__(self, data: bytes):
        root = parse_xml(data)
        self.model = root.get("ModelName", "")
        self.vendor = root.get("VendorName", "")
        self.schema = f"{root.get('SchemaMajorVersion', '?')}.{root.get('SchemaMinorVersion', '?')}"
        self.version = f"{root.get('MajorVersion', '?')}.{root.get('MinorVersion', '?')}.{root.get('SubMinorVersion', '?')}"
        self.nodes: dict[str, Node] = {}
        for el in root.iter():
            kind = el.tag.split("}")[-1]
            if kind in ("Group", "StructEntry"):                         # entries are taken with their StructReg
                continue
            if kind in FEATURE or kind in ("Port", "StructReg"):
                if kind == "StructReg":
                    for entry in el.findall("{*}StructEntry"):
                        n = Node(entry, "StructEntry", entry.get("Name"))
                        n.parent = Node(el, "StructReg", el.get("Comment") or "")
                        self.nodes[n.name] = n
                    continue
                name = el.get("Name")
                if name:
                    self.nodes[name] = Node(el, kind, name)

    def feature(self, name: str) -> Node:
        n = self.nodes.get(name)
        if n is None or n.kind not in FEATURE:
            raise KeyError(name)
        return n

    def children(self, category: str) -> list[Node]:
        c = self.nodes.get(category)
        if c is None or c.kind != "Category":
            return []
        return [self.nodes[x.text.strip()] for x in c.all("pFeature") if x.text and x.text.strip() in self.nodes]

    def readable(self, n: Node) -> bool:
        return n.kind in VALUE | REGISTER and n.kind != "Command"


class Reader:
    """Evaluates nodes against a device port; reads go through read(address, length) -> bytes (async), cached per cycle."""

    def __init__(self, nodemap: NodeMap, read):
        self.map, self.read_mem = nodemap, read
        self.cache: dict[tuple[int, int], bytes] = {}
        self.depth = 0

    def clear(self) -> None:
        self.cache.clear()

    async def _bytes(self, address: int, length: int) -> bytes:
        key = (address, length)
        if key not in self.cache:
            self.cache[key] = await self.read_mem(address, length)
        return self.cache[key]

    async def _ref(self, name: str):
        n = self.map.nodes.get(name.strip())
        if n is None:
            raise GenicamError(f"node {name} not found")
        return await self.value(n)

    async def _num_or_ref(self, n: Node, tag: str, default=None):
        v = n.text(tag)
        if v is not None:
            return _num(v)
        p = n.text("p" + tag)
        if p is not None:
            return await self._ref(p)
        return default

    async def _address(self, n: Node) -> int:
        a = 0
        for el in n.all("Address"):
            a += _num(el.text)
        for el in n.all("pAddress"):
            a += int(await self._ref(el.text))
        for el in n.all("IntSwissKnife"):                                  # an inline address formula
            a += int(await self.value(Node(el, "IntSwissKnife", "_address")))
        idx = n.all("pIndex")
        if idx:
            el = idx[0]
            off = _num(el.get("Offset")) if el.get("Offset") else (await self._ref(el.get("pOffset")) if el.get("pOffset") else 1)
            a += int(await self._ref(el.text)) * int(off)
        return a

    async def _raw_int(self, n: Node) -> tuple[int, int]:
        length = int(await self._num_or_ref(n, "Length", 4))
        data = await self._bytes(await self._address(n), length)
        big = (n.text("Endianess") or "LittleEndian") == "BigEndian"
        return int.from_bytes(data, "big" if big else "little"), length

    async def value(self, n: Node):
        self.depth += 1
        if self.depth > 64:
            self.depth = 0
            raise GenicamError(f"node references nested too deeply at {n.name}")
        try:
            return await self._value(n)
        finally:
            self.depth -= 1

    async def _value(self, n: Node):
        k = n.kind
        if k == "IntReg":
            raw, length = await self._raw_int(n)
            if (n.text("Sign") or "Unsigned") == "Signed" and raw >= 1 << (8 * length - 1):
                raw -= 1 << (8 * length)
            return raw
        if k in ("MaskedIntReg", "StructEntry"):
            raw, length = await self._raw_int(n)
            bits = 8 * length
            big = (n.text("Endianess") or "LittleEndian") == "BigEndian"
            bit = n.el.findtext("{*}Bit")
            if bit is not None:
                lsb = msb = int(bit)
            else:
                lsb, msb = int(n.el.findtext("{*}LSB") or 0), int(n.el.findtext("{*}MSB") or 0)
            width = abs(lsb - msb) + 1
            shift = bits - 1 - lsb if big else lsb
            v = (raw >> shift) & ((1 << width) - 1)
            if (n.el.findtext("{*}Sign") or "Unsigned") == "Signed" and v >= 1 << (width - 1):
                v -= 1 << width
            return v
        if k == "FloatReg":
            length = int(await self._num_or_ref(n, "Length", 4))
            data = await self._bytes(await self._address(n), length)
            big = (n.text("Endianess") or "LittleEndian") == "BigEndian"
            return struct.unpack((">" if big else "<") + ("f" if length == 4 else "d"), data)[0]
        if k in ("StringReg", "Register"):
            length = int(await self._num_or_ref(n, "Length", 4))
            data = await self._bytes(await self._address(n), length)
            return data.split(b"\x00", 1)[0].decode("latin-1").strip() if k == "StringReg" else data.hex()
        if k in ("Integer", "Float", "String"):
            v = n.text("Value")
            if v is not None:
                return v if k == "String" else _num(v) if k == "Integer" else float(_num(v))
            p = n.text("pValue")
            if p is None:
                raise GenicamError(f"{n.name} has no value")
            v = await self._ref(p)
            return int(v) if k == "Integer" else float(v) if k == "Float" else str(v)
        if k == "Boolean":
            v = await self._num_or_ref(n, "Value")
            on = _num(n.text("OnValue")) if n.text("OnValue") else 1
            return v == on
        if k == "Enumeration":
            v = await self._num_or_ref(n, "Value")
            for e in n.el.findall("{*}EnumEntry"):
                if _num(e.findtext("{*}Value")) == v:
                    return {"value": int(v), "entry": e.get("Name"), "display": e.findtext("{*}DisplayName") or e.get("Name")}
            return {"value": int(v), "entry": None, "display": str(v)}
        if k in ("SwissKnife", "IntSwissKnife"):
            variables = {}
            for el in n.el.findall("{*}pVariable"):
                variables[el.get("Name")] = await self._var(el.text)
            for el in n.el.findall("{*}Constant"):
                variables[el.get("Name")] = _num(el.text)
            for el in n.el.findall("{*}Expression"):
                variables[el.get("Name")] = evaluate(el.text, variables)
            return evaluate(n.el.findtext("{*}Formula"), variables, integer=k == "IntSwissKnife")
        if k in ("Converter", "IntConverter"):
            variables = {"TO": await self._var(n.text("pValue"))}
            for el in n.el.findall("{*}pVariable"):
                variables[el.get("Name")] = await self._var(el.text)
            for el in n.el.findall("{*}Constant"):
                variables[el.get("Name")] = _num(el.text)
            return evaluate(n.el.findtext("{*}FormulaFrom"), variables, integer=k == "IntConverter")
        raise GenicamError(f"{n.name}: a {k} has no value to read")

    async def _var(self, name: str):
        v = await self._ref(name)
        return v["value"] if isinstance(v, dict) else v

    async def get(self, name: str):
        """The value of a feature as published: numbers, strings, bools; an enumeration as its entry name."""
        try:
            n = self.map.feature(name)
        except KeyError:
            raise GenicamError(f"no feature {name}") from None
        return await self.value(n)
