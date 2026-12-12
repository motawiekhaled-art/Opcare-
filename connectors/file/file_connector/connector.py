"""File connector (spec OSS-DAQ-CON-001 section 15.13): reads CSV, JSON and JSON Lines files that other systems
export — data-logger and weather-station files, laboratory and quality exports, SCADA and historian reports, meter
read files, PLC and robot logs — from a local or mounted folder, FTP, FTPS or SFTP.

Two modes per file entry:
  latest    the newest file that matches the pattern; read again when it changes. CSV and JSON Lines: each point
            reads a column of the last row (or of the row whose key_column equals the point's key); JSON: each
            point reads one value with a JSON pointer.
  new_rows  growing or rotating log files: only the rows added since the last scan, in order, each with its own
            time stamp. Read positions are kept in the data volume, so a restart neither repeats nor loses rows.

The connector never writes, renames, moves or deletes a file — the backends have no such operation — so the
exporting system keeps full control of its folder.
"""
from __future__ import annotations

from types import SimpleNamespace

import asyncio
import csv
import io
import json
import random
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk.records import RecordError, coerce, column, leaves, parse_time, pointer_get, select

from . import fs

DEVICE = "files"
MB = 1024 * 1024


def zone(name: str | None):
    if name in (None, "", "UTC", "Etc/UTC"):
        return timezone.utc
    return ZoneInfo(name)


