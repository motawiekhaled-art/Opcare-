"""AI operations (roadmap step 9.3): drafts that a person approves.

Four kinds of draft, each made by rules from the site's own data, so that a draft exists even with no language model:

  triage      an alarm burst (5 or more alarms within 15 minutes): the alarms grouped by source and equipment, the
              likely cause (communication lost with one source, a power loss, or the first alarm upstream) and the
              first checks to make. Approving it can acknowledge the burst's alarms, with the draft as the comment.
  handover    the shift handover: what happened in the shift (alarms by priority, the most frequent, those still
              standing, work orders opened and closed, open insights, sources down, open logbook issues). Approving
              it writes it to the area's shift logbook.
  work_order  a work order for a standing high or critical alarm: title, priority, the steps and the trade, from a
              table of faults. Approving it opens the work order.
  schedule    an energy and pump schedule: for pumps, pumping stations, chillers and air compressors with a power
              meter, the energy used in the time-of-use peak over the last 7 days, the run hours to move out of the
              peak and the saving at the tariff's prices. Approving it opens a work order to apply the schedule.

Nothing is done without a person: a draft does nothing until someone with the operator role (engineer for schedules)
approves it, and approving never writes to equipment; it acknowledges alarms, writes the logbook or opens a work
order, as a person could. A person may edit the text before approving, or reject the draft.

When the assistant's model is set up (cloud by default, the site's own server for closed sites, each the fallback of
the other), the model rewrites the rule text in plain language. Every number of the model's text must be found in
the draft's facts (assistant.verify); if not, the rule text is kept and the draft says why.
"""
from __future__ import annotations

import asyncio
import logging
import re
import uuid
from datetime import datetime

from .services import ApiError
from .store import iso_to_ms, ms_to_iso, now_ms

log = logging.getLogger("daq_platform.aiops")

KINDS = ("triage", "handover", "work_order", "schedule")
STATES = ("draft", "approved", "rejected")
BURST_N, BURST_MS = 5, 15 * 60_000
STANDING_MS = 30 * 60_000                     # a high or critical alarm standing this long, with no work order, gets a draft
SHIFT_MS = 8 * 3600_000
KEEP = 2000
LOOP_S = 60

# templates with a power reading whose running hours can move: (role of the power, share of the load that can move)
FLEXIBLE = {"centrifugal-pump": ("power", 0.8), "pumping-station": ("power", 0.8), "submersible-pump": ("power", 0.8),
            "water-chiller": ("power", 0.3), "air-compressor": ("power", 0.5)}
WHY_FLEX = {"centrifugal-pump": ("fill the tanks before the peak and run on the stored water",
                                 "ملء الخزانات قبل الذروة والتشغيل من المياه المخزنة"),
            "pumping-station": ("fill the tanks before the peak and run on the stored water",
                                "ملء الخزانات قبل الذروة والتشغيل من المياه المخزنة"),
            "submersible-pump": ("pump to storage before the peak", "الضخ إلى التخزين قبل الذروة"),
            "water-chiller": ("pre-cool before the peak and raise the set point by 1 °C in the peak",
                              "التبريد المسبق قبل الذروة ورفع نقطة الضبط درجة واحدة في الذروة"),
            "air-compressor": ("fill the receivers before the peak and run one compressor in the peak",
                               "ملء خزانات الهواء قبل الذروة وتشغيل ضاغط واحد في الذروة")}

POWER_RE = re.compile(r"power|supply|mains|outage|trip|breaker|feeder|transformer|ups|generator|انقطاع|الكهرباء|التغذية|قاطع", re.I)
POWER_ROLES = {"supply_on", "mains_available", "mains_ok", "breaker_closed", "breaker_trip", "on_battery", "running_on_generator"}

