"""Screens (roadmap 2.3): operator graphics and dashboards in the style of ISA-101 (high-performance HMI).

A screen is a canvas (default 1920 x 1080) of elements: symbols (pumps, valves, tanks, pipes, breakers, transformers,
gates, cameras, villas ...) and widgets (values, moving analog indicators, trends, KPI tiles, alarm lists, state texts,
buttons, frames, a clock). Elements take their live state from bindings: a tag, or (on a screen made for a template) a
role of the asset being shown, so one "pump station" screen serves every pump station. Labels have an Arabic
version. Every save is kept as a version (the last 30); an older version can be brought back.

The symbol and widget catalogue lives in the browser (web/hmi-symbols.js); here, the types and their bindable "slots"
so that a saved screen is always one the viewer can draw.
"""
from __future__ import annotations

import json
import re

from .services import ApiError

ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
EL_ID = re.compile(r"[A-Za-z0-9_-]{1,40}")
COLOR = re.compile(r"#[0-9A-Fa-f]{6}")
MAX_ELEMENTS = 3000
MAX_BYTES = 2_000_000

# type -> bindable slots (the viewer reads these names)
SYMBOLS = {
    "pump": ("running", "fault", "speed"), "fan": ("running", "fault", "speed"), "compressor": ("running", "fault"),
    "motor": ("running", "fault", "speed"), "valve": ("open", "closed", "position", "fault"), "control-valve": ("position", "fault"),
    "check-valve": (), "tank": ("level", "high", "low"), "basin": ("level", "high", "low"), "pipe": ("flowing",),
    "meter": ("value",), "sensor": ("value",), "breaker": ("closed", "tripped"), "transformer": ("load", "temperature", "fault"),
    "generator": ("running", "fault", "power"), "busbar": ("live",), "solar": ("power",), "inverter": ("power", "fault", "running"),
    "battery": ("soc", "charging", "fault"), "ev-charger": ("charging", "fault", "power"), "chiller": ("running", "fault"),
    "ahu": ("running", "fault"), "cooling-tower": ("running", "fault"), "lift": ("running", "fault", "floor"),
    "fire-panel": ("fire", "fault"), "gate": ("open", "forced", "fault"), "camera": ("online", "recording"), "door": ("open", "forced"),
    "fence": ("alarm", "tamper"), "light": ("on", "fault"), "building": ("alarm",), "villa": ("power", "leak", "alarm"),
    "bin": ("fill", "fire"), "heat-exchanger": (), "arrow": (),
}
WIDGETS = {
    "value": ("value",), "text": (), "bar": ("value",), "trend": ("value", "value2"), "kpi": ("value",), "alarms": (),
    "state": ("value",), "button": (), "frame": (), "clock": (),
}
TYPES = {**SYMBOLS, **WIDGETS}
LINE_TYPES = {"pipe", "busbar", "fence", "arrow"}


def _err(msg: str, details=None):
    return ApiError(422, "SCREEN_INVALID", msg, details=details)


def _num(v, lo, hi, what):
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise _err(f"{what}: a number") from None
    if not lo <= x <= hi:
        raise _err(f"{what}: {lo:g} to {hi:g}")
    return round(x, 2)


def _short(v, n=200):
    return str(v)[:n] if v is not None else None


