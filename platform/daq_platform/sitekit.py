"""The real pilot site kit (roadmap step 8.2): tag mapping from the site's own exports, the commissioning checklist and
the Gate 8 30-day live tracker.

Tag mapping
    A real site's BMS, SCADA or PLC names its points the contractor's way ("PS1_P1_TRIP", "AHU-03 Supply Air Temp",
    "CH1.LCHWT"). The engineer imports the site's tag list: a CSV or Excel export, a JSON list, or the points of a source
    already configured here. Each row gets a suggestion: the equipment it belongs to (found from the numbers and letters
    in its name: "PS1", "P1", "AHU-03", "A-001", against the asset ids, names and tag prefixes of the site's equipment)
    and the template role (found from the rest of the words, as auto-binding does). Rows are applied one of two ways:
      map      the tag keeps the contractor's name and is bound to the equipment's role
      rename   the source point is renamed to the pack's name (<tag prefix><role>, e.g. gc.ps1.p1.fault) and bound;
               only for points of sources configured here; history recorded under the old name stays under it
    Mixed is the normal case ("both"): map where the names are fine, rename where they are not. The suggestions can be
    exported as CSV, corrected in Excel and imported back.

Commissioning
    Per site: automatic checks (sources connected, equipment bound, values live, every alarm rule seen raised or marked
    tested, someone on call and a message delivered, named people signed in, the licence, maintenance plans, remote
    support) and manual items signed by the engineer (survey, network, backup and restore, training, phones, handover).
    "Go live" records the day the site went live on the pack, and that starts Gate 8.

Gate 8 (the roadmap's "a real compound live on the pack for 30 days")
    live        30 days since go-live, on a site set up from an industry pack
    uptime      at least 99.5 % good minutes over the 30 days (the Gate 2 measure)
    used        the platform used every day by a named person
    data        at least 98 % of the site's bound tags fresh (hourly samples, averaged)
    alarms      at least 90 % of the site's high and critical alarms acknowledged within 30 minutes
    work        at least 4 work orders closed in the platform for the site's equipment (one a week)
    Weekly figures for the weekly review; once every criterion passes, Opcare's admin signs with the customer's name.
"""
from __future__ import annotations

import asyncio
import base64
import csv
import io
import json
import logging
import re
import time
import uuid
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone

from .services import ApiError
from .templates import TYPE_OK, _role_phrases, _vocabulary, unit_key, words

log = logging.getLogger("daq_platform.sitekit")
DAY = 86_400_000
HOUR = 3_600_000
MAX_ROWS = 20_000

# ------------------------------------------------------------------------------------------------ reading tag lists
COLUMNS = {
    "name": ("name", "tag", "tag name", "tagname", "point", "point name", "object name", "objectname", "signal", "signal name", "variable",
             "item", "item name", "io name", "symbol"),
    "description": ("description", "desc", "comment", "label", "text", "point description"),
    "unit": ("unit", "units", "eng units", "engineering units", "engineering unit", "eu"),
    "data_type": ("type", "data type", "datatype", "object type", "objecttype", "io type", "signal type"),
    "device": ("device", "controller", "panel", "plc", "station", "rtu", "outstation", "device name"),
    "address": ("address", "register", "object id", "objectid", "instance", "node id", "nodeid", "ioa", "point address"),
    "tag_id": ("tag_id", "tag id", "platform tag", "opcare tag"),
}


def _col(header: str) -> str | None:
    h = re.sub(r"[\s_]+", " ", str(header or "").strip().lower())
    for k, names in COLUMNS.items():
        if h in names:
            return k
    return None


XML_MAX = 32 * 1024 * 1024
SHARED_MAX = 200_000
_M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def _xml_events(z: zipfile.ZipFile, name: str, keep: str):
    """The `keep` elements (rows, or shared strings) of one part of the workbook, one at a time, parsed safely and in
    constant memory: read in 64 KB chunks, at most 32 MB actually unpacked (whatever the zip's header claims: no zip
    bomb), UTF-8 only (Excel writes UTF-8; another encoding could hide a declaration), no DOCTYPE or entity
    declarations at all. Every element is dropped from its parent once it has ended (each 64 KB), whatever it is, so neither a
    large sheet nor millions of junk elements become a tree in memory; one `keep` element holds at most 5,000."""
    parser = ET.XMLPullParser(events=("start", "end"))  # nosec B314 – UTF-8 only, DOCTYPE and entities refused below, size capped
    total, tail, first = 0, b"", True
    stack: list = []
    inside = 0                                         # elements inside the current `keep` element
    with z.open(name) as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > XML_MAX:
                raise ValueError(f"{name} unpacks to more than {XML_MAX // 2**20} MB")
            if first:
                if chunk.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in chunk[:200]:
                    raise ValueError("the workbook is not UTF-8")
                first = False
            look = tail + chunk
            if b"<!DOCTYPE" in look or b"<!ENTITY" in look:
                raise ValueError("the workbook declares XML entities")
            tail = chunk[-16:]
            parser.feed(chunk)
            for ev, el in parser.read_events():
                if ev == "start":
                    stack.append(el)
                    if len(stack) > 32:
                        raise ValueError(f"{name} nests elements more than 32 deep")
                    if any(x.tag == keep for x in stack[:-1]):
                        inside += 1
                        if inside > 5000:
                            raise ValueError(f"an element of {name} holds more than 5,000 others")
                    continue
                stack.pop()
                if el.tag == keep and not any(x.tag == keep for x in stack):
                    yield el
                    inside = 0
            # done with everything that has ended: each open element keeps only its open child (never inside an
            # open `keep` element, whose cells are still needed)
            for k, par in enumerate(stack):
                if par.tag == keep:
                    break
                nxt = stack[k + 1] if k + 1 < len(stack) else None
                if nxt is not None and len(par) and par[-1] is nxt:
                    del par[:-1]
                else:
                    del par[:]
    parser.close()


def _xlsx_rows(data: bytes) -> list[list[str]]:
    """The first sheet of an .xlsx as rows of text (standard library only), stopping at MAX_ROWS."""
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        shared: list[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            for el in _xml_events(z, "xl/sharedStrings.xml", _M + "si"):
                shared.append("".join(t.text or "" for t in el.iter(_M + "t"))[:300])
                if len(shared) > SHARED_MAX:
                    raise ValueError(f"more than {SHARED_MAX:,} texts in the workbook")
        sheets = sorted((n for n in z.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)),
                        key=lambda n: int(re.search(r"(\d+)", n.rsplit("/", 1)[1]).group(1)))
        if not sheets:
            raise ValueError("no worksheet")
        rows = []
        for r in _xml_events(z, sheets[0], _M + "row"):
            cells: dict[int, str] = {}
            for c in r.iter(_M + "c"):
                ref = re.match(r"([A-Z]{1,3})", c.get("r") or "A")
                col = 0
                for ch in (ref.group(1) if ref else "A"):
                    col = col * 26 + ord(ch) - 64
                v = c.find(_M + "v")
                if c.get("t") == "s" and v is not None:
                    txt = shared[int(v.text)]
                elif c.get("t") == "inlineStr":
                    txt = "".join(t.text or "" for t in c.iter(_M + "t"))
                else:
                    txt = v.text if v is not None else ""
                if col <= 200:
                    cells[col - 1] = (txt or "")[:300]
            if cells:
                rows.append([cells.get(i, "") for i in range(max(cells) + 1)])
            if len(rows) > MAX_ROWS + 1:
                break
        return rows
    except (zipfile.BadZipFile, ET.ParseError, KeyError, ValueError, IndexError, TypeError) as e:
        raise ApiError(422, "TAGLIST_INVALID", f"not an Excel (.xlsx) file: {e}") from e