# the fault table of work-order drafts: (pattern on the alarm's message, rule and role; title; trade; steps; steps in Arabic)
FAULTS = [
    (r"leak|تسرب", ("Find and repair the leak", "إيجاد التسرب وإصلاحه"), "plumber",
     ["Isolate the supply to the area", "Find the leak and photograph it", "Repair, test under pressure, restore the supply"],
     ["عزل التغذية عن المنطقة", "إيجاد التسرب وتصويره", "الإصلاح والاختبار تحت الضغط وإعادة التغذية"]),
    (r"level|tank|wet.?well|منسوب|خزان", ("Check the level and the pumps filling it", "فحص المنسوب والمضخات التي تملؤه"), "mechanical",
     ["Read the local level gauge and compare with the reading", "Check the pumps and valves filling or emptying it",
      "Clean or recalibrate the level sensor if the readings differ"],
     ["قراءة مبين المنسوب المحلي ومقارنته بالقراءة", "فحص المضخات والمحابس التي تملؤه أو تفرغه", "تنظيف حساس المنسوب أو معايرته إذا اختلفت القراءات"]),
    (r"vibration|bearing|اهتزاز|رولمان", ("Inspect the bearings and the alignment", "فحص الرولمان والمحاذاة"), "mechanical",
     ["Measure the vibration with a handheld meter", "Check the bearing temperature and the lubrication", "Check the coupling alignment and the mounting bolts"],
     ["قياس الاهتزاز بجهاز يدوي", "فحص حرارة الرولمان والتشحيم", "فحص محاذاة الوصلة ومسامير التثبيت"]),
    (r"temperat|overheat|hot|حرار", ("Find the cause of the high temperature", "إيجاد سبب ارتفاع الحرارة"), "mechanical",
     ["Check the cooling (fans, filters, coil)", "Check the load and the current against the nameplate", "Check the sensor against a handheld thermometer"],
     ["فحص التبريد (المراوح والفلاتر والملف)", "فحص الحمل والتيار مقابل لوحة البيانات", "فحص الحساس بترمومتر يدوي"]),
    (r"pressure|ضغط", ("Check the pressure and its cause", "فحص الضغط وسببه"), "mechanical",
     ["Read the local pressure gauge", "Check the valves, strainers and the pump running", "Check the transmitter's impulse line and zero"],
     ["قراءة مبين الضغط المحلي", "فحص المحابس والمصافي وتشغيل المضخة", "فحص خط الإشارة للمرسل وصفره"]),
    (r"pump.*trip|motor.*trip|overload|tripped|فصل", ("Find why it tripped and restart it", "إيجاد سبب الفصل وإعادة التشغيل"), "electrician",
     ["Read the fault on the starter or drive (overload, phase loss, earth fault)", "Measure the motor's insulation and the current on restart",
      "Restart it, watch the current and the pressure for 15 minutes"],
     ["قراءة العطل على البادئ أو المحول (حمل زائد، فقد فاز، تسرب أرضي)", "قياس عزل المحرك والتيار عند إعادة التشغيل",
      "إعادة التشغيل ومراقبة التيار والضغط 15 دقيقة"]),
    (POWER_RE.pattern, ("Restore the power supply", "إعادة التغذية الكهربائية"), "electrician",
     ["Check the breaker and the upstream feeder", "Find the cause of the trip before closing again", "Record the readings and close the breaker"],
     ["فحص القاطع والمغذي السابق له", "إيجاد سبب الفصل قبل إعادة التوصيل", "تسجيل القراءات وغلق القاطع"]),
    (r"fire|smoke|حريق|دخان", ("Inspect the fire alarm zone", "فحص منطقة إنذار الحريق"), "fire systems",
     ["Go to the zone and confirm there is no fire", "Find the detector or call point and its state", "Reset the panel and test the zone"],
     ["التوجه إلى المنطقة والتأكد من عدم وجود حريق", "تحديد الكاشف أو نقطة النداء وحالتها", "إعادة ضبط اللوحة واختبار المنطقة"]),
    (r"door|gate|barrier|باب|بوابة|حاجز", ("Repair the gate or door", "إصلاح البوابة أو الباب"), "access control",
     ["Check the motor, the limit switches and the safety loop", "Check the controller's power and its link", "Test opening and closing"],
     ["فحص المحرك ومفاتيح النهاية ودائرة الأمان", "فحص تغذية وحدة التحكم واتصالها", "اختبار الفتح والغلق"]),
    (r"comm|offline|quality|link|اتصال", ("Restore communication with the device", "إعادة الاتصال بالجهاز"), "instrumentation",
     ["Check the device's power", "Check the cable, the switch port and the gateway", "Check the connector's status page"],
     ["فحص تغذية الجهاز", "فحص الكابل ومنفذ السويتش والبوابة", "فحص صفحة حالة الموصل"]),
]
DEFAULT_FAULT = (("Inspect and repair", "فحص وإصلاح"), "technician",
                 ["Go to the equipment and confirm the alarm", "Find the cause and repair it", "Check the alarm clears and record the result"],
                 ["التوجه إلى المعدة والتأكد من الإنذار", "إيجاد السبب وإصلاحه", "التأكد من زوال الإنذار وتسجيل النتيجة"])

POLISH_SYSTEM = """You rewrite a draft written by rules for the operators of a facility, in plain {lang}. Keep it short and
practical, keep the same structure (a title line, then short lines). Use ONLY the facts given: do not add numbers, causes,
names or steps that are not in them, and do not drop a number of the draft. Answer with the rewritten draft only."""


def _fmt(v: float | None, n: int = 1) -> str:
    if v is None:
        return "-"
    return f"{v:,.{n}f}" if abs(v - round(v)) > 1e-9 or n == 0 else f"{v:,.0f}"


