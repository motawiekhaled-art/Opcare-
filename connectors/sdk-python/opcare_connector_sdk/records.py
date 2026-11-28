"""Turning records into tag values, shared by the sql, rest and file connectors (spec 15.11-15.13): JSON pointers
with array filters, column lookup in table rows, time stamps in the many forms databases, APIs and files use, and
conversion to the point's data type.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timezone, tzinfo
from decimal import Decimal
from typing import Any

from .core import Q

_FILTER = re.compile(r"^\[([^\[\]=]+)=([^\[\]]*)\]$")
TRUE = {"true", "1", "on", "yes", "y", "t", "active", "open", "running", "ok"}
FALSE = {"false", "0", "off", "no", "n", "f", "inactive", "closed", "stopped"}
QUALITY_WORDS = {"good": Q.GOOD, "ok": Q.GOOD, "valid": Q.GOOD, "uncertain": Q.UNCERTAIN, "questionable": Q.UNCERTAIN,
                 "bad": Q.BAD, "invalid": Q.BAD, "error": Q.BAD}


class RecordError(ValueError):
    pass


# ------------------------------------------------------------------ JSON pointer (RFC 6901) with array filters
def _segments(pointer: str) -> list[str]:
    if pointer in ("", "/"):
        return []
    if not pointer.startswith("/"):
        raise RecordError(f"'{pointer}' is not a JSON pointer (it starts with /)")
    return [s.replace("~1", "/").replace("~0", "~") for s in pointer[1:].split("/")]


def pointer_get(doc: Any, pointer: str) -> Any:
    """RFC 6901 pointer, plus: a segment [key=value] picks the first array element whose key equals value
    ([a=1,b=x] for several keys), and a negative index counts from the end. Raises KeyError when missing."""
    cur = doc
    for seg in _segments(pointer):
        m = _FILTER.match(seg)
        if m and isinstance(cur, list):
            conds = [c.split("=", 1) for c in seg[1:-1].split(",")]
            found = next((x for x in cur if isinstance(x, dict) and all(str(x.get(k.strip())) == v.strip() for k, v in conds)), None)
            if found is None:
                raise KeyError(seg)
            cur = found
        elif isinstance(cur, list):
            try:
                cur = cur[int(seg)]
            except (ValueError, IndexError):
                raise KeyError(seg) from None
        elif isinstance(cur, dict):
            if seg not in cur:
                raise KeyError(seg)
            cur = cur[seg]
        else:
            raise KeyError(seg)
    return cur


def escape(key: str) -> str:
    return str(key).replace("~", "~0").replace("/", "~1")


def leaves(doc: Any, prefix: str = "", max_items: int = 2000, key_hint: tuple = ("id", "name", "tag", "key", "code")) -> list[tuple[str, Any]]:
    """Every scalar under doc as (pointer, value), for browsing. Array elements that carry an id-like key are named
    with a filter ([id=...]) so the pointer keeps working when the array order changes."""
    out: list[tuple[str, Any]] = []

    def walk(x, p):
        if len(out) >= max_items:
            return
        if isinstance(x, dict):
            for k, v in x.items():
                walk(v, f"{p}/{escape(k)}")
        elif isinstance(x, list):
            for i, v in enumerate(x[:200]):
                key = next((k for k in key_hint if isinstance(v, dict) and isinstance(v.get(k), (str, int)) and
                            sum(1 for y in x if isinstance(y, dict) and y.get(k) == v.get(k)) == 1), None)
                walk(v, f"{p}/[{key}={v[key]}]" if key else f"{p}/{i}")
        else:
            out.append((p or "/", x))
    walk(doc, prefix)
    return out


# ------------------------------------------------------------------ table rows
def column(row: dict, name: str) -> tuple[bool, Any]:
    """Column value, matching names exactly first, then without regard to case (databases differ)."""
    if name in row:
        return True, row[name]
    low = name.lower()
    for k, v in row.items():
        if str(k).lower() == low:
            return True, v
    return False, None


def select(rows: list[dict], key_column: str, key: str) -> dict | None:
    for r in rows:
        ok, v = column(r, key_column)
        if ok and v is not None and str(v).strip() == str(key):
            return r
    return None


def quality_of(value: Any) -> int | None:
    """A quality column: OPC-style codes (192 good, 0 bad, 64 uncertain …) or words (good, bad, uncertain)."""
    if value is None:
        return None
    if isinstance(value, bool):
        return Q.GOOD if value else Q.BAD
    if isinstance(value, (int, Decimal)) or (isinstance(value, float) and value.is_integer()):
        v = int(value)
        return v if 0 <= v <= 255 else Q.UNCERTAIN
    return QUALITY_WORDS.get(str(value).strip().lower(), Q.UNCERTAIN)


# ------------------------------------------------------------------ time stamps
def _iso(dt: datetime) -> str:
    dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def parse_time(value: Any, fmt: str | None = None, tz: tzinfo | None = None) -> str | None:
    """A time stamp as databases, APIs and files give it -> ISO 8601 UTC, or None when there is none. Naive times
    are in `tz` (default UTC); numbers are Unix time in seconds, milliseconds or microseconds."""
    if value is None or value == "":
        return None
    zone = tz or timezone.utc
    if isinstance(value, datetime):
        return _iso(value if value.tzinfo else value.replace(tzinfo=zone))
    if isinstance(value, date):
        return _iso(datetime(value.year, value.month, value.day, tzinfo=zone))
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        x = float(value)
        x = x / 1e6 if x > 1e14 else x / 1e3 if x > 1e11 else x
        return _iso(datetime.fromtimestamp(x, timezone.utc))
    s = str(value).strip()
    if fmt:
        try:
            dt = datetime.strptime(s, fmt)
        except ValueError:
            raise RecordError(f"'{s}' does not match the time format '{fmt}'") from None
        return _iso(dt if dt.tzinfo else dt.replace(tzinfo=zone))
    if re.fullmatch(r"-?\d+(\.\d+)?", s):
        return parse_time(float(s), None, zone)
    try:
        iso_s = s.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso_s if "T" in iso_s else iso_s.replace(" ", "T", 1))
    except ValueError:
        raise RecordError(f"'{s}' is not a time stamp this connector knows (set a time format)") from None
    return _iso(dt if dt.tzinfo else dt.replace(tzinfo=zone))


# ------------------------------------------------------------------ data types
def _number(value: Any, decimal_sep: str) -> float:
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float, Decimal)):
        return float(value)
    s = str(value).strip().replace(" ", "").replace(" ", "")
    if decimal_sep == ",":
        s = s.replace(".", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        raise TypeError(f"'{value}' is not a number") from None


def coerce(value: Any, data_type: str, decimal_sep: str = ".") -> Any:
    """Record value -> point data type. Raises TypeError when it does not fit."""
    if value is None:
        raise TypeError("no value (NULL)")
    if data_type == "string":
        if isinstance(value, datetime):
            return _iso(value if value.tzinfo else value.replace(tzinfo=timezone.utc))
        if isinstance(value, (bytes, bytearray, memoryview)):
            return bytes(value).hex()
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, Decimal):
            return format(value, "f")
        if isinstance(value, (dict, list)):
            import json
            return json.dumps(value, separators=(",", ":"))[:4000]
        return str(value)
    if isinstance(value, (dict, list)):
        raise TypeError("an object or array, not a single value")
    if data_type == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float, Decimal)) and float(value) in (0.0, 1.0):
            return bool(value)
        s = str(value).strip().lower()
        if s in TRUE:
            return True
        if s in FALSE:
            return False
        raise TypeError(f"'{value}' is not on/off")
    if data_type in ("int", "enum"):
        x = _number(value, decimal_sep)
        if not x.is_integer():
            raise TypeError(f"'{value}' is not a whole number")
        return int(x)
    if data_type == "float":
        return _number(value, decimal_sep)
    raise TypeError(f"unknown data type {data_type}")
