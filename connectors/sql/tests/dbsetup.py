"""Test databases for the sql connector: per engine, the same plant tables with that engine's own types, created
through the driver with an admin account. Each engine runs when its environment variable holds a JSON object
{"host", "port", "database", "user", "password"} (CI job "sql-interop"; a local PostgreSQL works too):

    OPCARE_SQL_POSTGRESQL  OPCARE_SQL_MYSQL  OPCARE_SQL_MARIADB  OPCARE_SQL_SQLSERVER  OPCARE_SQL_ORACLE
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone

ENGINES = {"postgresql": "OPCARE_SQL_POSTGRESQL", "mysql": "OPCARE_SQL_MYSQL", "mariadb": "OPCARE_SQL_MARIADB",
           "sqlserver": "OPCARE_SQL_SQLSERVER", "oracle": "OPCARE_SQL_ORACLE"}


def settings(name: str) -> dict | None:
    raw = os.environ.get(ENGINES[name])
    return json.loads(raw) if raw else None


def engine_of(name: str) -> str:
    return "mysql" if name == "mariadb" else name


def admin_connect(name: str, s: dict):
    if name == "postgresql":
        import pg8000.dbapi
        return pg8000.dbapi.connect(user=s["user"], password=s["password"], host=s["host"], port=s["port"], database=s["database"])
    if name in ("mysql", "mariadb"):
        import pymysql
        return pymysql.connect(host=s["host"], port=s["port"], user=s["user"], password=s["password"], database=s["database"], autocommit=True)
    if name == "sqlserver":
        import pytds
        return pytds.connect(server=s["host"], port=s["port"], user=s["user"], password=s["password"], database=s["database"], autocommit=True)
    import oracledb
    return oracledb.connect(user=s["user"], password=s["password"], host=s["host"], port=s["port"], service_name=s["database"])


NOW = datetime.now(timezone.utc).replace(microsecond=0)


def _ts(name: str, dt: datetime) -> str:
    naive = dt.astimezone(timezone.utc).replace(tzinfo=None).isoformat(sep=" ", timespec="milliseconds")
    if name == "postgresql":
        return f"TIMESTAMPTZ '{dt.isoformat()}'"
    if name == "sqlserver":
        return f"CAST('{naive.replace(' ', 'T')}' AS DATETIME2)"
    if name == "oracle":
        return f"TIMESTAMP '{naive}'"
    return f"'{naive}'"


def setup(name: str, s: dict) -> str:
    """Creates the tables and rows; returns the schema name the connector sees."""
    con = admin_connect(name, s)
    cur = con.cursor()
    schema = {"postgresql": "plant", "sqlserver": "plant", "mysql": s["database"], "mariadb": s["database"],
              "oracle": s["user"].upper()}[name]
    t = (lambda x: f"plant.{x}") if name in ("postgresql", "sqlserver") else (lambda x: x)
    dbl = {"postgresql": "DOUBLE PRECISION", "mysql": "DOUBLE", "mariadb": "DOUBLE", "sqlserver": "FLOAT", "oracle": "BINARY_DOUBLE"}[name]
    txt = {"oracle": "VARCHAR2(200)"}.get(name, "VARCHAR(200)")
    ts = {"postgresql": "TIMESTAMPTZ", "mysql": "DATETIME(3)", "mariadb": "DATETIME(3)", "sqlserver": "DATETIME2(3)", "oracle": "TIMESTAMP(3)"}[name]
    boolean = {"postgresql": "BOOLEAN", "sqlserver": "BIT", "oracle": "NUMBER(1)"}.get(name, "TINYINT(1)")
    ident = {"postgresql": "SERIAL", "mysql": "INT AUTO_INCREMENT", "mariadb": "INT AUTO_INCREMENT", "sqlserver": "INT IDENTITY",
             "oracle": "NUMBER GENERATED ALWAYS AS IDENTITY"}[name]
    stmts = []
    if name == "postgresql":
        stmts.append("DROP SCHEMA IF EXISTS plant CASCADE")
        stmts.append("CREATE SCHEMA plant")
    elif name == "sqlserver":
        for tb in ("events", "tag_values", "tanks"):
            stmts.append(f"IF OBJECT_ID('plant.{tb}') IS NOT NULL DROP TABLE plant.{tb}")
        stmts.append("IF SCHEMA_ID('plant') IS NULL EXEC('CREATE SCHEMA plant')")
    else:
        for tb in ("events", "tag_values", "tanks"):
            stmts.append(f"BEGIN EXECUTE IMMEDIATE 'DROP TABLE {tb}'; EXCEPTION WHEN OTHERS THEN NULL; END;" if name == "oracle"
                         else f"DROP TABLE IF EXISTS {tb}")
    stmts += [
        f"CREATE TABLE {t('tanks')} (id INT PRIMARY KEY, name {txt}, level_m {dbl}, temp_c NUMERIC(6,2), running {boolean}, "
        f"note {txt}, updated_at {ts})",
        f"CREATE TABLE {t('tag_values')} (tag VARCHAR(64) PRIMARY KEY, value {dbl}, quality INT, ts {ts})",
        f"CREATE TABLE {t('events')} (id {ident} PRIMARY KEY, ts {ts}, tag VARCHAR(64), value {dbl}, message {txt})",
        f"INSERT INTO {t('tanks')} (id, name, level_m, temp_c, running, note, updated_at) VALUES "
        f"(1, 'Tank 1', 3.25, 21.50, 1, NULL, {_ts(name, NOW)})".replace(", 1, NULL", ", TRUE, NULL" if name == "postgresql" else ", 1, NULL"),
    ]
    for tag, v, q in (("FIC101.PV", 42.5, 192), ("TIC102.PV", 81.25, 192), ("PIC103.PV", 6.1, 0)):
        stmts.append(f"INSERT INTO {t('tag_values')} (tag, value, quality, ts) VALUES ('{tag}', {v}, {q}, {_ts(name, NOW - timedelta(seconds=5))})")
    for i, (tag, v) in enumerate((("TIC102.PV", 80.0), ("TIC102.PV", 80.5), ("FIC101.PV", 41.0))):
        stmts.append(f"INSERT INTO {t('events')} (ts, tag, value, message) VALUES ({_ts(name, NOW - timedelta(minutes=30 - i))}, '{tag}', {v}, 'sample {i}')")
    if name == "postgresql":
        stmts.append("CREATE FUNCTION plant.sneaky() RETURNS INT AS $$ BEGIN INSERT INTO plant.events (ts, tag, value, message) "
                     "VALUES (now(), 'X', 0, 'sneaky'); RETURN 1; END $$ LANGUAGE plpgsql")
    if name in ("mysql", "mariadb"):
        stmts.append("DROP FUNCTION IF EXISTS sneaky")
        stmts.append("SET GLOBAL log_bin_trust_function_creators = 1")
        stmts.append("CREATE FUNCTION sneaky() RETURNS INT MODIFIES SQL DATA BEGIN INSERT INTO events (ts, tag, value, message) "
                     "VALUES (NOW(3), 'X', 0, 'sneaky'); RETURN 1; END")
    for st in stmts:
        try:
            cur.execute(st)
        except Exception as exc:                                 # noqa: BLE001
            if "log_bin_trust_function_creators" not in st:
                raise RuntimeError(f"{name}: {st[:80]}: {exc}") from None
    con.commit()
    con.close()
    return schema


def execute(name: str, s: dict, sql: str) -> list:
    con = admin_connect(name, s)
    cur = con.cursor()
    cur.execute(sql)
    rows = cur.fetchall() if cur.description else []
    con.commit()
    con.close()
    return rows


def add_event(name: str, s: dict, tag: str, value: float, when: datetime) -> None:
    t = "plant.events" if name in ("postgresql", "sqlserver") else "events"
    execute(name, s, f"INSERT INTO {t} (ts, tag, value, message) VALUES ({_ts(name, when)}, '{tag}', {value}, 'new')")


def table_name(name: str, tb: str) -> str:
    return f"plant.{tb}" if name in ("postgresql", "sqlserver") else tb
