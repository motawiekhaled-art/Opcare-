"""Asset templates (roadmap step 1.2): define an equipment type once (its attributes and the tag roles it has) and reuse
it on every site, whatever protocol its tags come from.

    template  = {template_id, name, kind, industry, description, version,
                 attributes: [{name, type: text|number|bool|choice|date, unit?, required?, default?, choices?}],
                 roles:      [{role, label, data_type: number|bool|string|any, units?, required?, match: [phrases]}]}

Built-in industry packs ship as files in daq_platform/packs (read-only; copy one to change it). Custom templates are
stored in the database.

Auto-binding matches a template's roles to configured tags under a tag-id prefix or in a source. Each tag is read as
words, from the last segment of its id, the part after the prefix and its point name (OPC UA browse name, Modbus point
name, MQTT JSON key …): "FlowRate", "flow_rate", "flow-rate" and "flowrate" all read as "flow rate"; abbreviations
("temp", "disch", "chw") are expanded. A role's phrase matches when all its words are present; longer phrases win and
extra words cost a little. The tag's data type must suit the role (a running state needs a bool) and its unit, when it
has one, must be one the role accepts (a flow in m3/h, never bar). Each tag goes to one role, best match first; ties
are reported so an engineer can choose.
"""
from __future__ import annotations

import json
import pathlib
import re
from functools import lru_cache

from .services import ApiError
from .store import Store

PACKS_DIR = pathlib.Path(__file__).parent / "packs"
TID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
ROLE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
ATTR_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_ .-]{0,63}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ATTR_TYPES = ("text", "number", "bool", "choice", "date")
ROLE_TYPES = ("number", "bool", "string", "any")
KINDS = ("site", "area", "unit", "equipment")
TYPE_OK = {"number": {"float", "int"}, "bool": {"bool"}, "string": {"string", "enum"}, "any": {"float", "int", "bool", "string", "enum"}}

# abbreviations used in tag names and point names -> words (applied to both sides of a match)
SYNONYMS = {
    "temp": "temperature", "tmp": "temperature", "temperatur": "temperature", "press": "pressure", "pres": "pressure", "prs": "pressure",
    "disch": "discharge", "dis": "discharge", "dsch": "discharge", "suct": "suction", "suc": "suction", "freq": "frequency",
    "spd": "speed", "vib": "vibration", "vibr": "vibration", "curr": "current", "cur": "current", "amp": "amps", "volt": "voltage",
    "volts": "voltage", "pwr": "power", "flt": "fault", "alm": "alarm", "alrm": "alarm", "stpt": "setpoint", "spt": "setpoint",
    "hrs": "hours", "hr": "hours", "lvl": "level", "run": "running", "runs": "running", "runing": "running", "status": "status",
    "en": "energy", "nrg": "energy", "wtr": "water", "ret": "return", "rtn": "return", "sup": "supply", "sply": "supply",
    "lvg": "leaving", "ent": "entering", "evap": "evaporator", "cond": "condenser", "comp": "compressor", "trans": "transformer",
    "xfmr": "transformer", "tx": "transformer", "wdg": "winding", "oltc": "oltc", "cosphi": "cos phi",
    "chw": "chilled water", "cw": "condenser water", "chws": "chilled water supply", "chwr": "chilled water return",
    "cws": "condenser water supply", "cwr": "condenser water return", "lchwt": "leaving chilled water temperature",
    "echwt": "entering chilled water temperature", "lcwt": "leaving condenser water temperature", "ecwt": "entering condenser water temperature",
    "ia": "current l1", "ib": "current l2", "ic": "current l3", "i1": "current l1", "i2": "current l2", "i3": "current l3",
    "van": "voltage l1", "vbn": "voltage l2", "vcn": "voltage l3", "v1": "voltage l1", "v2": "voltage l2", "v3": "voltage l3",
    "ul1": "voltage l1", "ul2": "voltage l2", "ul3": "voltage l3", "vab": "voltage l1 l2", "uab": "voltage l1 l2", "u12": "voltage l1 l2",
    "l1n": "l1", "l2n": "l2", "l3n": "l3", "ptot": "p total", "qtot": "q total", "stot": "s total", "kwhimp": "kwh import", "kwhexp": "kwh export",
    "imp": "import", "exp": "export", "del": "delivered", "rec": "received", "thdv": "thd voltage", "thdi": "thd current",
    "thdu": "thd voltage", "wh": "kwh", "sp": "setpoint", "pct": "percent", "fb": "feedback", "fbk": "feedback", "cmd": "command",
}
NOISE = {"pv", "value", "val", "actual", "act", "meas", "measured", "reading", "the", "of", "is", "a"}