def iso_of(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


# ===================================================================== parsing
def csv_rows(text: str, f: dict, header: list[str] | None = None, at_start: bool = True) -> tuple[list[str], list[dict]]:
    """CSV text -> (header, rows). At the start of a file skip_rows lines and the header line are taken off;
    later chunks of a growing file use the header remembered from the start."""
    lines = text.splitlines()
    if at_start:
        lines = lines[f.get("skip_rows", 0):]
    reader = csv.reader(lines, delimiter=f.get("delimiter", ","))
    rows = [r for r in reader if r and any(c.strip() for c in r)]
    if header is None:
        if f.get("header", True):
            if not rows:
                return [], []
            header, rows = [h.strip() for h in rows[0]], rows[1:]
        else:
            header = list(f.get("columns") or [])
    out = []
    for r in rows:
        names = header + [f"col{i + 1}" for i in range(len(header), len(r))]
        out.append({names[i]: r[i].strip() for i in range(len(r))})
    return header, out


def jsonl_rows(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        if isinstance(doc, dict):
            out.append(doc)
    return out


def guess_type(v) -> str:
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float"
    s = str(v).strip()
    try:
        float(s.replace(",", "."))
        return "float"
    except ValueError:
        return "bool" if s.lower() in ("true", "false", "on", "off") else "string"


class FileConnector(Connector):
    type = "file"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.fs: fs.Backend | None = None
        self.task: asyncio.Task | None = None
        self.state = "connecting"
        self.files: dict[str, dict] = {}
        self.seen: dict[str, tuple] = {}                       # latest mode: (path, size, mtime) last published
        self.offsets: dict[str, dict] = {}                     # new_rows mode: {file id: {path: {offset, size, header}}}
        self.failed: dict[str, str] = {}
        self.stats = {"scans": 0, "files_read": 0, "bytes": 0, "rows": 0, "values": 0, "errors": 0}
        self._wake = asyncio.Event()

    # ---------------------------------------------------------------- configuration
    def device_of(self, address: dict) -> str:
        return DEVICE

    def devices(self, config: dict) -> list[str]:
        return [DEVICE]

    async def validate(self, config: dict) -> list[str]:
        errs = []
        conn, acq = config["connection"], config.get("acquisition") or {}
        try:
            zone(conn.get("time_zone"))
        except (ZoneInfoNotFoundError, ValueError):
            errs.append(f"connection/time_zone: '{conn.get('time_zone')}' is not an IANA time zone")
        if conn["kind"] in ("ftp", "ftps") and not conn.get("username"):
            errs.append("connection/username: needed for FTP (use 'anonymous' for anonymous FTP)")
        if conn["kind"] == "sftp" and not (conn.get("password_ref") or conn.get("private_key_ref")):
            errs.append("connection: SFTP needs password_ref or private_key_ref")
        if conn["kind"] == "sftp" and not conn.get("username"):
            errs.append("connection/username: needed for SFTP")
        if conn["kind"] == "s3" and not (conn.get("bucket") and conn.get("access_key_id") and conn.get("secret_access_key_ref")):
            errs.append("connection: S3 needs bucket, access_key_id and secret_access_key_ref")
        files = {f["id"]: f for f in acq.get("files", [])}
        if not files:
            errs.append("acquisition/files: at least one file entry is needed")
        if len(files) != len(acq.get("files", [])):
            errs.append("acquisition/files: a file id is used twice")
        for f in files.values():
            try:
                fs.split_pattern(f["pattern"])
            except ConnectorError as exc:
                errs.append(f"acquisition/files/{f['id']}: {exc.message}")
            fmt, mode = f.get("format", "csv"), f.get("mode", "latest")
            if fmt == "json" and mode == "new_rows":
                errs.append(f"acquisition/files/{f['id']}: new_rows works with csv and jsonl files (one record per line)")
            if mode == "new_rows" and f.get("encoding") == "utf-16":
                errs.append(f"acquisition/files/{f['id']}: new_rows needs an 8-bit or UTF-8 encoding")
            if fmt == "csv" and not f.get("header", True) and not f.get("columns"):
                errs.append(f"acquisition/files/{f['id']}: a CSV without a header line needs columns")
        for p in config["points"]:
            a = p["address"]
            f = files.get(a["file"])
            if f is None:
                errs.append(f"{p['tag_id']}: unknown file '{a['file']}'")
                continue
            if f.get("format", "csv") == "json":
                if "pointer" not in a:
                    errs.append(f"{p['tag_id']}: a JSON file needs the point's pointer")
            elif not a.get("column") and not f.get("value_column"):
                errs.append(f"{p['tag_id']}: set the point's column (or the file's value_column)")
            if a.get("key") and not f.get("key_column"):
                errs.append(f"{p['tag_id']}: the point has a key, so file '{f['id']}' needs key_column")
        return errs

    def _acq(self, config: dict | None = None) -> dict:
        return (config or self.config).get("acquisition") or {}

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked file {request}", attrs={"request": request})

    def _make_fs(self, config: dict) -> fs.Backend:
        conn = config["connection"]
        guard = ReadOnlyGuard("file", ALLOW["file"], on_block=self._blocked)
        kind = conn["kind"]
        if kind == "local":
            return fs.LocalFs(conn, guard)
        if kind == "s3":
            tls = conn.get("tls") or {}
            return fs.S3Fs(conn, guard, self.secret(conn["secret_access_key_ref"]).strip(),
                           self.secret(conn["session_token_ref"]).strip() if conn.get("session_token_ref") else None,
                           self.secret(tls["ca_cert_ref"]) if tls.get("ca_cert_ref") else None)
        pw = self.secret(conn["password_ref"]) if conn.get("password_ref") else None
        if kind in ("ftp", "ftps"):
            tls = conn.get("tls") or {}
            return fs.FtpFs(conn, guard, pw or "", self.secret(tls["ca_cert_ref"]) if tls.get("ca_cert_ref") else None)
        return fs.SftpFs(conn, guard, pw, self.secret(conn["private_key_ref"]) if conn.get("private_key_ref") else None)

    def _tz(self, config: dict | None = None):
        return zone((config or self.config)["connection"].get("time_zone"))

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.files = {f["id"]: f for f in self._acq()["files"]}
        self._load_offsets()
        self.task = asyncio.create_task(self._run())

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config.get("connection") != self.config.get("connection") or self._acq(config) != self._acq():
            return False
        self.config, self.table = config, table
        self.seen.clear()                                        # new points get values from the current file
        self._wake.set()
        return True

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        if self.fs:
            await self.fs.close()
            self.fs = None

    def _set_state(self, state: str, exc: ConnectorError | None = None) -> None:
        if state != self.state:
            self.state = state
            self.sink.device_state(DEVICE, state, exc)

    async def _run(self) -> None:
        delay = 2.0
        while True:
            try:
                self.fs = self._make_fs(self.config)
                await self.fs.connect()
                self._set_state("connected")
                delay = 2.0
                self.seen.clear()
                await self._schedule()
            except ConnectorError as exc:
                self._set_state("unreachable", exc)
                if exc.code == "AUTH_FAILED":
                    delay = max(delay, 30.0)
            if self.fs:
                await self.fs.close()
                self.fs = None
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 120.0)

    async def _schedule(self) -> None:
        default = self._acq().get("default_scan_ms", 10000)
        due = {fid: 0.0 for fid in self.files}
        while True:
            now = time.monotonic()
            for fid in [f for f, t in due.items() if t <= now]:
                await self._scan(self.files[fid])
                due[fid] = time.monotonic() + self.files[fid].get("scan_ms", default) / 1000
            self.sink.device_ok(DEVICE)
            wait = max(0.05, min(due.values()) - time.monotonic())
            try:
                await asyncio.wait_for(self._wake.wait(), wait)
                self._wake.clear()
                due = {fid: 0.0 for fid in self.files}
            except asyncio.TimeoutError:
                pass

    # ---------------------------------------------------------------- scanning
    def _points_of(self, fid: str) -> list:
        return [p for p in self.table.points.values() if p.address["file"] == fid]

    def _file_failed(self, f: dict, points: list, quality: int, flag: str, why: str) -> None:
        self.stats["errors"] += 1
        if self.failed.get(f["id"]) == why:
            return                                               # said once; values stay as they are
        self.failed[f["id"]] = why
        self.sink.event("config.rejected" if quality == Q.BAD_CONFIG_ERROR else "device.error", "medium",
                        f"File {f['id']}: {why}", device=DEVICE, attrs={"file": f["id"]})
        for p in points:
            self.sink.value(p.tag_id, None, quality, flags=[flag])

    async def _scan(self, f: dict) -> None:
        points = self._points_of(f["id"])
        if not points:
            return
        self.stats["scans"] += 1
        try:
            if f.get("mode", "latest") == "new_rows":
                await self._scan_new_rows(f, points)
            else:
                await self._scan_latest(f, points)
        except ConnectorError as exc:
            if exc.code in ("ADDR_INVALID", "CFG_INVALID"):
                self._file_failed(f, points, Q.BAD_CONFIG_ERROR, exc.code, exc.message)
                return
            raise

    def _decode(self, f: dict, data: bytes) -> str:
        return data.decode(f.get("encoding", "utf-8"), errors="replace")

    async def _read_whole(self, f: dict, e: fs.Entry) -> bytes:
        data = await self.fs.read(e.path, 0, f.get("max_file_mb", 64) * MB)
        self.stats["files_read"] += 1
        self.stats["bytes"] += len(data)
        return data

    async def _scan_latest(self, f: dict, points: list) -> None:
        e = await self.fs.newest(f["pattern"])
        if e is None:
            self._file_failed(f, points, Q.BAD_CONFIG_ERROR, "NO_FILE", f"no file matches {f['pattern']}")
            return
        ident = (e.path, e.size, e.mtime)
        if self.seen.get(f["id"]) == ident:
            return
        if e.size > f.get("max_file_mb", 64) * MB:
            self._file_failed(f, points, Q.BAD_CONFIG_ERROR, "FILE_TOO_LARGE",
                              f"{e.path} is {e.size / MB:.0f} MB, more than max_file_mb {f.get('max_file_mb', 64)}")
            return
        data = await self._read_whole(f, e)
        self.failed.pop(f["id"], None)
        self.seen[f["id"]] = ident
        for p, v, code, flags, ts in self._values_latest(f, points, data, e):
            self.stats["values"] += 1
            self.sink.value(p.tag_id, v, code, ts=ts, flags=flags)

    def _values_latest(self, f: dict, points: list, data: bytes, e: fs.Entry) -> list[tuple]:
        text = self._decode(f, data).lstrip("﻿")
        fmt, file_ts = f.get("format", "csv"), iso_of(e.mtime)
        out = []
        if fmt == "json":
            try:
                doc = json.loads(text)
            except ValueError:
                return [(p, None, Q.BAD_DEVICE_FAILURE, ["PARSE_ERROR"], None) for p in points]
            for p in points:
                try:
                    raw = pointer_get(doc, p.address["pointer"])
                except KeyError:
                    out.append((p, None, Q.BAD_CONFIG_ERROR, ["NOT_FOUND"], None))
                    continue
                ts = file_ts
                if f.get("time_column"):
                    try:
                        ts = parse_time(pointer_get(doc, f["time_column"]), f.get("time_format"), self._tz()) or file_ts
                    except (KeyError, RecordError):
                        pass
                out.append((p, *self._coerce(f, p, raw), ts))
            return out
        rows = csv_rows(text, f)[1] if fmt == "csv" else jsonl_rows(text)
        self.stats["rows"] += len(rows)
        for p in points:
            key = p.address.get("key")
            row = select(rows[::-1], f["key_column"], key) if key else (rows[-1] if rows else None)   # newest row
            out.append((p, *self._row_value(f, p, row, file_ts)))
        return out

    def _coerce(self, f: dict, p, raw) -> tuple:
        if raw is None or raw == "":
            return None, Q.BAD, ["NULL"]
        try:
            return coerce(raw, p.data_type, f.get("decimal", ".")), Q.GOOD, []
        except TypeError:
            return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]

    def _row_time(self, f: dict, row: dict, default: str | None) -> str | None:
        if not f.get("time_column"):
            return default
        ok, raw = column(row, f["time_column"])
        if not ok:
            return default
        try:
            return parse_time(raw, f.get("time_format"), self._tz()) or default
        except RecordError:
            return default

    def _row_value(self, f: dict, p, row: dict | None, default_ts: str | None) -> tuple:
        if row is None:
            return None, Q.BAD_CONFIG_ERROR, ["NOT_FOUND"], None
        col = p.address.get("column") or f.get("value_column")
        ok, raw = column(row, col)
        if not ok:
            return None, Q.BAD_CONFIG_ERROR, ["NO_COLUMN"], None
        return (*self._coerce(f, p, raw), self._row_time(f, row, default_ts))

    async def _scan_new_rows(self, f: dict, points: list) -> None:
        files = sorted(await self.fs.list(f["pattern"]), key=lambda e: (e.mtime, e.path))
        marks = self.offsets.setdefault(f["id"], {})
        if not files:
            self._file_failed(f, points, Q.BAD_CONFIG_ERROR, "NO_FILE", f"no file matches {f['pattern']}")
            return
        self.failed.pop(f["id"], None)
        if not marks:                                            # first run: the newest file from its start,
            for e in files[:-1]:                                 # older files count as already read
                marks[e.path] = {"offset": e.size, "header": None}
        names = {e.path for e in files}
        for gone in [k for k in marks if k not in names]:
            del marks[gone]                                      # rotated away
        limit = f.get("max_file_mb", 64) * MB
        changed = False
        for e in files:
            m = marks.get(e.path)
            if m is None or e.size < m["offset"]:                # new file, or replaced by a shorter one
                m = marks[e.path] = {"offset": 0, "header": None}
            if e.size == m["offset"]:
                continue
            data = await self.fs.read(e.path, m["offset"], min(limit, e.size - m["offset"]))
            self.stats["files_read"] += 1
            self.stats["bytes"] += len(data)
            end = data.rfind(b"\n")
            if end < 0:
                continue                                         # the line is not complete yet
            chunk = data[:end + 1]
            text = self._decode(f, chunk)
            at_start = m["offset"] == 0
            if at_start:
                text = text.lstrip("﻿")
            if f.get("format", "csv") == "csv":
                header, rows = csv_rows(text, f, m.get("header"), at_start)
                m["header"] = header
            else:
                rows = jsonl_rows(text)
            m["offset"] += len(chunk)
            changed = True
            self._publish_rows(f, points, rows)
        if changed:
            self._save_offsets()

    def _publish_rows(self, f: dict, points: list, rows: list[dict]) -> None:
        self.stats["rows"] += len(rows)
        for r in rows:
            ts = self._row_time(f, r, None) or now_iso()
            for p in points:
                key = p.address.get("key")
                if key and f.get("key_column"):
                    ok, rk = column(r, f["key_column"])
                    if not ok or str(rk).strip() != str(key):
                        continue
                v, code, flags, _ = self._row_value(f, p, r, ts)
                self.stats["values"] += 1
                self.sink.value(p.tag_id, v, code, ts=ts, flags=flags, record=True)

    # ---------------------------------------------------------------- read positions in the data volume
    def _offsets_file(self):
        return self.state_file(f"file-offsets-{self.config.get('source_id', 'source')}.json")

    def _load_offsets(self) -> None:
        try:
            saved = json.loads(self._offsets_file().read_text())
        except (OSError, ValueError):
            saved = {}
        # positions belong to a pattern: a changed pattern starts again
        self.offsets = {fid: v["files"] for fid, v in saved.items()
                        if fid in self.files and v.get("pattern") == self.files[fid]["pattern"]}

    def _save_offsets(self) -> None:
        try:
            out = {fid: {"pattern": self.files[fid]["pattern"], "files": v} for fid, v in self.offsets.items() if fid in self.files}
            f = self._offsets_file()
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps(out))
            tmp.replace(f)
        except OSError:
            pass

    # ---------------------------------------------------------------- admin operations
    async def _with_fs(self, config: dict, fn):
        if self.fs is not None and config.get("connection") == self.config.get("connection"):
            return await fn(self.fs)
        b = self._make_fs(config)
        await b.connect()
        try:
            return await fn(b)
        finally:
            await b.close()

    async def test_connection(self, config: dict) -> dict:
        t0 = time.monotonic()
        entry: dict = {"id": DEVICE}

        async def fn(b):
            checked = []
            for f in self._acq(config).get("files", []):
                files = await b.list(f["pattern"])
                if not files:
                    checked.append(f"{f['id']}: no file matches {f['pattern']} (error)")
                    continue
                e = max(files, key=lambda x: (x.mtime, x.path))
                checked.append(f"{f['id']}: {len(files)} file(s), newest {e.path} ({e.size / 1024:.1f} kB, {iso_of(e.mtime)})")
            return {**b.info(), "files": checked}
        try:
            entry.update(ok=True, info=await self._with_fs(config, fn))
            bad = [x for x in entry["info"]["files"] if "(error)" in x]
            if bad:
                entry.update(ok=False, error={"code": "CFG_INVALID", "message": "; ".join(bad)[:500]})
        except ConnectorError as exc:
            entry.update(ok=False, error=exc.as_dict())
        entry["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return {"devices": [entry]}

    async def browse(self, args: dict) -> dict:
        """path '' -> the configured file entries; a file id -> the columns (CSV, JSON Lines) or values (JSON) of its
        newest file with a sample. address 'folder/*.csv' -> the files that match, with a suggested file entry."""
        cfg = args.get("config") or self.config
        if not cfg:
            raise ConnectorError("CFG_INVALID", "no configuration to browse")
        max_items = min(int(args.get("max_items", 2000)), 5000)
        path = str(args.get("path") or "")
        address = str(args.get("address") or "").strip()
        files = {f["id"]: f for f in self._acq(cfg).get("files", [])}

        async def fn(b):
            if address:
                found = sorted(await b.list(address), key=lambda e: (-e.mtime, e.path))
                low = address.lower()
                fmt = "jsonl" if low.endswith((".jsonl", ".ndjson")) else "json" if low.endswith(".json") else "csv"
                fid = "".join(ch if ch.isalnum() else "-" for ch in fs.split_pattern(address)[1].lower().replace("*", ""))
                fid = fid.strip("-")[:50] or "file"
                suggested = {"id": fid, "pattern": address, "format": fmt}
                return {"items": [{"path": e.path, "name": e.path.rsplit("/", 1)[-1], "kind": "object", "has_children": False,
                                   "file": suggested, "info": {"size": e.size, "modified": iso_of(e.mtime)}}
                                  for e in found[:max_items]]}
            if not path:
                return {"items": [{"path": fid, "name": fid, "kind": "folder", "has_children": True,
                                   "info": {"pattern": f["pattern"], "format": f.get("format", "csv"),
                                            "mode": f.get("mode", "latest")}} for fid, f in files.items()][:max_items]}
            f = files.get(path)
            if f is None:
                raise ConnectorError("ADDR_INVALID", f"no file entry '{path}'")
            e = await b.newest(f["pattern"])
            if e is None:
                raise ConnectorError("ADDR_INVALID", f"no file matches {f['pattern']}")
            data = await b.read(e.path, 0, min(f.get("max_file_mb", 64), 16) * MB)
            text = data.decode(f.get("encoding", "utf-8"), errors="replace").lstrip("﻿")
            fmt = f.get("format", "csv")
            items = []
            if fmt == "json":
                try:
                    doc = json.loads(text)
                except ValueError:
                    raise ConnectorError("PROTOCOL_ERROR", f"{e.path} is not valid JSON") from None
                for ptr, v in leaves(doc, max_items=max_items):
                    items.append({"path": f"{path}{ptr}", "name": ptr.lstrip("/") or "/", "kind": "variable",
                                  "has_children": False, "address": {"file": path, "pointer": ptr},
                                  "data_type": guess_type(v), "info": {"sample": "" if v is None else str(v)[:60], "file": e.path}})
                return {"items": items}
            header, rows = csv_rows(text, f) if fmt == "csv" else (None, jsonl_rows(text))
            names = header or list(dict.fromkeys(k for r in rows[-20:] for k in r))
            last = rows[-1] if rows else {}
            for c in names[:max_items]:
                v = last.get(c)
                items.append({"path": f"{path}/{c}", "name": c, "kind": "variable", "has_children": False,
                              "address": {"file": path, "column": c}, "data_type": guess_type(v) if v not in (None, "") else "string",
                              "info": {"sample": "" if v is None else str(v)[:60], "file": e.path, "rows": len(rows),
                                       **({"time_column": True} if c == f.get("time_column") else {})}})
            return {"items": items}
        return await self._with_fs(cfg, fn)

    async def read_now(self, args: dict) -> dict:
        wanted = []
        for t in args.get("tag_ids") or []:
            p = self.table.points.get(t) if self.table else None
            if p is None:
                raise ConnectorError("POINT_NOT_FOUND", f"no point {t}")
            wanted.append((t, p))
        for a in args.get("addresses") or []:                    # the GUI's "Read" button, before saving
            wanted.append((None, SimpleNamespace(address=a["address"], data_type=a.get("data_type", "float"))))
        if len(wanted) > 100:
            raise ConnectorError("CFG_INVALID", "read_now takes at most 100 points")
        if self.fs is None:
            raise ConnectorError("CONN_CLOSED", "not connected to the file source")
        out, cache = [], {}
        for tag, p in wanted:
            fid = p.address.get("file")
            f = self.files.get(fid)
            if f is None:
                out.append({**({"t": tag} if tag else {"address": p.address}), "v": None, "q": Q.BAD_CONFIG_ERROR, "ts": now_iso()})
                continue
            if fid not in cache:
                try:
                    e = await self.fs.newest(f["pattern"])
                    cache[fid] = (e, await self._read_whole(f, e)) if e and e.size <= f.get("max_file_mb", 64) * MB else None
                except ConnectorError:
                    cache[fid] = None
            if cache[fid] is None:
                out.append({**({"t": tag} if tag else {"address": p.address}), "v": None, "q": Q.BAD_CONFIG_ERROR, "ts": now_iso()})
                continue
            e, data = cache[fid]
            _, v, code, _, ts = self._values_latest(f, [p], data, e)[0]
            out.append({**({"t": tag} if tag else {"address": p.address}), "v": v, "q": code, "ts": ts or now_iso()})
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, "state": self.state, "kind": self.config.get("connection", {}).get("kind"),
                "failing_files": dict(self.failed),
                "read_positions": {fid: {k: v["offset"] for k, v in m.items()} for fid, m in self.offsets.items()}}
