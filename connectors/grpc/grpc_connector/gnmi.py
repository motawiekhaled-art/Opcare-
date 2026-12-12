"""gNMI (OpenConfig gRPC Network Management Interface, gnmi.proto 0.7–0.10), Opcare's own message definitions (field
numbers from gnmi.proto) and helpers: path text <-> Path messages, TypedValue -> Python values, notifications ->
(path, value, time) leaves (JSON / JSON_IETF containers flattened into leaf paths). Only Capabilities, Get and
Subscribe are defined; Set is not — the connector cannot write.
"""
from __future__ import annotations

import json
import re

from . import protobuf as pb

SERVICE = "gnmi.gNMI"
ENCODINGS = {0: "JSON", 1: "BYTES", 2: "PROTO", 3: "ASCII", 4: "JSON_IETF"}
G = pb.Registry()
_ = ".gnmi."
G.enum(_ + "Encoding", ENCODINGS)
G.enum(_ + "SubscriptionMode", {0: "TARGET_DEFINED", 1: "ON_CHANGE", 2: "SAMPLE"})
G.enum(_ + "ListMode", {0: "STREAM", 1: "ONCE", 2: "POLL"})
G.enum(_ + "DataType", {0: "ALL", 1: "CONFIG", 2: "STATE", 3: "OPERATIONAL"})
G.message(_ + "Path", (1, "element", "string", True), (2, "origin", "string"), (3, "elem", "message", True, _ + "PathElem"), (4, "target", "string"))
G.message(_ + "PathElem", (1, "name", "string"), (2, "key", "message", True, _ + "PathElem.KeyEntry"))
G.message(_ + "PathElem.KeyEntry", (1, "key", "string"), (2, "value", "string"), map_entry=True)
G.message(_ + "TypedValue", (1, "string_val", "string", False, None, "value"), (2, "int_val", "int64", False, None, "value"),
          (3, "uint_val", "uint64", False, None, "value"), (4, "bool_val", "bool", False, None, "value"), (5, "bytes_val", "bytes", False, None, "value"),
          (6, "float_val", "float", False, None, "value"), (7, "decimal_val", "message", False, _ + "Decimal64", "value"),
          (8, "leaflist_val", "message", False, _ + "ScalarArray", "value"), (9, "any_val", "message", False, _ + "Any", "value"),
          (10, "json_val", "bytes", False, None, "value"), (11, "json_ietf_val", "bytes", False, None, "value"),
          (12, "ascii_val", "string", False, None, "value"), (13, "proto_bytes", "bytes", False, None, "value"),
          (14, "double_val", "double", False, None, "value"))
G.message(_ + "Decimal64", (1, "digits", "int64"), (2, "precision", "uint32"))
G.message(_ + "ScalarArray", (1, "element", "message", True, _ + "TypedValue"))
G.message(_ + "Any", (1, "type_url", "string"), (2, "value", "bytes"))
G.message(_ + "Update", (1, "path", "message", False, _ + "Path"), (3, "val", "message", False, _ + "TypedValue"), (4, "duplicates", "uint32"))
G.message(_ + "Notification", (1, "timestamp", "int64"), (2, "prefix", "message", False, _ + "Path"),
          (4, "update", "message", True, _ + "Update"), (5, "delete", "message", True, _ + "Path"), (6, "atomic", "bool"))
G.message(_ + "Subscription", (1, "path", "message", False, _ + "Path"), (2, "mode", "enum", False, _ + "SubscriptionMode"),
          (3, "sample_interval", "uint64"), (4, "suppress_redundant", "bool"), (5, "heartbeat_interval", "uint64"))
G.message(_ + "SubscriptionList", (1, "prefix", "message", False, _ + "Path"), (2, "subscription", "message", True, _ + "Subscription"),
          (5, "mode", "enum", False, _ + "ListMode"), (6, "allow_aggregation", "bool"), (8, "encoding", "enum", False, _ + "Encoding"),
          (9, "updates_only", "bool"))
G.message(_ + "Poll")
G.message(_ + "SubscribeRequest", (1, "subscribe", "message", False, _ + "SubscriptionList", "request"), (3, "poll", "message", False, _ + "Poll", "request"))
G.message(_ + "Error", (1, "code", "uint32"), (2, "message", "string"))
G.message(_ + "SubscribeResponse", (1, "update", "message", False, _ + "Notification", "response"), (3, "sync_response", "bool", False, None, "response"),
          (4, "error", "message", False, _ + "Error", "response"))
G.message(_ + "GetRequest", (1, "prefix", "message", False, _ + "Path"), (2, "path", "message", True, _ + "Path"),
          (3, "type", "enum", False, _ + "DataType"), (5, "encoding", "enum", False, _ + "Encoding"))