def _split_words(text: str) -> list[str]:
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(text))
    text = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", text)
    return [w for w in re.split(r"[^a-z0-9%]+", text.lower()) if w]


def _expand(words: list[str]) -> list[str]:
    out: list[str] = []
    for w in words:
        out.extend(SYNONYMS.get(w, w).split())
    return [w for w in out if w not in NOISE]


@lru_cache(maxsize=64)
def _vocabulary(phrases: tuple[str, ...]) -> frozenset[str]:
    vocab = {w for p in phrases for w in _expand(_split_words(p))} | set(SYNONYMS) | NOISE
    return frozenset(w for w in vocab if len(w) >= 2)


def _segment(word: str, vocab: frozenset[str]) -> list[str] | None:
    """'dischargepressure' -> ['discharge', 'pressure'] when the whole word is made of known words (fewest pieces)."""
    n = len(word)
    best: list[list[str] | None] = [None] * (n + 1)
    best[0] = []
    for i in range(n):
        if best[i] is None:
            continue
        for j in range(i + 2, n + 1):
            piece = word[i:j]
            if piece in vocab and (best[j] is None or len(best[j]) > len(best[i]) + 1):
                best[j] = best[i] + [piece]
    return best[n] if best[n] and len(best[n]) > 1 else None


def words(text: str, vocab: frozenset[str] = frozenset()) -> list[str]:
    raw: list[str] = []
    for w in _split_words(text):
        if w not in vocab and w not in SYNONYMS and len(w) >= 5:
            raw.extend(_segment(w, vocab) or [w])
        else:
            raw.append(w)
    seen, out = set(), []
    for w in _expand(raw):
        if w not in seen:
            seen.add(w)
            out.append(w)
    return out


UNIT_ALIASES = {"degc": "c", "°c": "c", "celsius": "c", "c": "c", "degf": "f", "°f": "f", "f": "f", "k": "k",
                "m3/hr": "m3/h", "m3h": "m3/h", "cmh": "m3/h", "l/sec": "l/s", "lps": "l/s", "lpm": "l/min", "l/m": "l/min",
                "amp": "a", "amps": "a", "a": "a", "pct": "%", "percent": "%", "kwh": "kwh", "kw.h": "kwh", "hrs": "h", "hours": "h",
                "hr": "h", "rpm": "rpm", "1/min": "rpm", "hz": "hz", "mm/sec": "mm/s"}


def unit_key(u: str | None) -> str:
    k = str(u or "").strip().lower().replace("³", "3").replace("^", "").replace(" ", "")
    return UNIT_ALIASES.get(k, k)


ADDRESS_SKIP = {"table", "encoding", "format", "device", "word_order", "byte_order", "data_type", "timestamp_pointer",
                "timestamp_format", "group_id", "edge_node_id", "device_id", "qos", "unit_id", "bit"}


def address_names(address) -> list[str]:
    """Meaningful names inside a point address: the identifier of an OPC UA node id ("nsu=…;s=P102.FlowRate" ->
    "FlowRate"), the last part of a JSON pointer, path or topic, a Sparkplug metric, a BACnet object name …"""
    out: list[str] = []
    if not isinstance(address, dict):
        return out
    for k, v in address.items():
        if k in ADDRESS_SKIP:
            continue
        if isinstance(v, dict):
            out.extend(address_names(v))
        elif isinstance(v, str) and v:
            v = v.rsplit(";s=", 1)[-1] if ";s=" in v else (v[2:] if v.startswith("s=") else v)
            if re.fullmatch(r"(ns[iu]?=[^;]*;)?[ig]=[0-9a-fA-F-]+", v):     # numeric / GUID node ids carry no name
                continue
            last = re.split(r"[./\\:]", v.strip("/"))[-1]
            if last and not last.isdigit():
                out.append(last)
    return out[:4]