def clean_screen(doc: dict, screen_id: str, templates: dict | None = None) -> tuple[dict, list[str]]:
    """A screen as stored, and warnings (things that will not show yet, e.g. a tag that does not exist)."""
    if not isinstance(doc, dict):
        raise _err("body must be an object")
    if len(json.dumps(doc)) > MAX_BYTES:
        raise _err(f"the screen is too big (more than {MAX_BYTES // 1_000_000} MB)")
    if not ID_RE.fullmatch(screen_id or ""):
        raise _err("screen_id: lower-case letters, digits and dashes")
    name = str(doc.get("name") or "").strip()
    if not name:
        raise _err("name: required")
    size = doc.get("size") or {}
    w, h = _num(size.get("w", 1920), 320, 7680, "size.w"), _num(size.get("h", 1080), 240, 4320, "size.h")
    out = {"screen_id": screen_id, "name": name[:80], "name_ar": _short(doc.get("name_ar"), 80) or None,
           "folder": _short(doc.get("folder"), 60) or None, "folder_ar": _short(doc.get("folder_ar"), 60) or None, "description": _short(doc.get("description"), 400) or None,
           "size": {"w": w, "h": h}, "background": doc.get("background") if COLOR.fullmatch(str(doc.get("background") or "")) else None,
           "template": None, "home": bool(doc.get("home")), "order": int(doc.get("order") or 0) if str(doc.get("order") or "0").lstrip("-").isdigit() else 0}
    template_roles = None
    if doc.get("template"):
        tid = str(doc["template"])
        if templates is not None and tid not in templates:
            raise _err(f"template: no template '{tid}'")
        out["template"] = tid
        template_roles = set(templates[tid]) if templates is not None else None
    els = doc.get("elements") or []
    if not isinstance(els, list):
        raise _err("elements: a list")
    if len(els) > MAX_ELEMENTS:
        raise _err(f"elements: at most {MAX_ELEMENTS}")
    seen, clean, warnings = set(), [], []
    for i, e in enumerate(els):
        where = f"elements[{i}]"
        if not isinstance(e, dict):
            raise _err(f"{where}: an object")
        t = e.get("type")
        if t not in TYPES:
            raise _err(f"{where}.type: unknown '{t}'")
        eid = str(e.get("id") or f"e{i}")
        if not EL_ID.fullmatch(eid) or eid in seen:
            raise _err(f"{where}.id: unique, letters, digits, - and _")
        seen.add(eid)
        el = {"id": eid, "type": t, "x": _num(e.get("x", 0), -w, 2 * w, f"{where}.x"), "y": _num(e.get("y", 0), -h, 2 * h, f"{where}.y"),
              "w": _num(e.get("w", 60), 1, 2 * w, f"{where}.w"), "h": _num(e.get("h", 60), 1, 2 * h, f"{where}.h")}
        rot = int(_num(e.get("rot", 0), 0, 359, f"{where}.rot"))
        if rot:
            el["rot"] = rot
        if e.get("flip"):
            el["flip"] = True
        for k in ("label", "label_ar"):
            if e.get(k):
                el[k] = _short(e[k], 120)
        if t in LINE_TYPES and e.get("points") is not None:
            pts = e["points"]
            if not isinstance(pts, list) or not 2 <= len(pts) <= 200:
                raise _err(f"{where}.points: 2 to 200 points")
            el["points"] = [[_num(p[0], -w, 2 * w, f"{where}.points"), _num(p[1], -h, 2 * h, f"{where}.points")] for p in pts
                            if isinstance(p, (list, tuple)) and len(p) == 2]
        props = e.get("props") or {}
        if not isinstance(props, dict):
            raise _err(f"{where}.props: an object")
        clean_props = {}
        for k, v in props.items():
            if not re.fullmatch(r"[a-z_][a-z0-9_]{0,30}", str(k)):
                continue
            if isinstance(v, (bool, int, float)) or v is None:
                clean_props[k] = v
            elif isinstance(v, str):
                clean_props[k] = v[:400]
            elif isinstance(v, list) and len(v) <= 50 and all(isinstance(x, (str, int, float, bool, dict)) for x in v):
                clean_props[k] = [{kk: (vv[:120] if isinstance(vv, str) else vv) for kk, vv in x.items() if isinstance(vv, (str, int, float, bool))}
                                  if isinstance(x, dict) else x for x in v]
        if clean_props:
            el["props"] = clean_props
        bind = e.get("bind") or {}
        if not isinstance(bind, dict):
            raise _err(f"{where}.bind: an object")
        b = {}
        for slot, src in bind.items():
            if slot not in TYPES[t]:
                raise _err(f"{where}.bind: a {t} has no '{slot}' (it has {', '.join(TYPES[t]) or 'nothing to bind'})")
            if not isinstance(src, dict):
                raise _err(f"{where}.bind.{slot}: {{\"tag\": …}} or {{\"role\": …}}")
            if src.get("tag"):
                b[slot] = {"tag": str(src["tag"])[:200]}
            elif src.get("role"):
                if not out["template"]:
                    raise _err(f"{where}.bind.{slot}: a role needs a screen made for a template")
                if template_roles is not None and src["role"] not in template_roles:
                    raise _err(f"{where}.bind.{slot}: template {out['template']} has no role '{src['role']}'")
                b[slot] = {"role": str(src["role"])}
        if b:
            el["bind"] = b
        link = e.get("link")
        if isinstance(link, dict) and (link.get("screen") or link.get("page") or link.get("asset")):
            el["link"] = {k: str(link[k])[:200] for k in ("screen", "asset", "page") if link.get(k)}
        if e.get("asset"):
            el["asset"] = str(e["asset"])[:200]          # the asset this symbol stands for (faceplate, alarms)
        clean.append(el)
    out["elements"] = clean
    return out, warnings


def screen_tags(doc: dict, roles: dict[str, str] | None = None) -> list[str]:
    """Every tag a screen shows; roles {role: tag} resolve a template screen for one asset."""
    tags = []
    for e in doc.get("elements", []):
        for src in (e.get("bind") or {}).values():
            if "tag" in src:
                tags.append(src["tag"])
            elif roles and src.get("role") in roles:
                tags.append(roles[src["role"]])
    return list(dict.fromkeys(tags))
