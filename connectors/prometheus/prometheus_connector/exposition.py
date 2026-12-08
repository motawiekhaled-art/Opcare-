"""Prometheus text exposition format 0.0.4 and OpenMetrics 1.0 text format: parsing, histogram quantiles.

Opcare's own code on the standard library. Both formats are read the same way; OpenMetrics differences handled:
time stamps in seconds (0.0.4: milliseconds), # UNIT, # EOF, exemplars after " # ", the _created / _info / stateset
conventions and counter families named without _total.
"""
from __future__ import annotations

import gzip
import math
import re
import zlib
from dataclasses import dataclass, field

MAX_BYTES = 64 * 2 ** 20
NAME = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:]*")
LABEL = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")
TYPES = {"counter", "gauge", "histogram", "gaugehistogram", "summary", "info", "stateset", "unknown", "untyped"}
SUFFIXES = ("_total", "_created", "_bucket", "_count", "_sum", "_gcount", "_gsum", "_info")


class ParseError(ValueError):
    pass


@dataclass
class Sample:
    name: str
    labels: dict
    value: float
    ts: float | None = None            # seconds since the epoch


@dataclass
class Family:
    name: str
    type: str = "unknown"
    help: str = ""
    unit: str = ""
    samples: list[Sample] = field(default_factory=list)


@dataclass
class Exposition:
    format: str                          # "openmetrics" | "prometheus"
    families: dict[str, Family]
    size: int = 0

    def samples(self) -> list[Sample]:
        return [s for f in self.families.values() for s in f.samples]

    def family_of(self, sample_name: str) -> Family | None:
        if sample_name in self.families:
            return self.families[sample_name]
        for suf in SUFFIXES:
            if sample_name.endswith(suf) and sample_name[:-len(suf)] in self.families:
                return self.families[sample_name[:-len(suf)]]
        return None


def unpack(body: bytes, encoding: str = "") -> bytes:
    enc = (encoding or "").lower()
    if "gzip" in enc or body[:2] == b"\x1f\x8b":
        d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    elif "deflate" in enc:
        d = zlib.decompressobj()
    else:
        return body
    out = d.decompress(body, MAX_BYTES + 1)
    if len(out) > MAX_BYTES:
        raise ParseError(f"more than {MAX_BYTES} bytes after decompression")
    return out


def _value(text: str) -> float:
    t = text.strip()
    low = t.lower()
    if low in ("nan",):
        return math.nan
    if low in ("+inf", "inf"):
        return math.inf
    if low == "-inf":
        return -math.inf
    try:
        return float(t)
    except ValueError:
        raise ParseError(f"'{t[:40]}' is not a number") from None


def _unescape(s: str, quotes: bool) -> str:
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            n = s[i + 1]
            out.append({"\\": "\\", "n": "\n", '"': '"'}.get(n, "\\" + n) if (quotes or n != '"') else "\\" + n)
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _labels(line: str, i: int) -> tuple[dict, int]:
    """line[i] == '{' -> (labels, index after '}')."""
    labels: dict = {}
    i += 1
    while True:
        while i < len(line) and line[i] in " \t":
            i += 1
        if i < len(line) and line[i] == "}":
            return labels, i + 1
        m = LABEL.match(line, i)
        if not m:
            raise ParseError(f"bad label name at column {i + 1}")
        name, i = m.group(0), m.end()
        while i < len(line) and line[i] in " \t":
            i += 1
        if line[i:i + 2] != '="':
            raise ParseError(f"label {name}: expected =\"")
        i += 2
        val = []
        while True:
            if i >= len(line):
                raise ParseError(f"label {name}: unterminated value")
            c = line[i]
            if c == "\\" and i + 1 < len(line):
                val.append({"\\": "\\", "n": "\n", '"': '"'}.get(line[i + 1], "\\" + line[i + 1]))
                i += 2
                continue
            if c == '"':
                i += 1
                break
            val.append(c)
            i += 1
        if name in labels:
            raise ParseError(f"label {name} given twice")
        labels[name] = "".join(val)
        while i < len(line) and line[i] in " \t":
            i += 1
        if i < len(line) and line[i] == ",":
            i += 1
        elif i < len(line) and line[i] == "}":
            return labels, i + 1
        else:
            raise ParseError("expected , or } after a label")