def _role_phrases(role: dict) -> list[str]:
    return list(role.get("match") or []) + [role.get("label") or "", role["role"].replace("_", " ")]


def propose(template: dict, tags: list[dict], prefix: str | None = None) -> dict:
    """Match template roles to tags. tags: [{tag_id, data_type, unit, name}]. Returns the proposal (see module doc)."""
    roles = template["roles"]
    vocab = _vocabulary(tuple(p for r in roles for p in _role_phrases(r)))
    phrases = {r["role"]: [(p, set(words(p, vocab))) for p in _role_phrases(r) if p] for r in roles}
    best: dict[tuple[str, str], tuple[float, str, str]] = {}
    rejected: list[dict] = []
    for t in tags:
        tid = t["tag_id"]
        texts = [("tag", words(tid.rsplit(".", 1)[-1], vocab))]
        if prefix and tid.startswith(prefix) and tid[len(prefix):].strip(".-"):
            texts.append(("tag", words(tid[len(prefix):], vocab)))
        for n in ([t["name"]] if t.get("name") else []) + list(t.get("names") or []):
            texts.append(("name", words(n, vocab)))
        for r in roles:
            top = None
            for via, tw in texts:
                if not tw:
                    continue
                ts = set(tw)
                for phrase, pw in phrases[r["role"]]:
                    if pw and pw <= ts and len(pw) / len(ts) >= 0.5:
                        score = 10 * len(pw) - 2 * (len(ts) - len(pw)) + (1 if via == "name" else 0)
                        if top is None or score > top[0]:
                            top = (score, phrase, via)
            if top is None:
                continue
            why = None
            if t.get("data_type") not in TYPE_OK.get(r.get("data_type", "any"), TYPE_OK["any"]):
                why = f"data type {t.get('data_type')} does not suit {r.get('data_type')}"
            elif r.get("units") and t.get("unit") and unit_key(t["unit"]) not in {unit_key(u) for u in r["units"]}:
                why = f"unit {t['unit']} is not one of {', '.join(r['units'])}"
            if why:
                rejected.append({"tag_id": tid, "role": r["role"], "reason": why})
            else:
                best[(r["role"], tid)] = top
    ranked = sorted(best.items(), key=lambda kv: (-kv[1][0], kv[0][0], kv[0][1]))
    by_role = {r["role"]: r for r in roles}
    taken_roles: dict[str, dict] = {}
    taken_tags: set[str] = set()
    tag_info = {t["tag_id"]: t for t in tags}
    for (role, tid), (score, phrase, via) in ranked:
        if role in taken_roles or tid in taken_tags:
            continue
        alts = sorted(t2 for (r2, t2), (s2, _, _) in best.items() if r2 == role and s2 == score and t2 != tid and t2 not in taken_tags)
        taken_roles[role] = {"role": role, "label": by_role[role].get("label") or role, "tag_id": tid, "score": score, "matched": phrase,
                             "via": via, "data_type": tag_info[tid].get("data_type"), "unit": tag_info[tid].get("unit"),
                             "alternatives": alts[:10]}
        taken_tags.add(tid)
    order = [r["role"] for r in roles]
    return {"template_id": template["template_id"], "candidates": len(tags),
            "bindings": [taken_roles[r] for r in order if r in taken_roles],
            "missing_required": [r["role"] for r in roles if r.get("required") and r["role"] not in taken_roles],
            "unbound_optional": [r["role"] for r in roles if not r.get("required") and r["role"] not in taken_roles],
            "unmatched_tags": sorted(t["tag_id"] for t in tags if t["tag_id"] not in taken_tags)[:500],
            "rejected": [x for x in rejected if x["tag_id"] not in taken_tags][:100],
            "ambiguous": [b["role"] for b in taken_roles.values() if b["alternatives"]]}


