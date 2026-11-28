"""Database engines for the sql connector: connecting, the read-only session, running one query in a read-only
transaction that is always rolled back, catalog queries for browsing, and identifier quoting.

Drivers (all permissive, chosen by Khaled in place of own protocol code for SQL, spec 15.11):
  sqlserver  python-tds (MIT)            postgresql pg8000 (BSD-3-Clause)
  mysql      PyMySQL (MIT)               oracle     python-oracledb thin mode (Apache-2.0 / UPL-1.0)
All are pure Python except python-oracledb's optional extension; no database client library is installed.
Drivers are synchronous: the connector runs them in a worker thread.
"""
from __future__ import annotations

import os
import ssl
import tempfile
from datetime import datetime, timezone, tzinfo

from opcare_connector_sdk import ConnectorError, ReadOnlyGuard

DEFAULT_PORT = {"sqlserver": 1433, "postgresql": 5432, "mysql": 3306, "oracle": 1521}
LABEL = {"sqlserver": "Microsoft SQL Server", "postgresql": "PostgreSQL", "mysql": "MySQL / MariaDB", "oracle": "Oracle"}
AUTH_MARKERS = ("28P01", "28000", "(1045", "1045,", "18456", "ORA-01017", "password authentication failed",
                "Login failed", "Access denied", "invalid username/password")


def driver(module: str, package: str):
    """The engine's driver module; a clear error when this installation does not have it."""
    import importlib
    try:
        return importlib.import_module(module)
    except ImportError:
        raise ConnectorError("INTERNAL", f"the database driver {package} is not installed here "
                                         f"(the connector image has it; for a local run: pip install {package})") from None


def tls_context(ca_pem: str | None, insecure: bool) -> ssl.SSLContext:
    ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
    if ca_pem:
        ctx.load_verify_locations(cadata=ca_pem)
    if insecure:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


class Engine:
    name = ""
    quote_open = quote_close = '"'

    def __init__(self, cfg: dict, password: str, guard: ReadOnlyGuard, ca_pem: str | None = None):
        self.cfg, self.password, self.guard, self.ca_pem = cfg, password, guard, ca_pem
        self.host, self.port = cfg["host"], cfg.get("port") or DEFAULT_PORT[cfg["engine"]]
        self.database, self.user = cfg["database"], cfg["username"]
        self.tls = cfg.get("tls") or {}
        self.login_timeout = cfg.get("login_timeout_s", 15)
        self.query_timeout = cfg.get("query_timeout_s", 30)
        self.con = None

    # -------------------------------------------------- quoting and SQL builders
    def q(self, ident: str) -> str:
        return self.quote_open + str(ident).replace(self.quote_close, self.quote_close * 2) + self.quote_close

    @staticmethod
    def lit(text: str) -> str:
        return "'" + str(text).replace("'", "''") + "'"

    def table(self, schema: str, table: str) -> str:
        return f"{self.q(schema)}.{self.q(table)}" if schema else self.q(table)

    def first_rows(self, schema: str, table: str, n: int = 1, order: str | None = None) -> str:
        o = f" ORDER BY {self.q(order)} DESC" if order else ""
        return f"SELECT * FROM {self.table(schema, table)}{o} LIMIT {n}"

    def tables_sql(self) -> str:
        raise NotImplementedError

    def columns_sql(self, schema: str, table: str) -> str:
        return ("SELECT column_name, data_type FROM information_schema.columns WHERE table_schema = "
                f"{self.lit(schema)} AND table_name = {self.lit(table)} ORDER BY ordinal_position")

    def version_sql(self) -> str:
        return "SELECT version()"

    def since_literal(self, since: datetime, tz: tzinfo) -> str:
        """A typed time literal the connector builds itself (never from user text)."""
        local = since.astimezone(tz).replace(tzinfo=None)
        return f"TIMESTAMP '{local.isoformat(sep=' ', timespec='milliseconds')}'"

    def bind_since(self, sql: str, since: datetime | None, tz: tzinfo) -> tuple[str, dict]:
        """:since -> a bound parameter (native :name drivers) or a typed literal."""
        if since is None:
            return sql, {}
        return sql.replace(":since", self.since_literal(since, tz)), {}

    # -------------------------------------------------- connection and queries (run in a worker thread)
    def connect(self) -> None:
        raise NotImplementedError

    def _query(self, sql: str, params: dict, max_rows: int) -> tuple[list[str], list[tuple]]:
        raise NotImplementedError

    def run(self, sql: str, params: dict | None = None, max_rows: int = 10000, kind: str = "SELECT") -> tuple[list[str], list[tuple]]:
        """One query in a read-only transaction, always rolled back. kind is the guard name: SELECT for user
        queries (already checked by sqlcheck), CATALOG for the connector's own catalog queries."""
        self.guard.check(kind)
        return self._query(sql, params or {}, max_rows)

    def server_version(self) -> str:
        return str(self.run(self.version_sql(), {}, 1, "CATALOG")[1][0][0])

    def alive(self) -> bool:
        """After a query error: is the connection still usable? (A query error, not a lost connection.)"""
        try:
            self.guard.check("CATALOG")
            self._ping()
            return True
        except ConnectorError:
            raise
        except Exception:                                         # noqa: BLE001 - any driver error means gone
            return False

    def _ping(self) -> None:
        self._query("SELECT 1", {}, 1)

    def close(self) -> None:
        if self.con is not None:
            try:
                self.con.close()
            except Exception:                                     # noqa: BLE001 - closing a broken connection
                pass
            self.con = None


