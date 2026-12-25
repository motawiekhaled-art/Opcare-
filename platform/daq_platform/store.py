"""Storage for the central platform: PostgreSQL (+TimescaleDB) in production, SQLite for dev/tests/demo.

Both use the same tables (sql/postgres.sql, sql/sqlite.sql) and the same statements below. Statements
are written with '?' placeholders and '{J}' for JSON values; they are adapted per dialect.
All database work runs on ONE worker thread (SQLite needs it; it also keeps PostgreSQL writes ordered).
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time as dtime, timezone
from zoneinfo import ZoneInfo
from typing import Any

SQL_DIR = pathlib.Path(__file__).with_name("sql")
SCHEMA_VERSION = 17


def iso_to_ms(ts: str) -> int:
    return int(datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() * 1000)


def ms_to_iso(ms: int) -> str:
    return datetime.fromtimestamp(ms // 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{ms % 1000:03d}Z"


def now_ms() -> int:
    return int(time.time() * 1000)


class Store:
    clock = staticmethod(now_ms)                # work orders are stamped by it (a rehearsal replays a month with its own clock)

    def __init__(self, url: str, tz: str | None = None):
        """url: 'sqlite:///path/to.db', 'sqlite://:memory:' or a PostgreSQL DSN 'postgresql://user@host/db'.
        tz: the time zone daily history is kept in (default OPCARE_TIMEZONE, else UTC)."""
        self.url = url
        self.audit_listeners: list = []                  # called after each audit record (the platform's self-watch, 7.3+)
        self._init_history(tz)
        self.dialect = "postgres" if url.startswith(("postgres://", "postgresql://")) else "sqlite"
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="db")
        self._conn = None
        self._pool.submit(self._open).result()

    def _init_history(self, tz: str | None = None) -> None:
        self.tz_name = tz or os.environ.get("OPCARE_TIMEZONE") or "UTC"
        self.tz = ZoneInfo(self.tz_name)
        self._last_ts: dict[str, int] | None = None       # newest stored timestamp per tag (duplicate detection)
        self._roll: dict[tuple[str, str, int], list] = {}  # (table, tag, bucket) -> [n, sum, min, max, first_ts, first_v, last_ts, last_v]
        self._roll_flushed = time.monotonic()
        self._day_of_hour: dict[int, int] = {}

    # ------------------------------------------------------------ plumbing
    def _open(self) -> None:
        if self.dialect == "postgres":
            import psycopg  # psycopg 3 (LGPL-3.0), production only
            self._conn = psycopg.connect(self.url)
            with self._conn.cursor() as cur:
                cur.execute((SQL_DIR / "postgres.sql").read_text())
            self._conn.commit()
        else:
            path = self.url.removeprefix("sqlite://").removeprefix("/") if ":memory:" in self.url \
                else self.url.removeprefix("sqlite:///")
            self._conn = sqlite3.connect(path or ":memory:", check_same_thread=False)
            self._conn.executescript((SQL_DIR / "sqlite.sql").read_text())
            if "name_ar" not in {r[1] for r in self._q("PRAGMA table_info(assets)")}:      # made before schema 9
                self._x("ALTER TABLE assets ADD COLUMN name_ar TEXT")
        rows = self._q("SELECT version FROM schema_version")
        if not rows:
            self._x("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
        elif rows[0][0] < SCHEMA_VERSION:
            self._x("UPDATE schema_version SET version = ?", (SCHEMA_VERSION,))

    def _sql(self, sql: str) -> str:
        if self.dialect == "postgres":
            return sql.replace("{J}", "%s::jsonb").replace("?", "%s")
        return sql.replace("{J}", "?")

    def _x(self, sql: str, params: tuple = (), many: list | None = None, commit: bool = True) -> int:
        cur = self._conn.cursor()
        try:
            if many is not None:
                cur.executemany(self._sql(sql), many)
            else:
                cur.execute(self._sql(sql), params)
        except Exception:
            if commit:                       # a failed statement must not leave the connection in a failed transaction
                self._conn.rollback()
            raise
        n = cur.rowcount
        if commit:
            self._conn.commit()
        return n

    def _q(self, sql: str, params: tuple = ()) -> list[tuple]:
        cur = self._conn.cursor()
        try:
            cur.execute(self._sql(sql), params)
            rows = cur.fetchall()
        except Exception:
            if self.dialect == "postgres" and self._conn.info.transaction_status == 3:   # INERROR
                self._conn.rollback()
            raise
        if self.dialect == "postgres" and self._conn.info.transaction_status == 2:  # INTRANS: end the read
            self._conn.commit()
        return rows

    async def run(self, fn, *args):
        """Run a store method on the database thread from async code."""
        return await asyncio.get_running_loop().run_in_executor(self._pool, fn, *args)

    def close(self) -> None:
        def _close():
            try:
                self.flush_rollups()
            except Exception:                                    # never lose the connection close over it
                pass
            self._conn.close()
        self._pool.submit(_close).result()
        self._pool.shutdown()

    @staticmethod
    def _json(v: Any) -> Any:
        return v if isinstance(v, (dict, list)) or v is None else json.loads(v)

    # ------------------------------------------------------------ configuration
    def save_source(self, cfg: dict, user: str) -> None:
        self._x("INSERT INTO sites (site_id, name) VALUES (?, ?) ON CONFLICT (site_id) DO NOTHING",
                (cfg["site"], cfg["site"]), commit=False)
        self._x("""INSERT INTO sources (source_id, site_id, type, name, enabled, revision, config, updated_ms, updated_by)
                   VALUES (?, ?, ?, ?, ?, ?, {J}, ?, ?)
                   ON CONFLICT (source_id) DO UPDATE SET site_id = excluded.site_id, type = excluded.type,
                     name = excluded.name, enabled = excluded.enabled, revision = excluded.revision,
                     config = excluded.config, updated_ms = excluded.updated_ms, updated_by = excluded.updated_by""",
                (cfg["source_id"], cfg["site"], cfg["type"], cfg["name"], bool(cfg["enabled"]), cfg["revision"],
                 json.dumps(cfg), now_ms(), user), commit=False)
        self._x("DELETE FROM tags WHERE source_id = ?", (cfg["source_id"],), commit=False)
        self._x("""INSERT INTO tags (tag_id, source_id, site_id, data_type, unit, name) VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT (tag_id) DO UPDATE SET source_id = excluded.source_id, site_id = excluded.site_id,
                     data_type = excluded.data_type, unit = excluded.unit, name = excluded.name""",
                many=[(p["tag_id"], cfg["source_id"], cfg["site"], p["data_type"], p.get("unit"), p.get("name"))
                      for p in cfg["points"] if p.get("enabled", True)], commit=False)
        self._conn.commit()

    def delete_source(self, source_id: str) -> int:
        n = self._x("DELETE FROM sources WHERE source_id = ?", (source_id,), commit=False)
        self._x("DELETE FROM tags WHERE source_id = ?", (source_id,), commit=False)
        self._x("DELETE FROM source_status WHERE source_id = ?", (source_id,), commit=False)
        self._conn.commit()
        return n

    def get_source(self, source_id: str) -> dict | None:
        rows = self._q("SELECT config FROM sources WHERE source_id = ?", (source_id,))
        return self._json(rows[0][0]) if rows else None

    def list_sources(self) -> list[dict]:
        rows = self._q("""SELECT s.source_id, s.site_id, s.type, s.name, s.enabled, s.revision, s.updated_ms,
                                 s.updated_by, st.state, st.body
                          FROM sources s LEFT JOIN source_status st ON st.source_id = s.source_id
                          ORDER BY s.site_id, s.source_id""")
        out = []
        for sid, site, typ, name, enabled, rev, upd, by, state, body in rows:
            status = self._json(body) if body else None
            out.append({"source_id": sid, "site": site, "type": typ, "name": name, "enabled": bool(enabled),
                        "revision": rev, "updated": ms_to_iso(upd), "updated_by": by,
                        "state": state or "unknown", "status": status})
        return out

    # ------------------------------------------------------------ live data
    def save_status(self, status: dict) -> None:
        ts = iso_to_ms(status["ts"]) if status.get("ts") else now_ms()
        self._x("""INSERT INTO source_status (source_id, state, ts_ms, body) VALUES (?, ?, ?, {J})
                   ON CONFLICT (source_id) DO UPDATE SET state = excluded.state, ts_ms = excluded.ts_ms,
                     body = excluded.body""", (status["src"], status["state"], ts, json.dumps(status)))

    def write_values(self, values: list[dict]) -> None:
        rows, latest = [], []
        if self._last_ts is None:
            self._last_ts = dict(self._q("SELECT tag_id, ts_ms FROM latest"))
        for v in values:
            ts, rx, val = iso_to_ms(v["ts"]), iso_to_ms(v["rx"]), v["v"]
            num = float(val) if isinstance(val, (int, float)) else None   # bool is an int: 1.0 / 0.0
            text = val if isinstance(val, str) else None
            rows.append((v["t"], ts, num, text, v["q"]))
            latest.append((v["t"], json.dumps(val), v["q"], ts, rx, json.dumps(v["f"]) if v.get("f") else None))
        fresh = self._fresh(rows)
        self._x("""INSERT INTO readings (tag_id, ts_ms, v_num, v_text, q) VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT (tag_id, ts_ms) DO NOTHING""", many=rows, commit=False)
        for tag, ts, num, _, q in fresh:
            if num is not None and q >= 192 and num == num and abs(num) != float("inf"):
                self._accumulate(tag, ts, num)
        self._x("""INSERT INTO latest (tag_id, v, q, ts_ms, rx_ms, flags) VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT (tag_id) DO UPDATE SET v = excluded.v, q = excluded.q, ts_ms = excluded.ts_ms,
                     rx_ms = excluded.rx_ms, flags = excluded.flags
                   WHERE excluded.ts_ms >= latest.ts_ms""", many=latest, commit=False)
        self._conn.commit()
        if time.monotonic() - self._roll_flushed > 5 or len(self._roll) > 50000:
            self.flush_rollups()

    # ------------------------------------------------------------ history rollups (roadmap 1.3)
    def _fresh(self, rows: list[tuple]) -> list[tuple]:
        """The rows not stored yet: newer than the tag's newest value, or older ones the table does not have (store-
        and-forward replays). A value repeated with the same timestamp (an integrity snapshot) is not counted twice."""
        fresh, older, seen = [], [], set()
        for r in rows:
            tag, ts = r[0], r[1]
            last = self._last_ts.get(tag)
            if last is None or ts > last:
                self._last_ts[tag] = ts
                fresh.append(r)
                seen.add((tag, ts))
            elif ts < last and (tag, ts) not in seen:
                older.append(r)
                seen.add((tag, ts))
        for i in range(0, len(older), 400):
            part = older[i:i + 400]
            tags = sorted({r[0] for r in part})
            stamps = sorted({r[1] for r in part})
            have = set(self._q(f"SELECT tag_id, ts_ms FROM readings WHERE tag_id IN ({', '.join('?' * len(tags))}) "
                               f"AND ts_ms IN ({', '.join('?' * len(stamps))})", tuple(tags) + tuple(stamps)))
            fresh.extend(r for r in part if (r[0], r[1]) not in have)
        return fresh

    def day_bucket(self, hour_ms: int) -> int:
        """Local midnight (epoch ms) of the day an hour belongs to, in the history time zone."""
        d = self._day_of_hour.get(hour_ms)
        if d is None:
            local = datetime.fromtimestamp(hour_ms / 1000, self.tz)
            d = int(datetime.combine(local.date(), dtime(0), tzinfo=self.tz).timestamp() * 1000)
            if len(self._day_of_hour) > 100000:
                self._day_of_hour.clear()
            self._day_of_hour[hour_ms] = d
        return d

    def _accumulate(self, tag: str, ts: int, v: float) -> None:
        hour = ts - ts % 3600000
        for key in (("rollup_1h", tag, hour), ("rollup_1d", tag, self.day_bucket(hour))):
            a = self._roll.get(key)
            if a is None:
                self._roll[key] = [1, v, v, v, ts, v, ts, v]
                continue
            a[0] += 1
            a[1] += v
            if v < a[2]:
                a[2] = v
            if v > a[3]:
                a[3] = v
            if ts < a[4]:
                a[4], a[5] = ts, v
            if ts >= a[6]:
                a[6], a[7] = ts, v

    def flush_rollups(self) -> int:
        """Merge the accumulated hours and days into rollup_1h / rollup_1d (one statement per table)."""
        self._roll_flushed = time.monotonic()
        if not self._roll:
            return 0
        pending, self._roll = self._roll, {}
        try:
            for table in ("rollup_1h", "rollup_1d"):
                rows = [(tag, b, *a) for (t, tag, b), a in pending.items() if t == table]
                if rows:
                    self._x(f"""INSERT INTO {table} (tag_id, bucket_ms, n, sum, min, max, first_ts, first_v, last_ts, last_v)
                               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                               ON CONFLICT (tag_id, bucket_ms) DO UPDATE SET n = {table}.n + excluded.n, sum = {table}.sum + excluded.sum,
                                 min = CASE WHEN excluded.min < {table}.min THEN excluded.min ELSE {table}.min END,
                                 max = CASE WHEN excluded.max > {table}.max THEN excluded.max ELSE {table}.max END,
                                 first_v = CASE WHEN excluded.first_ts < {table}.first_ts THEN excluded.first_v ELSE {table}.first_v END,
                                 first_ts = CASE WHEN excluded.first_ts < {table}.first_ts THEN excluded.first_ts ELSE {table}.first_ts END,
                                 last_v = CASE WHEN excluded.last_ts >= {table}.last_ts THEN excluded.last_v ELSE {table}.last_v END,
                                 last_ts = CASE WHEN excluded.last_ts >= {table}.last_ts THEN excluded.last_ts ELSE {table}.last_ts END""",
                            many=rows, commit=False)
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            for k, a in pending.items():                       # keep them for the next flush
                self._roll.setdefault(k, a)
            raise
        return len(pending)

    def rollups(self, table: str, tag_ids: list[str], from_ms: int, to_ms: int) -> list[tuple]:
        """(tag_id, bucket_ms, n, sum, min, max, first_ts, first_v, last_ts, last_v) with from <= bucket < to."""
        if table not in ("rollup_1h", "rollup_1d"):              # the table name goes into the SQL text
            raise ValueError(table)
        out: list[tuple] = []
        for i in range(0, len(tag_ids), 500):
            part = tag_ids[i:i + 500]
            out.extend(self._q(f"""SELECT tag_id, bucket_ms, n, sum, min, max, first_ts, first_v, last_ts, last_v FROM {table}
                                   WHERE tag_id IN ({', '.join('?' * len(part))}) AND bucket_ms >= ? AND bucket_ms < ?
                                   ORDER BY tag_id, bucket_ms""", tuple(part) + (from_ms, to_ms)))
        return out

    def raw_buckets(self, tag_ids: list[str], from_ms: int, to_ms: int, interval_ms: int) -> list[tuple]:
        """Good numeric values grouped in intervals aligned to the epoch: (tag_id, bucket_ms, n, sum, min, max,
        first_ts, last_ts)."""
        out: list[tuple] = []
        for i in range(0, len(tag_ids), 200):
            part = tag_ids[i:i + 200]
            out.extend(self._q(f"""SELECT tag_id, (ts_ms / ?) * ? AS b, COUNT(*), SUM(v_num), MIN(v_num), MAX(v_num), MIN(ts_ms), MAX(ts_ms)
                                   FROM readings WHERE tag_id IN ({', '.join('?' * len(part))}) AND ts_ms >= ? AND ts_ms < ?
                                     AND q >= 192 AND v_num IS NOT NULL
                                   GROUP BY tag_id, b ORDER BY tag_id, b""", (interval_ms, interval_ms) + tuple(part) + (from_ms, to_ms)))
        return out

    def values_at(self, tag_id: str, stamps: list[int]) -> dict[int, float]:
        out: dict[int, float] = {}
        for i in range(0, len(stamps), 500):
            part = stamps[i:i + 500]
            out.update(self._q(f"SELECT ts_ms, v_num FROM readings WHERE tag_id = ? AND ts_ms IN ({', '.join('?' * len(part))})",
                               (tag_id,) + tuple(part)))
        return out

    def raw_series(self, tag_ids: list[str], from_ms: int, to_ms: int, limit: int) -> list[tuple]:
        """Raw (tag_id, ts_ms, v_num, v_text, q), oldest first, at most `limit` per call."""
        out: list[tuple] = []
        for i in range(0, len(tag_ids), 200):
            part = tag_ids[i:i + 200]
            out.extend(self._q(f"""SELECT tag_id, ts_ms, v_num, v_text, q FROM readings WHERE tag_id IN ({', '.join('?' * len(part))})
                                   AND ts_ms >= ? AND ts_ms < ? ORDER BY tag_id, ts_ms LIMIT ?""", tuple(part) + (from_ms, to_ms, limit)))
        return out

    def tag_info(self, tag_ids: list[str]) -> dict[str, dict]:
        out = {}
        for i in range(0, len(tag_ids), 500):
            part = tag_ids[i:i + 500]
            for t, src, site, dt, unit, name in self._q(f"SELECT tag_id, source_id, site_id, data_type, unit, name FROM tags WHERE tag_id IN ({', '.join('?' * len(part))})", tuple(part)):
                out[t] = {"tag_id": t, "source_id": src, "site": site, "data_type": dt, "unit": unit, "name": name}
        return out

    def latest_of(self, tag_ids: list[str]) -> dict[str, tuple]:
        """{tag_id: (v, q, ts_ms)} from the latest table."""
        out = {}
        for i in range(0, len(tag_ids), 500):
            part = tag_ids[i:i + 500]
            for t, v, q, ts in self._q(f"SELECT tag_id, v, q, ts_ms FROM latest WHERE tag_id IN ({', '.join('?' * len(part))})", tuple(part)):
                out[t] = (json.loads(v) if v is not None else None, q, ts)
        return out

    def retention(self, raw_days: int, hourly_days: int, daily_days: int, timescale_raw: bool) -> dict:
        """Delete history older than the retention settings (0 = keep). Raw readings on TimescaleDB are dropped by its
        retention policy instead (whole chunks)."""
        now = now_ms()
        done = {}
        # a rollup goes when all of its hour / local day is older than the limit
        def day_cutoff(limit_ms: int) -> int:                  # the local midnight at or before the limit (days of 23 or 25 h too)
            try:
                local = datetime.fromtimestamp(limit_ms / 1000, self.tz)
            except (ValueError, OverflowError, OSError):      # before year 1: nothing that old to round to
                return limit_ms
            return int(datetime.combine(local.date(), dtime(0), tzinfo=self.tz).timestamp() * 1000)
        for table, col, days, cutoff in (("readings", "ts_ms", 0 if timescale_raw else raw_days, lambda t: t),
                                         ("rollup_1h", "bucket_ms", hourly_days, lambda t: t - 3600000),
                                         ("rollup_1d", "bucket_ms", daily_days, day_cutoff)):
            if days and days > 0:
                done[table] = self._x(f"DELETE FROM {table} WHERE {col} < ?", (cutoff(now - days * 86400000),))
        return done

    def timescale(self) -> bool:
        if self.dialect != "postgres":
            return False
        return bool(self._q("SELECT 1 FROM pg_extension WHERE extname = 'timescaledb'"))

    def set_timescale_retention(self, raw_days: int) -> None:
        self._q("SELECT remove_retention_policy('readings', if_exists => true)")
        if raw_days > 0:
            self._q("SELECT add_retention_policy('readings', ?::BIGINT * 86400000)", (raw_days,))
        self._conn.commit()

    # ------------------------------------------------------------ settings and calculated tags (roadmap 1.3)
    def get_setting(self, key: str):
        rows = self._q("SELECT value FROM settings WHERE key = ?", (key,))
        return self._json(rows[0][0]) if rows else None

    def set_setting(self, key: str, value, user: str) -> None:
        self._x("""INSERT INTO settings (key, value, updated_ms, updated_by) VALUES (?, {J}, ?, ?)
                   ON CONFLICT (key) DO UPDATE SET value = excluded.value, updated_ms = excluded.updated_ms, updated_by = excluded.updated_by""",
                (key, json.dumps(value), now_ms(), user))

    def list_calcs(self) -> list[dict]:
        return [{**(self._json(doc) or {}), "updated": ms_to_iso(ums), "updated_by": uby}
                for doc, ums, uby in self._q("SELECT doc, updated_ms, updated_by FROM calcs ORDER BY tag_id")]

    def save_calc(self, doc: dict, user: str) -> None:
        try:
            self._x("""INSERT INTO calcs (tag_id, doc, updated_ms, updated_by) VALUES (?, {J}, ?, ?)
                       ON CONFLICT (tag_id) DO UPDATE SET doc = excluded.doc, updated_ms = excluded.updated_ms, updated_by = excluded.updated_by""",
                    (doc["tag_id"], json.dumps(doc), now_ms(), user), commit=False)
            self._x("INSERT INTO sites (site_id, name) VALUES (?, ?) ON CONFLICT (site_id) DO NOTHING", (doc["site"], doc["site"]), commit=False)
            self._x("""INSERT INTO tags (tag_id, source_id, site_id, data_type, unit, name) VALUES (?, 'calc', ?, ?, ?, ?)
                       ON CONFLICT (tag_id) DO UPDATE SET source_id = excluded.source_id, site_id = excluded.site_id,
                         data_type = excluded.data_type, unit = excluded.unit, name = excluded.name""",
                    (doc["tag_id"], doc["site"], doc["data_type"], doc.get("unit"), doc.get("name")), commit=False)
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def delete_calc(self, tag_id: str) -> None:
        try:
            self._x("DELETE FROM calcs WHERE tag_id = ?", (tag_id,), commit=False)
            self._x("DELETE FROM tags WHERE tag_id = ? AND source_id = 'calc'", (tag_id,), commit=False)
            self._x("DELETE FROM latest WHERE tag_id = ?", (tag_id,), commit=False)
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise
        if self._last_ts is not None:
            self._last_ts.pop(tag_id, None)

    def tag_owner(self, tag_id: str) -> str | None:
        rows = self._q("SELECT source_id FROM tags WHERE tag_id = ?", (tag_id,))
        return rows[0][0] if rows else None

    def asset_of_tag(self, tag_id: str) -> str | None:
        rows = self._q("SELECT asset_id FROM asset_tags WHERE tag_id = ?", (tag_id,))
        return rows[0][0] if rows else None

    def check_seq(self, src: str, boot: str, seq: int) -> int:
        """Record (boot, seq) for a source; return the number of batches missing before this one."""
        rows = self._q("SELECT boot, seq FROM ingest_seq WHERE src = ?", (src,))
        missing = 0
        if rows and rows[0][0] == boot and seq > rows[0][1] + 1:
            missing = seq - rows[0][1] - 1
        elif not rows and seq > 1:
            missing = 0          # first batch seen after a platform restart: nothing to compare with
        self._x("""INSERT INTO ingest_seq (src, boot, seq, gaps) VALUES (?, ?, ?, ?)
                   ON CONFLICT (src) DO UPDATE SET boot = excluded.boot, seq = excluded.seq,
                     gaps = ingest_seq.gaps + excluded.gaps""", (src, boot, seq, missing))
        return missing

    def save_event(self, ev: dict) -> None:
        self._x("""INSERT INTO events (event_id, src, type, severity, ts_ms, message, body)
                   VALUES (?, ?, ?, ?, ?, ?, {J}) ON CONFLICT (event_id) DO NOTHING""",
                (ev["id"], ev["src"], ev["type"], ev["severity"], iso_to_ms(ev["ts"]), ev["message"], json.dumps(ev)))

    # ------------------------------------------------------------ queries
    def list_tags(self, source_id: str | None = None, search: str | None = None, limit: int = 5000, site: str | None = None) -> list[dict]:
        sql = """SELECT t.tag_id, t.source_id, t.site_id, t.data_type, t.unit, l.v, l.q, l.ts_ms, l.rx_ms, l.flags
                 FROM tags t LEFT JOIN latest l ON l.tag_id = t.tag_id WHERE 1 = 1"""
        params: list = []
        if source_id:
            sql += " AND t.source_id = ?"
            params.append(source_id)
        if search:
            sql += " AND t.tag_id LIKE ?"
            params.append(f"%{search}%")
        if site:                                         # a tenant's site (7.1)
            sql += " AND t.site_id = ?"
            params.append(site)
        sql += " ORDER BY t.tag_id LIMIT ?"
        params.append(limit)
        out = []
        for tag, src, site, dt, unit, v, q, ts, rx, flags in self._q(sql, tuple(params)):
            out.append({"tag_id": tag, "source_id": src, "site": site, "data_type": dt, "unit": unit,
                        "v": json.loads(v) if v is not None else None, "q": q,
                        "ts": ms_to_iso(ts) if ts else None, "rx": ms_to_iso(rx) if rx else None,
                        "f": json.loads(flags) if flags else None})
        return out

    def history(self, tag_id: str, from_ms: int, to_ms: int, limit: int = 2000) -> list[dict]:
        rows = self._q("""SELECT ts_ms, v_num, v_text, q FROM readings WHERE tag_id = ? AND ts_ms >= ? AND ts_ms <= ?
                          ORDER BY ts_ms DESC LIMIT ?""", (tag_id, from_ms, to_ms, limit))
        return [{"ts": ms_to_iso(ts), "v": text if text is not None else num, "q": q}
                for ts, num, text, q in reversed(rows)]

    def events(self, limit: int = 100, since_ms: int = 0) -> list[dict]:
        rows = self._q("SELECT body FROM events WHERE ts_ms >= ? ORDER BY ts_ms DESC LIMIT ?", (since_ms, limit))
        return [self._json(b) for (b,) in rows]

    def seq_stats(self) -> dict:
        return {src: {"boot": boot, "seq": seq, "missing_batches": gaps}
                for src, boot, seq, gaps in self._q("SELECT src, boot, seq, gaps FROM ingest_seq")}

    audit_failures = 0
    audit_listeners: list = []          # replaced per store in __init__; the default covers stores made without it

    def audit(self, user: str, action: str, target: str, detail: str = "") -> None:
        """One audit record. A failure is counted (the platform raises an alarm, IEC 62443-3-3 SR 2.10) and re-raised."""
        try:
            self._x("INSERT INTO audit_log (ts_ms, username, action, target, detail) VALUES (?, ?, ?, ?, ?)",
                    (now_ms(), user, action, target, detail[:2000]))
        except Exception as exc:
            self.audit_failures += 1
            self.last_audit_error = f"{type(exc).__name__}: {exc}"[:300]
            raise
        for fn in self.audit_listeners:
            try:
                fn(user, action, target, detail)
            except Exception:                                 # noqa: BLE001 - a listener never breaks auditing
                pass

    def purge_audit(self, before_ms: int) -> int:
        """Audit records older than the retention (SR 2.9)."""
        return self._x("DELETE FROM audit_log WHERE ts_ms < ?", (before_ms,))

    def audit_count(self) -> int:
        return self._q("SELECT COUNT(*) FROM audit_log")[0][0]

    def data_path(self) -> str | None:
        """The folder the database lives in, when it is on this computer (SQLite)."""
        if self.dialect == "sqlite" and ":memory:" not in self.url:
            return os.path.dirname(os.path.abspath(self.url.removeprefix("sqlite:///"))) or "."
        return None

    def audit_log(self, limit: int = 200) -> list[dict]:
        rows = self._q("SELECT ts_ms, username, action, target, detail FROM audit_log ORDER BY id DESC LIMIT ?",
                       (limit,))
        return [{"ts": ms_to_iso(t), "user": u, "action": a, "target": tg, "detail": d} for t, u, a, tg, d in rows]

    # ------------------------------------------------------------ users and sessions
    USER_COLS = "username, name, email, role, active, must_change, created_ms, updated_ms, last_login_ms"

    @staticmethod
    def _user(row) -> dict:
        u, n, e, r, a, m, c, up, ll = row
        return {"username": u, "name": n, "email": e, "role": r, "active": bool(a), "must_change_password": bool(m),
                "created": ms_to_iso(c), "updated": ms_to_iso(up), "last_login": ms_to_iso(ll) if ll else None}

    def list_users(self) -> list[dict]:
        return [self._user(r) for r in self._q(f"SELECT {self.USER_COLS} FROM users ORDER BY username")]

    def get_user(self, username: str) -> dict | None:
        rows = self._q(f"SELECT {self.USER_COLS}, password_hash FROM users WHERE username = ?", (username,))
        if not rows:
            return None
        return {**self._user(rows[0][:-1]), "password_hash": rows[0][-1]}

    def create_user(self, username: str, name: str, email: str | None, role: str, password_hash: str,
                    must_change: bool) -> None:
        t = now_ms()
        self._x("""INSERT INTO users (username, name, email, role, password_hash, active, must_change, created_ms, updated_ms)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""", (username, name, email, role, password_hash, True, must_change, t, t))

    def update_user(self, username: str, name: str, email: str | None, role: str, active: bool) -> None:
        self._x("UPDATE users SET name = ?, email = ?, role = ?, active = ?, updated_ms = ? WHERE username = ?",
                (name, email, role, active, now_ms(), username))

    def set_password(self, username: str, password_hash: str, must_change: bool) -> None:
        self._x("UPDATE users SET password_hash = ?, must_change = ?, updated_ms = ? WHERE username = ?",
                (password_hash, must_change, now_ms(), username))

    def delete_user(self, username: str) -> None:
        self._x("DELETE FROM sessions WHERE username = ?", (username,), commit=False)
        self._x("DELETE FROM users WHERE username = ?", (username,), commit=False)
        self._conn.commit()

    def count_admins(self) -> int:
        rows = self._q("SELECT count(*) FROM users WHERE role = ? AND active = ? AND username NOT IN (SELECT username FROM user_access)",
                       ("admin", True))                       # Opcare's admins: a customer's admin does not count (7.1)
        return rows[0][0] if rows else 0

    def count_users(self) -> int:
        rows = self._q("SELECT count(*) FROM users")
        return rows[0][0] if rows else 0

    def touch_login(self, username: str) -> None:
        self._x("UPDATE users SET last_login_ms = ? WHERE username = ?", (now_ms(), username))

    def create_session(self, token_hash: str, username: str, expires_ms: int) -> None:
        t = now_ms()
        self._x("DELETE FROM sessions WHERE expires_ms < ?", (t,), commit=False)
        self._x("INSERT INTO sessions (token_hash, username, created_ms, expires_ms) VALUES (?, ?, ?, ?)",
                (token_hash, username, t, expires_ms), commit=False)
        self._conn.commit()

    def get_session(self, token_hash: str) -> tuple | None:
        """(user dict, expires_ms, created_ms) for a live session of an active user, else None."""
        rows = self._q(f"""SELECT {', '.join('u.' + c.strip() for c in self.USER_COLS.split(','))}, s.expires_ms, s.created_ms
                           FROM sessions s JOIN users u ON u.username = s.username
                           WHERE s.token_hash = ? AND s.expires_ms > ? AND u.active = ?""",
                       (token_hash, now_ms(), True))
        return (self._user(rows[0][:-2]), rows[0][-2], rows[0][-1]) if rows else None

    def extend_session(self, token_hash: str, expires_ms: int) -> None:
        self._x("UPDATE sessions SET expires_ms = ? WHERE token_hash = ?", (expires_ms, token_hash))

    def delete_session(self, token_hash: str) -> None:
        self._x("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))

    def delete_user_sessions(self, username: str, keep: str | None = None) -> None:
        self._x("DELETE FROM sessions WHERE username = ? AND token_hash <> ?", (username, keep or ""))

    # ------------------------------------------------------------ assets (ISA-95 hierarchy)
    ASSET_COLS = "asset_id, parent_id, kind, name, description, attrs, sort, template, updated_ms, updated_by, name_ar"

    def _asset(self, row) -> dict:
        aid, parent, kind, name, desc, attrs, sort, template, ums, uby, name_ar = row
        return {"asset_id": aid, "parent_id": parent, "kind": kind, "name": name, "name_ar": name_ar or None, "description": desc or "",
                "attrs": self._json(attrs) or {}, "sort": sort, "template": template, "updated": ms_to_iso(ums), "updated_by": uby}

    def list_assets(self, roots: list[str] | None = None) -> list[dict]:
        """Every asset with its number of bound tags; with roots, only the trees under them (a tenant's, 7.1)."""
        if roots is None:
            counts = dict(self._q("SELECT asset_id, COUNT(*) FROM asset_tags GROUP BY asset_id"))
            rows = self._q(f"SELECT {self.ASSET_COLS} FROM assets ORDER BY sort, name")
        else:
            if not roots:
                return []
            sub = f"""WITH RECURSIVE sub(id) AS (SELECT asset_id FROM assets WHERE asset_id IN ({', '.join('?' * len(roots))})
                      UNION ALL SELECT a.asset_id FROM assets a JOIN sub ON a.parent_id = sub.id)"""
            counts = dict(self._q(sub + " SELECT b.asset_id, COUNT(*) FROM asset_tags b JOIN sub ON b.asset_id = sub.id GROUP BY b.asset_id", tuple(roots)))
            rows = self._q(sub + f" SELECT {self.ASSET_COLS} FROM assets JOIN sub ON assets.asset_id = sub.id ORDER BY sort, name", tuple(roots))
        out = []
        for row in rows:
            a = self._asset(row)
            a["tags"] = counts.get(a["asset_id"], 0)
            out.append(a)
        return out

    def asset_family(self, asset_id: str) -> dict | None:
        """One asset (with its tag count), the way down to it from its root, and its children: an asset page without
        reading every asset."""
        rows = self._q(f"SELECT {self.ASSET_COLS} FROM assets WHERE asset_id = ?", (asset_id,))
        if not rows:
            return None
        a = self._asset(rows[0])
        path = [self._asset(r) for r in self._q(f"""WITH RECURSIVE up(id, depth) AS (SELECT parent_id, 1 FROM assets WHERE asset_id = ?
                     UNION ALL SELECT a.parent_id, up.depth + 1 FROM assets a JOIN up ON a.asset_id = up.id WHERE up.depth < 50)
                     SELECT {self.ASSET_COLS} FROM assets JOIN up ON assets.asset_id = up.id ORDER BY up.depth DESC""", (asset_id,))]
        children = [self._asset(r) for r in self._q(f"SELECT {self.ASSET_COLS} FROM assets WHERE parent_id = ?", (asset_id,))]
        ids = [asset_id] + [c["asset_id"] for c in children]
        counts: dict = {}
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            counts.update(self._q(f"SELECT asset_id, COUNT(*) FROM asset_tags WHERE asset_id IN ({', '.join('?' * len(part))}) GROUP BY asset_id", tuple(part)))
        a["tags"] = counts.get(asset_id, 0)
        for c in children:
            c["tags"] = counts.get(c["asset_id"], 0)
        return {"asset": a, "path": path, "children": children}

    def get_asset(self, asset_id: str) -> dict | None:
        rows = self._q(f"SELECT {self.ASSET_COLS} FROM assets WHERE asset_id = ?", (asset_id,))
        return self._asset(rows[0]) if rows else None

    def save_assets(self, assets: list[dict], user: str, bindings: dict[str, list[dict]] | None = None,
                    delete_ids: list[str] | None = None) -> None:
        """Insert or update assets, replace the tag bindings of the assets named in `bindings`, and delete `delete_ids`
        (with their bindings), in one transaction."""
        t = now_ms()
        try:
            for aid in delete_ids or []:
                self._x("DELETE FROM asset_tags WHERE asset_id = ?", (aid,), commit=False)
                self._x("DELETE FROM assets WHERE asset_id = ?", (aid,), commit=False)
            if assets:
                self._x("""INSERT INTO assets (asset_id, parent_id, kind, name, description, attrs, sort, template, updated_ms, updated_by, name_ar)
                           VALUES (?, ?, ?, ?, ?, {J}, ?, ?, ?, ?, ?)
                           ON CONFLICT (asset_id) DO UPDATE SET parent_id = excluded.parent_id, kind = excluded.kind,
                             name = excluded.name, name_ar = excluded.name_ar, description = excluded.description, attrs = excluded.attrs,
                             sort = excluded.sort, template = excluded.template, updated_ms = excluded.updated_ms,
                             updated_by = excluded.updated_by""",
                        many=[(a["asset_id"], a.get("parent_id"), a["kind"], a["name"], a.get("description") or "",
                               json.dumps(a.get("attrs") or {}), int(a.get("sort") or 0), a.get("template"), t, user, a.get("name_ar") or None) for a in assets],
                        commit=False)
            for aid, tags in (bindings or {}).items():
                self._x("DELETE FROM asset_tags WHERE asset_id = ?", (aid,), commit=False)
                for b in tags:
                    self._x("DELETE FROM asset_tags WHERE tag_id = ?", (b["tag_id"],), commit=False)
                if tags:
                    self._x("INSERT INTO asset_tags (asset_id, role, tag_id) VALUES (?, ?, ?)",
                            many=[(aid, b["role"], b["tag_id"]) for b in tags], commit=False)
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def asset_tags(self, asset_ids: list[str] | None = None) -> dict[str, list[dict]]:
        """Bindings with each tag's latest value: {asset_id: [{role, tag_id, data_type, unit, source_id, v, q, ts}]}."""
        sql = """SELECT b.asset_id, b.role, b.tag_id, t.data_type, t.unit, t.source_id, l.v, l.q, l.ts_ms
                 FROM asset_tags b LEFT JOIN tags t ON t.tag_id = b.tag_id LEFT JOIN latest l ON l.tag_id = b.tag_id"""
        params: tuple = ()
        if asset_ids is not None:
            if not asset_ids:
                return {}
            sql += f" WHERE b.asset_id IN ({', '.join('?' * len(asset_ids))})"
            params = tuple(asset_ids)
        out: dict[str, list[dict]] = {}
        for aid, role, tag, dt, unit, src, v, q, ts in self._q(sql + " ORDER BY b.asset_id, b.role", params):
            out.setdefault(aid, []).append({"role": role, "tag_id": tag, "data_type": dt, "unit": unit, "source_id": src,
                                            "v": json.loads(v) if v is not None else None, "q": q, "ts": ms_to_iso(ts) if ts else None,
                                            "known": dt is not None})
        return out

    # ------------------------------------------------------------------ asset templates (roadmap 1.2)
    def list_templates(self) -> list[dict]:
        return [{**(self._json(doc) or {}), "updated": ms_to_iso(ums), "updated_by": uby}
                for doc, ums, uby in self._q("SELECT doc, updated_ms, updated_by FROM asset_templates ORDER BY template_id")]

    def save_template(self, doc: dict, user: str) -> None:
        self._x("""INSERT INTO asset_templates (template_id, doc, updated_ms, updated_by) VALUES (?, {J}, ?, ?)
                   ON CONFLICT (template_id) DO UPDATE SET doc = excluded.doc, updated_ms = excluded.updated_ms,
                     updated_by = excluded.updated_by""", (doc["template_id"], json.dumps(doc), now_ms(), user))

    def delete_template(self, template_id: str) -> None:
        self._x("DELETE FROM asset_templates WHERE template_id = ?", (template_id,))

    def template_usage(self) -> dict[str, int]:
        return dict(self._q("SELECT template, COUNT(*) FROM assets WHERE template IS NOT NULL GROUP BY template"))

    def bound_tags(self) -> dict[str, str]:
        """{tag_id: asset_id} for every bound tag."""
        return dict(self._q("SELECT tag_id, asset_id FROM asset_tags"))

    def candidate_tags(self, prefix: str | None, source_id: str | None, limit: int = 5000) -> list[dict]:
        """Configured tags (with their point names) under a tag-id prefix and / or in one source, for auto-binding."""
        sql, params = "SELECT tag_id, source_id, data_type, unit, name FROM tags WHERE 1 = 1", []
        if prefix:
            sql += " AND tag_id LIKE ?"
            params.append(prefix + "%")
        if source_id:
            sql += " AND source_id = ?"
            params.append(source_id)
        sql += " ORDER BY tag_id LIMIT ?"
        params.append(limit)
        return [{"tag_id": t, "source_id": s, "data_type": d, "unit": u, "name": n} for t, s, d, u, n in self._q(sql, tuple(params))]

    # ------------------------------------------------------------ alarms (roadmap 2.1)
    def list_alarm_rules(self) -> list[dict]:
        return [{**(self._json(doc) or {}), "updated": ms_to_iso(ums), "updated_by": uby}
                for doc, ums, uby in self._q("SELECT doc, updated_ms, updated_by FROM alarm_rules ORDER BY rule_id")]

    def save_alarm_rule(self, doc: dict, user: str) -> None:
        self._x("""INSERT INTO alarm_rules (rule_id, doc, updated_ms, updated_by) VALUES (?, {J}, ?, ?)
                   ON CONFLICT (rule_id) DO UPDATE SET doc = excluded.doc, updated_ms = excluded.updated_ms, updated_by = excluded.updated_by""",
                (doc["rule_id"], json.dumps(doc), now_ms(), user))

    def delete_alarm_rule(self, rule_id: str) -> None:
        try:
            self._x("DELETE FROM alarm_rules WHERE rule_id = ?", (rule_id,), commit=False)
            self._x("DELETE FROM alarm_state WHERE alarm_id LIKE ?", (rule_id + "|%",), commit=False)
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def load_alarm_states(self) -> list[dict]:
        return [self._json(doc) for (doc,) in self._q("SELECT doc FROM alarm_state")]

    def save_alarm_changes(self, states: list[dict], gone: list[str], events: list[tuple]) -> None:
        """One transaction: changed alarm states (upsert), alarms back to normal (deleted), journal entries."""
        t = now_ms()
        try:
            if states:
                self._x("""INSERT INTO alarm_state (alarm_id, doc, updated_ms) VALUES (?, {J}, ?)
                           ON CONFLICT (alarm_id) DO UPDATE SET doc = excluded.doc, updated_ms = excluded.updated_ms""",
                        many=[(s["alarm_id"], json.dumps(s), t) for s in states], commit=False)
            for a in gone:
                self._x("DELETE FROM alarm_state WHERE alarm_id = ?", (a,), commit=False)
            if events:
                self._x("""INSERT INTO alarm_events (ts_ms, alarm_id, rule_id, tag_id, asset_id, priority, event, username, value, message, comment)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", many=events, commit=False)
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def alarm_events(self, from_ms: int, to_ms: int, alarm_id: str | None = None, tag: str | None = None, asset: str | None = None,
                     event: str | None = None, limit: int = 1000) -> list[dict]:
        sql = "SELECT id, ts_ms, alarm_id, rule_id, tag_id, asset_id, priority, event, username, value, message, comment FROM alarm_events WHERE ts_ms >= ? AND ts_ms < ?"
        params: list = [from_ms, to_ms]
        for col, val in (("alarm_id", alarm_id), ("tag_id", tag), ("asset_id", asset), ("event", event)):
            if val:
                sql += f" AND {col} = ?"
                params.append(val)
        sql += " ORDER BY ts_ms DESC, id DESC LIMIT ?"
        params.append(limit)
        return [{"id": i, "ts": ms_to_iso(ts), "alarm_id": a, "rule_id": r, "tag_id": t, "asset_id": s, "priority": p, "event": e,
                 "user": u, "value": json.loads(v) if v else None, "message": m, "comment": c}
                for i, ts, a, r, t, s, p, e, u, v, m, c in self._q(sql, tuple(params))]

    def alarm_activations(self, from_ms: int) -> list[tuple]:
        """(ts_ms, alarm_id, rule_id, priority) of every activation since from_ms (for the alarm-management figures)."""
        return self._q("SELECT ts_ms, alarm_id, rule_id, priority FROM alarm_events WHERE event = 'active' AND ts_ms >= ? ORDER BY ts_ms", (from_ms,))

    # ------------------------------------------------------------ notifications (roadmap 2.2)
    def notify_docs(self, kind: str | None = None) -> list[dict]:
        """People, rotas, policies and channels: [{kind, id, doc, updated, updated_by}]."""
        sql, params = "SELECT kind, id, doc, updated_ms, updated_by FROM notify_docs", ()
        if kind:
            sql, params = sql + " WHERE kind = ?", (kind,)
        return [{"kind": k, "id": i, "doc": self._json(d) or {}, "updated": ms_to_iso(u), "updated_by": b}
                for k, i, d, u, b in self._q(sql + " ORDER BY kind, id", params)]

    def save_notify_doc(self, kind: str, id_: str, doc: dict, user: str) -> None:
        self._x("""INSERT INTO notify_docs (kind, id, doc, updated_ms, updated_by) VALUES (?, ?, {J}, ?, ?)
                   ON CONFLICT (kind, id) DO UPDATE SET doc = excluded.doc, updated_ms = excluded.updated_ms, updated_by = excluded.updated_by""",
                (kind, id_, json.dumps(doc), now_ms(), user))

    def delete_notify_doc(self, kind: str, id_: str) -> int:
        return self._x("DELETE FROM notify_docs WHERE kind = ? AND id = ?", (kind, id_))

    def open_pages(self) -> list[dict]:
        return [self._json(d) for (d,) in self._q("SELECT doc FROM notify_pages WHERE state = 'open' ORDER BY created_ms")]

    def save_pages(self, pages: list[dict]) -> None:
        if pages:
            t = now_ms()
            self._x("""INSERT INTO notify_pages (page_id, alarm_id, policy_id, state, doc, created_ms, updated_ms) VALUES (?, ?, ?, ?, {J}, ?, ?)
                       ON CONFLICT (page_id) DO UPDATE SET state = excluded.state, doc = excluded.doc, updated_ms = excluded.updated_ms""",
                    many=[(p["page_id"], p["alarm_id"], p["policy_id"], p["state"], json.dumps(p), p["created_ms"], t) for p in pages])

    def pages(self, from_ms: int, alarm_id: str | None = None, limit: int = 500) -> list[dict]:
        sql, params = "SELECT doc FROM notify_pages WHERE created_ms >= ?", [from_ms]
        if alarm_id:
            sql += " AND alarm_id = ?"
            params.append(alarm_id)
        return [self._json(d) for (d,) in self._q(sql + " ORDER BY created_ms DESC LIMIT ?", (*params, limit))]

    def log_messages(self, rows: list[dict]) -> list[int]:
        """New outbox entries; returns their ids."""
        ids, t = [], now_ms()
        cur = self._conn.cursor()
        try:
            for r in rows:
                cur.execute(self._sql("""INSERT INTO notify_log (ts_ms, page_id, alarm_id, person_id, channel, address, kind, status, attempts, text, updated_ms)
                                         VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?) RETURNING id"""),
                            (r["ts_ms"], r.get("page_id"), r.get("alarm_id"), r.get("person_id"), r["channel"], r["address"], r["kind"], r["status"], r.get("text"), t))
                row = cur.fetchall()
                ids.append(row[0][0] if row else None)
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise
        return ids

    def update_message(self, id_: int, **fields) -> None:
        cols = [c for c in ("status", "attempts", "latency_ms", "provider_ref", "error", "text") if c in fields]
        if cols:
            self._x(f"UPDATE notify_log SET {', '.join(c + ' = ?' for c in cols)}, updated_ms = ? WHERE id = ?",
                    (*[fields[c] for c in cols], now_ms(), id_))

    def message_by_ref(self, ref: str) -> dict | None:
        rows = self._q("SELECT id, status FROM notify_log WHERE provider_ref = ? ORDER BY id DESC LIMIT 1", (ref,))
        return {"id": rows[0][0], "status": rows[0][1]} if rows else None

    def last_message_to(self, address: str, channel_prefix: str) -> dict | None:
        """Newest message sent to an address (an incoming reply belongs to it)."""
        rows = self._q("SELECT id, page_id, alarm_id, person_id FROM notify_log WHERE address = ? AND channel LIKE ? AND page_id IS NOT NULL ORDER BY id DESC LIMIT 1",
                       (address, channel_prefix + "%"))
        return dict(zip(("id", "page_id", "alarm_id", "person_id"), rows[0])) if rows else None

    def notify_log(self, from_ms: int, to_ms: int, alarm_id: str | None = None, person: str | None = None, status: str | None = None,
                   page_id: str | None = None, limit: int = 1000) -> list[dict]:
        sql = """SELECT id, ts_ms, page_id, alarm_id, person_id, channel, address, kind, status, attempts, latency_ms, provider_ref, error, text, updated_ms
                 FROM notify_log WHERE ts_ms >= ? AND ts_ms < ?"""
        params: list = [from_ms, to_ms]
        for col, val in (("alarm_id", alarm_id), ("person_id", person), ("status", status), ("page_id", page_id)):
            if val:
                sql += f" AND {col} = ?"
                params.append(val)
        keys = ("id", "ts", "page_id", "alarm_id", "person_id", "channel", "address", "kind", "status", "attempts", "latency_ms", "provider_ref", "error", "text", "updated")
        out = []
        for row in self._q(sql + " ORDER BY id DESC LIMIT ?", (*params, limit)):
            d = dict(zip(keys, row))
            d["ts"], d["updated"] = ms_to_iso(d["ts"]), ms_to_iso(d["updated"])
            out.append(d)
        return out

    # ------------------------------------------------------------ screens (roadmap 2.3)
    def list_screens(self) -> list[dict]:
        return [{**(self._json(d) or {}), "updated": ms_to_iso(u), "updated_by": b}
                for d, u, b in self._q("SELECT doc, updated_ms, updated_by FROM screens ORDER BY screen_id")]

    def get_screen(self, screen_id: str) -> dict | None:
        rows = self._q("SELECT doc, updated_ms, updated_by FROM screens WHERE screen_id = ?", (screen_id,))
        return {**(self._json(rows[0][0]) or {}), "updated": ms_to_iso(rows[0][1]), "updated_by": rows[0][2]} if rows else None

    def save_screen(self, doc: dict, user: str, keep: int = 30) -> int:
        """Save a screen and keep it as a new version (the oldest beyond `keep` go). Returns the version number."""
        sid, t = doc["screen_id"], now_ms()
        try:
            rows = self._q("SELECT max(version) FROM screen_versions WHERE screen_id = ?", (sid,))
            version = (rows[0][0] or 0) + 1 if rows else 1
            doc = {**doc, "version": version}
            self._x("""INSERT INTO screens (screen_id, doc, updated_ms, updated_by) VALUES (?, {J}, ?, ?)
                       ON CONFLICT (screen_id) DO UPDATE SET doc = excluded.doc, updated_ms = excluded.updated_ms, updated_by = excluded.updated_by""",
                    (sid, json.dumps(doc), t, user), commit=False)
            self._x("INSERT INTO screen_versions (screen_id, version, doc, saved_ms, saved_by) VALUES (?, ?, {J}, ?, ?)",
                    (sid, version, json.dumps(doc), t, user), commit=False)
            self._x("DELETE FROM screen_versions WHERE screen_id = ? AND version <= ?", (sid, version - keep), commit=False)
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise
        return version

    def delete_screen(self, screen_id: str) -> int:
        n = self._x("DELETE FROM screens WHERE screen_id = ?", (screen_id,))
        self._x("DELETE FROM screen_versions WHERE screen_id = ?", (screen_id,))
        return n

    def screen_versions(self, screen_id: str) -> list[dict]:
        return [{"version": v, "saved": ms_to_iso(t), "saved_by": b, "elements": len((self._json(d) or {}).get("elements", []))}
                for v, d, t, b in self._q("SELECT version, doc, saved_ms, saved_by FROM screen_versions WHERE screen_id = ? ORDER BY version DESC", (screen_id,))]

    def screen_version(self, screen_id: str, version: int) -> dict | None:
        rows = self._q("SELECT doc FROM screen_versions WHERE screen_id = ? AND version = ?", (screen_id, version))
        return self._json(rows[0][0]) if rows else None

    def tag_values(self, tag_ids: list[str]) -> dict[str, dict]:
        """Latest value, quality, time, unit and type of each tag (the tags a screen shows)."""
        out = {}
        for i in range(0, len(tag_ids), 500):
            part = tag_ids[i:i + 500]
            for t, dt, unit, v, q, ts in self._q(f"""SELECT t.tag_id, t.data_type, t.unit, l.v, l.q, l.ts_ms FROM tags t LEFT JOIN latest l ON l.tag_id = t.tag_id
                                                    WHERE t.tag_id IN ({', '.join('?' * len(part))})""", tuple(part)):
                out[t] = {"v": json.loads(v) if v is not None else None, "q": q, "ts": ms_to_iso(ts) if ts else None, "unit": unit, "data_type": dt}
        return out

    def asset_bindings(self, asset_id: str) -> dict[str, str]:
        """{role: tag_id} of one asset."""
        return {r: t for r, t in self._q("SELECT role, tag_id FROM asset_tags WHERE asset_id = ?", (asset_id,))}

    def template_bindings(self, template_id: str, role: str) -> list[tuple]:
        """(asset_id, tag_id) for every asset of a template that binds the role."""
        return self._q("""SELECT a.asset_id, b.tag_id FROM assets a JOIN asset_tags b ON b.asset_id = a.asset_id
                          WHERE a.template = ? AND b.role = ?""", (template_id, role))

    def asset_names(self) -> dict[str, tuple]:
        """{asset_id: (name, parent_id, name in Arabic or None)} for every asset."""
        return {a: (n, p, ar or None) for a, n, p, ar in self._q("SELECT asset_id, name, parent_id, name_ar FROM assets")}

    def tag_assets(self, tag_ids: list[str]) -> dict[str, str]:
        out = {}
        for i in range(0, len(tag_ids), 500):
            part = tag_ids[i:i + 500]
            out.update(self._q(f"SELECT tag_id, asset_id FROM asset_tags WHERE tag_id IN ({', '.join('?' * len(part))})", tuple(part)))
        return out

    def known_tags(self, tag_ids: list[str]) -> set[str]:
        found: set[str] = set()
        for i in range(0, len(tag_ids), 500):
            part = tag_ids[i:i + 500]
            found |= {r[0] for r in self._q(f"SELECT tag_id FROM tags WHERE tag_id IN ({', '.join('?' * len(part))})", tuple(part))}
        return found

    # ------------------------------------------------------------ reports (roadmap 2.4)
    def list_reports(self) -> list[dict]:
        return [{**(self._json(d) or {}), "updated": ms_to_iso(u), "updated_by": b}
                for d, u, b in self._q("SELECT doc, updated_ms, updated_by FROM report_defs ORDER BY report_id")]

    def save_report(self, doc: dict, user: str) -> None:
        self._x("""INSERT INTO report_defs (report_id, doc, updated_ms, updated_by) VALUES (?, {J}, ?, ?)
                   ON CONFLICT (report_id) DO UPDATE SET doc = excluded.doc, updated_ms = excluded.updated_ms, updated_by = excluded.updated_by""",
                (doc["report_id"], json.dumps(doc), now_ms(), user))

    def delete_report(self, report_id: str) -> int:
        return self._x("DELETE FROM report_defs WHERE report_id = ?", (report_id,))

    def save_report_run(self, run: dict) -> None:
        self._x("""INSERT INTO report_runs (run_id, report_id, from_ms, to_ms, created_ms, trigger, doc, delivery) VALUES (?, ?, ?, ?, ?, ?, {J}, {J})
                   ON CONFLICT (run_id) DO UPDATE SET doc = excluded.doc, delivery = excluded.delivery""",
                (run["run_id"], run["report_id"], run["from_ms"], run["to_ms"], run["created_ms"], run["trigger"], json.dumps(run["doc"]),
                 json.dumps(run.get("delivery") or [])))

    def report_runs(self, report_id: str | None = None, limit: int = 100) -> list[dict]:
        sql, params = "SELECT run_id, report_id, from_ms, to_ms, created_ms, trigger, delivery FROM report_runs", []
        if report_id:
            sql, params = sql + " WHERE report_id = ?", [report_id]
        return [{"run_id": r, "report_id": rep, "from": ms_to_iso(f), "to": ms_to_iso(t), "from_ms": f, "to_ms": t, "created": ms_to_iso(c),
                 "trigger": tr, "delivery": self._json(d) or []}
                for r, rep, f, t, c, tr, d in self._q(sql + " ORDER BY created_ms DESC LIMIT ?", (*params, limit))]

    def get_report_run(self, run_id: str) -> dict | None:
        rows = self._q("SELECT run_id, report_id, from_ms, to_ms, created_ms, trigger, doc, delivery FROM report_runs WHERE run_id = ?", (run_id,))
        if not rows:
            return None
        r, rep, f, t, c, tr, doc, d = rows[0]
        return {"run_id": r, "report_id": rep, "from_ms": f, "to_ms": t, "created": ms_to_iso(c), "trigger": tr, "doc": self._json(doc), "delivery": self._json(d) or []}

    def last_report_run(self, report_id: str, trigger: str = "schedule") -> int | None:
        rows = self._q("SELECT max(to_ms) FROM report_runs WHERE report_id = ? AND trigger = ?", (report_id, trigger))
        return rows[0][0] if rows and rows[0][0] is not None else None

    def alarm_event_rows(self, from_ms: int, to_ms: int, limit: int = 500000) -> list[tuple]:
        """(ts_ms, alarm_id, rule_id, asset_id, priority, event) oldest first (for reports)."""
        return self._q("""SELECT ts_ms, alarm_id, rule_id, asset_id, priority, event FROM alarm_events WHERE ts_ms >= ? AND ts_ms < ?
                          ORDER BY ts_ms, id LIMIT ?""", (from_ms, to_ms, limit))

    def bool_starts(self, tag_ids: list[str], from_ms: int, to_ms: int) -> dict[str, int]:
        """How many times each on/off tag went from off to on in [from, to) (Good readings; the first reading counts if on
        and the one before the period was off)."""
        out: dict[str, int] = {}
        for i in range(0, len(tag_ids), 200):
            part = tag_ids[i:i + 200]
            marks = ", ".join("?" * len(part))
            for t, n in self._q(f"""SELECT tag_id, COUNT(*) FROM (
                                      SELECT tag_id, ts_ms, v_num, LAG(v_num) OVER (PARTITION BY tag_id ORDER BY ts_ms) AS prev FROM readings
                                      WHERE tag_id IN ({marks}) AND q >= 192 AND v_num IS NOT NULL AND ts_ms >= ? AND ts_ms < ?) x
                                    WHERE ts_ms >= ? AND v_num > 0.5 AND prev IS NOT NULL AND prev <= 0.5 GROUP BY tag_id""",
                                (*part, from_ms - 86400000, to_ms, from_ms)):
                out[t] = int(n)
        return out

    # ------------------------------------------------------------ field work (roadmap 2.4, technician app)
    def create_work_order(self, doc: dict) -> int:
        t = self.clock()
        cur = self._conn.cursor()
        try:
            cur.execute(self._sql("""INSERT INTO work_orders (state, asset_id, alarm_id, doc, created_ms, updated_ms) VALUES (?, ?, ?, {J}, ?, ?) RETURNING wo_id"""),
                        (doc["state"], doc.get("asset_id"), doc.get("alarm_id"), json.dumps(doc), t, t))
            rows = cur.fetchall()
            wo_id = rows[0][0] if rows else 0
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise
        return int(wo_id)

    def update_work_order(self, wo_id: int, doc: dict) -> None:
        t = self.clock()
        self._x("UPDATE work_orders SET state = ?, asset_id = ?, doc = {J}, updated_ms = ?, closed_ms = ? WHERE wo_id = ?",
                (doc["state"], doc.get("asset_id"), json.dumps(doc), t, t if doc["state"] in ("done", "cancelled") else None, wo_id))

    def get_work_order(self, wo_id: int) -> dict | None:
        rows = self._q("SELECT wo_id, doc, created_ms, updated_ms, closed_ms FROM work_orders WHERE wo_id = ?", (wo_id,))
        return self._wo(rows[0]) if rows else None

    def _wo(self, row) -> dict:
        i, d, c, u, cl = row
        return {**(self._json(d) or {}), "wo_id": int(i), "created_ms": c, "updated_ms": u, "closed_ms": cl,
                "created": ms_to_iso(c), "updated": ms_to_iso(u), "closed": ms_to_iso(cl) if cl else None}

    def work_orders(self, state: str | None = None, from_ms: int | None = None, to_ms: int | None = None, alarm_id: str | None = None,
                    limit: int = 500, asset_id: str | None = None) -> list[dict]:
        """Newest first. from/to: created or closed in the range, or open across it. asset_id: one asset's (a villa's)."""
        sql, params = "SELECT wo_id, doc, created_ms, updated_ms, closed_ms FROM work_orders WHERE 1 = 1", []
        if asset_id:
            sql, params = sql + " AND asset_id = ?", params + [asset_id]
        if state == "open":
            sql += " AND state IN ('open', 'in_progress')"
        elif state:
            sql, params = sql + " AND state = ?", params + [state]
        if alarm_id:
            sql, params = sql + " AND alarm_id = ?", params + [alarm_id]
        if from_ms is not None and to_ms is not None:
            sql += " AND created_ms < ? AND (closed_ms IS NULL OR closed_ms >= ?)"
            params += [to_ms, from_ms]
        return [self._wo(r) for r in self._q(sql + " ORDER BY wo_id DESC LIMIT ?", (*params, limit))]

    def add_photo(self, photo_id: str, wo_id: int, mime: str, data: bytes, user: str) -> None:
        self._x("INSERT INTO work_order_photos (photo_id, wo_id, mime, data, created_ms, created_by) VALUES (?, ?, ?, ?, ?, ?)",
                (photo_id, wo_id, mime, data, now_ms(), user))

    def get_photo(self, photo_id: str) -> tuple | None:
        rows = self._q("SELECT wo_id, mime, data FROM work_order_photos WHERE photo_id = ?", (photo_id,))
        return (rows[0][0], rows[0][1], bytes(rows[0][2])) if rows else None

    def list_rounds(self) -> list[dict]:
        return [{**(self._json(d) or {}), "updated": ms_to_iso(u), "updated_by": b}
                for d, u, b in self._q("SELECT doc, updated_ms, updated_by FROM meter_rounds ORDER BY round_id")]

    def save_round(self, doc: dict, user: str) -> None:
        self._x("""INSERT INTO meter_rounds (round_id, doc, updated_ms, updated_by) VALUES (?, {J}, ?, ?)
                   ON CONFLICT (round_id) DO UPDATE SET doc = excluded.doc, updated_ms = excluded.updated_ms, updated_by = excluded.updated_by""",
                (doc["round_id"], json.dumps(doc), now_ms(), user))

    def delete_round(self, round_id: str) -> int:
        return self._x("DELETE FROM meter_rounds WHERE round_id = ?", (round_id,))

    def register_manual_tags(self, points: list[dict], site: str) -> None:
        """Tags read by hand on a meter round (source 'manual'); tags that already come from a connector keep it."""
        try:
            self._x("INSERT INTO sites (site_id, name) VALUES (?, ?) ON CONFLICT (site_id) DO NOTHING", (site, site), commit=False)
            for p in points:
                self._x("""INSERT INTO tags (tag_id, source_id, site_id, data_type, unit, name) VALUES (?, 'manual', ?, 'float', ?, ?)
                           ON CONFLICT (tag_id) DO NOTHING""", (p["tag_id"], site, p.get("unit"), p.get("label")), commit=False)
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def add_manual_readings(self, rows: list[dict]) -> list[bool]:
        """Insert readings; one sent twice (same client_id, e.g. a phone re-sending after a lost answer) is kept once.
        Returns per row whether it was new."""
        ids = [r["client_id"] for r in rows if r.get("client_id")]
        seen = {c for (c,) in self._q(f"SELECT client_id FROM manual_readings WHERE client_id IN ({', '.join('?' * len(ids))})", tuple(ids))} if ids else set()
        out = []
        try:
            for r in rows:
                if r.get("client_id") and r["client_id"] in seen:
                    out.append(False)
                    continue
                seen.add(r.get("client_id"))
                self._x("INSERT INTO manual_readings (round_id, tag_id, ts_ms, value, username, note, client_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (r.get("round_id"), r["tag_id"], r["ts_ms"], r["value"], r["username"], r.get("note"), r.get("client_id")), commit=False)
                out.append(True)
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise
        return out

    def manual_readings(self, from_ms: int, to_ms: int, limit: int = 2000) -> list[dict]:
        return [{"id": i, "round_id": r, "tag_id": t, "ts_ms": ts, "value": v, "by": u, "note": n}
                for i, r, t, ts, v, u, n in self._q("""SELECT id, round_id, tag_id, ts_ms, value, username, note FROM manual_readings
                                                       WHERE ts_ms >= ? AND ts_ms < ? ORDER BY ts_ms LIMIT ?""", (from_ms, to_ms, limit))]

    def save_push_subscription(self, endpoint: str, username: str, doc: dict) -> None:
        self._x("""INSERT INTO push_subscriptions (endpoint, username, doc, created_ms) VALUES (?, ?, {J}, ?)
                   ON CONFLICT (endpoint) DO UPDATE SET username = excluded.username, doc = excluded.doc""",
                (endpoint, username, json.dumps(doc), now_ms()))

    def push_subscriptions(self, username: str | None = None) -> list[dict]:
        sql, params = "SELECT endpoint, username, doc FROM push_subscriptions", ()
        if username:
            sql, params = sql + " WHERE username = ?", (username,)
        return [{"endpoint": e, "username": u, **(self._json(d) or {})} for e, u, d in self._q(sql, params)]

    def delete_push_subscription(self, endpoint: str) -> int:
        return self._x("DELETE FROM push_subscriptions WHERE endpoint = ?", (endpoint,))

    # ------------------------------------------------------------ pilot monitoring (roadmap Gate 2)
    def save_minute(self, minute_ms: int, sources_total: int, sources_up: int, values_n: int) -> None:
        self._x("""INSERT INTO uptime_minutes (minute_ms, sources_total, sources_up, values_n) VALUES (?, ?, ?, ?)
                   ON CONFLICT (minute_ms) DO UPDATE SET sources_total = excluded.sources_total, sources_up = excluded.sources_up,
                     values_n = uptime_minutes.values_n + excluded.values_n""", (minute_ms, sources_total, sources_up, values_n))

    def minutes(self, from_ms: int, to_ms: int) -> list[tuple]:
        """(minute_ms, sources_total, sources_up, values_n) in [from, to), oldest first."""
        return self._q("SELECT minute_ms, sources_total, sources_up, values_n FROM uptime_minutes WHERE minute_ms >= ? AND minute_ms < ? ORDER BY minute_ms",
                       (from_ms, to_ms))

    def first_minute(self) -> int | None:
        rows = self._q("SELECT min(minute_ms) FROM uptime_minutes")
        return rows[0][0] if rows and rows[0][0] is not None else None

    def add_usage(self, rows: list[tuple]) -> None:
        """[(day, username, requests, actions, first_ms, last_ms)] added to the day's counts."""
        try:
            for r in rows:
                self._x("""INSERT INTO usage_daily (day, username, requests, actions, first_ms, last_ms) VALUES (?, ?, ?, ?, ?, ?)
                           ON CONFLICT (day, username) DO UPDATE SET requests = usage_daily.requests + excluded.requests,
                             actions = usage_daily.actions + excluded.actions, first_ms = LEAST(usage_daily.first_ms, excluded.first_ms),
                             last_ms = GREATEST(usage_daily.last_ms, excluded.last_ms)""".replace("LEAST(", "min(" if self.dialect == "sqlite" else "LEAST(")
                        .replace("GREATEST(", "max(" if self.dialect == "sqlite" else "GREATEST("), r, commit=False)
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def usage(self, from_day: str, to_day: str) -> list[dict]:
        return [{"day": d, "username": u, "requests": r, "actions": a, "first_ms": f, "last_ms": l}
                for d, u, r, a, f, l in self._q("""SELECT day, username, requests, actions, first_ms, last_ms FROM usage_daily
                                                   WHERE day >= ? AND day <= ? ORDER BY day, username""", (from_day, to_day))]

    # ------------------------------------------------------------ energy model (roadmap 3.1)
    def energy_docs(self, kind: str) -> list[dict]:
        return [{**(self._json(d) or {}), "_id": i} for i, d in self._q("SELECT doc_id, doc FROM energy_docs WHERE kind = ? ORDER BY doc_id", (kind,))]

    def save_energy_doc(self, kind: str, doc_id: str, doc: dict, user: str) -> None:
        self._x("""INSERT INTO energy_docs (kind, doc_id, doc, updated_ms, updated_by) VALUES (?, ?, {J}, ?, ?)
                   ON CONFLICT (kind, doc_id) DO UPDATE SET doc = excluded.doc, updated_ms = excluded.updated_ms, updated_by = excluded.updated_by""",
                (kind, doc_id, json.dumps(doc), now_ms(), user))

    def delete_energy_doc(self, kind: str, doc_id: str) -> int:
        return self._x("DELETE FROM energy_docs WHERE kind = ? AND doc_id = ?", (kind, doc_id))

    def counter_tags(self, like: str) -> list[str]:
        """Tags with daily history whose id matches a LIKE pattern (the counters a virtual meter's pattern can sum)."""
        return [r[0] for r in self._q("SELECT DISTINCT tag_id FROM rollup_1d WHERE tag_id LIKE ? ORDER BY tag_id", (like,))]

    # ------------------------------------------------------------ report acceptance (roadmap Gate 3)
    def save_acceptance(self, doc: dict) -> None:
        self._x("""INSERT INTO report_acceptance (request_id, run_id, report_id, created_ms, doc) VALUES (?, ?, ?, ?, {J})
                   ON CONFLICT (request_id) DO UPDATE SET doc = excluded.doc""",
                (doc["request_id"], doc["run_id"], doc["report_id"], doc["created_ms"], json.dumps(doc)))

    def acceptances(self, limit: int = 500) -> list[dict]:
        return [self._json(d) for (d,) in self._q("SELECT doc FROM report_acceptance ORDER BY created_ms DESC LIMIT ?", (limit,))]

    # ------------------------------------------------------------ maintenance (roadmap 4.1)
    def maintenance_docs(self, kind: str) -> list[dict]:
        return [{**(self._json(d) or {}), "_id": i} for i, d in self._q("SELECT doc_id, doc FROM maintenance_docs WHERE kind = ? ORDER BY doc_id", (kind,))]

    def save_maintenance_doc(self, kind: str, doc_id: str, doc: dict, user: str) -> None:
        self._x("""INSERT INTO maintenance_docs (kind, doc_id, doc, updated_ms, updated_by) VALUES (?, ?, {J}, ?, ?)
                   ON CONFLICT (kind, doc_id) DO UPDATE SET doc = excluded.doc, updated_ms = excluded.updated_ms, updated_by = excluded.updated_by""",
                (kind, doc_id, json.dumps(doc), now_ms(), user))

    def delete_maintenance_doc(self, kind: str, doc_id: str) -> int:
        return self._x("DELETE FROM maintenance_docs WHERE kind = ? AND doc_id = ?", (kind, doc_id))

    # ------------------------------------------------------------ production (roadmap 4.2)
    def production_docs(self, kind: str) -> list[dict]:
        return [{**(self._json(d) or {}), "_id": i} for i, d in self._q("SELECT doc_id, doc FROM production_docs WHERE kind = ? ORDER BY doc_id", (kind,))]

    def save_production_doc(self, kind: str, doc_id: str, doc: dict, user: str) -> None:
        self._x("""INSERT INTO production_docs (kind, doc_id, doc, updated_ms, updated_by) VALUES (?, ?, {J}, ?, ?)
                   ON CONFLICT (kind, doc_id) DO UPDATE SET doc = excluded.doc, updated_ms = excluded.updated_ms, updated_by = excluded.updated_by""",
                (kind, doc_id, json.dumps(doc), now_ms(), user))

    def delete_production_doc(self, kind: str, doc_id: str) -> int:
        return self._x("DELETE FROM production_docs WHERE kind = ? AND doc_id = ?", (kind, doc_id))

    def last_before(self, tag_id: str, ms: int) -> tuple | None:
        """(ts_ms, v_num) of the tag's last Good reading before ms."""
        rows = self._q("SELECT ts_ms, v_num FROM readings WHERE tag_id = ? AND ts_ms < ? AND q >= 192 ORDER BY ts_ms DESC LIMIT 1", (tag_id, ms))
        return (rows[0][0], rows[0][1]) if rows else None

    # ------------------------------------------------------------ command service (roadmap 5.2)
    def command_docs(self, kind: str) -> list[dict]:
        return [{**(self._json(d) or {}), "_id": i} for i, d in self._q("SELECT doc_id, doc FROM command_docs WHERE kind = ? ORDER BY doc_id", (kind,))]

    def save_command_doc(self, kind: str, doc_id: str, doc: dict, user: str) -> None:
        self._x("""INSERT INTO command_docs (kind, doc_id, doc, updated_ms, updated_by) VALUES (?, ?, {J}, ?, ?)
                   ON CONFLICT (kind, doc_id) DO UPDATE SET doc = excluded.doc, updated_ms = excluded.updated_ms, updated_by = excluded.updated_by""",
                (kind, doc_id, json.dumps(doc), now_ms(), user))

    def delete_command_doc(self, kind: str, doc_id: str) -> int:
        return self._x("DELETE FROM command_docs WHERE kind = ? AND doc_id = ?", (kind, doc_id))

    # ------------------------------------------------------------ tenants (roadmap 7.1)
    def list_tenants(self) -> list[dict]:
        return [self._json(d) for (d,) in self._q("SELECT doc FROM tenants ORDER BY tenant_id")]

    def save_tenant(self, tid: str, doc: dict, user: str) -> None:
        self._x("""INSERT INTO tenants (tenant_id, doc, updated_ms, updated_by) VALUES (?, {J}, ?, ?)
                   ON CONFLICT (tenant_id) DO UPDATE SET doc = excluded.doc, updated_ms = excluded.updated_ms, updated_by = excluded.updated_by""",
                (tid, json.dumps(doc), now_ms(), user))

    def delete_tenant(self, tid: str) -> int:
        return self._x("DELETE FROM tenants WHERE tenant_id = ?", (tid,))

    def list_access(self) -> list[dict]:
        return [{"username": u, "tenant": t, "assignments": self._json(a), "source": s, "external_id": e}
                for u, t, a, s, e in self._q("SELECT username, tenant, assignments, source, external_id FROM user_access")]

    def save_access(self, doc: dict) -> None:
        self._x("""INSERT INTO user_access (username, tenant, assignments, source, external_id, updated_ms) VALUES (?, ?, {J}, ?, ?, ?)
                   ON CONFLICT (username) DO UPDATE SET tenant = excluded.tenant, assignments = excluded.assignments, source = excluded.source,
                   external_id = excluded.external_id, updated_ms = excluded.updated_ms""",
                (doc["username"], doc["tenant"], json.dumps(doc["assignments"]), doc.get("source") or "local", doc.get("external_id"), now_ms()))

    def delete_access(self, username: str) -> int:
        return self._x("DELETE FROM user_access WHERE username = ?", (username,))

    # -- records (roadmap 7.3): partners, licence requests, exam attempts, certificates, signing keys
    def save_record(self, kind: str, rec_id: str, owner: str | None, doc: dict) -> None:
        now = now_ms()
        self._x("""INSERT INTO records (kind, rec_id, owner, doc, created_ms, updated_ms) VALUES (?, ?, ?, {J}, ?, ?)
                   ON CONFLICT (kind, rec_id) DO UPDATE SET owner = excluded.owner, doc = excluded.doc, updated_ms = excluded.updated_ms""",
                (kind, rec_id, owner, json.dumps(doc), now, now))

    def get_record(self, kind: str, rec_id: str) -> dict | None:
        rows = self._q("SELECT doc FROM records WHERE kind = ? AND rec_id = ?", (kind, rec_id))
        return self._json(rows[0][0]) if rows else None

    def list_records(self, kind: str, owner: str | None = None, limit: int = 1000) -> list[dict]:
        if owner is None:
            rows = self._q("SELECT doc FROM records WHERE kind = ? ORDER BY created_ms DESC, rec_id LIMIT ?", (kind, limit))
        else:
            rows = self._q("SELECT doc FROM records WHERE kind = ? AND owner = ? ORDER BY created_ms DESC, rec_id LIMIT ?", (kind, owner, limit))
        return [self._json(d) for (d,) in rows]

    def delete_record(self, kind: str, rec_id: str) -> int:
        return self._x("DELETE FROM records WHERE kind = ? AND rec_id = ?", (kind, rec_id))

    def tag_site_exceptions(self) -> dict[str, str]:
        """Tags whose id does not start with their site's name: tag -> site (tenants, 7.1). Usually few or none."""
        return dict(self._q("SELECT tag_id, site_id FROM tags WHERE substr(tag_id, 1, length(site_id) + 1) <> site_id || '.'"))

    def all_tag_assets(self) -> dict[str, str]:
        """tag -> the asset it is bound to (for the tenant scopes)."""
        return dict((t, a) for a, t in self._q("SELECT asset_id, tag_id FROM asset_tags"))

    # ------------------------------------------------------------ analytics (roadmap 6.1)
    def analytics_docs(self, kind: str) -> list[dict]:
        return [self._json(d) for (d,) in self._q("SELECT doc FROM analytics_docs WHERE kind = ? ORDER BY doc_id", (kind,))]

    def save_analytics_doc(self, kind: str, doc_id: str, doc: dict, user: str) -> None:
        self._x("""INSERT INTO analytics_docs (kind, doc_id, doc, updated_ms, updated_by) VALUES (?, ?, {J}, ?, ?)
                   ON CONFLICT (kind, doc_id) DO UPDATE SET doc = excluded.doc, updated_ms = excluded.updated_ms, updated_by = excluded.updated_by""",
                (kind, doc_id, json.dumps(doc), now_ms(), user))

    def delete_analytics_doc(self, kind: str, doc_id: str) -> int:
        return self._x("DELETE FROM analytics_docs WHERE kind = ? AND doc_id = ?", (kind, doc_id))

    # ------------------------------------------------------------ site acceptance test (roadmap Gate 5)
    def sat_docs(self) -> list[dict]:
        return [self._json(d) for (d,) in self._q("SELECT doc FROM sat_docs ORDER BY sat_id")]

    def save_sat_doc(self, doc: dict, user: str) -> None:
        self._x("""INSERT INTO sat_docs (sat_id, doc, updated_ms, updated_by) VALUES (?, {J}, ?, ?)
                   ON CONFLICT (sat_id) DO UPDATE SET doc = excluded.doc, updated_ms = excluded.updated_ms, updated_by = excluded.updated_by""",
                (doc["sat_id"], json.dumps(doc), now_ms(), user))

    def delete_sat(self, sat_id: str) -> int:
        self._x("DELETE FROM sat_files WHERE sat_id = ?", (sat_id,), commit=False)
        return self._x("DELETE FROM sat_docs WHERE sat_id = ?", (sat_id,))

    def save_sat_file(self, sat_id: str, name: str, data: bytes, sha256: str) -> None:
        self._x("""INSERT INTO sat_files (sat_id, name, data, sha256, created_ms) VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT (sat_id, name) DO UPDATE SET data = excluded.data, sha256 = excluded.sha256, created_ms = excluded.created_ms""",
                (sat_id, name, data, sha256, now_ms()))

    def get_sat_file(self, sat_id: str, name: str) -> bytes | None:
        rows = self._q("SELECT data FROM sat_files WHERE sat_id = ? AND name = ?", (sat_id, name))
        return bytes(rows[0][0]) if rows else None
