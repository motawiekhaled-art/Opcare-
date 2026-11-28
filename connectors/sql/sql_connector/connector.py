"""SQL database connector (spec OSS-DAQ-CON-001 section 15.11): reads values from Microsoft SQL Server, PostgreSQL /
TimescaleDB, MySQL / MariaDB and Oracle with read-only queries — historian and MES tables, SCADA archives,
laboratory (LIMS) results, ERP and maintenance records.

Three query shapes:
  wide     one row (the first, or the row whose key_column equals the point's key); each point reads a column
  narrow   tag / value tables: one row per key in key_column, the value in value_column (or the point's column)
  history  new rows since the last run (:since in the query, a high-water mark kept in the data volume), all
           published in time order with their time stamps (alarm and event logs, historian tables, lab results)

Read-only, three layers: sqlcheck allows one SELECT / WITH statement only; every query runs in a read-only
transaction where the engine has one and is always rolled back; and the configuration asks for a read-only
account.
"""
from __future__ import annotations

from types import SimpleNamespace

import asyncio
import json
import random
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk.records import RecordError, coerce, column, parse_time, quality_of, select

from . import engines, sqlcheck

DEVICE = "database"


def zone(name: str | None):
    if name in (None, "", "UTC", "Etc/UTC"):
        return timezone.utc
    return ZoneInfo(name)


