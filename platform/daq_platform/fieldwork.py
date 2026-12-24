"""Field work (roadmap 2.4): what the technician app works with.

    my alarms     the alarms of the policies that call the technician (directly or through a rota he is in)
    work orders   opened from an alarm or by hand; assigned, worked, closed with what was done; notes and photos
    asset lookup  by the QR sticker on a pump or a meter: live values, alarms, open work orders
    meter rounds  readings typed in where there is no connection; they go into history like connector values

A work order:
    {"wo_id", "title", "asset_id", "alarm_id", "priority", "state": requested | open | in_progress | done | cancelled, "assignee",
     "created_by", "log": [{"ts", "by", "kind": created | note | state | photo | assigned, "text", "photo_id"}], "result"}
Readings sent twice (a phone that lost the answer and sends its queue again) are kept once: each carries a client_id.
"""
from __future__ import annotations

import re
import uuid

from .services import ApiError
from .store import iso_to_ms, ms_to_iso, now_ms

STATES = ("requested", "open", "in_progress", "done", "cancelled")
# requested: raised by the predictive model (6.2) for the planner, who approves it (open) or cancels it
NEXT = {"requested": {"open", "cancelled"}, "open": {"in_progress", "done", "cancelled"}, "in_progress": {"open", "done", "cancelled"}, "done": {"open"}, "cancelled": {"open"}}
PRIORITIES = ("critical", "high", "medium", "low")
PHOTO_TYPES = {"image/jpeg", "image/png", "image/webp"}
MAX_PHOTO = 6 * 1024 * 1024
MAX_PHOTOS = 12
ROUND_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,59}")
TAG_ID = re.compile(r"[A-Za-z0-9_.:\-/]{1,200}")


def _txt(v, n: int) -> str:
    return str(v or "").strip()[:n]