def check_attrs(template: dict | None, attrs: dict) -> list[str]:
    """Wrong attribute values (errors that block a save). Missing required attributes are gaps, not errors."""
    errors = []
    for a in (template or {}).get("attributes", []):
        v = attrs.get(a["name"])
        if v in (None, ""):
            continue
        t = a["type"]
        if t == "number" and (isinstance(v, bool) or not isinstance(v, (int, float))):
            try:
                float(str(v))
            except ValueError:
                errors.append(f"attrs/{a['name']}: '{v}' is not a number")
        elif t == "bool" and not isinstance(v, bool) and str(v).lower() not in ("true", "false", "yes", "no", "1", "0"):
            errors.append(f"attrs/{a['name']}: '{v}' is not yes / no")
        elif t == "choice" and str(v) not in a.get("choices", []):
            errors.append(f"attrs/{a['name']}: '{v}' is not one of {', '.join(a.get('choices', []))}")
        elif t == "date" and not DATE_RE.match(str(v)):
            errors.append(f"attrs/{a['name']}: '{v}' is not a date (YYYY-MM-DD)")
    return errors


def conformance(template: dict, attrs: dict, bindings: list[dict]) -> dict:
    """How far an asset matches its template: each role bound / missing / wrong type or unit; required attributes."""
    by_role = {b["role"]: b for b in bindings}
    roles = []
    for r in template["roles"]:
        b = by_role.get(r["role"])
        if b is None:
            status = "missing" if r.get("required") else "optional"
        elif not b.get("data_type"):
            status = "unknown_tag"
        elif b["data_type"] not in TYPE_OK.get(r.get("data_type", "any"), TYPE_OK["any"]):
            status = "wrong_type"
        elif r.get("units") and b.get("unit") and unit_key(b["unit"]) not in {unit_key(u) for u in r["units"]}:
            status = "wrong_unit"
        else:
            status = "bound"
        roles.append({"role": r["role"], "label": r.get("label") or r["role"], "required": bool(r.get("required")),
                      "data_type": r.get("data_type"), "units": r.get("units") or [], "status": status, "tag_id": b["tag_id"] if b else None})
    names = {r["role"] for r in template["roles"]}
    missing_attrs = [a["name"] for a in template.get("attributes", []) if a.get("required") and attrs.get(a["name"]) in (None, "")]
    problems = [r for r in roles if r["status"] in ("missing", "wrong_type", "wrong_unit", "unknown_tag")]
    return {"complete": not problems and not missing_attrs, "roles": roles, "extra_roles": sorted(set(by_role) - names),
            "missing_attributes": missing_attrs, "bound": sum(r["status"] == "bound" for r in roles), "of": len(roles),
            "problems": len(problems) + len(missing_attrs)}


def load_packs() -> dict[str, dict]:
    out = {}
    for f in sorted(PACKS_DIR.glob("*.json")):
        doc = json.loads(f.read_text(encoding="utf-8"))
        errors: list[str] = []
        doc = TemplateService.clean(doc, errors)
        if errors:
            raise ValueError(f"{f.name}: {errors}")
        out[doc["template_id"]] = {**doc, "builtin": True}
    return out