class AiOps:
    def __init__(self, store, platform, clock=now_ms):
        self.store, self.p, self.clock = store, platform, clock
        self.settings = {"polish": True, "auto": True, "tariff_id": None}
        self._task = None
        self._lock = asyncio.Lock()

    @property
    def tz(self):
        return self.p.performance.tz

    def local(self, ms: int | None, fmt: str = "%Y-%m-%d %H:%M") -> str | None:
        return datetime.fromtimestamp(ms / 1000, self.tz).strftime(fmt) if ms else None

    async def load(self) -> None:
        self.settings = {**self.settings, **(await self.store.run(self.store.get_setting, "aiops") or {})}

    async def save_settings(self, body: dict, user: str) -> dict:
        if not isinstance(body, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        s = dict(self.settings)
        for k in ("polish", "auto"):
            if k in body:
                s[k] = bool(body[k])
        if "tariff_id" in body:                                # the time-of-use tariff the schedules price (an offer, say)
            tid = body["tariff_id"] or None
            if tid is not None and not (self.p.energy.tariffs.get(tid) or {}).get("tou"):
                raise ApiError(400, "BAD_REQUEST", f"tariff_id: no time-of-use tariff {tid}")
            s["tariff_id"] = tid
        self.settings = s
        await self.store.run(self.store.set_setting, "aiops", s, user)
        await self.store.run(self.store.audit, user, "aiops.settings", "aiops", ", ".join(sorted(body))[:100])
        return self.view_settings()

    def view_settings(self) -> dict:
        m = self._model()
        return {**self.settings, "model": getattr(m, "name", None), "model_ready": m is not None}

    # ------------------------------------------------------------------------------------------ drafts
    async def drafts(self, scope=None, state: str | None = None, kind: str | None = None) -> list[dict]:
        rows = await self.store.run(self.store.list_records, "ai_draft", None, KEEP)
        rows = [d for d in rows if (not state or d["status"] == state) and (not kind or d["kind"] == kind)]
        if scope is not None and not scope.everything:
            rows = [d for d in rows if d.get("asset_ids") and all(scope.asset(a) for a in d["asset_ids"])]
        return rows

    async def get(self, draft_id: str, scope=None) -> dict:
        d = await self.store.run(self.store.get_record, "ai_draft", str(draft_id))
        if not d or (scope is not None and not scope.everything and not (d.get("asset_ids") and all(scope.asset(a) for a in d["asset_ids"]))):
            raise ApiError(404, "NOT_FOUND", f"no draft {draft_id}")
        return d

    async def _save(self, d: dict) -> dict:
        await self.store.run(self.store.save_record, "ai_draft", d["draft_id"], d["kind"], d)
        try:
            self.p.hub.publish({"type": "aiops", "draft_id": d["draft_id"], "status": d["status"]})
        except Exception:                                      # noqa: BLE001 — a page that is not listening is fine
            pass
        return d

    async def _new(self, kind: str, facts: dict, text: str, text_ar: str, title: str, title_ar: str, asset_ids: list[str],
                   user: str, key: str | None = None, extra: dict | None = None) -> dict:
        d = {"draft_id": uuid.uuid4().hex[:12], "kind": kind, "status": "draft", "key": key, "title": title, "title_ar": title_ar,
             "facts": facts, "rule_text": text, "text": text, "text_ar": text_ar, "model": None, "model_note": None,
             "asset_ids": sorted(set(a for a in asset_ids if a)), "created": ms_to_iso(self.clock()), "created_ms": self.clock(),
             "created_by": user, "decided_by": None, "decided": None, "result": None, **(extra or {})}
        await self._polish(d)
        await self._save(d)
        await self.store.run(self.store.audit, user, "aiops.draft", d["draft_id"], f"{kind}: {title}"[:200])
        await self._prune()
        return d

    async def _prune(self) -> None:
        rows = await self.store.run(self.store.list_records, "ai_draft", None, KEEP + 200)
        for d in rows[KEEP:]:
            await self.store.run(self.store.delete_record, "ai_draft", d["draft_id"])

    async def edit(self, draft_id: str, body: dict, user: str, scope=None) -> dict:
        d = await self.get(draft_id, scope)
        if d["status"] != "draft":
            raise ApiError(409, "DECIDED", f"the draft is already {d['status']}")
        for k in ("text", "text_ar"):
            if k in (body or {}):
                v = str(body[k] or "").strip()
                if not v or len(v) > 8000:
                    raise ApiError(400, "BAD_REQUEST", f"{k}: 1 to 8000 characters")
                d[k] = v
                d["edited_by"] = user
        return await self._save(d)

    async def reject(self, draft_id: str, reason: str | None, user: str, scope=None) -> dict:
        d = await self.get(draft_id, scope)
        if d["status"] != "draft":
            raise ApiError(409, "DECIDED", f"the draft is already {d['status']}")
        d.update(status="rejected", decided_by=user, decided=ms_to_iso(self.clock()), result={"reason": str(reason or "")[:500] or None})
        await self.store.run(self.store.audit, user, "aiops.reject", d["draft_id"], d["kind"])
        return await self._save(d)

    async def approve(self, draft_id: str, body: dict, user: str, engineer: bool = False, scope=None) -> dict:
        """A person approves the draft; only then is it acted on. Never a write to equipment."""
        body = body if isinstance(body, dict) else {}
        async with self._lock:
            d = await self.get(draft_id, scope)
            if d["status"] != "draft":
                raise ApiError(409, "DECIDED", f"the draft is already {d['status']}")
            if d["kind"] == "schedule" and not engineer:
                raise ApiError(403, "FORBIDDEN", "an engineer approves energy and pump schedules")
            if body.get("text"):
                await self.edit(draft_id, {"text": body["text"]}, user, scope)
                d = await self.get(draft_id, scope)
            res = await getattr(self, f"_apply_{d['kind']}")(d, body, user)
            d.update(status="approved", decided_by=user, decided=ms_to_iso(self.clock()), result=res)
            await self.store.run(self.store.audit, user, "aiops.approve", d["draft_id"], f"{d['kind']}: {res}"[:200])
            return await self._save(d)

    # ------------------------------------------------------------------------------------------ the model
    def _model(self):
        a = getattr(self.p, "assistant", None)
        if not a:
            return None
        lic = getattr(self.p, "licensing", None)
        if lic is not None and hasattr(lic, "allows") and not lic.allows("assistant"):
            return None
        return a.model()

    async def _polish(self, d: dict) -> None:
        m = self._model() if self.settings.get("polish") else None
        if m is None:
            return
        from .assistant import ModelError, verify
        try:
            r = await m.step(POLISH_SYSTEM.format(lang="English"),
                             [{"role": "user", "text": "FACTS:\n" + _json(d["facts"]) + "\n\nDRAFT:\n" + d["rule_text"]}], [])
        except ModelError as e:
            d["model_note"] = f"the model could not be reached ({str(e)[:120]}); the rule text is kept"
            return
        except Exception as e:                                 # noqa: BLE001
            d["model_note"] = f"the model failed ({type(e).__name__}); the rule text is kept"
            return
        text = (r.get("text") or "").strip()
        if not text:
            d["model_note"] = "the model gave no text; the rule text is kept"
            return
        bad = verify(text, [d["facts"], d["rule_text"]])
        if bad:
            d["model_note"] = "the model's text had numbers not in the facts (" + ", ".join(_fmt(b, 2) for b in bad[:5]) + "); the rule text is kept"
            return
        d["text"], d["model"] = text[:8000], getattr(m, "used", None) or getattr(m, "name", None)

    # ------------------------------------------------------------------------------------------ helpers
    async def _assets(self) -> dict[str, dict]:
        return {a["asset_id"]: a for a in await self.store.run(self.store.list_assets)}

    def _name(self, assets: dict, aid: str | None, ar: bool = False) -> str:
        a = assets.get(aid or "") or {}
        return (a.get("name_ar") if ar else None) or a.get("name") or aid or "-"

    async def _tag_sources(self) -> dict[str, tuple[str | None, str | None, str | None]]:
        """{tag_id: (source_id, asset_id, role)}"""
        out = {}
        for aid, bs in (await self.store.run(self.store.asset_tags, None)).items():
            for b in bs:
                out[b["tag_id"]] = (b.get("source_id"), aid, b["role"])
        return out

    # ------------------------------------------------------------------------------------------ triage
    async def find_burst(self, to_ms: int | None = None) -> list[dict] | None:
        t = to_ms or self.clock()
        rows = await self.store.run(lambda: self.store.alarm_events(t - BURST_MS, t + 1, event="active", limit=2000))
        for r in rows:
            r["ts_ms"] = iso_to_ms(r["ts"]) if isinstance(r["ts"], str) else int(r["ts"])
        rows = sorted(rows, key=lambda r: r["ts_ms"])
        return rows if len(rows) >= BURST_N else None

    async def triage(self, user: str, to_ms: int | None = None, rows: list[dict] | None = None) -> dict:
        rows = rows or await self.find_burst(to_ms)
        if not rows:
            raise ApiError(409, "NO_BURST", f"no alarm burst: fewer than {BURST_N} alarms came on in the last 15 minutes")
        assets, tags = await self._assets(), await self._tag_sources()
        rules = getattr(self.p.alarms, "rules", {})
        first, last = rows[0], rows[-1]
        by_src: dict[str, list[dict]] = {}
        by_asset: dict[str, list[dict]] = {}
        comm, power = [], []
        for r in rows:
            src, aid, role = tags.get(r.get("tag_id") or "", (None, None, None))
            aid = r.get("asset_id") or aid
            r["_src"], r["_asset"], r["_role"] = src, aid, role
            by_src.setdefault(src or "-", []).append(r)
            by_asset.setdefault(aid or "-", []).append(r)
            rule = rules.get(r.get("rule_id"))
            if getattr(rule, "type", None) == "bad_quality":
                comm.append(r)
            elif role in POWER_ROLES or POWER_RE.search(f"{r.get('message') or ''} {r.get('rule_id') or ''} {role or ''}"):
                power.append(r)
        top_src, top_rows = max(by_src.items(), key=lambda kv: len(kv[1]))
        comm_src = {}
        for r in comm:
            comm_src[r["_src"] or "-"] = comm_src.get(r["_src"] or "-", 0) + 1
        if comm and max(comm_src.values()) * 2 >= len(rows):
            src = max(comm_src, key=comm_src.get)
            cause = {"kind": "communication", "source": src, "alarms": comm_src[src]}
            why = (f"Communication with source {src} was lost: {comm_src[src]} of the {len(rows)} alarms are bad-quality readings from it.",
                   f"انقطع الاتصال بالمصدر {src}: {comm_src[src]} من {len(rows)} إنذارات قراءات سيئة الجودة منه.")
            checks = (["Check the power of the device and its gateway", f"Check the network link of source {src} (cable, switch port)",
                       "Open the connector's status page; the other alarms may clear when the link is back"],
                      ["فحص تغذية الجهاز وبوابته", f"فحص وصلة الشبكة للمصدر {src} (الكابل ومنفذ السويتش)",
                       "فتح صفحة حالة الموصل؛ قد تزول باقي الإنذارات عند عودة الاتصال"])
        elif power:
            p0 = power[0]
            cause = {"kind": "power", "asset_id": p0["_asset"], "alarm": p0.get("message") or p0.get("rule_id"), "at": self.local(p0["ts_ms"], "%H:%M")}
            why = (f"A power loss: the first power alarm was \"{cause['alarm']}\" at {self._name(assets, p0['_asset'])} ({cause['at']}); "
                   f"{len(power)} of the {len(rows)} alarms are about power.",
                   f"انقطاع كهرباء: أول إنذار كهرباء كان \"{cause['alarm']}\" في {self._name(assets, p0['_asset'], True)} ({cause['at']})؛ "
                   f"{len(power)} من {len(rows)} إنذارات عن الكهرباء.")
            checks = (["Check the incoming supply and the main breakers", "Check the generator and the transfer switch started",
                       "Expect the process alarms to clear after the power is back; check the pumps restarted"],
                      ["فحص التغذية الواردة والقواطع الرئيسية", "التأكد من بدء المولد ومفتاح التحويل",
                       "يتوقع زوال إنذارات التشغيل بعد عودة الكهرباء؛ التأكد من إعادة تشغيل المضخات"])
        else:
            up = {a: assets.get(a, {}).get("parent_id") for a in assets}

            def below(child, parent):
                n = 0
                while child and n < 64:
                    if child == parent:
                        return True
                    child, n = up.get(child), n + 1
                return False
            root = first["_asset"]
            under = sum(1 for r in rows if r["_asset"] and root and below(r["_asset"], root))
            cause = {"kind": "first", "asset_id": root, "alarm": first.get("message") or first.get("rule_id"), "at": self.local(first["ts_ms"], "%H:%M"), "related": under}
            why = (f"It started at {self._name(assets, root)}: \"{cause['alarm']}\" at {cause['at']}, the first of the {len(rows)} alarms"
                   + (f"; {under} of them are on that equipment or below it." if under > 1 else "."),
                   f"بدأ في {self._name(assets, root, True)}: \"{cause['alarm']}\" الساعة {cause['at']}، أول {len(rows)} إنذارات"
                   + (f"؛ {under} منها على هذه المعدة أو ما يتبعها." if under > 1 else "."))
            checks = (["Go to that equipment first and confirm the first alarm", "Clear its cause; the later alarms may follow it",
                       "Then check the alarms that are left"],
                      ["التوجه إلى هذه المعدة أولاً والتأكد من الإنذار الأول", "معالجة سببه؛ قد تتبعه الإنذارات اللاحقة",
                       "ثم فحص الإنذارات المتبقية"])
        by_parent: dict[str, list[dict]] = {}
        for r in rows:
            par = (assets.get(r["_asset"] or "") or {}).get("parent_id") or r["_asset"] or "-"
            by_parent.setdefault(par, []).append(r)
        if len(by_parent) < len(by_asset):                     # 50 villas of zone C: one line for zone C
            by_asset = by_parent
        groups = sorted(by_asset.items(), key=lambda kv: -len(kv[1]))[:8]
        prio: dict[str, int] = {}
        for r in rows:
            prio[r["priority"]] = prio.get(r["priority"], 0) + 1
        facts = {"alarms": len(rows), "from": self.local(first["ts_ms"], "%H:%M"), "to": self.local(last["ts_ms"], "%H:%M"),
                 "minutes": round((last["ts_ms"] - first["ts_ms"]) / 60000, 1), "by_priority": prio, "cause": cause,
                 "most_from_source": {"source": top_src, "alarms": len(top_rows)},
                 "groups": [{"equipment": self._name(assets, a), "alarms": len(g)} for a, g in groups]}
        ttl = (f"Alarm burst: {len(rows)} alarms from {facts['from']} to {facts['to']}", f"موجة إنذارات: {len(rows)} إنذارات من {facts['from']} إلى {facts['to']}")
        lines = [ttl[0], "", "Likely cause: " + why[0], "", "Grouped:"] + [f"- {self._name(assets, a)}: {len(g)}" for a, g in groups] + \
                ["", "First checks:"] + [f"{i}. {c}" for i, c in enumerate(checks[0], 1)]
        lines_ar = [ttl[1], "", "السبب المرجح: " + why[1], "", "التجميع:"] + [f"- {self._name(assets, a, True)}: {len(g)}" for a, g in groups] + \
                   ["", "الفحوص الأولى:"] + [f"{i}. {c}" for i, c in enumerate(checks[1], 1)]
        return await self._new("triage", facts, "\n".join(lines), "\n".join(lines_ar), ttl[0], ttl[1],
                               [r["_asset"] for r in rows if r["_asset"]], user, key=f"burst:{first['id']}",
                               extra={"alarm_ids": sorted({r["alarm_id"] for r in rows}), "window_ms": [first["ts_ms"], last["ts_ms"]]})

    async def _apply_triage(self, d: dict, body: dict, user: str) -> dict:
        if not body.get("ack"):
            return {"acknowledged": 0}
        live = [a for a in d.get("alarm_ids") or [] if a in self.p.alarms.alarms and not self.p.alarms.alarms[a].get("acked")]
        n = await self.p.alarms.ack(live, user, f"triage {d['draft_id']}: " + (d["facts"]["cause"]["kind"])) if live else 0
        return {"acknowledged": n}

    # ------------------------------------------------------------------------------------------ handover
    async def handover(self, user: str, area: str | None = None, from_ms: int | None = None, to_ms: int | None = None) -> dict:
        prod = getattr(self.p, "production", None)
        sh = None
        if area:
            v = await prod.shift_view(area, None, None)
            sh = v["shift"]
            from_ms, to_ms = sh["from_ms"], min(sh["to_ms"], self.clock())
        to_ms = to_ms or self.clock()
        from_ms = from_ms or to_ms - SHIFT_MS
        if not 0 < to_ms - from_ms <= 24 * 3600_000:
            raise ApiError(400, "BAD_REQUEST", "a shift is up to 24 hours")
        st, assets = self.store, await self._assets()
        rows = await st.run(lambda: st.alarm_events(from_ms, to_ms, limit=5000))
        came = [r for r in rows if r["event"] == "active"]
        prio: dict[str, int] = {}
        freq: dict[str, int] = {}
        rules0 = getattr(self.p.alarms, "rules", {})
        for r in came:
            prio[r["priority"]] = prio.get(r["priority"], 0) + 1
            rule = rules0.get(r["rule_id"])
            k = (rule.doc.get("name") if rule is not None and getattr(rule, "doc", None) else None) or r.get("message") or r["rule_id"]
            freq[k] = freq.get(k, 0) + 1
        top = sorted(freq.items(), key=lambda x: -x[1])[:5]
        act = [a for a in self.p.alarms.alarms.values() if a.get("active")]
        unacked = [a for a in act if not a.get("acked")]
        rules = getattr(self.p.alarms, "rules", {})
        down = sorted({self._name(assets, a.get("asset_id")) for a in act if getattr(rules.get(a["rule_id"]), "type", None) == "bad_quality"})
        wos = await st.run(lambda: st.work_orders(from_ms=from_ms, to_ms=to_ms, limit=500))
        opened = [w for w in wos if from_ms <= w["created_ms"] < to_ms]
        closed = [w for w in wos if w.get("closed_ms") and from_ms <= w["closed_ms"] < to_ms]
        still = await st.run(lambda: st.work_orders(state="open", limit=500))
        ins = []
        an = getattr(self.p, "analytics", None)
        if an is not None and hasattr(an, "list"):
            try:
                ins = an.list("open")["insights"]
            except Exception:                                  # noqa: BLE001 — insights unavailable: the rest stands
                ins = []
        issues = [e for e in (v["carried"] + [e for e in v["entries"] if e["issue"]]) if not e["closed"]] if sh else []
        crit = [a for a in act if a["priority"] in ("critical", "high")][:5]
        facts = {"from": self.local(from_ms), "to": self.local(to_ms), "alarms_came_on": len(came), "by_priority": prio,
                 "most_frequent": [{"alarm": k, "times": n} for k, n in top], "alarms_active_now": len(act), "unacknowledged": len(unacked),
                 "work_orders_opened": len(opened), "work_orders_closed": len(closed), "work_orders_open_now": len(still),
                 "open_insights": len(ins), "sources_down": down, "open_logbook_issues": len(issues), "area": area}
        ttl = (f"Shift handover {facts['from']} to {self.local(to_ms, '%H:%M')}", f"تسليم الوردية {facts['from']} إلى {self.local(to_ms, '%H:%M')}")
        pr = ", ".join(f"{k} {n}" for k, n in sorted(prio.items(), key=lambda kv: kv[0])) or "none"
        L = [ttl[0], "",
             f"Alarms: {len(came)} came on ({pr}); {len(act)} still active, {len(unacked)} not acknowledged."]
        A = [ttl[1], "",
             f"الإنذارات: ظهر {len(came)} ({pr})؛ ما زال {len(act)} نشطاً، و{len(unacked)} بلا إقرار."]
        if top:
            L.append("Most frequent: " + "; ".join(f"{k} ({n})" for k, n in top))
            A.append("الأكثر تكراراً: " + "؛ ".join(f"{k} ({n})" for k, n in top))
        if crit:
            L.append("Standing high alarms: " + "; ".join(f"{a.get('message') or a['rule_id']} at {a.get('asset_name') or a.get('asset_id')}" for a in crit))
            A.append("إنذارات عالية قائمة: " + "؛ ".join(f"{a.get('message_ar') or a.get('message') or a['rule_id']} في {a.get('asset_name_ar') or a.get('asset_name') or a.get('asset_id')}" for a in crit))
        L.append(f"Work orders: {len(opened)} opened, {len(closed)} closed; {len(still)} open now.")
        A.append(f"أوامر العمل: فُتح {len(opened)}، وأُغلق {len(closed)}؛ المفتوح الآن {len(still)}.")
        if ins:
            L.append(f"Open insights: {len(ins)} (" + "; ".join((i.get("name") or i.get("target") or "") for i in ins[:3]) + ")")
            A.append(f"رؤى مفتوحة: {len(ins)}")
        if down:
            L.append("Sources down: " + ", ".join(down))
            A.append("مصادر منقطعة: " + "، ".join(down))
        if issues:
            L.append(f"Open logbook issues: {len(issues)} (" + "; ".join(e["text"][:60] for e in issues[:3]) + ")")
            A.append(f"مشكلات مفتوحة في السجل: {len(issues)}")
        L += ["", "For the next shift: follow up the unacknowledged and standing alarms and the open work orders first."]
        A += ["", "للوردية التالية: متابعة الإنذارات غير المُقرّة والقائمة وأوامر العمل المفتوحة أولاً."]
        aids = sorted({a.get("asset_id") for a in act if a.get("asset_id")})
        return await self._new("handover", facts, "\n".join(L), "\n".join(A), ttl[0], ttl[1], aids, user,
                               extra={"area": area, "shift": {"date": sh["date"], "name": sh["name"]} if sh else None, "window_ms": [from_ms, to_ms]})

    async def _apply_handover(self, d: dict, body: dict, user: str) -> dict:
        area = body.get("area") or d.get("area")
        if not area:
            return {"logbook": None}
        doc = {"area": area, "text": d["text"][:4000]}
        if d.get("shift"):
            doc.update(date=d["shift"]["date"], shift=d["shift"]["name"])
        e = await self.p.production.add_entry(doc, user)
        return {"logbook": e["entry_id"], "area": area}

    # ------------------------------------------------------------------------------------------ work orders
    def _fault(self, a: dict, role: str | None):
        hay = f"{a.get('message') or ''} {a.get('name') or ''} {a.get('rule_id') or ''} {role or ''}"
        for pat, title, trade, steps, steps_ar in FAULTS:
            if re.search(pat, hay, re.I):
                return title, trade, steps, steps_ar
        return DEFAULT_FAULT

    async def work_order(self, alarm_id: str, user: str) -> dict:
        a = self.p.alarms.alarms.get(alarm_id)
        if not a or not a.get("active"):
            raise ApiError(404, "NOT_FOUND", f"no active alarm {alarm_id}")
        same = await self.store.run(lambda: self.store.work_orders(state="open", alarm_id=alarm_id))
        if same:
            raise ApiError(409, "EXISTS", f"work order #{same[0]['wo_id']} is already open for this alarm")
        tags = await self._tag_sources()
        role = tags.get(a.get("tag_id") or "", (None, None, None))[2]
        (title, title_ar), trade, steps, steps_ar = self._fault(a, role)
        name, name_ar = a.get("asset_name") or a.get("asset_id") or "-", a.get("asset_name_ar") or a.get("asset_name") or a.get("asset_id") or "-"
        mins = round((self.clock() - (a.get("activated_ms") or self.clock())) / 60000)
        facts = {"alarm": a.get("message") or a["rule_id"], "equipment": name, "priority": a["priority"], "value": a.get("value"),
                 "unit": a.get("unit"), "active_minutes": mins, "since": self.local(a.get("activated_ms")), "trade": trade}
        t_en, t_ar = f"{title}: {name}", f"{title_ar}: {name_ar}"
        val = f" (value {a.get('value')}{' ' + a['unit'] if a.get('unit') else ''})" if a.get("value") is not None else ""
        L = [t_en, "", f"Alarm: {facts['alarm']}{val}, {a['priority']}, active for {mins} minutes since {facts['since']}.", f"Trade: {trade}", "", "Steps:"] + \
            [f"{i}. {s}" for i, s in enumerate(steps, 1)]
        A = [t_ar, "", f"الإنذار: {a.get('message_ar') or facts['alarm']}{val}، {a['priority']}، نشط منذ {mins} دقيقة ({facts['since']}).", f"التخصص: {trade}", "", "الخطوات:"] + \
            [f"{i}. {s}" for i, s in enumerate(steps_ar, 1)]
        return await self._new("work_order", facts, "\n".join(L), "\n".join(A), t_en, t_ar, [a.get("asset_id")], user, key=f"wo:{alarm_id}:{a.get('activated_ms')}",
                               extra={"alarm_id": alarm_id, "wo": {"title": t_en[:160], "asset_id": a.get("asset_id"), "priority": a["priority"]}})

    async def _apply_work_order(self, d: dict, body: dict, user: str) -> dict:
        wo = dict(d["wo"])
        data = {"title": wo["title"], "priority": wo["priority"], "description": d["text"][:2000], "assignee": str(body.get("assignee") or "")[:60] or None}
        if d.get("alarm_id") in self.p.alarms.alarms:
            data["alarm_id"] = d["alarm_id"]
        if wo.get("asset_id"):
            data["asset_id"] = wo["asset_id"]
        w = await self.p.field.create({k: v for k, v in data.items() if v is not None}, user, link={"ai_draft": d["draft_id"]})
        return {"work_order": w["wo_id"]}

    # ------------------------------------------------------------------------------------------ schedules
    def _tou(self):
        """The time-of-use tariff: the one chosen in the settings, else the first electricity meter's that has one, else
        the first there is."""
        en = self.p.energy
        used = [m.get("tariff_id") for m in en.meters.values() if m.get("utility", "electricity") == "electricity"]
        for tid in [self.settings.get("tariff_id")] + used + list(en.tariffs):
            t = en.tariffs.get(tid)
            if t and t.get("tou") and t["tou"].get("periods"):
                return t
        return None

    async def schedule(self, user: str, days: int = 7) -> dict:
        t = self._tou()
        if not t:
            raise ApiError(409, "NO_TOU", "no time-of-use electricity tariff: a schedule needs peak and off-peak prices (Energy → Tariffs)")
        from .energy import _in_period
        tou = t["tou"]
        peak = max(tou["periods"], key=lambda p: p["price"])
        off = float(tou["default_price"])
        if peak["price"] <= off:
            raise ApiError(409, "NO_TOU", "the tariff's peak is not dearer than off-peak")
        assets = await self._assets()
        flex = {aid: a for aid, a in assets.items() if a.get("template") in FLEXIBLE}
        binds = await self.store.run(self.store.asset_tags, list(flex)) if flex else {}
        now = self.clock()
        end = int(datetime.fromtimestamp(now / 1000, self.tz).replace(minute=0, second=0, microsecond=0).timestamp() * 1000)
        start = end - days * 86_400_000                          # whole hours: each hour of the day counted `days` times
        items = []
        for aid, a in flex.items():
            role, share = FLEXIBLE[a["template"]]
            b = next((b for b in binds.get(aid, []) if b["role"] == role), None)
            if not b:
                continue
            rows = await self.store.run(self.store.rollups, "rollup_1h", [b["tag_id"]], start, end)
            kwh_peak = kwh_all = 0.0
            hours_peak = 0
            for _tag, bucket, n, s, *_ in rows:
                if not n:
                    continue
                kw = float(s) / n
                if (b.get("unit") or "").lower() == "w":
                    kw /= 1000
                kwh_all += kw
                if _in_period(peak, datetime.fromtimestamp(bucket / 1000, self.tz)):
                    kwh_peak += kw
                    hours_peak += 1 if kw > 0.05 else 0
            if kwh_peak <= 0:
                continue
            nd = days
            move = kwh_peak * share / nd
            save_month = move * (peak["price"] - off) * 30
            items.append({"asset_id": aid, "name": a.get("name") or aid, "name_ar": a.get("name_ar") or a.get("name") or aid, "template": a["template"],
                          "peak_kwh_day": round(kwh_peak / nd, 1), "peak_run_hours_day": round(hours_peak / nd, 1), "share": share,
                          "move_kwh_day": round(move, 1), "saving_month": round(save_month), "how": WHY_FLEX[a["template"]]})
        def ancestors(aid):
            out, n = set(), 0
            while aid and n < 64:
                aid, n = (assets.get(aid) or {}).get("parent_id"), n + 1
                if aid:
                    out.add(aid)
            return out
        pumps = [i for i in items if i["template"] in ("centrifugal-pump", "submersible-pump")]
        items = [i for i in items if i["template"] != "pumping-station"
                 or not any((assets.get(i["asset_id"]) or {}).get("parent_id") in ancestors(pp["asset_id"]) for pp in pumps)]
        if not items:
            raise ApiError(409, "NO_LOAD", f"no pump, chiller or compressor with a power reading ran in the {peak.get('name') or 'peak'} period in the last {days} days")
        items.sort(key=lambda i: -i["saving_month"])
        total = round(sum(i["saving_month"] for i in items))
        cur = t.get("currency") or "EGP"
        facts = {"tariff": t["name"], "peak": f"{peak['from']}-{peak['to']}", "peak_price": peak["price"], "off_peak_price": off, "currency": cur,
                 "days": days, "saving_month_total": total,
                 "equipment": [{k: i[k] for k in ("name", "peak_kwh_day", "peak_run_hours_day", "move_kwh_day", "saving_month")} for i in items]}
        ttl = (f"Energy and pump schedule: about {total:,} {cur} a month", f"جدول الطاقة والمضخات: نحو {total:,} {cur} شهرياً")
        L = [ttl[0], "", f"Tariff {t['name']}: peak {facts['peak']} at {peak['price']} {cur}/kWh, off-peak {off} {cur}/kWh (last {days} days).", ""]
        A = [ttl[1], "", f"التعريفة {t.get('name_ar') or t['name']}: الذروة {facts['peak']} بسعر {peak['price']} {cur}/ك.و.س، خارج الذروة {off} (آخر {days} أيام).", ""]
        for i in items[:12]:
            L.append(f"- {i['name']}: {i['peak_kwh_day']} kWh a day in the peak ({i['peak_run_hours_day']} run hours); move {i['move_kwh_day']} kWh a day "
                     f"out of the peak: {i['how'][0]}. Saving about {i['saving_month']:,} {cur} a month.")
            A.append(f"- {i['name_ar']}: {i['peak_kwh_day']} ك.و.س يومياً في الذروة ({i['peak_run_hours_day']} ساعة تشغيل)؛ نقل {i['move_kwh_day']} ك.و.س يومياً "
                     f"خارج الذروة: {i['how'][1]}. وفر نحو {i['saving_month']:,} {cur} شهرياً.")
        L += ["", "Applying it: an engineer changes the run times in the controller or the BMS; the platform does not write to the equipment.",
              "Check the tank levels and the comfort the first week."]
        A += ["", "التطبيق: يغيّر المهندس مواعيد التشغيل في وحدة التحكم أو نظام إدارة المبنى؛ المنصة لا تكتب إلى المعدات.",
              "متابعة مناسيب الخزانات والراحة في الأسبوع الأول."]
        return await self._new("schedule", facts, "\n".join(L), "\n".join(A), ttl[0], ttl[1], [i["asset_id"] for i in items], user,
                               key=f"schedule:{self.local(now, '%Y-%m-%d')}", extra={"items": items})

    async def _apply_schedule(self, d: dict, body: dict, user: str) -> dict:
        w = await self.p.field.create({"title": d["title"][:160], "priority": "medium", "description": d["text"][:2000],
                                       "assignee": str(body.get("assignee") or "")[:60] or user}, user, link={"ai_draft": d["draft_id"]})
        return {"work_order": w["wo_id"]}

    # ------------------------------------------------------------------------------------------ the loop
    async def scan(self) -> list[dict]:
        """Drafts that make themselves: a triage for a new burst, a work order for a standing high alarm."""
        made = []
        if not self.settings.get("auto"):
            return made
        drafts = await self.store.run(self.store.list_records, "ai_draft", None, 300)
        keys = {d.get("key") for d in drafts}
        burst = await self.find_burst()
        if burst:
            last_tri = max((d["window_ms"][1] for d in drafts if d["kind"] == "triage" and d.get("window_ms")), default=0)
            if f"burst:{burst[0]['id']}" not in keys and burst[0]["ts_ms"] > last_tri:
                made.append(await self.triage("ai-operations", rows=burst))
        now = self.clock()
        for a in list(self.p.alarms.alarms.values()):
            if not a.get("active") or a["priority"] not in ("critical", "high") or a.get("shelved_until"):
                continue
            if not a.get("activated_ms") or now - a["activated_ms"] < STANDING_MS or f"wo:{a['alarm_id']}:{a['activated_ms']}" in keys:
                continue
            if await self.store.run(lambda: self.store.work_orders(state="open", alarm_id=a["alarm_id"])):
                continue
            try:
                made.append(await self.work_order(a["alarm_id"], "ai-operations"))
            except ApiError:
                pass
        return made

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(LOOP_S)
            try:
                await self.scan()
            except asyncio.CancelledError:
                raise
            except Exception:                                  # noqa: BLE001 — the loop keeps going
                log.exception("aiops scan")


def _json(v) -> str:
    import json
    return json.dumps(v, ensure_ascii=False, default=str)
