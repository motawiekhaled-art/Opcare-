"""A DICOM storage receiver (Storage SCP and Verification SCP): modalities, PACS or routers send it a copy of what they
store; it reads the header of each object (up to the pixel data), counts it and lets the object go — nothing is
written to disk and no patient data is kept or published (spec 14a). Opcare's own code."""
from __future__ import annotations

import asyncio
import ipaddress
import struct
import time

from . import dataset as D
from .ul import (C_ECHO, C_STORE, RECEIVE_TS, RSP, STORAGE_PREFIX, VERIFICATION, DimseError, Link, ReleaseRequested, assoc_ac,
                 parse_assoc)

UNSUPPORTED_ABSTRACT, UNSUPPORTED_TS = 3, 4


class StoreReceiver:
    def __init__(self, ae_title: str, allowed: list[dict], on_object, on_reject=None, guard=None, max_pdu: int = 65536,
                 timeout: float = 60.0, accept_any_called: bool = False):
        self.ae_title, self.guard, self.max_pdu, self.timeout = ae_title, guard, max_pdu, timeout
        self.allowed = [({"ae": a.get("ae_title"), "net": ipaddress.ip_network(a["host"], strict=False) if a.get("host") else None}) for a in allowed]
        self.on_object, self.on_reject = on_object, on_reject
        self.accept_any_called = accept_any_called
        self.server: asyncio.base_events.Server | None = None
        self.stats = {"associations": 0, "rejected": 0, "closed_unknown_host": 0, "objects": 0, "echoes": 0, "errors": 0, "bytes": 0}
        self.tasks: set[asyncio.Task] = set()

    async def start(self, host: str, port: int, ssl=None) -> "StoreReceiver":
        if self.guard is not None:
            self.guard.check("LISTEN")
        self.server = await asyncio.start_server(self._conn, host, port, ssl=ssl)
        return self

    @property
    def port(self) -> int:
        return self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self.server:
            self.server.close()
            for t in list(self.tasks):
                t.cancel()
            await asyncio.gather(*self.tasks, return_exceptions=True)
            try:
                await asyncio.wait_for(self.server.wait_closed(), 2)
            except asyncio.TimeoutError:
                pass
            self.server = None

    def _host_ok(self, ip: str) -> bool:
        try:
            a = ipaddress.ip_address(ip.split("%")[0])
        except ValueError:
            return False
        return any(r["net"] is None or a in r["net"] for r in self.allowed)

    def _ae_ok(self, ip: str, calling: str) -> bool:
        a = ipaddress.ip_address(ip.split("%")[0])
        return any((r["net"] is None or a in r["net"]) and (not r["ae"] or r["ae"] == calling) for r in self.allowed)

    async def _conn(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        self.tasks.add(task)
        peer = w.get_extra_info("peername") or ("?", 0)
        try:
            if not self._host_ok(peer[0]):                      # spec 2 rule 4: closed before anything is read
                self.stats["closed_unknown_host"] += 1
                if self.on_reject:
                    self.on_reject(peer[0], "", "address not allowed")
                w.close()
                return
            link = Link(r, w, self.guard, self.timeout, self.max_pdu)
            await self._association(link, peer[0])
        except (DimseError, ConnectionError, OSError, asyncio.IncompleteReadError):
            self.stats["errors"] += 1
        finally:
            self.tasks.discard(task)
            try:
                w.close()
            except (OSError, RuntimeError):
                pass

    async def _reject(self, link: Link, source: int, reason: int) -> None:
        self.stats["rejected"] += 1
        await link.write(struct.pack(">BBI", 0x03, 0, 4) + bytes([0, 1, source, reason]))

    async def _association(self, link: Link, ip: str) -> None:
        t, body = await link.read_pdu()
        if t != 0x01:
            return
        rq = parse_assoc(body)
        if not self._ae_ok(ip, rq["calling"]):
            if self.on_reject:
                self.on_reject(ip, rq["calling"], "calling AE title not allowed")
            return await self._reject(link, 1, 3)
        if rq["called"] != self.ae_title and not self.accept_any_called:
            if self.on_reject:
                self.on_reject(ip, rq["calling"], f"called AE title {rq['called']} is not {self.ae_title}")
            return await self._reject(link, 1, 7)
        results = {}
        for pc in rq["contexts"]:
            a = pc["abstract"] or ""
            if a == VERIFICATION or a.startswith(STORAGE_PREFIX):
                ts = next((t for t in RECEIVE_TS if t in pc["ts"]), None)
                results[pc["id"]] = (0, ts) if ts else (UNSUPPORTED_TS, pc["ts"][0] if pc["ts"] else None)
            else:
                results[pc["id"]] = (UNSUPPORTED_ABSTRACT, pc["ts"][0] if pc["ts"] else None)
        for pc in rq["contexts"]:
            if results[pc["id"]][0] == 0:
                link.contexts[pc["id"]] = (pc["abstract"], results[pc["id"]][1])
        link.peer_max = rq["max_pdu"]
        if link.guard is not None:
            link.guard.check("ASSOCIATE_AC")
        await link.write(assoc_ac(rq, results, self.max_pdu))
        self.stats["associations"] += 1
        link.max_dataset = 2 * 1024 * 1024                    # the header is all we read; the rest of the object is counted only
        while True:
            try:
                pc, cmd, data = await link.receive()
            except ReleaseRequested:
                await link.write(struct.pack(">BBI", 0x06, 0, 4) + b"\x00" * 4)
                return
            field = cmd.get(0x00000100)
            mid = cmd.get(0x00000110, 0)
            abstract, ts = link.contexts.get(pc, (None, None))
            if field == C_ECHO:
                self.stats["echoes"] += 1
                await link.send(pc, {0x00000002: VERIFICATION, 0x00000100: C_ECHO | RSP, 0x00000120: mid, 0x00000900: 0}, name="C-ECHO-RSP")
            elif field == C_STORE:
                status = 0x0000
                info = {"calling_ae": link_calling(rq), "ip": ip, "sop_class": cmd.get(0x00000002, abstract), "ts": ts,
                        "bytes": len(data or b""), "truncated": bool(cmd.get("_truncated"))}
                try:
                    ds = D.scrub(D.decode_ts(data or b"", ts))
                    info.update(study=ds.get(0x0020000D), series=ds.get(0x0020000E), modality=ds.get(0x00080060) or "",
                                station=ds.get(0x00081010) or "", sop_instance=ds.get(0x00080018) or cmd.get(0x00001000))
                except D.DicomError:
                    status = 0xC000                               # cannot understand
                self.stats["objects"] += 1
                self.stats["bytes"] += info["bytes"]
                if status == 0:
                    self.on_object(info)
                await link.send(pc, {0x00000002: cmd.get(0x00000002, abstract), 0x00000100: C_STORE | RSP, 0x00000120: mid,
                                     0x00000900: status, 0x00001000: cmd.get(0x00001000, "")}, name="C-STORE-RSP")
            else:
                await link.send(pc, {0x00000100: (field or 0) | RSP, 0x00000120: mid, 0x00000900: 0x0211}, name="DIMSE-RSP")


def link_calling(rq: dict) -> str:
    return rq.get("calling", "")


class Tally:
    """What arrived, counted per (calling AE, modality, station): since start, today (local), and recent rate."""

    def __init__(self, today: str):
        self.day = today
        self.keys: dict[tuple, dict] = {}
        self.recent: list[tuple[float, tuple]] = []
        self.last: dict[tuple, float] = {}

    def add(self, info: dict, today: str) -> None:
        if today != self.day:
            self.day = today
            for k in self.keys.values():
                k["images_today"], k["studies_today"] = 0, set()
        key = (info.get("calling_ae", ""), info.get("modality", ""), info.get("station", ""))
        k = self.keys.setdefault(key, {"images": 0, "bytes": 0, "studies": set(), "series": set(), "images_today": 0, "studies_today": set()})
        k["images"] += 1
        k["images_today"] += 1
        k["bytes"] += info.get("bytes", 0)
        for f in ("studies", "series", "studies_today"):
            uid = info.get("study" if f != "series" else "series")
            if uid and len(k[f]) < 200000:
                k[f].add(uid)
        now = time.monotonic()
        self.recent.append((now, key))
        self.last[key] = now
        if len(self.recent) > 100000:
            del self.recent[:20000]

    def query(self, metric: str, modality: str | None = None, calling_ae: str | None = None, station: str | None = None, today: str = ""):
        keys = [k for k in self.keys if (modality is None or k[1] == modality) and (calling_ae is None or k[0] == calling_ae)
                and (station is None or k[2] == station)]
        if today and today != self.day:
            if metric in ("images_today", "studies_today"):
                return 0
        if metric in ("images", "bytes", "images_today"):
            return sum(self.keys[k][metric] for k in keys)
        if metric in ("studies", "series", "studies_today"):
            s = set()
            for k in keys:
                s |= self.keys[k][metric]
            return len(s)
        now = time.monotonic()
        if metric == "images_per_min":
            ks = set(keys)
            return round(sum(1 for t, k in self.recent if now - t <= 300 and k in ks) / 5, 2)
        if metric == "last_age_s":
            ts = [self.last[k] for k in keys if k in self.last]
            return round(now - max(ts), 1) if ts else None
        raise KeyError(metric)

    def to_state(self) -> dict:
        return {"day": self.day, "keys": [{"key": list(k), "images_today": v["images_today"], "studies_today": sorted(v["studies_today"])}
                                          for k, v in self.keys.items()]}

    def load_state(self, st: dict) -> None:
        if st.get("day") != self.day:
            return
        for e in st.get("keys", []):
            k = self.keys.setdefault(tuple(e["key"]), {"images": 0, "bytes": 0, "studies": set(), "series": set(), "images_today": 0,
                                                       "studies_today": set()})
            k["images_today"] = e.get("images_today", 0)
            k["studies_today"] = set(e.get("studies_today", []))