class FieldWork:
    def __init__(self, store, platform=None, clock=now_ms):
        self.store, self.platform, self.clock = store, platform, clock
        self.rounds: dict[str, dict] = {}
        self.open_orders: list[dict] = []          # open work orders, to show next to their alarms

    async def load(self) -> None:
        self.rounds = {r["round_id"]: r for r in await self.store.run(self.store.list_rounds)}
        await self.refresh_open()

    # -------------------------------------------------------------- my alarms
    def person_of(self, username: str) -> dict | None:
        n = self.platform.notify if self.platform else None
        return next((p for p in n.people.values() if p.get("username") == username), None) if n else None

    def my_policies(self, username: str) -> list[dict]:
        """Policies that call this person, directly or through a rota he belongs to (on call now or not)."""
        n = self.platform.notify
        me = self.person_of(username)
        if not me:
            return []
        pid = me["person_id"]
        rotas = set()
        for rid, r in n.rotas.items():
            members = set(r.get("members") or []) | set(r.get("fallback") or []) | {p for sh in r.get("shifts") or [] for p in sh.get("people", [])}
            if pid in members:
                rotas.add(rid)
        out = []
        for pol in n.policies.values():
            targets = [t for st in pol["steps"] for t in st["targets"]]
            if any(t.get("person") == pid or t.get("rota") in rotas for t in targets):
                out.append(pol)
        return out

    def my_alarms(self, username: str, everything: bool = False) -> dict:
        eng = self.platform.alarms
        pols = self.my_policies(username)
        views = []
        for a in eng.alarms.values():
            if a.get("shelved_until") or (not a.get("active") and a.get("acked")):
                continue
            if everything or any(self.platform.notify.matches(p, a) for p in pols):
                views.append(eng.view(a))
        rank = {p: i for i, p in enumerate(PRIORITIES)}
        views.sort(key=lambda v: (v["acked"], rank.get(v["priority"], 9), -(iso_to_ms(v["activated"]) if v.get("activated") else 0)))
        open_wo = {}
        for w in self.open_orders:
            if w.get("alarm_id"):
                open_wo[w["alarm_id"]] = w["wo_id"]
        for v in views:
            v["work_order"] = open_wo.get(v["alarm_id"])
        return {"alarms": views, "mine": bool(pols), "person": (self.person_of(username) or {}).get("person_id")}

    async def refresh_open(self) -> None:
        self.open_orders = await self.store.run(lambda: self.store.work_orders(state="open", limit=1000))

    # -------------------------------------------------------------- work orders
    async def create(self, data: dict, user: str, link: dict | None = None) -> dict:
        """link: what the work order was opened from, kept in its document (a line stop, step 4.2/Gate 4)."""
        if not isinstance(data, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        alarm = None
        if data.get("alarm_id"):
            alarm = self.platform.alarms.alarms.get(data["alarm_id"])
            if not alarm:
                raise ApiError(404, "NOT_FOUND", f"no active alarm {data['alarm_id']}")
            same = await self.store.run(lambda: self.store.work_orders(state="open", alarm_id=data["alarm_id"]))
            if same:
                raise ApiError(409, "EXISTS", f"work order #{same[0]['wo_id']} is already open for this alarm", details=[same[0]["wo_id"]])
        title = _txt(data.get("title"), 160) or (alarm and (alarm.get("message_ar") if data.get("lang") == "ar" and alarm.get("message_ar") else alarm.get("message"))) or ""
        if not title:
            raise ApiError(400, "BAD_REQUEST", "title: what is to be done")
        asset = data.get("asset_id") or (alarm or {}).get("asset_id")
        if asset and asset not in await self.store.run(self.store.asset_names):
            raise ApiError(400, "BAD_REQUEST", f"asset_id: no asset {asset}")
        prio = data.get("priority") if data.get("priority") in PRIORITIES else (alarm or {}).get("priority", "medium")
        t = ms_to_iso(self.clock())
        doc = {"title": title, "asset_id": asset, "alarm_id": (alarm or {}).get("alarm_id"), "priority": prio, "state": "open",
               "assignee": _txt(data.get("assignee"), 60) or user, "created_by": user, "description": _txt(data.get("description"), 2000),
               "log": [{"ts": t, "by": user, "kind": "created", "text": title}], "result": "", "photos": []}
        if isinstance(data.get("maintenance"), dict) and user == "maintenance-plan":      # opened by a maintenance plan (step 4.1)
            doc["maintenance"] = data["maintenance"]
        if data.get("lockout"):                    # a lock-out / permit to work: no command on this equipment while open (5.2)
            doc["lockout"] = True
        if isinstance(data.get("prediction"), dict) and user == "predictive":            # a request from the predictive model (6.2)
            doc["prediction"] = data["prediction"]
            doc["state"] = "requested"
        if isinstance(data.get("resident"), dict) and user.startswith("resident:"):     # a resident's request (step 9.2)
            doc["resident"] = {k: str(data["resident"].get(k) or "")[:120] for k in ("resident_id", "name", "villa")}
            doc["state"], doc["assignee"] = "requested", ""
        if link:
            doc["link"] = link
        wo_id = await self.store.run(self.store.create_work_order, doc)
        if alarm:
            await self.platform.alarms.comment(alarm["alarm_id"], f"work order #{wo_id} opened by {user}", user)
        await self.refresh_open()
        return await self.get(wo_id)

    async def get(self, wo_id: int) -> dict:
        w = await self.store.run(self.store.get_work_order, int(wo_id))
        if not w:
            raise ApiError(404, "NOT_FOUND", f"no work order #{wo_id}")
        names = await self.store.run(self.store.asset_names)
        n = names.get(w.get("asset_id") or "", (None, None, None))
        return {**w, "asset_name": n[0], "asset_name_ar": n[2]}

    async def update(self, wo_id: int, data: dict, user: str) -> dict:
        """{state, note, assignee, result, title}: each change becomes a line of the work order's log."""
        w = await self.get(wo_id)
        if not isinstance(data, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        t = ms_to_iso(self.clock())
        changed = False
        if data.get("title") and _txt(data["title"], 160) != w["title"]:
            w["title"] = _txt(data["title"], 160)
            changed = True
        if "assignee" in data and _txt(data["assignee"], 60) and _txt(data["assignee"], 60) != w.get("assignee"):
            w["assignee"] = _txt(data["assignee"], 60)
            w["log"].append({"ts": t, "by": user, "kind": "assigned", "text": w["assignee"]})
            changed = True
        if data.get("note"):
            w["log"].append({"ts": t, "by": user, "kind": "note", "text": _txt(data["note"], 2000)})
            changed = True
        if data.get("result") is not None and _txt(data.get("result"), 2000) != w.get("result"):
            w["result"] = _txt(data["result"], 2000)
            changed = True
        st = data.get("state")
        if st and st != w["state"]:
            if st not in STATES or st not in NEXT[w["state"]]:
                raise ApiError(409, "BAD_STATE", f"a work order that is {w['state']} cannot become {st}")
            if st == "done" and not (w.get("result") or "").strip():
                raise ApiError(400, "BAD_REQUEST", "result: say what was done before closing the work order")
            w["log"].append({"ts": t, "by": user, "kind": "state", "text": st})
            w["state"] = st
            changed = True
            if st == "done" and w.get("alarm_id") and w["alarm_id"] in self.platform.alarms.alarms:
                await self.platform.alarms.comment(w["alarm_id"], f"work order #{w['wo_id']} done by {user}: {w['result'][:200]}", user)
        if changed:
            keep = {k: w[k] for k in ("title", "asset_id", "alarm_id", "priority", "state", "assignee", "created_by", "description", "log", "result", "photos")}
            for k in ("maintenance", "link", "lockout", "prediction", "resident"):
                if w.get(k):
                    keep[k] = w[k]
            await self.store.run(self.store.update_work_order, w["wo_id"], keep)
            await self.refresh_open()
        return await self.get(w["wo_id"])

    async def add_photo(self, wo_id: int, data: bytes, mime: str, user: str, caption: str = "") -> dict:
        w = await self.get(wo_id)
        mime = (mime or "").split(";")[0].strip().lower()
        if mime not in PHOTO_TYPES:
            raise ApiError(415, "UNSUPPORTED", "a photo: JPEG, PNG or WebP")
        if not data or len(data) > MAX_PHOTO:
            raise ApiError(413, "TOO_LARGE", f"a photo up to {MAX_PHOTO // 1024 // 1024} MB")
        if len(w.get("photos") or []) >= MAX_PHOTOS:
            raise ApiError(409, "TOO_MANY", f"at most {MAX_PHOTOS} photos on a work order")
        magic = {"image/jpeg": b"\xff\xd8", "image/png": b"\x89PNG", "image/webp": b"RIFF"}[mime]
        if not data.startswith(magic):
            raise ApiError(415, "UNSUPPORTED", "the file is not the image type it says")
        pid = uuid.uuid4().hex[:20]
        await self.store.run(self.store.add_photo, pid, w["wo_id"], mime, data, user)
        w["photos"] = (w.get("photos") or []) + [pid]
        w["log"].append({"ts": ms_to_iso(self.clock()), "by": user, "kind": "photo", "text": _txt(caption, 200), "photo_id": pid})
        keep = {k: w[k] for k in ("title", "asset_id", "alarm_id", "priority", "state", "assignee", "created_by", "description", "log", "result", "photos")}
        for k in ("maintenance", "link", "lockout", "prediction", "resident"):  # a photo keeps what the work order was opened from
            if w.get(k):
                keep[k] = w[k]
        await self.store.run(self.store.update_work_order, w["wo_id"], keep)
        return await self.get(w["wo_id"])

    async def list(self, state: str | None, mine: str | None) -> list[dict]:
        items = await self.store.run(lambda: self.store.work_orders(state=state or None, limit=500))
        if mine:
            items = [w for w in items if w.get("assignee") == mine or w.get("created_by") == mine]
        names = await self.store.run(self.store.asset_names)
        for w in items:
            n = names.get(w.get("asset_id") or "", (None, None, None))
            w["asset_name"], w["asset_name_ar"] = n[0], n[2]
            w.pop("log", None)
        return items

    # -------------------------------------------------------------- asset lookup (QR sticker)
    async def asset_card(self, asset_id: str) -> dict:
        names = await self.store.run(self.store.asset_names)
        if asset_id not in names:
            raise ApiError(404, "NOT_FOUND", f"no asset {asset_id}")
        a = await self.store.run(self.store.get_asset, asset_id)
        roles = await self.store.run(self.store.asset_bindings, asset_id)
        values = await self.store.run(self.store.tag_values, list(roles.values())) if roles else {}
        info = await self.store.run(self.store.tag_info, list(roles.values())) if roles else {}
        alarms = [self.platform.alarms.view(x) for x in self.platform.alarms.alarms.values()
                  if (x.get("asset_id") or "") == asset_id or (x.get("asset_id") or "").startswith(asset_id + ".")]
        wos = [w for w in await self.store.run(lambda: self.store.work_orders(state="open", limit=1000)) if w.get("asset_id") == asset_id]
        path, p = [], names[asset_id][1]
        while p and p in names and len(path) < 20:
            path.insert(0, {"asset_id": p, "name": names[p][0], "name_ar": names[p][2]})
            p = names[p][1]
        return {"asset_id": asset_id, "name": a["name"], "name_ar": a.get("name_ar"), "kind": a["kind"], "template": a.get("template"),
                "attrs": a.get("attrs") or {}, "path": path,
                "values": [{"role": r, "tag_id": t, "name": info.get(t, {}).get("name"), **(values.get(t) or {})} for r, t in sorted(roles.items())],
                "alarms": alarms, "work_orders": [{"wo_id": w["wo_id"], "title": w["title"], "state": w["state"], "assignee": w.get("assignee")} for w in wos],
                "children": [{"asset_id": c, "name": n, "name_ar": ar} for c, (n, par, ar) in sorted(names.items()) if par == asset_id][:200]}

    @staticmethod
    def qr_svg(url: str, label: str | None = None) -> str:
        try:
            import segno                                  # BSD; QR codes for the asset stickers
        except ImportError as exc:                        # pragma: no cover
            raise ApiError(501, "NOT_AVAILABLE", f"QR stickers need segno (pip install segno): {exc}") from None
        return segno.make(url, error="m").svg_inline(scale=5, border=2, dark="#0B1F33")

    # -------------------------------------------------------------- meter rounds
    def clean_round(self, doc: dict, rid: str) -> dict:
        if not isinstance(doc, dict):
            raise ApiError(400, "BAD_REQUEST", "a round is an object")
        errs = []
        if not ROUND_ID.fullmatch(rid or ""):
            errs.append("round_id: lower-case letters, digits and dashes")
        pts = doc.get("points") or []
        if not isinstance(pts, list) or not 1 <= len(pts) <= 300:
            errs.append("points: 1 to 300 readings")
            pts = []
        out = {"round_id": rid, "name": _txt(doc.get("name"), 80) or rid, "name_ar": _txt(doc.get("name_ar"), 80) or None,
               "site": _txt(doc.get("site"), 60) or "manual", "points": []}
        for i, p in enumerate(pts):
            if not isinstance(p, dict) or not TAG_ID.fullmatch(str(p.get("tag_id") or "")):
                errs.append(f"points/{i}/tag_id: required (an existing tag, or a new one for this meter)")
                continue
            kind = p.get("kind") if p.get("kind") in ("counter", "value") else "value"
            q = {"tag_id": p["tag_id"], "label": _txt(p.get("label"), 80) or p["tag_id"], "label_ar": _txt(p.get("label_ar"), 80) or None,
                 "asset_id": _txt(p.get("asset_id"), 100) or None, "unit": _txt(p.get("unit"), 20) or None, "kind": kind}
            for k in ("min", "max"):
                if p.get(k) is not None:
                    try:
                        q[k] = float(p[k])
                    except (TypeError, ValueError):
                        errs.append(f"points/{i}/{k}: a number")
            out["points"].append(q)
        if errs:
            raise ApiError(400, "BAD_REQUEST", errs[0], details=errs)
        return out

    async def save_round(self, rid: str, doc: dict, user: str, create: bool) -> dict:
        if create and rid in self.rounds:
            raise ApiError(409, "EXISTS", f"round '{rid}' already exists")
        r = self.clean_round(doc, rid)
        await self.store.run(self.store.register_manual_tags, r["points"], r["site"])
        await self.store.run(self.store.save_round, r, user)
        await self.load()
        return self.rounds[rid]

    async def round_view(self, rid: str) -> dict:
        r = self.rounds.get(rid)
        if not r:
            raise ApiError(404, "NOT_FOUND", f"no round '{rid}'")
        last = await self.store.run(self.store.tag_values, [p["tag_id"] for p in r["points"]])
        names = await self.store.run(self.store.asset_names)
        return {**r, "points": [{**p, "last": last.get(p["tag_id"]), "asset_name": names.get(p.get("asset_id") or "", (None,))[0],
                                 "asset_name_ar": names.get(p.get("asset_id") or "", (None, None, None))[2]} for p in r["points"]]}

    async def submit(self, rid: str, readings: list, user: str, confirm: bool = False) -> dict:
        """[{tag_id, value, ts?, note?, client_id}] -> stored and sent into history. Out-of-range values and counters going
        backwards come back as warnings unless confirm=true (the technician checked the meter again)."""
        r = self.rounds.get(rid)
        if not r:
            raise ApiError(404, "NOT_FOUND", f"no round '{rid}'")
        if not isinstance(readings, list) or not readings or len(readings) > 300:
            raise ApiError(400, "BAD_REQUEST", "readings: 1 to 300 {tag_id, value}")
        pts = {p["tag_id"]: p for p in r["points"]}
        last = await self.store.run(self.store.tag_values, list(pts))
        now = self.clock()
        rows, warnings, errors = [], [], []
        for i, x in enumerate(readings):
            if not isinstance(x, dict) or x.get("tag_id") not in pts:
                errors.append(f"readings/{i}: tag_id is not a point of this round")
                continue
            try:
                v = float(str(x.get("value")).replace(",", "").replace("٫", ".").translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")))
            except (TypeError, ValueError):
                errors.append(f"readings/{i}: value is not a number")
                continue
            if v != v or abs(v) == float("inf"):
                errors.append(f"readings/{i}: value is not a number")
                continue
            try:
                ts = min(iso_to_ms(x["ts"]), now) if x.get("ts") else now
            except ValueError:
                ts = now
            if ts < now - 7 * 86400_000:
                errors.append(f"readings/{i}: taken more than 7 days ago")
                continue
            p = pts[x["tag_id"]]
            prev = (last.get(x["tag_id"]) or {}).get("v")
            if p["kind"] == "counter" and isinstance(prev, (int, float)) and v < prev:
                warnings.append({"tag_id": p["tag_id"], "code": "BACKWARDS", "text": f"{p['label']}: {v:g} is less than the last reading {prev:g}"})
            if (p.get("min") is not None and v < p["min"]) or (p.get("max") is not None and v > p["max"]):
                warnings.append({"tag_id": p["tag_id"], "code": "RANGE", "text": f"{p['label']}: {v:g} is outside {p.get('min', '…')}–{p.get('max', '…')}"})
            rows.append({"round_id": rid, "tag_id": p["tag_id"], "ts_ms": ts, "value": v, "username": user, "note": _txt(x.get("note"), 300) or None,
                         "client_id": _txt(x.get("client_id"), 80) or None})
        if errors:
            raise ApiError(400, "BAD_REQUEST", errors[0], details=errors)
        if warnings and not confirm:
            return {"saved": 0, "duplicates": 0, "warnings": warnings, "confirm_needed": True}
        new = await self.store.run(self.store.add_manual_readings, rows)
        fresh = [rw for rw, ok in zip(rows, new) if ok]
        if fresh and self.platform:
            await self.platform.ingest([{"t": rw["tag_id"], "v": rw["value"], "q": 192, "ts": ms_to_iso(rw["ts_ms"]), "rx": ms_to_iso(now),
                                         "f": ["MANUAL"]} for rw in fresh])
        return {"saved": len(fresh), "duplicates": len(rows) - len(fresh), "warnings": warnings, "confirm_needed": False}