def classify(exc: Exception) -> ConnectorError:
    """Driver exception -> connection-level ConnectorError (AUTH_FAILED, CONN_*), or None for query errors."""
    text = str(exc)
    if any(m in text for m in AUTH_MARKERS):
        return ConnectorError("AUTH_FAILED", f"the database refused the user name or password: {text[:300]}")
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)) or "timed out" in text.lower() or "timeout" in type(exc).__name__.lower():
        return ConnectorError("CONN_TIMEOUT", f"no answer from the database: {text[:300]}")
    return ConnectorError("CONN_REFUSED", f"cannot use the database connection: {text[:300]}")


# ====================================================================== PostgreSQL / TimescaleDB (pg8000)
class Postgres(Engine):
    name = "postgresql"

    def connect(self) -> None:
        pg = driver("pg8000.native", "pg8000")
        self.guard.check("CONNECT")
        ctx = tls_context(self.ca_pem, self.tls.get("insecure_skip_verify", False)) if self.tls.get("enabled") else None
        self.con = pg.Connection(self.user, host=self.host, port=self.port, database=self.database, password=self.password,
                                 ssl_context=ctx, timeout=self.login_timeout, application_name="opcare-daq")
        self.guard.check("SESSION_READ_ONLY")
        self.con.run("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
        self.con.run(f"SET statement_timeout = {int(self.query_timeout * 1000)}")
        self.con.run(f"SET TimeZone = {self.lit(self.cfg.get('time_zone', 'UTC'))}")

    def bind_since(self, sql: str, since, tz):
        return (sql, {"since": since}) if since is not None else (sql, {})

    def _query(self, sql, params, max_rows):
        self.guard.check("SESSION_READ_ONLY")
        self.con.run("START TRANSACTION READ ONLY")
        try:
            rows = self.con.run(sql, **params)
            cols = [c["name"] for c in (self.con.columns or [])]
        finally:
            self.guard.check("ROLLBACK")
            self.con.run("ROLLBACK")
        return cols, [tuple(r) for r in (rows or [])[:max_rows]]

    def tables_sql(self):
        return ("SELECT table_schema, table_name, table_type FROM information_schema.tables WHERE table_schema NOT IN "
                "('pg_catalog', 'information_schema', '_timescaledb_internal', '_timescaledb_catalog', "
                "'_timescaledb_config', '_timescaledb_cache', 'timescaledb_information', 'timescaledb_experimental') "
                "ORDER BY 1, 2 LIMIT 2000")


# ====================================================================== MySQL / MariaDB (PyMySQL)
class MySql(Engine):
    name = "mysql"
    quote_open = quote_close = "`"

    def connect(self) -> None:
        pymysql = driver("pymysql", "PyMySQL")
        self.guard.check("CONNECT")
        ssl_arg = None
        if self.tls.get("enabled"):
            ssl_arg = tls_context(self.ca_pem, self.tls.get("insecure_skip_verify", False))
        self.con = pymysql.connect(host=self.host, port=self.port, user=self.user, password=self.password,
                                   database=self.database, connect_timeout=self.login_timeout,
                                   read_timeout=self.query_timeout + 5, write_timeout=self.query_timeout + 5,
                                   ssl=ssl_arg, autocommit=False, charset="utf8mb4", program_name="opcare-daq")
        self.guard.check("SESSION_READ_ONLY")
        with self.con.cursor() as c:
            c.execute("SET SESSION TRANSACTION READ ONLY")
            for stmt in (f"SET SESSION max_execution_time = {int(self.query_timeout * 1000)}",       # MySQL
                         f"SET SESSION max_statement_time = {int(self.query_timeout)}"):              # MariaDB
                try:
                    c.execute(stmt)
                except Exception:                                    # noqa: BLE001 - the other engine's variable
                    pass

    def since_literal(self, since, tz):
        local = since.astimezone(tz).replace(tzinfo=None)
        return f"TIMESTAMP('{local.isoformat(sep=' ', timespec='microseconds')}')"

    def _query(self, sql, params, max_rows):
        with self.con.cursor() as c:
            self.guard.check("SESSION_READ_ONLY")
            c.execute("START TRANSACTION READ ONLY")
            try:
                c.execute(sql)
                cols = [d[0] for d in (c.description or [])]
                rows = c.fetchmany(max_rows) if c.description else []
            finally:
                self.guard.check("ROLLBACK")
                self.con.rollback()
        return cols, [tuple(r) for r in rows]

    def _ping(self) -> None:
        self.con.ping(reconnect=False)

    def tables_sql(self):
        return ("SELECT table_schema, table_name, table_type FROM information_schema.tables WHERE table_schema = DATABASE() "
                "ORDER BY 1, 2 LIMIT 2000")


# ====================================================================== Microsoft SQL Server (python-tds)
class SqlServer(Engine):
    name = "sqlserver"
    quote_open, quote_close = "[", "]"

    def connect(self) -> None:
        pytds = driver("pytds", "python-tds")
        self.guard.check("CONNECT")
        kw = {}
        if self.tls.get("enabled"):
            if self.ca_pem:
                fd, path = tempfile.mkstemp(suffix=".pem")
                with os.fdopen(fd, "w") as f:
                    f.write(self.ca_pem)
                kw["cafile"] = path
            kw["validate_host"] = not self.tls.get("insecure_skip_verify", False)
            kw["enc_login_only"] = False
        self.con = pytds.connect(server=self.host, port=self.port, database=self.database, user=self.user,
                                 password=self.password, login_timeout=self.login_timeout, timeout=self.query_timeout,
                                 autocommit=False, appname="opcare-daq", readonly=True, **kw)
        self.guard.check("SESSION_READ_ONLY")
        with self.con.cursor() as c:
            c.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        self.con.rollback()

    def first_rows(self, schema, table, n=1, order=None):
        o = f" ORDER BY {self.q(order)} DESC" if order else ""
        return f"SELECT TOP {n} * FROM {self.table(schema, table)}{o}"

    def since_literal(self, since, tz):
        local = since.astimezone(tz).replace(tzinfo=None)
        return f"CAST('{local.isoformat(timespec='milliseconds')}' AS DATETIME2)"

    def version_sql(self):
        return "SELECT @@VERSION"

    def _query(self, sql, params, max_rows):
        # SQL Server has no read-only transaction: the read-only login (db_datareader) and sqlcheck protect it;
        # the transaction is still always rolled back.
        with self.con.cursor() as c:
            try:
                c.execute(sql)
                cols = [d[0] for d in (c.description or [])]
                rows = c.fetchmany(max_rows) if c.description else []
            finally:
                self.guard.check("ROLLBACK")
                self.con.rollback()
        return cols, [tuple(r) for r in rows]

    def tables_sql(self):
        return ("SELECT TOP 2000 TABLE_SCHEMA, TABLE_NAME, TABLE_TYPE FROM INFORMATION_SCHEMA.TABLES "
                "ORDER BY TABLE_SCHEMA, TABLE_NAME")

    def columns_sql(self, schema, table):
        return ("SELECT COLUMN_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = "
                f"{self.lit(schema)} AND TABLE_NAME = {self.lit(table)} ORDER BY ORDINAL_POSITION")


# ====================================================================== Oracle (python-oracledb thin mode)
class Oracle(Engine):
    name = "oracle"

    def connect(self) -> None:
        oracledb = driver("oracledb", "oracledb")
        self.guard.check("CONNECT")
        params = dict(user=self.user, password=self.password, host=self.host, port=self.port,
                      service_name=self.database, tcp_connect_timeout=self.login_timeout)
        if self.tls.get("enabled"):
            params.update(protocol="tcps", ssl_server_dn_match=not self.tls.get("insecure_skip_verify", False))
            if self.ca_pem:
                d = tempfile.mkdtemp()
                with open(os.path.join(d, "ewallet.pem"), "w") as f:
                    f.write(self.ca_pem)
                params["wallet_location"] = d
        self.con = oracledb.connect(**params)
        self.con.call_timeout = int(self.query_timeout * 1000)

    # :since becomes a TIMESTAMP literal (base class): a bound Python datetime would be sent as DATE, without
    # fractions of a second.

    def first_rows(self, schema, table, n=1, order=None):
        o = f" ORDER BY {self.q(order)} DESC" if order else ""
        return f"SELECT * FROM {self.table(schema, table)}{o} FETCH FIRST {n} ROWS ONLY"

    def version_sql(self):
        return "SELECT 'Oracle Database' FROM dual"

    def server_version(self) -> str:
        return f"Oracle Database {self.con.version}"             # from the login answer; v$version needs rights

    def _ping(self) -> None:
        self.con.ping()

    def _query(self, sql, params, max_rows):
        c = self.con.cursor()
        try:
            self.guard.check("SESSION_READ_ONLY")
            c.execute("SET TRANSACTION READ ONLY")
            c.execute(sql, params)
            cols = [d[0] for d in (c.description or [])]
            rows = c.fetchmany(max_rows) if c.description else []
        finally:
            self.guard.check("ROLLBACK")
            self.con.rollback()
            c.close()
        return cols, [tuple(r) for r in rows]

    def tables_sql(self):
        return ("SELECT o.owner, o.object_name, o.object_type FROM all_objects o JOIN all_users u ON u.username = o.owner "
                "WHERE o.object_type IN ('TABLE', 'VIEW') AND u.oracle_maintained = 'N' ORDER BY 1, 2 FETCH FIRST 2000 ROWS ONLY")

    def columns_sql(self, schema, table):
        return ("SELECT column_name, data_type FROM all_tab_columns WHERE owner = "
                f"{self.lit(schema)} AND table_name = {self.lit(table)} ORDER BY column_id")


ENGINES = {"postgresql": Postgres, "mysql": MySql, "sqlserver": SqlServer, "oracle": Oracle}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)
