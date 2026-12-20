"""The command service (roadmap step 5.2): who may operate what, the interlocks, the reason, the second person, the
record.

Permissions (control grants):
- Nobody may command or approve by default, administrators included. An administrator grants a named person
  {command, approve} over a scope: sites, sources, or assets with everything under them.
- A person may never approve their own command.

The flow of a command, POST /api/commands {source_id, tag_id, value, reason}:
1. The point must be writable: listed in the source's control document (step 5.1), with control enabled.
2. The person needs a grant to command it, and must give a reason (3 characters or more).
3. Interlocks, checked now and again just before sending:
   - value: a live value must meet a condition, e.g. the earth switch open, or the tank above 10 %; the value must
     also be Good and fresh (no older than max_age_s, 300 s by default);
   - alarm: no active alarm on the equipment (or on a given asset, or of a given rule, or of at least a given
     priority);
   - lock-out: no open work order marked lock-out on the equipment or on anything above it. This applies to every
     point that has an asset, with or without an interlock for it.
4. A point marked critical waits for a second person with an approve grant: approve or reject within 10 minutes, or
   the command expires. The interlocks are checked again when it is approved.
5. Sent through the control connector (control.send). The answer, with its read-back, is the command's result.

Each command is kept, refused ones included: who, what, why, the interlocks as found, who approved, the result. Each
step is also in the audit log (command.requested, .refused, .approved, .rejected, .cancelled, .expired, .executed,
.failed).
"""
from __future__ import annotations

import operator
import uuid

from .services import ApiError
from .store import ms_to_iso, now_ms

PENDING_MS = 10 * 60_000
OPS = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge, "==": operator.eq, "!=": operator.ne}
PRIO = {"critical": 1, "high": 2, "medium": 3, "low": 4}
FINAL = {"executed", "failed", "refused", "rejected", "cancelled", "expired"}


