"""The platform watches itself (roadmap Gate 7; IEC 62443-3-3 SR 2.9, SR 2.10, SR 6.2).

Alarms, raised and cleared like any other (journaled, notified, on the screens):
    platform.disk-low         the data folder has less than OPCARE_DISK_ALARM_PCT % free (default 15)          high
    platform.audit-failed     an audit record could not be written                                             high
    security.account-locked   an account was locked after wrong passwords (clears after 15 minutes)            medium
    security.address-blocked  a network address was blocked after failed sign-ins (clears after 15 minutes)    medium
Audit retention: the setting security.audit {"retention_days": 730 by default, 90 at least}; older records are deleted
once a day, and the deletion is itself audited.
The data folder: OPCARE_DATA_DIR, else the SQLite database's folder (a PostgreSQL server watches its own disk).
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import time

from .services import ApiError

log = logging.getLogger("opcare.selfwatch")
RULES = [
    {"rule_id": "platform.disk-low", "name": "Platform disk almost full", "name_ar": "قرص المنصة يكاد يمتلئ", "priority": "high",
     "message": "Free disk space on the platform's data folder is low: shorten the history retention or add disk."},
    {"rule_id": "platform.audit-failed", "name": "Audit log cannot be written", "name_ar": "تعذّرت كتابة سجل التدقيق", "priority": "high",
     "message": "The platform could not write an audit record: check the database and its disk."},
    {"rule_id": "security.account-locked", "name": "Account locked after wrong passwords", "name_ar": "قُفل حساب بعد كلمات مرور خاطئة", "priority": "medium",
     "message": "An account was locked after repeated wrong passwords: check whether it was the person or someone guessing."},
    {"rule_id": "security.address-blocked", "name": "Address blocked after failed sign-ins", "name_ar": "حُظر عنوان بعد محاولات دخول فاشلة", "priority": "medium",
     "message": "A network address was blocked after many failed sign-ins: possible password guessing."},
]
HOLD_MS = 15 * 60_000
DEFAULT = {"retention_days": 730}


class SelfWatch:
    def __init__(self, platform, interval_s: float = 60.0):
        self.p, self.store = platform, platform.store
        self.interval = interval_s
        self._task = None
        self._seen_failures = 0
        self._security: dict[str, int] = {}          # alarm id -> when it was raised (ms)
        self._last_purge = 0.0
        self.settings = dict(DEFAULT)
        self.status: dict = {}

    async def load(self) -> None:
        s = await self.store.run(self.store.get_setting, "security.audit")
        if isinstance(s, dict):
            self.settings.update(s)
        self.store.audit_listeners.append(self._on_audit)

    def start(self) -> None:
        if not self._task:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    # -- security events arrive with the audit record (called on the database thread)
    def _on_audit(self, user, action, target, detail) -> None:
        rule = {"account_locked": "security.account-locked", "address_blocked": "security.address-blocked"}.get(action)
        if rule and getattr(self.p, "_loop", None) is not None:
            asyncio.run_coroutine_threadsafe(self._raise(rule, str(target)[:80], f"{target}: {detail}"[:300]), self.p._loop)

    async def _raise(self, rule: str, target: str, message: str) -> None:
        self._security[f"{rule}|{target}"] = int(time.time() * 1000)
        await self._ext(rule, target, True, message)

    async def _ext(self, rule: str, target: str, active: bool, message: str | None = None, value=None) -> None:
        """Raise or clear a platform alarm. A rule joins the alarm rules the first time it fires, so the rule
        list stays as the customer made it until the platform has something to report."""
        ext = self.p.alarms.external
        if rule not in ext:
            if not active:
                return
            self.p.alarms.register_external(next(r for r in RULES if r["rule_id"] == rule))
        await self.p.alarms.raise_external(rule, target, None, active, message, value)

    # -- the periodic checks
    def data_dir(self) -> str | None:
        return os.environ.get("OPCARE_DATA_DIR") or self.store.data_path()

    async def check(self) -> dict:
        now = int(time.time() * 1000)
        out = {}
        d = self.data_dir()
        if d and os.path.isdir(d):
            u = shutil.disk_usage(d)
            free = round(100 * u.free / u.total, 1)
            limit = float(os.environ.get("OPCARE_DISK_ALARM_PCT", "15"))
            out["disk"] = {"folder": d, "free_pct": free, "free_gb": round(u.free / 1e9, 1), "alarm_below_pct": limit}
            await self._ext("platform.disk-low", "data", free < limit,
                            f"Only {free} % ({u.free / 1e9:.1f} GB) free on {d}: shorten the history retention or add disk.", free)
        n = self.store.audit_failures
        if n > self._seen_failures:
            await self._ext("platform.audit-failed", "audit", True,
                            f"{n - self._seen_failures} audit record(s) could not be written: {getattr(self.store, 'last_audit_error', '')}")
            self._seen_failures = n
        out["audit_failures"] = n
        for aid, t in list(self._security.items()):
            if now - t > HOLD_MS:
                rule, target = aid.split("|", 1)
                await self._ext(rule, target, False)
                self._security.pop(aid, None)
        if time.monotonic() - self._last_purge > 86400 or not self._last_purge:
            self._last_purge = time.monotonic()
            out["purged"] = await self.purge(now)
        out["audit_records"] = await self.store.run(self.store.audit_count)
        out["retention_days"] = self.settings["retention_days"]
        self.status = out
        return out

    async def purge(self, now_ms: int) -> int:
        n = await self.store.run(self.store.purge_audit, now_ms - int(self.settings["retention_days"]) * 86_400_000)
        if n:
            await self.store.run(self.store.audit, "platform", "audit.purge", "audit_log", f"{n} records older than {self.settings['retention_days']} days")
        return n

    async def save_settings(self, body: dict, by: str) -> dict:
        days = (body or {}).get("retention_days")
        if not isinstance(days, int) or isinstance(days, bool) or not 90 <= days <= 3650:
            raise ApiError(400, "BAD_REQUEST", "retention_days: 90 to 3650")
        self.settings["retention_days"] = days
        await self.store.run(self.store.set_setting, "security.audit", dict(self.settings), by)
        await self.store.run(self.store.audit, by, "audit.retention", "audit_log", f"{days} days")
        return dict(self.settings)

    async def _loop(self) -> None:
        while True:
            try:
                await self.check()
            except Exception as exc:                          # noqa: BLE001 - the watch never stops
                log.warning("self-watch: %s", exc)
            await asyncio.sleep(self.interval)