def parse(body: bytes | str, content_type: str = "") -> Exposition:
    text = body.decode("utf-8") if isinstance(body, bytes) else body
    om = "openmetrics" in content_type.lower() or text.rstrip().endswith("# EOF")
    fams: dict[str, Family] = {}
    current: Family | None = None
    eof = False

    def family(name: str) -> Family:
        f = fams.get(name)
        if f is None:
            f = fams[name] = Family(name)
        return f

    for n, raw in enumerate(text.split("\n"), 1):
        line = raw.rstrip("\r")
        if not line.strip():
            continue
        if eof:
            raise ParseError(f"line {n}: content after # EOF")
        try:
            if line.startswith("#"):
                parts = line.split(None, 3)
                if line.strip() == "# EOF":
                    eof = True
                    continue
                if len(parts) >= 3 and parts[1] in ("HELP", "TYPE", "UNIT"):
                    f = family(parts[2])
                    rest = parts[3] if len(parts) > 3 else ""
                    if parts[1] == "HELP":
                        f.help = _unescape(rest, om)
                    elif parts[1] == "TYPE":
                        t = rest.strip().lower()
                        if t not in TYPES:
                            raise ParseError(f"unknown metric type '{t}'")
                        f.type = "unknown" if t == "untyped" else t
                    else:
                        f.unit = rest.strip()
                    current = f
                continue                                            # other comments are ignored
            m = NAME.match(line)
            if not m:
                raise ParseError("expected a metric name")
            name, i = m.group(0), m.end()
            labels: dict = {}
            if i < len(line) and line[i] == "{":
                labels, i = _labels(line, i)
            rest = line[i:].strip()
            if " # " in rest:                                       # OpenMetrics exemplar
                rest = rest.split(" # ", 1)[0].strip()
            vals = rest.split()
            if not vals or len(vals) > 2:
                raise ParseError("expected a value and an optional time stamp")
            value = _value(vals[0])
            ts = None
            if len(vals) == 2:
                ts = float(vals[1]) if om else float(vals[1]) / 1000
            f = current if current is not None and (name == current.name or
                                                    (name.startswith(current.name) and name[len(current.name):] in SUFFIXES)) else None
            if f is None:
                f = fams.get(name) or next((fams[name[:-len(s)]] for s in SUFFIXES if name.endswith(s) and name[:-len(s)] in fams), None)
                if f is None:
                    f = family(name)
                current = f
            f.samples.append(Sample(name, labels, value, ts))
        except ParseError as e:
            raise ParseError(f"line {n}: {e}") from None
    return Exposition("openmetrics" if om else "prometheus", fams, len(text))


def matches(s: Sample, want: dict | None) -> bool:
    return all(s.labels.get(k, "") == str(v) for k, v in (want or {}).items())


def histogram_quantile(q: float, buckets: list[tuple[float, float]]) -> float | None:
    """Prometheus' histogram_quantile on one histogram: buckets [(le, cumulative count)] -> the q-quantile,
    by linear interpolation inside the bucket that holds it (the +Inf bucket answers the largest finite bound)."""
    b = sorted(buckets)
    if len(b) < 2 or b[-1][0] != math.inf:
        return None
    total = b[-1][1]
    if total == 0 or math.isnan(total):
        return None
    rank = q * total
    prev_le, prev_c = 0.0, 0.0
    for le, c in b:
        if c >= rank:
            if le == math.inf:
                return b[-2][0]
            if prev_le == 0.0 and le <= 0:
                return le
            return prev_le + (le - prev_le) * ((rank - prev_c) / (c - prev_c) if c > prev_c else 0)
        prev_le, prev_c = le, c
    return b[-2][0]