BACNET_TYPES = {"analog": "float", "binary": "bool", "multi": "int", "ai": "float", "ao": "float", "av": "float", "bi": "bool", "bo": "bool",
                "bv": "bool", "mi": "int", "mo": "int", "mv": "int", "float": "float", "real": "float", "int": "int", "integer": "int",
                "bool": "bool", "boolean": "bool", "digital": "bool", "di": "bool", "do": "bool", "string": "string", "word": "int", "dint": "int"}


def _dtype(v: str) -> str | None:
    k = re.split(r"[\s_\-]+", str(v or "").strip().lower())[0] if v else ""
    return BACNET_TYPES.get(k)


def parse_tag_list(fmt: str, content) -> list[dict]:
    """Rows {name, description, unit, data_type, device, address, tag_id} from CSV text, base64 .xlsx or a JSON list."""
    if fmt == "json":
        items = content if isinstance(content, list) else json.loads(content or "[]")
        if not isinstance(items, list):
            raise ApiError(422, "TAGLIST_INVALID", "content: a list of rows")
        table = [{(_col(k) or k): v for k, v in it.items()} if isinstance(it, dict) else {"name": it} for it in items]
    else:
        if fmt == "xlsx":
            try:
                raw = _xlsx_rows(base64.b64decode(str(content or ""), validate=False))
            except (ValueError, TypeError) as e:
                raise ApiError(422, "TAGLIST_INVALID", "content: the .xlsx file in base64") from e
        elif fmt == "csv":
            text = str(content or "").lstrip("\ufeff")
            try:
                dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
            except csv.Error:
                dialect = csv.excel
            raw = list(csv.reader(io.StringIO(text), dialect))
        else:
            raise ApiError(400, "BAD_REQUEST", "format: csv, xlsx or json")
        raw = [r for r in raw if any(str(c).strip() for c in r)]
        if not raw:
            raise ApiError(422, "TAGLIST_INVALID", "the list is empty")
        head = [_col(c) for c in raw[0]]
        if "name" not in head:
            raise ApiError(422, "TAGLIST_INVALID", "no column with the point names (Name, Tag, Point name, Object name …) in the first row")
        table = [{k: str(row[i]).strip() for i, k in enumerate(head) if k and i < len(row)} for row in raw[1:]]
    rows = []
    for t in table:
        name = str(t.get("name") or "").strip()
        if not name:
            continue
        rows.append({"name": name[:200], "description": str(t.get("description") or "")[:300], "unit": str(t.get("unit") or "")[:20] or None,
                     "data_type": _dtype(t.get("data_type")) if t.get("data_type") else None, "device": str(t.get("device") or "")[:100] or None,
                     "address": str(t.get("address") or "")[:100] or None, "tag_id": str(t.get("tag_id") or "").strip() or None})
        if len(rows) > MAX_ROWS:
            raise ApiError(413, "TOO_LARGE", f"at most {MAX_ROWS:,} rows in one list")
    if not rows:
        raise ApiError(422, "TAGLIST_INVALID", "no rows with a point name")
    return rows


# ------------------------------------------------------------------------------------------------ matching
IDENT = re.compile(r"([a-z]*)[\s_\-.:/]?0*(\d+)")
ABBR = {"centrifugal-pump": ("p", "pmp", "pump", "bp"), "submersible-pump": ("p", "sp", "pump"), "water-chiller": ("ch", "chl", "chlr", "chiller"),
        "air-handling-unit": ("ahu",), "power-transformer": ("tx", "tr", "t", "xfmr", "trafo"), "diesel-generator": ("dg", "gen", "g", "genset"),
        "lift": ("l", "lift", "el", "elv"), "escalator": ("es", "esc"), "vehicle-gate": ("g", "gate", "b", "barrier"), "water-tank": ("t", "tk", "tank", "gt"),
        "cooling-tower": ("ct",), "boiler": ("b", "blr"), "ups": ("ups",), "transfer-switch": ("ats",), "power-meter": ("em", "pm", "m", "mtr"),
        "water-meter": ("wm", "m"), "street-light-pillar": ("fp", "lp", "sl"), "intrusion-zone": ("z", "zone", "iz"), "car-park-level": ("lvl", "b", "p"),
        "fire-pump-set": ("fp", "fps"), "isolation-room": ("iso", "ir", "room"), "villa": ("v", "villa")}


def idents(text: str) -> list[str]:
    """'PS1_P1_TRIP' -> ['ps1', 'p1']; 'Villa A-001' -> ['a1']; 'AHU-03 SAT' -> ['ahu3']."""
    out = []
    for letters, num in IDENT.findall(str(text or "").lower()):
        out.append(f"{letters}{int(num)}")
    return out


def _variants(ident: str, template: str | None, name_words: list[str]) -> set[str]:
    """Other ways the same thing is written: 'pump1' -> p1, pu1, pum1 (only long words get shortened: 'ps1' stays)."""
    return _abbr(ident, template, name_words) | _short(ident)


def _short(ident: str) -> set[str]:
    m = re.fullmatch(r"([a-z]*)(\d+)", ident)
    if not m or len(m.group(1)) < 4:
        return {ident}
    letters, num = m.groups()
    return {ident, letters[:1] + num, letters[:2] + num, letters[:3] + num}


def _abbr(ident: str, template: str | None, name_words: list[str]) -> set[str]:
    """The abbreviations a trade uses for the equipment: CH-1 for a chiller, AHU-3, TX2, DG1, BP1 for a booster pump."""
    m = re.fullmatch(r"([a-z]*)(\d+)", ident)
    if not m:
        return {ident}
    letters, num = m.groups()
    out = {ident}
    if len(letters) >= 4 or not letters or letters in ABBR.get(template or "", ()):
        for a in ABBR.get(template or "", ()):
            out.add(a + num)
        if len(name_words) >= 2 and letters in name_words:
            i = name_words.index(letters)
            out.add("".join(w[0] for w in name_words[max(0, i - 1):i + 1]) + num)
    return out