class SqlConnector(Connector):
    type = "sql"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.engine: engines.Engine | None = None
        self.lock = asyncio.Lock()
        self.task: asyncio.Task | None = None
        self.state = "connecting"
        self.queries: dict[str, dict] = {}
        self.failed: dict[str, str] = {}
        self.marks: dict[str, str] = {}                       # history high-water marks (ISO)
        self.stats = {"queries": 0, "rows": 0, "values": 0, "query_errors": 0, "reconnects": 0, "last_ms": None}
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
        queries = {q["id"]: q for q in acq.get("queries", [])}
        if not queries:
            errs.append("acquisition/queries: at least one query is needed")
        if len(queries) != len(acq.get("queries", [])):
            errs.append("acquisition/queries: a query id is used twice")
        for q in queries.values():
            try:
                sqlcheck.check(q["sql"], conn["engine"])
            except sqlcheck.SqlRejected as exc:
                errs.append(f"acquisition/queries/{q['id']}: {exc.reason}")
                continue
            shape = q.get("shape", "wide")
            if shape == "narrow" and not q.get("key_column"):
                errs.append(f"acquisition/queries/{q['id']}: a narrow query needs key_column")
            if shape == "history" and not q.get("time_column"):
                errs.append(f"acquisition/queries/{q['id']}: a history query needs time_column")
            if shape == "history" and not sqlcheck.uses_since(q["sql"], conn["engine"]):
                errs.append(f"acquisition/queries/{q['id']}: a history query needs :since in its WHERE clause "
                            "(e.g. WHERE ts > :since)")
        for p in config["points"]:
            a = p["address"]
            q = queries.get(a["query"])
            if q is None:
                errs.append(f"{p['tag_id']}: unknown query '{a['query']}'")
                continue
            shape = q.get("shape", "wide")
            if not a.get("key") and shape == "narrow":           # history points without a key take every row
                errs.append(f"{p['tag_id']}: query '{q['id']}' reads rows by {q.get('key_column') or 'a key column'}: "
                            "set the point's key")
            if not a.get("column") and not q.get("value_column"):
                errs.append(f"{p['tag_id']}: set the point's column (or the query's value_column)")
        return errs

    def _acq(self, config: dict | None = None) -> dict:
        return (config or self.config).get("acquisition") or {}

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked SQL {request}", attrs={"request": request})

    def _make_engine(self, config: dict) -> engines.Engine:
        conn = config["connection"]
        tls = conn.get("tls") or {}
        return engines.ENGINES[conn["engine"]](conn, self.secret(conn["password_ref"]),
                                               ReadOnlyGuard("sql", ALLOW["sql"], on_block=self._blocked),
                                               self.secret(tls["ca_cert_ref"]) if tls.get("enabled") and tls.get("ca_cert_ref") else None)

    async def _call(self, eng: engines.Engine, fn, *args):
        """Runs a synchronous driver call in a worker thread, one at a time per connection. Connection-level
        failures become ConnectorError; query errors are returned to the caller as exceptions of the driver."""
        async with self.lock:
            return await asyncio.to_thread(fn, *args)

    async def _connect(self, config: dict) -> engines.Engine:
        eng = self._make_engine(config)
        try:
            await asyncio.wait_for(self._call(eng, eng.connect), eng.login_timeout + 5)
        except asyncio.TimeoutError:
            raise ConnectorError("CONN_TIMEOUT", f"no answer from {eng.host}:{eng.port} within {eng.login_timeout} s") from None
        except ConnectorError:
            raise
        except Exception as exc:                                 # noqa: BLE001 - driver-specific exceptions
            raise engines.classify(exc) from None
        return eng

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.queries = {q["id"]: q for q in self._acq()["queries"]}
        self._load_marks()
        self.task = asyncio.create_task(self._run())

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config.get("connection") != self.config.get("connection") or self._acq(config) != self._acq():
            return False
        self.config, self.table = config, table
        self._wake.set()
        return True

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        if self.engine:
            await asyncio.to_thread(self.engine.close)
            self.engine = None

    def _set_state(self, state: str, exc: ConnectorError | None = None) -> None:
        if state != self.state:
            self.state = state
            self.sink.device_state(DEVICE, state, exc)

    async def _run(self) -> None:
        delay = 2.0
        while True:
            try:
                self.engine = await self._connect(self.config)
                self._set_state("connected")
                delay = 2.0
                await self._schedule()
            except ConnectorError as exc:
                self._set_state("unreachable", exc)
                if exc.code == "AUTH_FAILED":
                    delay = max(delay, 30.0)                     # do not lock the account with retries
            if self.engine:
                await asyncio.to_thread(self.engine.close)
                self.engine = None
            self.stats["reconnects"] += 1
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 120.0)

    async def _schedule(self) -> None:
        default = self._acq().get("default_scan_ms", 10000)
        due = {qid: 0.0 for qid in self.queries}
        while True:
            now = time.monotonic()
            for qid in [q for q, t in due.items() if t <= now]:
                await self._run_query(self.queries[qid])
                due[qid] = time.monotonic() + self.queries[qid].get("scan_ms", default) / 1000
            self.sink.device_ok(DEVICE)
            wait = max(0.05, min(due.values()) - time.monotonic())
            try:
                await asyncio.wait_for(self._wake.wait(), wait)
                self._wake.clear()
                due = {qid: 0.0 for qid in self.queries}
            except asyncio.TimeoutError:
                pass

    # ---------------------------------------------------------------- queries
    def _points_of(self, qid: str) -> list:
        return [p for p in self.table.points.values() if p.address["query"] == qid]

    def _tz(self, config: dict | None = None):
        return zone((config or self.config)["connection"].get("time_zone"))

    async def _execute(self, eng: engines.Engine, q: dict, since: datetime | None, max_rows: int | None = None, tz=None):
        sqlcheck.check(q["sql"], eng.name)                      # again at run time: nothing unchecked reaches the database
        sql, params = eng.bind_since(q["sql"], since, tz or self._tz())
        t0 = time.monotonic()
        try:
            cols, rows = await asyncio.wait_for(self._call(eng, eng.run, sql, params, max_rows or q.get("max_rows", 10000)),
                                                eng.query_timeout + 10)
        except asyncio.TimeoutError:
            raise ConnectorError("CONN_TIMEOUT", f"query {q['id']} did not finish within {eng.query_timeout} s") from None
        self.stats["last_ms"] = round((time.monotonic() - t0) * 1000, 1)
        self.stats["queries"] += 1
        self.stats["rows"] += len(rows)
        return [dict(zip(cols, r)) for r in rows]

    async def _run_query(self, q: dict) -> None:
        points = self._points_of(q["id"])
        if not points:
            return
        since = None
        if q.get("shape") == "history":
            mark = self.marks.get(q["id"])
            since = (datetime.fromisoformat(mark.replace("Z", "+00:00")) if mark else
                     datetime.now(timezone.utc) - timedelta(seconds=q.get("history_backfill_s", 3600)))
        try:
            rows = await self._execute(self.engine, q, since)
        except ConnectorError:
            raise
        except sqlcheck.SqlRejected as exc:
            self._query_failed(q, points, f"refused: {exc.reason}")
            return
        except Exception as exc:                                 # noqa: BLE001 - database error of this query
            if not await self._alive(self.engine):
                raise engines.classify(exc) from None
            self._query_failed(q, points, str(exc)[:300])
            return
        if q["id"] in self.failed:
            del self.failed[q["id"]]
        if q.get("shape") == "history":
            self._publish_history(q, points, rows)
        else:
            self._publish_current(q, points, rows)

    async def _alive(self, eng: engines.Engine) -> bool:
        """A failed query on a working connection is the query's problem; otherwise the connection is lost."""
        try:
            return await asyncio.wait_for(self._call(eng, eng.alive), eng.query_timeout + 5)
        except asyncio.TimeoutError:
            return False

    def _query_failed(self, q: dict, points: list, why: str) -> None:
        self.stats["query_errors"] += 1
        if self.failed.get(q["id"]) != why:
            self.failed[q["id"]] = why
            self.sink.event("config.rejected", "medium", f"Query {q['id']} failed: {why}", device=DEVICE,
                            attrs={"query": q["id"]})
        for p in points:
            self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["QUERY_ERROR"])

    def _value_of(self, q: dict, p, row: dict | None) -> tuple:
        """-> (value or None, quality, flags, ts)"""
        if row is None:
            return None, Q.BAD_CONFIG_ERROR, ["NOT_FOUND"], None
        col = p.address.get("column") or q.get("value_column")
        ok, raw = column(row, col)
        if not ok:
            return None, Q.BAD_CONFIG_ERROR, ["NO_COLUMN"], None
        ts = None
        if q.get("time_column"):
            try:
                ts = parse_time(column(row, q["time_column"])[1], tz=self._tz())
            except RecordError:
                ts = None
        q_code = Q.GOOD
        if q.get("quality_column"):
            found, qv = column(row, q["quality_column"])
            q_code = quality_of(qv) if found and qv is not None else Q.GOOD
        if raw is None:
            return None, Q.BAD, ["NULL"], ts
        if Q.is_bad(q_code):
            return None, q_code, [], ts
        try:
            return coerce(raw, p.data_type), q_code, [], ts
        except TypeError:
            return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"], ts

    def _publish_current(self, q: dict, points: list, rows: list[dict]) -> None:
        for p in points:
            key = p.address.get("key")
            row = select(rows, q["key_column"], key) if key and q.get("key_column") else (rows[0] if rows else None)
            v, code, flags, ts = self._value_of(q, p, row)
            self.stats["values"] += 1
            self.sink.value(p.tag_id, v, code, ts=ts, flags=flags)

    def _publish_history(self, q: dict, points: list, rows: list[dict]) -> None:
        tz = self._tz()
        stamped = []
        for r in rows:
            try:
                ts = parse_time(column(r, q["time_column"])[1], tz=tz)
            except RecordError:
                ts = None
            if ts:
                stamped.append((ts, r))
        stamped.sort(key=lambda x: x[0])
        for ts, r in stamped:
            for p in points:
                key = p.address.get("key")
                if key and q.get("key_column"):
                    ok, rk = column(r, q["key_column"])
                    if not ok or str(rk).strip() != str(key):
                        continue
                v, code, flags, _ = self._value_of(q, p, r)
                self.stats["values"] += 1
                self.sink.value(p.tag_id, v, code, ts=ts, flags=flags, record=True)
        if stamped:
            self.marks[q["id"]] = stamped[-1][0]
            self._save_marks()

    # ---------------------------------------------------------------- history marks in the data volume
    def _marks_file(self):
        return self.state_file(f"sql-marks-{self.config.get('source_id', 'source')}.json")

    def _load_marks(self) -> None:
        try:
            self.marks = json.loads(self._marks_file().read_text())
        except (OSError, ValueError):
            self.marks = {}

    def _save_marks(self) -> None:
        try:
            f = self._marks_file()
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.marks))
            tmp.replace(f)
        except OSError:
            pass

    # ---------------------------------------------------------------- admin operations
    async def _with_engine(self, config: dict, fn):
        if self.engine is not None and config.get("connection") == self.config.get("connection"):
            return await fn(self.engine)
        eng = await self._connect(config)
        try:
            return await fn(eng)
        finally:
            await asyncio.to_thread(eng.close)

    async def _catalog(self, eng: engines.Engine, sql: str, max_rows: int = 2000) -> list[tuple]:
        try:
            return (await self._call(eng, eng.run, sql, {}, max_rows, "CATALOG"))[1]
        except Exception as exc:                                 # noqa: BLE001
            if not await self._alive(eng):
                raise engines.classify(exc) from None
            raise ConnectorError("PROTOCOL_ERROR", f"catalog query failed: {str(exc)[:300]}") from None

    async def test_connection(self, config: dict) -> dict:
        t0 = time.monotonic()
        entry: dict = {"id": DEVICE}
        conn = config["connection"]

        async def fn(eng):
            try:
                version = await self._call(eng, eng.server_version)
            except ConnectorError:
                raise
            except Exception as exc:                             # noqa: BLE001
                if not await self._alive(eng):
                    raise engines.classify(exc) from None
                version = "unknown"
            tables = await self._catalog(eng, eng.tables_sql())
            info = {"engine": engines.LABEL[conn["engine"]], "version": str(version).splitlines()[0][:160],
                    "database": conn["database"], "user": conn["username"], "tables": len(tables),
                    "read_only_transactions": conn["engine"] != "sqlserver"}
            checked = []
            for q in self._acq(config).get("queries", []):
                try:
                    sqlcheck.check(q["sql"], conn["engine"])
                    since = datetime.now(timezone.utc) - timedelta(seconds=60) if q.get("shape") == "history" else None
                    rows = await self._execute(eng, q, since, 5, zone(conn.get("time_zone")))
                    checked.append(f"{q['id']}: {len(rows)} row(s)")
                except sqlcheck.SqlRejected as exc:
                    checked.append(f"{q['id']}: refused ({exc.reason})")
                except ConnectorError:
                    raise
                except Exception as exc:                         # noqa: BLE001
                    checked.append(f"{q['id']}: error ({str(exc)[:120]})")
            if checked:
                info["queries"] = checked
            return info
        try:
            entry.update(ok=True, info=await self._with_engine(config, fn))
            if any("error" in x or "refused" in x for x in entry["info"].get("queries", [])):
                entry.update(ok=False, error={"code": "CFG_INVALID", "message": "; ".join(
                    x for x in entry["info"]["queries"] if "error" in x or "refused" in x)[:500]})
        except ConnectorError as exc:
            entry.update(ok=False, error=exc.as_dict())
        entry["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return {"devices": [entry]}

    async def browse(self, args: dict) -> dict:
        """path '' -> schemas; 'schema' -> tables and views; 'schema/table' -> columns with a sample row and a
        suggested query."""
        cfg = args.get("config") or self.config
        if not cfg:
            raise ConnectorError("CFG_INVALID", "no configuration to browse")
        path = str(args.get("path") or "")
        max_items = min(int(args.get("max_items", 2000)), 5000)

        async def fn(eng):
            tables = await self._catalog(eng, eng.tables_sql())
            if not path:
                schemas: dict[str, int] = {}
                for s, _, _ in tables:
                    schemas[s] = schemas.get(s, 0) + 1
                return {"items": [{"path": s, "name": s, "kind": "folder", "has_children": True,
                                   "info": {"tables": n}} for s, n in schemas.items()][:max_items]}
            schema, _, tbl = path.partition("/")
            if not tbl:
                return {"items": [{"path": f"{s}/{t}", "name": t, "kind": "object", "has_children": True,
                                   "info": {"type": "view" if "VIEW" in str(k).upper() else "table"}}
                                  for s, t, k in tables if s == schema][:max_items]}
            if not any(s == schema and t == tbl for s, t, _ in tables):
                raise ConnectorError("ADDR_INVALID", f"no table {schema}.{tbl}")
            cols = await self._catalog(eng, eng.columns_sql(schema, tbl), 1000)
            time_col = next((c for c, t in cols if any(w in str(t).lower() for w in ("time", "date"))), None)
            sample_sql = eng.first_rows(schema, tbl, 1, time_col)
            try:
                sample_rows = await self._catalog(eng, sample_sql, 1)
            except ConnectorError:
                sample_rows = []
            sample = dict(zip([c for c, _ in cols], sample_rows[0])) if sample_rows else {}
            qid = "".join(ch if ch.isalnum() else "-" for ch in tbl.lower()).strip("-")[:50] or "query"
            query = {"id": qid, "sql": sample_sql, "shape": "wide", **({"time_column": time_col} if time_col else {})}
            items = []
            for c, t in cols[:max_items]:
                tl = str(t).lower()
                dt = ("float" if any(w in tl for w in ("float", "double", "real", "numeric", "decimal", "money", "number"))
                      else "int" if "int" in tl else "bool" if tl in ("bit", "boolean", "bool") else "string")
                v = sample.get(c)
                items.append({"path": f"{path}/{c}", "name": c, "kind": "variable", "has_children": False,
                              "address": {"query": qid, "column": c}, "data_type": dt, "query": query,
                              "info": {"type": str(t), "sample": "" if v is None else str(v)[:60],
                                       **({"time_column": True} if c == time_col else {})}})
            return {"items": items}
        return await self._with_engine(cfg, fn)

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
        if self.engine is None:
            raise ConnectorError("CONN_CLOSED", "not connected to the database")
        out, cache = [], {}
        for tag, p in wanted:
            q = self.queries.get(p.address.get("query"))
            if q is None:
                out.append({**({"t": tag} if tag else {"address": p.address}), "v": None, "q": Q.BAD_CONFIG_ERROR, "ts": now_iso()})
                continue
            if q["id"] not in cache:
                since = datetime.now(timezone.utc) - timedelta(seconds=q.get("history_backfill_s", 3600)) if q.get("shape") == "history" else None
                try:
                    cache[q["id"]] = await self._execute(self.engine, q, since)
                except Exception:                                # noqa: BLE001
                    cache[q["id"]] = None
            rows = cache[q["id"]]
            if rows is None:
                out.append({**({"t": tag} if tag else {"address": p.address}), "v": None, "q": Q.BAD_CONFIG_ERROR, "ts": now_iso()})
                continue
            key = p.address.get("key")
            row = (select(rows, q["key_column"], key) if key and q.get("key_column") else
                   (rows[-1] if q.get("shape") == "history" and rows else rows[0] if rows else None))
            v, code, _, ts = self._value_of(q, p, row)
            out.append({**({"t": tag} if tag else {"address": p.address}), "v": v, "q": code, "ts": ts or now_iso()})
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, "state": self.state, "engine": self.config.get("connection", {}).get("engine"),
                "failing_queries": dict(self.failed), "history_marks": dict(self.marks)}