class TemplateService:
    def __init__(self, store: Store):
        self.store = store
        self.builtin = load_packs()

    # ------------------------------------------------------------------ validation
    @staticmethod
    def clean(doc: dict, errors: list) -> dict:
        if not isinstance(doc, dict):
            errors.append("a template is an object")
            return {}
        t = {"template_id": str(doc.get("template_id") or "").strip(), "name": str(doc.get("name") or "").strip(),
             "kind": str(doc.get("kind") or "equipment"), "industry": str(doc.get("industry") or "Other").strip()[:80],
             "description": str(doc.get("description") or "").strip()[:2000], "version": doc.get("version") or 1,
             "attributes": [], "roles": []}
        if not TID_RE.match(t["template_id"]):
            errors.append(f"template_id: '{t['template_id']}' — 2-64 lower-case letters, digits or dashes")
        if not t["name"] or len(t["name"]) > 120:
            errors.append("name: 1-120 characters")
        if t["kind"] not in KINDS:
            errors.append(f"kind: one of {', '.join(KINDS)}")
        attrs, roles = doc.get("attributes") or [], doc.get("roles") or []
        if not isinstance(attrs, list) or len(attrs) > 100:
            errors.append("attributes: a list of at most 100")
            attrs = []
        if not isinstance(roles, list) or not roles or len(roles) > 200:
            errors.append("roles: a list of 1-200 tag roles")
            roles = roles if isinstance(roles, list) else []
        seen: set[str] = set()
        for i, a in enumerate(attrs):
            if not isinstance(a, dict):
                errors.append(f"attributes/{i}: an object")
                continue
            name, typ = str(a.get("name") or "").strip(), a.get("type") or "text"
            if not ATTR_KEY_RE.match(name):
                errors.append(f"attributes/{i}/name: '{name}' — a letter then letters, digits, space, . _ -")
            elif name in seen:
                errors.append(f"attributes/{i}/name: '{name}' is given twice")
            seen.add(name)
            if typ not in ATTR_TYPES:
                errors.append(f"attributes/{i}/type: one of {', '.join(ATTR_TYPES)}")
            x = {"name": name, "type": typ}
            if a.get("unit"):
                x["unit"] = str(a["unit"])[:20]
            if a.get("required"):
                x["required"] = True
            if typ == "choice":
                ch = a.get("choices")
                if not isinstance(ch, list) or not ch or not all(isinstance(c, str) and c for c in ch):
                    errors.append(f"attributes/{i}/choices: a list of texts for a choice")
                else:
                    x["choices"] = ch[:100]
            if a.get("default") not in (None, ""):
                x["default"] = a["default"]
            t["attributes"].append(x)
        seen = set()
        for i, r in enumerate(roles):
            if not isinstance(r, dict):
                errors.append(f"roles/{i}: an object")
                continue
            role = str(r.get("role") or "")
            if not ROLE_RE.match(role):
                errors.append(f"roles/{i}/role: '{role}' — lower-case letters, digits and _, starting with a letter")
            elif role in seen:
                errors.append(f"roles/{i}/role: '{role}' is given twice")
            seen.add(role)
            dt = r.get("data_type") or "any"
            if dt not in ROLE_TYPES:
                errors.append(f"roles/{i}/data_type: one of {', '.join(ROLE_TYPES)}")
            match = r.get("match") or []
            if not isinstance(match, list) or len(match) > 30 or not all(isinstance(m, str) and 0 < len(m) <= 60 for m in match):
                errors.append(f"roles/{i}/match: up to 30 phrases of 1-60 characters")
                match = []
            units = r.get("units") or []
            if not isinstance(units, list) or not all(isinstance(u, str) and u for u in units):
                errors.append(f"roles/{i}/units: a list of unit texts")
                units = []
            x = {"role": role, "label": str(r.get("label") or role.replace("_", " ").capitalize())[:80], "data_type": dt, "match": match}
            if r.get("required"):
                x["required"] = True
            if units:
                x["units"] = units[:20]
            t["roles"].append(x)
        if not isinstance(t["version"], int) or t["version"] < 1:
            t["version"] = 1
        return t

    # ------------------------------------------------------------------ reading
    async def all(self) -> dict[str, dict]:
        custom = {t["template_id"]: {**t, "builtin": False} for t in await self.store.run(self.store.list_templates)}
        return {**custom, **self.builtin}

    async def get(self, template_id: str) -> dict:
        t = (await self.all()).get(template_id)
        if t is None:
            raise ApiError(404, "NOT_FOUND", f"template {template_id} not found")
        return t

    async def list(self) -> dict:
        usage = await self.store.run(self.store.template_usage)
        items = [{k: t.get(k) for k in ("template_id", "name", "kind", "industry", "description", "version", "builtin")}
                 | {"roles": len(t["roles"]), "required_roles": sum(bool(r.get("required")) for r in t["roles"]),
                    "attributes": len(t["attributes"]), "used_by": usage.get(t["template_id"], 0)}
                 for t in (await self.all()).values()]
        items.sort(key=lambda t: (t["industry"].lower(), t["name"].lower()))
        return {"templates": items, "industries": sorted({t["industry"] for t in items})}

    async def detail(self, template_id: str) -> dict:
        t = await self.get(template_id)
        usage = await self.store.run(self.store.template_usage)
        return {**t, "used_by": usage.get(template_id, 0)}

    # ------------------------------------------------------------------ changes (custom templates only)
    async def create(self, doc: dict, user: str) -> dict:
        if isinstance(doc, dict) and doc.get("copy_of"):
            src = await self.get(str(doc["copy_of"]))
            doc = {**src, **{k: v for k, v in doc.items() if k != "copy_of"}, "version": 1}
            if not doc.get("template_id") or doc["template_id"] == src["template_id"]:
                existing = await self.all()
                base, n = f"{src['template_id']}-custom"[:60], 2
                tid = base
                while tid in existing:
                    tid, n = f"{base}-{n}", n + 1
                doc["template_id"] = tid
                doc["name"] = doc.get("name") if doc.get("name") != src["name"] else f"{src['name']} (custom)"
        errors: list[str] = []
        t = self.clean(doc, errors)
        if errors:
            raise ApiError(422, "TEMPLATE_INVALID", f"{len(errors)} problem(s): {errors[0]}", details=errors)
        if t["template_id"] in await self.all():
            raise ApiError(409, "EXISTS", f"template {t['template_id']} already exists")
        await self.store.run(self.store.save_template, t, user)
        await self.store.run(self.store.audit, user, "templates.create", t["template_id"], t["name"])
        return await self.detail(t["template_id"])

    async def update(self, template_id: str, doc: dict, user: str) -> dict:
        old = await self.get(template_id)
        if old.get("builtin"):
            raise ApiError(409, "BUILTIN", f"{old['name']} is a built-in template: copy it to change it")
        if not isinstance(doc, dict) or doc.get("template_id", template_id) != template_id:
            raise ApiError(400, "BAD_REQUEST", "a template's id cannot change")
        errors: list[str] = []
        t = self.clean({**old, **doc, "template_id": template_id, "version": old.get("version", 1) + 1}, errors)
        if errors:
            raise ApiError(422, "TEMPLATE_INVALID", f"{len(errors)} problem(s): {errors[0]}", details=errors)
        await self.store.run(self.store.save_template, t, user)
        await self.store.run(self.store.audit, user, "templates.update", template_id, f"version {t['version']}")
        return await self.detail(template_id)

    async def delete(self, template_id: str, user: str) -> None:
        old = await self.get(template_id)
        if old.get("builtin"):
            raise ApiError(409, "BUILTIN", f"{old['name']} is a built-in template and cannot be deleted")
        used = (await self.store.run(self.store.template_usage)).get(template_id, 0)
        if used:
            raise ApiError(409, "IN_USE", f"{used} asset(s) use {old['name']}: change their template first")
        await self.store.run(self.store.delete_template, template_id)
        await self.store.run(self.store.audit, user, "templates.delete", template_id, old["name"])

    # ------------------------------------------------------------------ binding
    async def candidates(self, prefix: str | None, source_id: str | None, own: set[str] | None = None,
                         exclude: set[str] | None = None) -> tuple[list[dict], list[dict]]:
        """Tags under the prefix / in the source that are free (or bound to `own`), and those bound to other assets."""
        if not prefix and not source_id:
            raise ApiError(422, "BIND_INVALID", "give a tag prefix (e.g. ps-west.p101.) or a source")
        tags = await self.store.run(self.store.candidate_tags, prefix or None, source_id or None)
        addresses: dict[str, list[str]] = {}
        for sid in sorted({t["source_id"] for t in tags if t.get("source_id")})[:200]:
            cfg = await self.store.run(self.store.get_source, sid) or {}
            for pt in cfg.get("points") or []:
                if isinstance(pt, dict) and pt.get("tag_id"):
                    addresses[pt["tag_id"]] = address_names(pt.get("address"))
        for t in tags:
            t["names"] = addresses.get(t["tag_id"], [])
        bound = await self.store.run(self.store.bound_tags)
        free, elsewhere = [], []
        for t in tags:
            owner = bound.get(t["tag_id"])
            if (owner and owner not in (own or set())) or t["tag_id"] in (exclude or set()):
                elsewhere.append({"tag_id": t["tag_id"], "asset_id": owner})
            else:
                free.append(t)
        return free, elsewhere
