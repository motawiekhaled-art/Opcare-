"""NETCONF (RFC 6241 / 6242) message layer: end-of-message (1.0) and chunked (1.1) framing, hello, RPCs, subtree
filters built from schema-node paths, and evaluation of those paths on replies.

Paths use the RESTCONF / gNMI convention: a module name (or a prefix from the connection's namespace map) on the first
node and wherever the namespace changes, list entries selected by key predicates:
    /ietf-interfaces:interfaces/interface[name='ge-0/0/1']/statistics/in-octets
Module names are turned into namespaces with the device's hello (capability URIs carry ?module=...).
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

NC = "urn:ietf:params:xml:ns:netconf:base:1.0"
NOTIF = "urn:ietf:params:xml:ns:netconf:notification:1.0"
EOM = b"]]>]]>"
BASE10, BASE11 = "urn:ietf:params:netconf:base:1.0", "urn:ietf:params:netconf:base:1.1"
MAX_FRAME = 256 * 2 ** 20


class NetconfError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# ------------------------------------------------------------------ framing
class Framer:
    """Incremental decoder: feed bytes, get complete messages. chunked=False: ]]>]]> delimited (base:1.0)."""

    def __init__(self, limit: int = MAX_FRAME):
        self.buf = b""
        self.chunked = False
        self.limit = limit

    def feed(self, data: bytes) -> list[bytes]:
        self.buf += data
        if len(self.buf) > self.limit:
            raise NetconfError("PROTOCOL_ERROR", f"NETCONF message larger than {self.limit} bytes")
        out = []
        while True:
            msg = self._one()
            if msg is None:
                return out
            out.append(msg)

    def _one(self) -> bytes | None:
        if not self.chunked:
            i = self.buf.find(EOM)
            if i < 0:
                return None
            msg, self.buf = self.buf[:i], self.buf[i + len(EOM):]
            return msg
        parts, pos = [], 0
        while True:
            m = re.match(rb"\n#(\d+|#)\n", self.buf[pos:pos + 13])
            if not m:
                head = self.buf[pos:pos + 13]
                if len(head) >= 13 or not re.fullmatch(rb"(\n(#(\d{1,10}|#)?)?)?", head):   # not even the start of a header
                    raise NetconfError("PROTOCOL_ERROR", "bad NETCONF 1.1 chunk header")
                return None
            if m.group(1) == b"#":
                msg, self.buf = b"".join(parts), self.buf[pos + m.end():]
                return msg
            n = int(m.group(1))
            if n < 1 or n > 4294967295:
                raise NetconfError("PROTOCOL_ERROR", "bad chunk size")
            start = pos + m.end()
            if len(self.buf) < start + n:
                return None
            parts.append(self.buf[start:start + n])
            pos = start + n


def frame(msg: bytes, chunked: bool) -> bytes:
    return b"\n#%d\n%s\n##\n" % (len(msg), msg) if chunked else msg + EOM


# ------------------------------------------------------------------ hello and RPCs
def hello(caps: list[str], session_id: int | None = None) -> bytes:
    c = "".join(f"<capability>{_esc(x)}</capability>" for x in caps)
    sid = f"<session-id>{session_id}</session-id>" if session_id is not None else ""
    return f'<?xml version="1.0" encoding="UTF-8"?><hello xmlns="{NC}"><capabilities>{c}</capabilities>{sid}</hello>'.encode()


def parse_hello(msg: bytes) -> tuple[list[str], int | None]:
    root = safe_xml(msg)
    if local(root.tag) != "hello":
        raise NetconfError("PROTOCOL_ERROR", "the first message is not a hello")
    caps = [(c.text or "").strip() for c in root.iter() if local(c.tag) == "capability"]
    sid = next((int(e.text) for e in root.iter() if local(e.tag) == "session-id" and (e.text or "").strip().isdigit()), None)
    return caps, sid


def modules(caps: list[str]) -> dict[str, tuple[str, str | None]]:
    """capabilities -> {module name: (namespace, revision)} (RFC 6020 5.6.4 capability URIs)."""
    out = {}
    for c in caps:
        if "module=" in c:
            ns, _, q = c.partition("?")
            params = dict(p.partition("=")[::2] for p in q.split("&"))
            if params.get("module"):
                out[params["module"]] = (ns, params.get("revision"))
    return out


def rpc(msg_id: int, body: str) -> bytes:
    return f'<?xml version="1.0" encoding="UTF-8"?><rpc message-id="{msg_id}" xmlns="{NC}">{body}</rpc>'.encode()


def safe_xml(data: bytes) -> ET.Element:
    head = data[:4096].lower()
    if b"<!doctype" in head or b"<!entity" in head:
        raise NetconfError("PROTOCOL_ERROR", "XML with a DOCTYPE / ENTITY is refused")
    try:
        return ET.fromstring(data)
    except ET.ParseError as e:
        raise NetconfError("PROTOCOL_ERROR", f"not XML: {e}") from None


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def ns_of(tag: str) -> str:
    return tag[1:].split("}", 1)[0] if tag.startswith("{") else ""


def rpc_reply(msg: bytes) -> ET.Element:
    """A reply -> its root; raises NetconfError for <rpc-error> with severity error."""
    root = safe_xml(msg)
    if local(root.tag) != "rpc-reply":
        raise NetconfError("PROTOCOL_ERROR", f"expected rpc-reply, got {local(root.tag)}")
    for err in root.iter(f"{{{NC}}}rpc-error"):
        sev = err.findtext(f"{{{NC}}}error-severity") or "error"
        if sev != "warning":
            tag = err.findtext(f"{{{NC}}}error-tag") or "error"
            text = (err.findtext(f"{{{NC}}}error-message") or "").strip()
            code = "AUTH_FAILED" if tag == "access-denied" else "OP_UNSUPPORTED" if tag in ("operation-not-supported", "unknown-element") \
                else "ADDR_INVALID" if tag in ("invalid-value", "bad-element", "unknown-namespace", "data-missing") else "PROTOCOL_ERROR"
            raise NetconfError(code, f"rpc-error {tag}: {text}"[:300])
    return root


# ------------------------------------------------------------------ paths
STEP = re.compile(r"^(?:(?P<prefix>[A-Za-z_][A-Za-z0-9_.-]*):)?(?P<name>[A-Za-z_][A-Za-z0-9_.-]*)(?P<preds>(\[[^\]]*\])*)$")
PRED = re.compile(r"\[\s*(?:(?P<pp>[A-Za-z_][A-Za-z0-9_.-]*):)?(?P<key>[A-Za-z_][A-Za-z0-9_.-]*)\s*=\s*(?P<q>['\"])(?P<val>.*?)(?P=q)\s*\]")


@dataclass
class Step:
    ns: str
    name: str
    keys: list[tuple[str, str, str]] = field(default_factory=list)      # (namespace, key leaf, value)


def split_path(path: str) -> list[str]:
    out, cur, depth, q = [], "", 0, None
    for ch in path.strip():
        if q:
            cur += ch
            if ch == q:
                q = None
            continue
        if ch in "'\"" and depth:
            q = ch
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
        if ch == "/" and depth == 0:
            if cur:
                out.append(cur)
            cur = ""
            continue
        cur += ch
    if cur:
        out.append(cur)
    return out


def parse_path(path: str, resolve) -> list[Step]:
    """resolve(prefix) -> namespace (module name or configured prefix); raises NetconfError for unknown ones."""
    steps, ns = [], None
    for raw in split_path(path):
        m = STEP.match(raw)
        if not m:
            raise NetconfError("ADDR_INVALID", f"bad path step '{raw}'")
        if m.group("prefix"):
            ns = resolve(m.group("prefix"))
        if ns is None:
            raise NetconfError("ADDR_INVALID", "the first step of a path needs a module name, e.g. /ietf-interfaces:interfaces")
        keys = [(resolve(p.group("pp")) if p.group("pp") else ns, p.group("key"), p.group("val")) for p in PRED.finditer(m.group("preds") or "")]
        if (m.group("preds") or "") and not keys:
            raise NetconfError("ADDR_INVALID", f"bad predicate in '{raw}' (use [key='value'])")
        steps.append(Step(ns, m.group("name"), keys))
    if not steps:
        raise NetconfError("ADDR_INVALID", "empty path")
    return steps


def filter_xml(paths: list[list[Step]]) -> str:
    """Several paths -> one subtree filter (RFC 6241 6): containment nodes, content-match nodes for list keys, and an
    empty selection node at the end of each path (which selects everything below it)."""
    class Node:
        def __init__(self):
            self.children: dict[tuple, "Node"] = {}
            self.select = False

    root = Node()
    for steps in paths:
        node = root
        for s in steps:
            if node.select:
                break                                                     # an ancestor already selects all of it
            node = node.children.setdefault((s.ns, s.name, tuple(s.keys)), Node())
        else:
            node.select, node.children = True, {}

    def emit(node: Node, parent_ns: str | None) -> str:
        out = []
        for (ns, name, keys), child in node.children.items():
            attr = f' xmlns="{ns}"' if ns != parent_ns else ""
            if child.select and not keys:
                out.append(f"<{name}{attr}/>")
                continue
            match = "".join(f"<{k}{_xmlns(kns, ns)}>{_esc(v)}</{k}>" for kns, k, v in keys)
            out.append(f"<{name}{attr}>{match}{emit(child, ns)}</{name}>")
        return "".join(out)
    return emit(root, None)


def _xmlns(ns: str, parent: str) -> str:
    return "" if ns == parent else f' xmlns="{ns}"'


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def select(data: ET.Element, steps: list[Step]) -> list[ET.Element]:
    """The nodes a path selects in a <data> element."""
    cur = [data]
    for s in steps:
        nxt = []
        for e in cur:
            for c in e:
                if c.tag == f"{{{s.ns}}}{s.name}" and all((c.findtext(f"{{{kns}}}{k}") or "").strip() == v for kns, k, v in s.keys):
                    nxt.append(c)
        cur = nxt
        if not cur:
            return []
    return cur


def key_guess(e: ET.Element) -> tuple[str, str] | None:
    """For browsing a list entry without its YANG: the leaf that most likely is its key."""
    leaves = [(local(c.tag), (c.text or "").strip()) for c in e if not len(c) and (c.text or "").strip()]
    for want in ("name", "id", "index", "key", "if-index", "slot", "port"):
        for k, v in leaves:
            if k == want:
                return k, v
    return leaves[0] if leaves else None