class Equipment:
    """One piece of equipment of the site, with the identity groups that name it (its own last)."""

    def __init__(self, a: dict, site: str, ancestors: list[dict], prefix: str | None):
        self.asset_id, self.template, self.name, self.prefix = a["asset_id"], a.get("template"), a.get("name") or a["asset_id"], prefix
        name_words = [w for w in re.findall(r"[a-z]+", self.name.lower()) if len(w) > 1]
        groups: list[dict] = []                      # {"canon": {...}, "var": {...}}
        own = a["asset_id"][len(site) + 1:] if a["asset_id"].startswith(site + "-") else a["asset_id"]
        for i in idents(own.replace("-", ".")):
            if not any(i in g["canon"] for g in groups):
                groups.append({"canon": {i}, "abbr": _abbr(i, self.template, name_words), "var": _variants(i, self.template, name_words)})
        for text in ([prefix[len(site) + 1:]] if prefix and prefix.startswith(site + ".") else []) + [self.name]:
            for i in idents(text):
                if any(i in g["canon"] for g in groups):
                    continue
                num = re.sub(r"^[a-z]*", "", i)
                same = [g for g in groups if any(re.sub(r"^[a-z]*", "", x) == num for x in g["canon"])]
                if same:                              # the same number: another name of the asset's own (last) group
                    same[-1]["canon"].add(i)
                    same[-1]["abbr"] |= _abbr(i, self.template, name_words)
                    same[-1]["var"] |= _variants(i, self.template, name_words)
                else:
                    groups.append({"canon": {i}, "abbr": _abbr(i, self.template, name_words), "var": _variants(i, self.template, name_words)})
        self.groups = groups
        self.words = set(name_words) | set(re.findall(r"[a-z]{3,}", (self.template or "").replace("-", " ")))
        self.area_words = {w for x in ancestors for w in re.findall(r"[a-z]{3,}", (x.get("name") or "").lower())} - {"the", "and"}

    def score(self, row_ids: set[str], row_words: set[str], row_short: dict[str, str] | None = None) -> float:
        """row_short: the row's own short forms ('p1' -> 'pump1'), so 'Pump1' also names 'P-1'."""
        row_short = row_short or {}
        used: set[str] = set()
        matched, missed = 0.0, 0
        for g in reversed(self.groups):              # the asset's own group first
            exact = (g["canon"] & row_ids) - used
            abbr = ((g["abbr"] & row_ids) | {row_short[x] for x in g["canon"] & set(row_short)}) - used
            near = (g["var"] & row_ids) - used
            if exact:
                matched += 1.0
                used |= exact
            elif abbr:
                matched += 0.9
                used |= abbr
            elif near:
                matched += 0.7
                used |= near
            else:
                missed += 1
        if self.groups and not matched:
            return 0.0
        s = matched - 0.5 * missed
        if not self.groups:                          # an unnumbered piece (the pool plant, the wet well): by its words
            hits = len(self.words & row_words)
            s = 0.4 * hits if hits >= 1 else 0.0
        s += 0.3 * bool(self.area_words & row_words)
        return round(s, 2)


EXTRA_WORDS = frozenset({"total", "status", "actual", "value", "cmd", "level", "low", "high", "rate", "temp", "frequency", "output", "input",
                         "operating", "velocity", "active", "outlet", "inlet", "bearing", "motor", "run", "trip"})


def _vocab(template: dict) -> frozenset[str]:
    return _vocabulary(tuple(p for r in template["roles"] for p in _role_phrases(r))) | EXTRA_WORDS


def _role_for(template: dict, text_words: list[str], data_type: str | None, unit: str | None) -> tuple[str | None, int, list[str]]:
    roles = template["roles"]
    vocab = _vocab(template)
    ts = set(text_words)
    if not ts:
        return None, 0, []
    best: list[tuple[int, str]] = []
    for r in roles:
        if data_type and data_type not in TYPE_OK.get(r.get("data_type", "any"), TYPE_OK["any"]):
            continue
        if unit and r.get("units") and unit_key(unit) not in {unit_key(u) for u in r["units"]}:
            continue
        top = None
        for p in _role_phrases(r):
            pw = set(words(p, vocab))
            if pw and pw <= ts:
                sc = 10 * len(pw) - (len(ts) - len(pw))
                top = sc if top is None or sc > top else top
        if top is not None:
            best.append((top, r["role"]))
    if not best:
        return None, 0, []
    best.sort(key=lambda x: -x[0])
    alts = [r for s, r in best[1:4] if s == best[0][0]]
    return best[0][1], best[0][0], alts