G.message(_ + "GetResponse", (1, "notification", "message", True, _ + "Notification"))
G.message(_ + "CapabilityRequest")
G.message(_ + "ModelData", (1, "name", "string"), (2, "organization", "string"), (3, "version", "string"))
G.message(_ + "CapabilityResponse", (1, "supported_models", "message", True, _ + "ModelData"),
          (2, "supported_encodings", "enum", True, _ + "Encoding"), (3, "gNMI_version", "string"))

_ELEM = re.compile(r"([^/\[\]]+)((?:\[[^=\]]+=(?:[^\]\\]|\\.)*\])*)")
_KEY = re.compile(r"\[([^=\]]+)=((?:[^\]\\]|\\.)*)\]")


class PathError(ValueError):
    pass


def parse_path(text: str) -> dict:
    """'/interfaces/interface[name=Ethernet1]/state/counters' (optionally 'origin:/...') -> a Path dict."""
    origin = ""
    m = re.match(r"^([A-Za-z][\w-]*):(/.*)$", text)
    if m:
        origin, text = m.group(1), m.group(2)
    if not text.startswith("/"):
        raise PathError(f"'{text}': a gNMI path starts with /")
    elems, rest = [], text[1:]
    while rest:
        m = _ELEM.match(rest)
        if not m:
            raise PathError(f"'{text}': cannot read '{rest}'")
        e = {"name": m.group(1)}
        keys = {k: v.replace("\\]", "]").replace("\\\\", "\\") for k, v in _KEY.findall(m.group(2))}
        if keys:
            e["key"] = keys
        elems.append(e)
        rest = rest[m.end():]
        if rest and not rest.startswith("/"):
            raise PathError(f"'{text}': cannot read '{rest}'")
        rest = rest[1:]
    return {"elem": elems, **({"origin": origin} if origin else {})}


def path_text(p: dict | None, prefix: dict | None = None, origin: bool = False) -> str:
    parts = []
    for src in (prefix or {}, p or {}):
        for e in src.get("elem") or [{"name": x} for x in src.get("element", [])]:
            keys = "".join(f"[{k}={str(v).replace(chr(93), chr(92) + chr(93))}]" for k, v in sorted((e.get("key") or {}).items()))
            parts.append(e.get("name", "") + keys)
    o = (prefix or {}).get("origin") or (p or {}).get("origin") or ""
    return (f"{o}:" if origin and o else "") + "/" + "/".join(parts)


def typed_value(tv: dict):
    """A TypedValue as a Python value; JSON values as decoded JSON (possibly a container)."""
    if not tv:
        return None
    k = (tv.get("_oneof") or {}).get("value") or next((x for x in tv if x != "_oneof"), None)
    v = tv.get(k)
    if k == "decimal_val":
        return v.get("digits", 0) / (10 ** v.get("precision", 0))
    if k == "leaflist_val":
        return [typed_value(e) for e in v.get("element", [])]
    if k in ("json_val", "json_ietf_val"):
        try:
            return json.loads(v)
        except ValueError:
            return v.decode("utf-8", "replace")
    if k == "any_val":
        return v.get("value", b"")
    return v


def _strip_module(name: str) -> str:
    return name.split(":", 1)[1] if ":" in name else name


def leaves(base: str, value) -> list[tuple[str, object]]:
    """JSON containers flattened into leaf paths (module prefixes like 'openconfig-interfaces:' dropped; lists of
    objects keyed by their first scalar 'name' / 'index' / 'id' member, as YANG lists are)."""
    out = []
    if isinstance(value, dict):
        for k, v in value.items():
            out += leaves(f"{base.rstrip('/')}/{_strip_module(k)}", v)
    elif isinstance(value, list) and value and all(isinstance(x, dict) for x in value):
        for x in value:
            key = next((k for k in ("name", "index", "id", "ifindex") if k in x and not isinstance(x[k], (dict, list))), None)
            if key is None:
                continue
            out += leaves(f"{base}[{key}={x[key]}]", {k: v for k, v in x.items()})
    else:
        out.append((base, value))
    return out


def notification_leaves(n: dict) -> list[tuple[str, object, int]]:
    """(path text, value, timestamp ns) for each updated leaf of a Notification; deletes give value None."""
    ts = n.get("timestamp", 0)
    out = []
    for u in n.get("update", []):
        base = path_text(u.get("path"), n.get("prefix"))
        out += [(p, v, ts) for p, v in leaves(base, typed_value(u.get("val") or {}))]
    for d in n.get("delete", []):
        out.append((path_text(d, n.get("prefix")), None, ts))
    return out


def typed(v) -> dict:
    """A Python value as a TypedValue (simulators)."""
    if isinstance(v, bool):
        return {"bool_val": v}
    if isinstance(v, int):
        return {"uint_val": v} if v >= 0 else {"int_val": v}
    if isinstance(v, float):
        return {"double_val": v}
    if isinstance(v, (dict, list)):
        return {"json_ietf_val": json.dumps(v).encode()}
    return {"string_val": str(v)}