class CommandService:
    def __init__(self, store, platform, clock=now_ms):
        self.store, self.platform, self.clock = store, platform, clock
        self.grants: dict[str, dict] = {}
        self.commands: dict[str, dict] = {}

    async def load(self) -> None:
        self.grants = {d["_id"]: {k: v for k, v in d.items() if k != "_id"} for d in await self.store.run(self.store.command_docs, "grant")}
        self.commands = {d["_id"]: {k: v for k, v in d.items() if k != "_id"} for d in await self.store.run(self.store.command_docs, "command")}

    # ------------------------------------------------------------------ grants
    async def save_grant(self, user_name: str, body: dict, by: str) -> dict:
        if not isinstance(body, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        if not isinstance(user_name, str) or not 1 <= len(user_name) <= 100:
            raise ApiError(400, "BAD_REQUEST", "the person's user name")
        scope = body.get("scope") or {}
        clean = {}
        for k in ("sites", "sources", "assets"):
            v = scope.get(k) or []
            if not isinstance(v, list) or any(not isinstance(x, str) or not x for x in v) or len(v) > 200:
                raise ApiError(400, "BAD_REQUEST", f"scope.{k}: a list of ids")
            clean[k] = sorted(set(v))
        if not any(clean.values()):
            raise ApiError(400, "BAD_REQUEST", "the scope is empty: give sites, sources or assets")
        names = await self.store.run(self.store.asset_names)
        bad = [a for a in clean["assets"] if a not in names]
        if bad:
            raise ApiError(400, "BAD_REQUEST", f"no asset {', '.join(bad[:5])}")
        if not body.get("command") and not body.get("approve"):
            raise ApiError(400, "BAD_REQUEST", "grant command, approve, or both")
        g = {"user": user_name, "command": bool(body.get("command")), "approve": bool(body.get("approve")), "scope": clean,
             "note": (body.get("note") or "")[:300], "granted_by": by, "at": ms_to_iso(self.clock())}
        await self.store.run(lambda: self.store.save_command_doc("grant", user_name, g, by))
        self.grants[user_name] = g
        await self.store.run(self.store.audit, by, "control.grant", user_name,
                             f"command={g['command']} approve={g['approve']} scope={clean}"[:300])
        return g

    async def delete_grant(self, user_name: str, by: str) -> None:
        if user_name not in self.grants:
            raise ApiError(404, "NOT_FOUND", f"{user_name} has no control grant")
        await self.store.run(self.store.delete_command_doc, "grant", user_name)
        del self.grants[user_name]
        await self.store.run(self.store.audit, by, "control.grant.revoke", user_name, "")

    def allowed(self, user_name: str, what: str, site: str, sid: str, asset: str | None, names: dict) -> bool:
        g = self.grants.get(user_name)
        if not g or not g.get(what):
            return False
        sc = g["scope"]
        if site in sc["sites"] or sid in sc["sources"]:
            return True
        return bool(asset) and any(asset == a or self.platform.reports._under(names, asset, a) for a in sc["assets"])

    # ------------------------------------------------------------------ point settings (kept with the control document)
    async def check_point_extras(self, x: dict, names: dict, tag: str) -> None:
        if "critical" in x and not isinstance(x["critical"], bool):
            raise ApiError(422, "CFG_INVALID", f"{tag}: critical is true or false")
        if x.get("asset_id") is not None and x["asset_id"] not in names:
            raise ApiError(422, "CFG_INVALID", f"{tag}: no asset {x['asset_id']}")
        ils = x.get("interlocks", [])
        if not isinstance(ils, list) or len(ils) > 20:
            raise ApiError(422, "CFG_INVALID", f"{tag}: interlocks, a list of at most 20")
        for i, il in enumerate(ils):
            w = f"{tag}: interlock {i + 1}"
            if not isinstance(il, dict) or il.get("kind") not in ("value", "alarm", "work_order"):
                raise ApiError(422, "CFG_INVALID", f"{w}: kind value, alarm or work_order")
            if il["kind"] == "value":
                if not isinstance(il.get("tag_id"), str) or il.get("op") not in OPS or "value" not in il:
                    raise ApiError(422, "CFG_INVALID", f"{w}: tag_id, op ({' '.join(OPS)}) and value")
                if "max_age_s" in il and (not isinstance(il["max_age_s"], (int, float)) or il["max_age_s"] <= 0):
                    raise ApiError(422, "CFG_INVALID", f"{w}: max_age_s, seconds")
            if il.get("asset_id") is not None and il["asset_id"] not in names:
                raise ApiError(422, "CFG_INVALID", f"{w}: no asset {il['asset_id']}")
            if il.get("min_priority") is not None and il["min_priority"] not in PRIO:
                raise ApiError(422, "CFG_INVALID", f"{w}: min_priority one of {', '.join(PRIO)}")
            if il.get("text") is not None and (not isinstance(il["text"], str) or len(il["text"]) > 200):
                raise ApiError(422, "CFG_INVALID", f"{w}: text, at most 200 characters")

    # ------------------------------------------------------------------ interlocks
    async def interlocks(self, p: dict, names: dict) -> list[dict]:
        """Every interlock of the point with its finding: [{kind, text, ok, found}]; lock-out is always checked when
        the point has an asset."""
        out = []
        asset = p.get("asset_id")
        ils = list(p.get("interlocks") or [])
        if asset and not any(il["kind"] == "work_order" and not il.get("asset_id") for il in ils):
            ils.append({"kind": "work_order", "implicit": True})
        now = self.clock()
        vals = [il["tag_id"] for il in ils if il["kind"] == "value"]
        latest = await self.store.run(self.store.latest_of, vals) if vals else {}
        for il in ils:
            r = {"kind": il["kind"], "text": il.get("text"), "ok": True, "found": None}
            if il["kind"] == "value":
                cur = latest.get(il["tag_id"])
                r["text"] = r["text"] or f"{il['tag_id']} {il['op']} {il['value']}"
                age = il.get("max_age_s", 300)
                if cur is None or cur[0] is None:
                    r.update(ok=False, found="no value")
                elif cur[1] < 192:
                    r.update(ok=False, found=f"{cur[0]} (quality not good)")
                elif now - cur[2] > age * 1000:
                    r.update(ok=False, found=f"{cur[0]} ({int((now - cur[2]) / 1000)} s old, more than {age} s)")
                else:
                    try:
                        ok = OPS[il["op"]](cur[0], il["value"])
                    except TypeError:
                        ok = False
                    r.update(ok=bool(ok), found=cur[0])
            elif il["kind"] == "alarm":
                target = il.get("asset_id") or asset
                lim = PRIO.get(il.get("min_priority"), 9)
                hits = [a for a in self.platform.alarms.alarms.values() if a.get("active")
                        and (not il.get("rule_id") or a["rule_id"] == il["rule_id"])
                        and (not target or a.get("asset_id") == target or (a.get("asset_id") and self.platform.reports._under(names, a["asset_id"], target)))
                        and PRIO.get(a.get("priority"), 9) <= lim]
                n = names.get(target, (target, None, None)) if target else (None, None, None)
                r.update(asset=n[0], asset_ar=n[2], auto=not il.get("text"))
                r["text"] = r["text"] or f"no active alarm on {n[0] or 'the site'}"
                if hits:
                    r.update(ok=False, found=", ".join(f"{a.get('name') or a['rule_id']} ({a.get('priority')})" for a in hits[:5]))
            else:
                target = il.get("asset_id") or asset
                chain = {target}
                x = target
                for _ in range(50):
                    x = names.get(x, (None, None, None))[1] if x else None
                    if not x:
                        break
                    chain.add(x)
                wos = [w for w in await self.store.run(lambda: self.store.work_orders(limit=2000))
                       if w["state"] in ("open", "in_progress") and w.get("lockout") and w.get("asset_id") in chain]
                n = names.get(target, (target, None, None))
                r.update(asset=n[0], asset_ar=n[2], auto=not il.get("text"))
                r["text"] = r["text"] or f"no lock-out on {n[0]}"
                if wos:
                    r.update(ok=False, found=", ".join(f"#{w['wo_id']} {w['title']}" for w in wos[:5]))
                if il.get("implicit"):
                    r["implicit"] = True
            out.append(r)
        return out

    # ------------------------------------------------------------------ commands
    async def _save(self, c: dict, user: str, event: str, text: str = "") -> None:
        c["log"].append({"ts": ms_to_iso(self.clock()), "by": user, "event": event, "text": text[:300]})
        c["updated"] = ms_to_iso(self.clock())
        await self.store.run(lambda: self.store.save_command_doc("command", c["command_id"], c, user))
        self.commands[c["command_id"]] = c
        await self.store.run(self.store.audit, user, f"command.{event}", f"{c['source_id']}:{c['tag_id']}",
                             f"{c['command_id'][:8]} value={c['value']!r} reason={c['reason'][:120]!r} {text}"[:400])
        try:
            self.platform.hub.publish({"type": "command", "command_id": c["command_id"], "state": c["state"]})
        except Exception:  # noqa: BLE001 - the screens' refresh is a convenience
            pass

    def _expire(self, c: dict) -> bool:
        return c["state"] == "pending_approval" and self.clock() > c["expires_ms"]

    async def sweep(self) -> None:
        for c in list(self.commands.values()):
            if self._expire(c):
                c["state"] = "expired"
                await self._save(c, "command-service", "expired", "not approved within 10 minutes")

    async def request(self, body: dict, user: str) -> dict:
        if not isinstance(body, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be {source_id, tag_id, value, reason}")
        sid, tag, reason = body.get("source_id"), body.get("tag_id"), (body.get("reason") or "").strip()
        if not isinstance(sid, str) or not isinstance(tag, str) or "value" not in body:
            raise ApiError(400, "BAD_REQUEST", "source_id, tag_id and value are required")
        if len(reason) < 3:
            raise ApiError(400, "BAD_REQUEST", "say why: a reason of at least 3 characters is required")
        cfg, doc, p = await self.platform.control.point(sid, tag)
        names = await self.store.run(self.store.asset_names)
        asset = (p or {}).get("asset_id")
        if not self.allowed(user, "command", cfg["site"], sid, asset, names):
            await self.store.run(self.store.audit, user, "command.denied", f"{sid}:{tag}", "no control grant for this point")
            raise ApiError(403, "NO_CONTROL_GRANT", "you have no control grant for this point")
        c = {"command_id": str(uuid.uuid4()), "source_id": sid, "site": cfg["site"], "tag_id": tag, "value": body["value"],
             "reason": reason[:500], "requested_by": user, "requested_at": ms_to_iso(self.clock()), "requested_ms": self.clock(),
             "asset_id": asset, "label": (p or {}).get("label"), "critical": bool((p or {}).get("critical")), "state": "new",
             "interlocks": [], "log": []}
        if not doc or not doc.get("enabled") or p is None:
            c["state"], c["error"] = "refused", {"code": "NOT_WRITABLE", "message": f"{tag} is not writable (control off or point not listed)"}
            await self._save(c, user, "refused", c["error"]["message"])
            raise ApiError(409, "NOT_WRITABLE", c["error"]["message"], [c["command_id"]])
        c["interlocks"] = await self.interlocks(p, names)
        bad = [i for i in c["interlocks"] if not i["ok"]]
        if bad:
            c["state"], c["error"] = "refused", {"code": "INTERLOCK", "message": "; ".join(f"{i['text']}: {i['found']}" for i in bad)}
            await self._save(c, user, "refused", c["error"]["message"])
            raise ApiError(409, "INTERLOCK", c["error"]["message"], [c["command_id"]])
        if c["critical"]:
            c["state"], c["expires_ms"] = "pending_approval", self.clock() + PENDING_MS
            c["expires"] = ms_to_iso(c["expires_ms"])
            await self._save(c, user, "requested", "critical point: waiting for a second person's approval")
            return self.view(c, user, names)
        await self._save(c, user, "requested")
        return self.view(await self._execute(c, user), user, names)

    async def _execute(self, c: dict, by: str) -> dict:
        try:
            res = await self.platform.control.send(c["source_id"], c["tag_id"], c["value"], c["reason"], c["command_id"], c["requested_by"])
            c["state"], c["result"] = "executed", {k: res.get(k) for k in ("readback", "steps")}
            c["executed_at"] = ms_to_iso(self.clock())
            await self._save(c, by, "executed", f"read back {res.get('readback')!r}")
        except ApiError as exc:
            c["state"] = "failed" if exc.status >= 500 else "refused"
            c["error"] = {"code": exc.code, "message": exc.message}
            await self._save(c, by, c["state"], f"{exc.code} {exc.message}")
        return c

    def _get(self, cid: str) -> dict:
        c = self.commands.get(cid)
        if not c:
            raise ApiError(404, "NOT_FOUND", f"no command {cid}")
        return c

    async def approve(self, cid: str, user: str, note: str | None) -> dict:
        c = self._get(cid)
        names = await self.store.run(self.store.asset_names)
        if self._expire(c):
            await self.sweep()
        if c["state"] != "pending_approval":
            raise ApiError(409, "NOT_PENDING", f"the command is {c['state'].replace('_', ' ')}")
        if user == c["requested_by"]:
            raise ApiError(403, "FOUR_EYES", "a command is approved by a second person, not by whoever asked for it")
        if not self.allowed(user, "approve", c["site"], c["source_id"], c.get("asset_id"), names):
            raise ApiError(403, "NO_APPROVE_GRANT", "you may not approve commands on this point")
        c["approval"] = {"by": user, "at": ms_to_iso(self.clock()), "note": (note or "")[:300]}
        _cfg, doc, p = await self.platform.control.point(c["source_id"], c["tag_id"])
        if not doc or not doc.get("enabled") or p is None:
            c["state"], c["error"] = "refused", {"code": "NOT_WRITABLE", "message": "control was switched off or the point removed while waiting"}
            await self._save(c, user, "refused", c["error"]["message"])
            raise ApiError(409, "NOT_WRITABLE", c["error"]["message"])
        c["interlocks_at_approval"] = await self.interlocks(p, names)
        bad = [i for i in c["interlocks_at_approval"] if not i["ok"]]
        if bad:
            c["state"], c["error"] = "refused", {"code": "INTERLOCK", "message": "; ".join(f"{i['text']}: {i['found']}" for i in bad)}
            await self._save(c, user, "refused", "interlock at approval: " + c["error"]["message"])
            raise ApiError(409, "INTERLOCK", c["error"]["message"], [c["command_id"]])
        await self._save(c, user, "approved", note or "")
        return self.view(await self._execute(c, user), user, names)

    async def reject(self, cid: str, user: str, note: str | None) -> dict:
        c = self._get(cid)
        names = await self.store.run(self.store.asset_names)
        if c["state"] != "pending_approval" or self._expire(c):
            raise ApiError(409, "NOT_PENDING", f"the command is {c['state'].replace('_', ' ')}")
        if user == c["requested_by"]:
            raise ApiError(403, "FOUR_EYES", "cancel your own command instead")
        if not self.allowed(user, "approve", c["site"], c["source_id"], c.get("asset_id"), names):
            raise ApiError(403, "NO_APPROVE_GRANT", "you may not decide on commands on this point")
        if not (note or "").strip():
            raise ApiError(400, "BAD_REQUEST", "say why it is rejected")
        c["state"], c["rejection"] = "rejected", {"by": user, "at": ms_to_iso(self.clock()), "note": note[:300]}
        await self._save(c, user, "rejected", note)
        return self.view(c, user, names)

    async def cancel(self, cid: str, user: str) -> dict:
        c = self._get(cid)
        if c["state"] != "pending_approval":
            raise ApiError(409, "NOT_PENDING", f"the command is {c['state'].replace('_', ' ')}")
        if user != c["requested_by"]:
            raise ApiError(403, "NOT_YOURS", "only whoever asked for the command can cancel it")
        c["state"] = "cancelled"
        await self._save(c, user, "cancelled")
        return self.view(c, user, await self.store.run(self.store.asset_names))

    def view(self, c: dict, user: str | None, names: dict) -> dict:
        v = {k: c.get(k) for k in ("command_id", "source_id", "site", "tag_id", "label", "value", "reason", "requested_by", "requested_at", "asset_id",
                                   "critical", "state", "interlocks", "interlocks_at_approval", "approval", "rejection", "result", "error",
                                   "expires", "executed_at", "log")}
        n = names.get(c.get("asset_id") or "", (None, None, None))
        v["asset_name"], v["asset_name_ar"] = n[0], n[2]
        if user:
            v["can_approve"] = (c["state"] == "pending_approval" and user != c["requested_by"]
                                and self.allowed(user, "approve", c["site"], c["source_id"], c.get("asset_id"), names))
            v["can_cancel"] = c["state"] == "pending_approval" and user == c["requested_by"]
        return v

    async def list(self, user: str, state: str | None = None, limit: int = 200) -> list[dict]:
        await self.sweep()
        names = await self.store.run(self.store.asset_names)
        cs = sorted(self.commands.values(), key=lambda c: c["requested_ms"], reverse=True)
        if state == "pending":
            cs = [c for c in cs if c["state"] == "pending_approval"]
        elif state:
            cs = [c for c in cs if c["state"] == state]
        return [self.view(c, user, names) for c in cs[:limit]]

    async def points(self, user: str) -> list[dict]:
        """Every writable point of every source with control enabled, its current value, and what the caller may do."""
        names = await self.store.run(self.store.asset_names)
        out = []
        for cfg in await self.store.run(self.store.list_sources):
            doc = await self.store.run(self.store.get_setting, f"control:{cfg['source_id']}")
            if not doc or not doc.get("enabled"):
                continue
            full = await self.store.run(self.store.get_source, cfg["source_id"])
            pts = {p["tag_id"]: p for p in full["points"]}
            latest = await self.store.run(self.store.latest_of, [p["tag_id"] for p in doc["points"]])
            for p in doc["points"]:
                cur = latest.get(p["tag_id"])
                n = names.get(p.get("asset_id") or "", (None, None, None))
                sp = pts.get(p["tag_id"], {})
                out.append({"source_id": cfg["source_id"], "source_name": full.get("name"), "site": cfg["site"], "tag_id": p["tag_id"],
                            "label": p.get("label") or sp.get("name") or p["tag_id"], "data_type": sp.get("data_type"), "unit": sp.get("unit"),
                            "asset_id": p.get("asset_id"), "asset_name": n[0], "asset_name_ar": n[2], "critical": bool(p.get("critical")),
                            "mode": p.get("mode", "direct"), "min": p.get("min"), "max": p.get("max"), "values": p.get("values"),
                            "interlocks": len(p.get("interlocks") or []), "value": cur[0] if cur else None, "q": cur[1] if cur else None,
                            "ts": ms_to_iso(cur[2]) if cur else None,
                            "can_command": self.allowed(user, "command", cfg["site"], cfg["source_id"], p.get("asset_id"), names),
                            "can_approve": self.allowed(user, "approve", cfg["site"], cfg["source_id"], p.get("asset_id"), names)})
        return out