def suggest_row(row: dict, equipment: list[Equipment], templates: dict, site: str = "") -> dict:
    text = " ".join(x for x in (row["name"], row.get("description") or "") if x)
    row_ids = set(idents(text))
    raw_words = re.findall(r"[a-z]+", re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text).lower())
    row_words = set(raw_words)
    row_short = {v: i for i in row_ids for v in _short(i) if v != i}
    scored = sorted(((e.score(row_ids, row_words, row_short), e) for e in equipment), key=lambda x: -x[0])
    scored = [(s, e) for s, e in scored if s > 0]
    if not scored:
        return {"asset_id": None, "role": None, "confidence": "none", "why": "no equipment of the site is named in it"}
    top = scored[0][0]
    tied = [e for s, e in scored if s == top]
    ident_all = {v for e in tied for g in e.groups for v in g["var"] | g["canon"]}
    for s, e in scored[:8]:
        if s < top - 0.01 and len(tied) == 1 and s < top * 0.75:
            break
        t = templates.get(e.template or "")
        if not t:
            continue
        role, rs, alts = None, 0, []
        for part in (row["name"], text):              # the point's own name first, then with its description
            clean = re.sub(r"\b[a-z]*0*\d+\b", " ", re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", part).lower().replace("_", " "))
            leftover = [w for w in words(clean, _vocab(t)) if w not in ident_all and w != site]
            role, rs, alts = _role_for(t, leftover, row.get("data_type"), row.get("unit"))
            if role:
                break
        if role:
            sure = len(tied) == 1 and e is tied[0]
            conf = "high" if sure and rs >= 7 and not alts and top >= 1.5 else "medium" if rs >= 7 and (sure or top >= 1) else "low"
            return {"asset_id": e.asset_id, "role": role, "confidence": conf, "score": s, "alternatives": [x.asset_id for x in tied if x is not e][:5],
                    "roles_alternatives": alts, "target": f"{e.prefix}{role.replace('_', '-')}" if e.prefix else None}
    e = tied[0]
    return {"asset_id": e.asset_id, "role": None, "confidence": "low", "score": top, "alternatives": [x.asset_id for x in tied[1:6]],
            "why": "the equipment is found, the value is not"}


# ------------------------------------------------------------------------------------------------ the service
class SiteKit:
    def __init__(self, store, platform, clock=lambda: int(time.time() * 1000)):
        self.store, self.p, self.clock = store, platform, clock
        self._task = None

    # ---------------------------------------------------------------- the site's equipment
    async def _site_assets(self, site: str) -> tuple[list[dict], dict[str, str | None]]:
        rows = await self.store.run(self.store.list_assets)
        up = {a["asset_id"]: a.get("parent_id") for a in rows}
        if site not in up:
            raise ApiError(404, "NOT_FOUND", f"site {site} not found in the asset model")

        def under(aid):
            n = 0
            while aid and n < 64:
                if aid == site:
                    return True
                aid, n = up.get(aid), n + 1
            return False
        return [a for a in rows if under(a["asset_id"])], up

    async def _equipment(self, site: str) -> list[Equipment]:
        mine, up = await self._site_assets(site)
        by_id = {a["asset_id"]: a for a in mine}
        binds = await self.store.run(self.store.asset_tags, [a["asset_id"] for a in mine if a.get("template")])
        out = []
        for a in mine:
            if not a.get("template") or a["asset_id"] == site:
                continue
            prefix = (a.get("attrs") or {}).get("Tag prefix")
            if not prefix:
                tags = [b["tag_id"] for b in binds.get(a["asset_id"], [])]
                if len(tags) >= 2:
                    common = tags[0]
                    for t in tags[1:]:
                        while not t.startswith(common):
                            common = common[:-1]
                    prefix = common[:common.rfind(".") + 1] or None
            anc, x = [], up.get(a["asset_id"])
            while x and x in by_id and len(anc) < 10:
                anc.append(by_id[x])
                x = up.get(x)
            out.append(Equipment(a, site, anc, prefix))
        return out

    async def _acquired(self) -> dict:
        """Every point of every source: tag_id -> {source_id, names (address names, point name), data_type, unit}."""
        from .templates import address_names
        out, by_name = {}, {}
        for s in await self.store.run(self.store.list_sources):
            cfg = await self.store.run(self.store.get_source, s["source_id"]) or {}
            for pt in cfg.get("points") or []:
                if not isinstance(pt, dict) or not pt.get("tag_id"):
                    continue
                names = address_names(pt.get("address")) + [x for x in (pt.get("name"), pt.get("description")) if x]
                full = _address_text(pt.get("address"))
                out[pt["tag_id"]] = {"source_id": s["source_id"], "names": names, "full": full, "data_type": pt.get("data_type"), "unit": pt.get("unit")}
                for n in [full] + names + [pt["tag_id"], pt["tag_id"].rsplit(".", 1)[-1]]:
                    by_name.setdefault(str(n).lower(), pt["tag_id"])
        return {"points": out, "by_name": by_name}

    # ---------------------------------------------------------------- tag lists
    async def import_list(self, body: dict, user: str) -> dict:
        body = body if isinstance(body, dict) else {}
        site = str(body.get("site") or "").strip()
        name = str(body.get("name") or "").strip()[:120] or "Tag list"
        acq = await self._acquired()
        if body.get("source_id"):
            sid = str(body["source_id"])
            pts = {t: p for t, p in acq["points"].items() if p["source_id"] == sid}
            if not pts:
                raise ApiError(404, "NOT_FOUND", f"source {sid} has no points")
            rows = [{"name": p.get("full") or t, "description": t if p.get("full") else " ".join(p["names"][:2]), "unit": p.get("unit"),
                     "data_type": p.get("data_type"), "device": None, "address": None, "tag_id": t} for t, p in sorted(pts.items())]
            origin = f"source {sid}"
        else:
            rows = await asyncio.to_thread(parse_tag_list, str(body.get("format") or "csv"), body.get("content"))
            origin = f"{body.get('format') or 'csv'} file {str(body.get('file_name') or '')[:80]}".strip()
        equipment = await self._equipment(site)
        templates = await self._templates()

        def suggest_all():                                  # CPU work: in a thread, never on the event loop
            for i, r in enumerate(rows):
                r["i"] = i
                if not r.get("tag_id"):                     # find the acquired point by its name
                    r["tag_id"] = acq["by_name"].get(r["name"].lower())
                p = acq["points"].get(r["tag_id"] or "")
                if r["tag_id"] and not p:
                    r["tag_id"] = None
                r["source_id"] = p["source_id"] if p else None
                if p:
                    r["data_type"] = r.get("data_type") or p.get("data_type")
                    r["unit"] = r.get("unit") or p.get("unit")
                r["suggestion"] = suggest_row(r, equipment, templates, site)
        await asyncio.to_thread(suggest_all)
        doc = {"list_id": uuid.uuid4().hex[:12], "name": name, "site": site, "origin": origin, "created": self.clock(), "by": user, "rows": rows}
        await self.store.run(self.store.save_record, "taglist", doc["list_id"], site, doc)
        await self.store.run(self.store.audit, user, "taglist.import", doc["list_id"], f"{site}: {len(rows)} rows from {origin}")
        return self.view(doc)

    async def _templates(self) -> dict:
        from .templates import TemplateService
        return await TemplateService(self.store).all()

    @staticmethod
    def _counts(doc: dict) -> dict:
        c = {"rows": len(doc["rows"]), "high": 0, "medium": 0, "low": 0, "none": 0, "acquired": 0, "applied": 0}
        for r in doc["rows"]:
            c[r["suggestion"]["confidence"]] += 1
            c["acquired"] += bool(r.get("tag_id"))
            c["applied"] += (r.get("decision") or {}).get("status") == "applied"
        return c

    def view(self, doc: dict, rows: bool = True) -> dict:
        out = {k: doc[k] for k in ("list_id", "name", "site", "origin", "created", "by")}
        out["counts"] = self._counts(doc)
        if rows:
            out["rows"] = doc["rows"]
        return out

    async def get_list(self, list_id: str) -> dict:
        doc = await self.store.run(self.store.get_record, "taglist", list_id)
        if not doc:
            raise ApiError(404, "NOT_FOUND", f"tag list {list_id} not found")
        return doc

    async def lists(self, site: str | None = None) -> list[dict]:
        return [self.view(d, rows=False) for d in await self.store.run(self.store.list_records, "taglist", site or None, 200)]

    async def delete_list(self, list_id: str, user: str) -> None:
        await self.get_list(list_id)
        await self.store.run(self.store.delete_record, "taglist", list_id)
        await self.store.run(self.store.audit, user, "taglist.delete", list_id, "")

    CSV_COLS = ("i", "name", "description", "unit", "tag_id", "source_id", "asset_id", "role", "mode", "confidence", "target")

    def to_csv(self, doc: dict) -> str:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(self.CSV_COLS)
        for r in doc["rows"]:
            d, s = r.get("decision") or {}, r["suggestion"]
            w.writerow([_cell(x) for x in (r["i"], r["name"], r.get("description") or "", r.get("unit") or "", r.get("tag_id") or "", r.get("source_id") or "",
                        d.get("asset_id") or s.get("asset_id") or "", d.get("role") or s.get("role") or "",
                        d.get("mode") or ("map" if r.get("tag_id") else ""), s["confidence"], s.get("target") or "")])
        return buf.getvalue()

    @staticmethod
    def _from_csv(text: str) -> list[dict]:
        text = "\n".join(_uncell_line(line) for line in str(text or "").splitlines())
        rows = list(csv.DictReader(io.StringIO(str(text or "").lstrip("\ufeff"))))
        out = []
        for r in rows:
            try:
                i = int(r.get("i") or "")
            except ValueError:
                continue
            if (r.get("asset_id") or "").strip() and (r.get("role") or "").strip() and (r.get("mode") or "").strip():
                out.append({"i": i, "asset_id": r["asset_id"].strip(), "role": r["role"].strip(), "mode": r["mode"].strip().lower()})
        return out

    async def apply(self, list_id: str, body: dict, user: str) -> dict:
        """Apply rows: {rows: [{i, asset_id, role, mode: map|rename}]} or {csv: the exported CSV, edited} or
        {accept: "high"|"medium", mode: map|rename|auto} (the suggestions at or above that confidence;
        auto = map when the tag is acquired under a name that is not the pack's, rename never by itself)."""
        from .assets import AssetService
        doc = await self.get_list(list_id)
        body = body if isinstance(body, dict) else {}
        if isinstance(body.get("csv"), str):
            todo = self._from_csv(body["csv"])
        elif isinstance(body.get("rows"), list):
            todo = [x for x in body["rows"] if isinstance(x, dict)]
        elif body.get("accept") in ("high", "medium"):
            ok = {"high"} | ({"medium"} if body["accept"] == "medium" else set())
            mode = body.get("mode") or "map"
            todo = [{"i": r["i"], "asset_id": r["suggestion"]["asset_id"], "role": r["suggestion"]["role"], "mode": mode}
                    for r in doc["rows"] if r["suggestion"]["confidence"] in ok and r["suggestion"].get("role")
                    and (r.get("decision") or {}).get("status") != "applied"]
        else:
            raise ApiError(400, "BAD_REQUEST", "rows, csv or accept")
        if len(todo) > MAX_ROWS:
            raise ApiError(413, "TOO_LARGE", "too many rows")
        rows = {r["i"]: r for r in doc["rows"]}
        mine, _ = await self._site_assets(doc["site"])
        assets = {a["asset_id"]: a for a in mine}
        templates = await self._templates()
        eq = {e.asset_id: e for e in await self._equipment(doc["site"])}
        bound = await self.store.run(self.store.bound_tags)
        acq = (await self._acquired())["points"]
        results, binds, renames = [], {}, {}
        taken_targets: set[str] = set()
        for x in todo:
            r = rows.get(x.get("i"))
            aid, role, mode = x.get("asset_id"), x.get("role"), x.get("mode")

            def fail(why, r=r, x=x):
                results.append({"i": x.get("i"), "status": "failed", "why": why})
                if r is not None:
                    r["decision"] = {"asset_id": aid, "role": role, "mode": mode, "status": "failed", "why": why, "at": self.clock(), "by": user}
            if r is None:
                fail("no such row")
                continue
            a = assets.get(aid)
            if not a or not a.get("template"):
                fail(f"{aid}: not equipment of site {doc['site']}")
                continue
            t = templates.get(a["template"])
            if not t or role not in {z["role"] for z in t["roles"]}:
                fail(f"{role}: not a value of {a['template']}")
                continue
            if mode not in ("map", "rename"):
                fail("mode: map or rename")
                continue
            if not r.get("tag_id"):
                fail("the point is not acquired by any source yet: add it to a source first")
                continue
            if role in binds.get(aid, {}):
                fail(f"{aid} {role} is given twice in this batch")
                continue
            tag = r["tag_id"]
            owner = bound.get(tag)
            if owner and owner != aid:
                fail(f"{tag} is already bound to {owner}")
                continue
            if mode == "rename":
                e = eq.get(aid)
                target = f"{e.prefix}{role.replace('_', '-')}" if e and e.prefix else None
                if not target:
                    fail(f"{aid} has no tag prefix to rename to")
                    continue
                if target != tag and (target in acq or target in taken_targets):
                    fail(f"{target} already exists")
                    continue
                if not acq.get(tag) or not acq[tag].get("source_id"):
                    fail("only points of sources configured here can be renamed")
                    continue
                taken_targets.add(target)
                if target != tag:
                    renames.setdefault(acq[tag]["source_id"], {})[tag] = target
                tag = target
            binds.setdefault(aid, {})[role] = tag
            r["decision"] = {"asset_id": aid, "role": role, "mode": mode, "status": "applied", "tag": tag, "at": self.clock(), "by": user}
            results.append({"i": r["i"], "status": "applied", "tag": tag})
        # renames: one new revision per source; remembered so they can be undone for equipment whose bindings fail
        old_cfgs = {}
        renamed_for: dict[str, list[tuple[str, str, str]]] = {}              # asset -> [(source, old tag, new tag)]
        for aid, roles in binds.items():
            for sid, ren in renames.items():
                for old_t, new_t in ren.items():
                    if new_t in roles.values():
                        renamed_for.setdefault(aid, []).append((sid, old_t, new_t))
        for sid, ren in renames.items():
            cfg = await self.store.run(self.store.get_source, sid)
            old_cfgs[sid] = json.loads(json.dumps(cfg))
            for pt in cfg.get("points") or []:
                if pt.get("tag_id") in ren:
                    pt["tag_id"] = ren[pt["tag_id"]]
            await self.p.save_source(cfg, user, False, sid)
        svc = AssetService(self.store)
        if renames:
            await asyncio.sleep(0.2)                      # the renamed tags are registered by the new revision
        moved = {o: n for ren in renames.values() for o, n in ren.items()}
        undo: dict[str, dict[str, str]] = {}                                  # source -> {new tag: old tag}
        failed_aids: set[str] = set()
        for aid, roles in binds.items():
            cur = (await self.store.run(self.store.asset_tags, [aid])).get(aid, [])
            # every other binding of this equipment stays, and follows its tag when the tag is renamed (no binding is
            # left on a name that no longer exists)
            keep = [{"role": b["role"], "tag_id": moved.get(b["tag_id"], b["tag_id"])} for b in cur if b["role"] not in roles]
            keep = [b for b in keep if b["tag_id"] not in roles.values() or b["role"] in roles]
            try:
                await svc.update(aid, {"tags": keep + [{"role": k, "tag_id": v} for k, v in roles.items()]}, user)
            except ApiError as err:
                failed_aids.add(aid)
                for sid, old_t, new_t in renamed_for.get(aid, []):
                    undo.setdefault(sid, {})[new_t] = old_t
                for res in results:
                    r = rows.get(res["i"])
                    if r and (r.get("decision") or {}).get("asset_id") == aid and res["status"] == "applied":
                        res.update(status="failed", why=err.message + (" (its renames were undone)" if renamed_for.get(aid) else ""))
                        r["decision"].update(status="failed", why=res["why"])
        # all or nothing per equipment: a rename whose binding failed is put back, one more revision per source
        for sid, back in undo.items():
            cfg = await self.store.run(self.store.get_source, sid)
            for pt in cfg.get("points") or []:
                if pt.get("tag_id") in back:
                    pt["tag_id"] = back[pt["tag_id"]]
            await self.p.save_source(cfg, user, False, sid)
            for new_t in back:
                renames[sid].pop(next(o for o, n in renames[sid].items() if n == new_t), None)
        renames = {sid: ren for sid, ren in renames.items() if ren}
        binds = {aid: roles for aid, roles in binds.items() if aid not in failed_aids}
        if binds:                                        # the site's alarm rules watch the newly bound tags at once
            await self.p.alarms.rebuild()
            await self.p.alarms.reevaluate(sorted({t for roles in binds.values() for t in roles.values()}))
        await self.store.run(self.store.save_record, "taglist", list_id, doc["site"], doc)
        n_ok = sum(1 for x in results if x["status"] == "applied")
        await self.store.run(self.store.audit, user, "taglist.apply", list_id,
                             f"{n_ok} applied ({sum(len(v) for v in renames.values())} renamed), {len(results) - n_ok} failed")
        return {"applied": n_ok, "renamed": sum(len(v) for v in renames.values()), "failed": [x for x in results if x["status"] == "failed"][:200],
                "list": self.view(doc, rows=False)}

    # ---------------------------------------------------------------- coverage (used by commissioning)
    async def coverage(self, site: str) -> dict:
        from .templates import conformance
        mine, _ = await self._site_assets(site)
        eqs = [a for a in mine if a.get("template") and a["asset_id"] != site]
        templates = await self._templates()
        binds = await self.store.run(self.store.asset_tags, [a["asset_id"] for a in eqs])
        info = await self.store.run(self.store.tag_values, sorted({b["tag_id"] for v in binds.values() for b in v}))
        incomplete = []
        for a in eqs:
            t = templates.get(a["template"])
            if not t:
                continue
            bs = [{**b, **{k: info.get(b["tag_id"], {}).get(k) for k in ("data_type", "unit")}} for b in binds.get(a["asset_id"], [])]
            c = conformance(t, a.get("attrs") or {}, bs)
            missing = [r["role"] for r in c["roles"] if r["status"] in ("missing", "wrong_type", "wrong_unit", "unknown_tag")]
            if missing:
                incomplete.append({"asset_id": a["asset_id"], "name": a["name"], "missing": missing})
        tags = sorted({b["tag_id"] for v in binds.values() for b in v})
        latest = await self.store.run(self.store.latest_of, tags)
        acq = (await self._acquired())["points"]
        up = {x["source_id"] for x in await self.store.run(self.store.list_sources) if x.get("enabled") and x.get("state") in ("running", "connected")}
        # a point that reports by exception keeps its last value: it is live while its source is connected
        return {"equipment": len(eqs), "complete": len(eqs) - len(incomplete), "incomplete": incomplete, "tags": tags,
                "latest": {t: {"v": v, "q": q, "ts_ms": ts, "source_up": (acq.get(t) or {}).get("source_id") in up} for t, (v, q, ts) in latest.items()}}

    # ---------------------------------------------------------------- commissioning
    MANUAL = [
        ("survey", "Site survey done and signed by the site's engineer (docs/site-kit/01-site-survey-checklist.md)"),
        ("network", "Network approved by the customer's IT: outbound only, firewall rules recorded"),
        ("backup", "Nightly backup running off the server, and one restore tested on another computer"),
        ("training", "Operators, engineers and technicians trained (the user guide by role)"),
        ("phones", "Technicians' phones have the app, alerts on, and scanned a QR sticker"),
        ("handover", "Go-live pack handed over: contacts, support hours, how to report a problem"),
    ]

    async def _rec(self, kind: str, site: str) -> dict:
        return await self.store.run(self.store.get_record, kind, site) or {"site": site, "manual": {}, "tested": {}, "went_live": None, "signoffs": [], "hours": {}}

    async def commissioning(self, site: str) -> dict:
        now = self.clock()
        rec = await self._rec("commissioning", site)
        cov = await self.coverage(site)
        checks = []

        def check(cid, name, passed, detail, blocker=True, items=None):
            checks.append({"id": cid, "name": name, "passed": bool(passed), "detail": detail, "blocker": blocker, "items": (items or [])[:20]})
        # 1 sources
        tag_src = {p["source_id"] for t, p in (await self._acquired())["points"].items() if t in set(cov["tags"])}
        srcs = [s for s in await self.store.run(self.store.list_sources) if s.get("enabled") and (s.get("site_id") == site or s["source_id"] in tag_src)]
        down = [s["source_id"] for s in srcs if s.get("state") not in ("running", "connected")]
        check("sources", "Every source of the site connected", srcs and not down,
              f"{len(srcs) - len(down)} of {len(srcs)} connected" if srcs else "no source feeds this site yet", items=down)
        # 2 equipment bound
        check("equipment", "Every piece of equipment has its required values bound", cov["equipment"] and not cov["incomplete"],
              f"{cov['complete']} of {cov['equipment']} complete", items=[f"{x['asset_id']}: {', '.join(x['missing'])}" for x in cov["incomplete"]])
        # 3 live values
        stale = [t for t in cov["tags"] if not _fresh(cov["latest"].get(t), now, 15 * 60_000)]
        share = 100 * (len(cov["tags"]) - len(stale)) / len(cov["tags"]) if cov["tags"] else 0
        check("values", "Values live (at least 98 % of bound tags good and current)", cov["tags"] and share >= 98,
              f"{share:.1f} % of {len(cov['tags']):,} tags good and current", items=stale)
        # 4 alarm rules seen raised (or marked tested)
        rules = await self._site_rules(site, cov)
        since = int(rec.get("started") or (now - 90 * DAY))
        seen = {r[2] for r in await self.store.run(self.store.alarm_event_rows, since, now + 1) if r[5] == "active"}
        untested = [r for r in rules if r not in seen and r not in rec["tested"]]
        check("alarms", "Every alarm rule of the site raised once (or marked tested)", rules and not untested,
              f"{len(rules) - len(untested)} of {len(rules)} rules tested", items=untested)
        # 5 notifications
        rotas = [d for d in await self.store.run(self.store.notify_docs, "rota") if (d["doc"].get("members") or d["doc"].get("people"))]
        sent = [x for x in await self.store.run(self.store.notify_log, now - 30 * DAY, now + 1, None, None, None, None, 200)
                if x.get("status") in ("sent", "delivered", "read")]
        check("notify", "Someone on call, and a message delivered in the last 30 days", rotas and sent,
              f"{len(rotas)} rota(s), {len(sent)} message(s) delivered")
        # 6 people
        used = await self.store.run(self.store.usage, _day(now - 7 * DAY), _day(now))
        people = sorted({u["username"] for u in used})
        check("people", "At least two named people signed in during the last 7 days", len(people) >= 2, ", ".join(people[:10]) or "nobody yet")
        # 7 licence
        lic = await self.p.licensing.status()
        lic_ok = not lic["evaluation"] and not lic["development"] and site in (lic.get("licensed_sites") or {}) and lic["state"] in ("ok", "warning")
        check("licence", "The customer's licence installed and covering the site", lic_ok,
              ("evaluation" if lic["evaluation"] else "development licence" if lic["development"] else lic["licence"].get("customer") or "") +
              f" · {lic['state']}" + ("" if site in (lic.get("licensed_sites") or {}) else f" · site {site} not in it"))
        # 8 maintenance plans
        plans = [p for p in self.p.maintenance.plans.values()
                 if (p.get("applies_to") or {}).get("template") in {e.template for e in await self._equipment(site)} or
                 (p.get("applies_to") or {}).get("asset_id", "").startswith(site)]
        check("maintenance", "Maintenance plans for the site's equipment", plans, f"{len(plans)} plan(s)")
        # 9 remote support
        sup = getattr(self.p, "support", None)
        link = sup.link_status() if sup else {}
        check("support", "Remote support sending its health to Opcare", link.get("ok"),
              link.get("detail") or "not set up (Admin → Remote support)", blocker=False)
        manual = [{"id": k, "name": n, **(rec["manual"].get(k) or {"done": False})} for k, n in self.MANUAL]
        blockers = [c["name"] for c in checks if c["blocker"] and not c["passed"]] + [m["name"] for m in manual if not m["done"]]
        return {"site": site, "checks": checks, "manual": manual, "rules": rules, "tested": rec["tested"], "ready": not blockers,
                "blockers": blockers, "went_live": rec.get("went_live")}

    async def _site_rules(self, site: str, cov: dict) -> list[str]:
        here = {e.template for e in await self._equipment(site)}
        tags = set(cov["tags"])
        out = []
        for rid, r in self.p.alarms.rules.items():
            d = getattr(r, "doc", r)
            t = d.get("target") or {}
            if t.get("template") in here or t.get("tag") in tags or any(x in tags for x in (t.get("tags") or [])):
                out.append(rid)
        return sorted(out)

    async def mark(self, site: str, body: dict, user: str) -> dict:
        """{item, done, note} for a manual item, or {rule, tested: true, note} for an alarm rule tested by hand."""
        await self._site_assets(site)
        rec = await self._rec("commissioning", site)
        body = body if isinstance(body, dict) else {}
        note = str(body.get("note") or "")[:300]
        if body.get("item"):
            if body["item"] not in dict(self.MANUAL):
                raise ApiError(400, "BAD_REQUEST", f"item: one of {', '.join(k for k, _ in self.MANUAL)}")
            rec["manual"][body["item"]] = {"done": bool(body.get("done", True)), "by": user, "at": self.clock(), "note": note}
        elif body.get("rule"):
            if body["rule"] not in self.p.alarms.rules:
                raise ApiError(404, "NOT_FOUND", f"rule {body['rule']} not found")
            if body.get("tested", True):
                rec["tested"][body["rule"]] = {"by": user, "at": self.clock(), "note": note}
            else:
                rec["tested"].pop(body["rule"], None)
        else:
            raise ApiError(400, "BAD_REQUEST", "item or rule")
        await self.store.run(self.store.save_record, "commissioning", site, None, rec)
        await self.store.run(self.store.audit, user, "commissioning.mark", site, str(body.get("item") or body.get("rule")))
        return await self.commissioning(site)

    async def go_live(self, site: str, body: dict, user: str, at: int | None = None) -> dict:
        """at: a past go-live time, for tests and replays only: never from the API (a user's name proves nothing)."""
        c = await self.commissioning(site)
        body = body if isinstance(body, dict) else {}
        exceptions = str(body.get("exceptions") or "").strip()
        if c["went_live"]:
            raise ApiError(409, "ALREADY_LIVE", f"site {site} went live on {_day(c['went_live']['at'])}")
        if not c["ready"] and len(exceptions) < 10:
            raise ApiError(409, "NOT_READY", "not ready to go live: " + "; ".join(c["blockers"][:5]) +
                           " (or give the agreed exceptions, at least 10 characters)")
        rec = await self._rec("commissioning", site)
        at = int(at) if at is not None else self.clock()
        rec["went_live"] = {"at": at, "by": user, "exceptions": exceptions[:1000] if not c["ready"] else "", "blockers": c["blockers"]}
        await self.store.run(self.store.save_record, "commissioning", site, None, rec)
        await self.store.run(self.store.audit, user, "commissioning.go-live", site, exceptions[:200])
        return await self.commissioning(site)

    # ---------------------------------------------------------------- Gate 8
    async def sample(self) -> None:
        """Each hour: the share of each live site's bound tags that are fresh (the 'data' criterion)."""
        now = self.clock()
        hour = now - now % HOUR
        for rec in await self.store.run(self.store.list_records, "commissioning", None, 200):
            if not rec.get("went_live") or now - rec["went_live"]["at"] > 45 * DAY:
                continue
            try:
                cov = await self.coverage(rec["site"])
            except ApiError:
                continue
            tags = cov["tags"]
            fresh = sum(1 for t in tags if _fresh(cov["latest"].get(t), now, HOUR))
            g = await self._rec("gate8", rec["site"])
            g["hours"][str(hour)] = round(100 * fresh / len(tags), 2) if tags else 0.0
            await self.store.run(self.store.save_record, "gate8", rec["site"], None, g)

    async def gate8(self, site: str) -> dict:
        now = self.clock()
        c = await self._rec("commissioning", site)
        g = await self._rec("gate8", site)
        mine, _ = await self._site_assets(site)
        ids = {a["asset_id"] for a in mine}
        pack = next((a for a in mine if a["asset_id"] == site), {})
        from_pack = bool((pack.get("attrs") or {}).get("Building type")) or any((a.get("attrs") or {}).get("Tag prefix") for a in mine)
        live = c.get("went_live")
        crit = []
        weeks = []
        if live:
            f = live["at"]
            t = min(now, f + 30 * DAY)
            days = (now - f) / DAY
            w = await self.p.pilot.window(f, t) if t > f else {"uptime": None, "days_used": 0, "people": [], "downtime_minutes": 0, "outages": []}
            # days to be used: every whole calendar day (UTC) inside the window, each one on its own, so using the
            # platform every other day can never pass; the partly covered days at either end are not required
            whole = _whole_days(f, t)
            need = max(1, len(whole)) if days >= 30 else len(whole)
            used = await self._days_used(whole)
            w["days_used"] = used
            hours = {int(k): v for k, v in g["hours"].items() if f <= int(k) < t}
            expected = max(len(hours), int((t - f) // HOUR))           # an hour without a sample (platform down) counts as 0
            data = round(sum(hours.values()) / expected, 2) if hours else None
            alarms = await self._alarms_acted(ids, f, t)
            wos = [o for o in await self.store.run(self.store.work_orders, "done", f, t, None, 5000) if o.get("asset_id") in ids
                   and o.get("closed_ms") and f <= o["closed_ms"] < t]
            crit = [
                {"id": "live", "name": "Live on the pack for 30 days", "passed": days >= 30 and from_pack,
                 "detail": f"day {min(30, int(days) + 1)} of 30 since {_day(f)}" + ("" if from_pack else " · the site was not set up from an industry pack")},
                {"id": "uptime", "name": "Uptime at least 99.5 %", "passed": days >= 30 and (w["uptime"] or 0) >= 99.5,
                 "detail": f"{w['uptime']} % · {w['downtime_minutes']} minutes down or without data" if w["uptime"] is not None else "no minutes yet",
                 "on_track": w["downtime_minutes"] <= 216},
                {"id": "used", "name": "Used every day by a named person", "passed": days >= 30 and w["days_used"] >= need,
                 "detail": f"{min(w['days_used'], need)} of {need} whole days · {', '.join(w['people'][:8])}", "on_track": w["days_used"] >= need},
                {"id": "data", "name": "Data complete: at least 98 % of bound tags fresh", "passed": days >= 30 and (data or 0) >= 98,
                 "detail": f"{data} % over {len(hours)} hourly samples" if data is not None else "no sample yet (hourly)", "on_track": data is None or data >= 98},
                {"id": "alarms", "name": "At least 90 % of high and critical alarms acknowledged within 30 minutes",
                 "passed": days >= 30 and alarms["share"] is not None and alarms["share"] >= 90,
                 "detail": f"{alarms['in_time']} of {alarms['total']} ({alarms['share']} %)" if alarms["total"] else "no high or critical alarm yet",
                 "on_track": alarms["share"] is None or alarms["share"] >= 90},
                {"id": "work", "name": "At least 4 work orders closed in the platform", "passed": len(wos) >= 4, "detail": f"{len(wos)} closed"},
            ]
            for k in range(0, 5):
                wf, wt = f + k * 7 * DAY, min(f + (k + 1) * 7 * DAY, f + 30 * DAY, now)
                if wf >= wt:
                    break
                ww = await self.p.pilot.window(wf, wt)
                hh = [v for kk, v in hours.items() if wf <= kk < wt]
                aa = await self._alarms_acted(ids, wf, wt)
                weeks.append({"week": k + 1, "from": _day(wf), "to": _day(wt - 1), "uptime": ww["uptime"], "days_used": ww["days_used"],
                              "people": ww["people"], "data": round(sum(hh) / len(hh), 2) if hh else None, "alarms": aa["total"],
                              "alarms_in_time": aa["share"], "work_orders": sum(1 for o in wos if wf <= o["closed_ms"] < wt),
                              "outages": ww["outages"][:5]})
        ready = bool(crit) and all(x["passed"] for x in crit)
        if not live:
            status = "not_live"
        elif ready:
            status = "passed" if g["signoffs"] else "ready"
        else:
            status = "on_track" if all(x["passed"] or x.get("on_track", True) for x in crit) else "at_risk"
        return {"gate": "Gate 8: a real compound live on the pack for 30 days", "site": site, "went_live": live, "criteria": crit, "weeks": weeks,
                "ready": ready, "signed": ready and bool(g["signoffs"]), "signoffs": g["signoffs"], "status": status}

    async def _days_used(self, whole: list[str]) -> int:
        """How many of these calendar days had a named person signed in (a usage row of that very day)."""
        if not whole:
            return 0
        rows = await self.store.run(self.store.usage, whole[0], whole[-1])
        seen = {u["day"] for u in rows if u.get("username") and (u.get("requests") or u.get("first_ms") is not None)}
        return sum(1 for d in whole if d in seen)

    async def _alarms_acted(self, ids: set[str], f: int, t: int) -> dict:
        ev = await self.store.run(self.store.alarm_events, f, t + 30 * 60_000, None, None, None, None, 100_000)
        ev.sort(key=lambda e: e["id"])
        acts, acks = [], {}
        for e in ev:
            if e.get("asset_id") not in ids:
                continue
            ts = _iso_ms(e["ts"])
            if e["event"] == "active" and e.get("priority") in ("high", "critical") and ts < t and e.get("comment") != "shelved":
                acts.append((e["alarm_id"], ts))
            elif e["event"] == "ack":
                acks.setdefault(e["alarm_id"], []).append(ts)
        in_time = sum(1 for aid, ts in acts if any(ts <= a <= ts + 30 * 60_000 for a in acks.get(aid, [])))
        return {"total": len(acts), "in_time": in_time, "share": round(100 * in_time / len(acts), 1) if acts else None}

    async def sign8(self, site: str, body: dict, who: dict) -> dict:
        g = await self.gate8(site)
        if not g["ready"]:
            raise ApiError(409, "NOT_READY", "every criterion must pass before Gate 8 is signed: " +
                           ", ".join(c["name"] for c in g["criteria"] if not c["passed"]) if g["criteria"] else "the site has not gone live")
        body = body if isinstance(body, dict) else {}
        name, customer = str(body.get("name") or "").strip(), str(body.get("customer") or "").strip()
        if len(name) < 2 or len(customer) < 2:
            raise ApiError(400, "BAD_REQUEST", "name (Opcare) and customer (the customer's representative who accepts)")
        rec = await self._rec("gate8", site)
        rec["signoffs"].append({"name": name[:80], "customer": customer[:120], "comment": str(body.get("comment") or "")[:500],
                                "user": who["user"], "at": self.clock()})
        await self.store.run(self.store.save_record, "gate8", site, None, rec)
        await self.store.run(self.store.audit, who["user"], "gate8.sign", site, f"{name[:80]} / {customer[:80]}")
        return await self.gate8(site)

    async def live_sites(self) -> list[dict]:
        out = []
        for rec in await self.store.run(self.store.list_records, "commissioning", None, 200):
            out.append({"site": rec["site"], "went_live": rec.get("went_live")})
        return out

    # ---------------------------------------------------------------- loop
    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _loop(self) -> None:
        while True:
            now = self.clock()
            await asyncio.sleep(max(5.0, (HOUR - now % HOUR) / 1000 + 5))
            try:
                await self.sample()
            except Exception:                                  # noqa: BLE001 – keep sampling next hour
                log.exception("site kit: hourly sample failed")


def _address_text(address) -> str | None:
    """The name a device gives the point: an OPC UA node identifier, a BACnet object name, a topic or JSON pointer."""
    if not isinstance(address, dict):
        return None
    for k in ("object_name", "name", "node_id", "symbol", "topic", "pointer", "path", "metric", "item"):
        v = address.get(k)
        if isinstance(v, str) and v:
            return v.rsplit(";s=", 1)[-1] if ";s=" in v else v
    return None


HELD_MAX = DAY      # a point that reports by exception counts as current for at most a day without a new value


def _fresh(v: dict | None, now: int, within: int) -> bool:
    """A good value (OPC quality 192 and above; none given counts as good) received within the time, or, for a point
    that reports by exception, held for at most a day while its source is connected (a gateway that stays connected
    while the devices behind it are dead does not keep stale values 'current' for ever)."""
    if not v or v.get("ts_ms") is None or not (v.get("q") is None or v["q"] >= 192):
        return False
    age = now - v["ts_ms"]
    return age <= within or (bool(v.get("source_up")) and age <= HELD_MAX)


def _cell(x) -> str:
    """A CSV cell that Excel will not run as a formula (names come from contractors' files and from devices)."""
    t = str(x)
    return "'" + t if t[:1] in ("=", "+", "-", "@", "\t", "\r") else t


def _uncell_line(line: str) -> str:
    """The exported cells read back: a leading quote added by _cell is removed again."""
    return re.sub(r"(^|,)'([=+\-@])", r"\1\2", line)


def _day(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).date().isoformat()


def _whole_days(f: int, t: int) -> list[str]:
    """The calendar days (UTC) lying wholly inside [f, t)."""
    start = -(-f // DAY) * DAY
    return [_day(d) for d in range(start, t - DAY + 1, DAY)]


def _iso_ms(s: str) -> int:
    return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() * 1000)
