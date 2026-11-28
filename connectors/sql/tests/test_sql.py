"""SQL connector tests: the read-only SQL check, engine builders, and end-to-end runs against real databases
(PostgreSQL, MySQL, MariaDB, SQL Server, Oracle; each when its OPCARE_SQL_<ENGINE> variable is set — see dbsetup.py;
CI job "sql-interop" starts all five as service containers, test-only), with every published message checked
against the schemas.

Run from the repository root:  python -m pytest connectors/sql/tests -q
"""
import asyncio
import pathlib
import sys
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/sql", "connectors/sql/tests"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

import dbsetup  # noqa: E402
from opcare_connector_sdk import ALLOW, ConnectorError, ReadOnlyGuard  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from sql_connector import SqlConnector  # noqa: E402
from sql_connector import engines, sqlcheck  # noqa: E402

SITE = "hq-cairo"


# ===================================================================== unit tests
ACCEPTED = [
    ("SELECT TOP 1 * FROM dbo.Tanks ORDER BY ts DESC", "sqlserver"),
    ("select load, comment, status, case when a > 1 then 'x' end as c from t", ""),
    ("WITH last AS (SELECT * FROM h WHERE ts > :since) SELECT * FROM last;", "postgresql"),
    ("SELECT 'DROP TABLE x; DELETE' AS s FROM t -- delete everything\n", ""),
    ('SELECT "update", "into" FROM t', "postgresql"),
    ("SELECT [Delete], [Exec] FROM t", "sqlserver"),
    ("SELECT `insert` FROM t", "mysql"),
    ("SELECT x::text FROM t WHERE ts > :since", "postgresql"),
    ("SELECT $tag$;DROP$tag$ AS s FROM t", "postgresql"),
    ("/* report */ SELECT a FROM t /* nested /* comment */ */", "postgresql"),
    ("(SELECT 1)", ""),
]
REFUSED = [
    ("DELETE FROM t", "", "only SELECT"),
    ("SELECT * FROM t; DROP TABLE t", "", "one statement"),
    ("WITH d AS (DELETE FROM t RETURNING *) SELECT * FROM d", "postgresql", "DELETE"),
    ("SELECT * INTO newt FROM t", "sqlserver", "INTO"),
    ("SELECT * FROM t FOR UPDATE", "postgresql", "FOR UPDATE"),
    ("SELECT * FROM t FOR NO KEY UPDATE", "postgresql", "UPDATE"),
    ("SELECT * FROM t LOCK IN SHARE MODE", "mysql", "LOCK IN SHARE MODE"),
    ("SELECT nextval('s')", "postgresql", "NEXTVAL"),
    ("SELECT pg_sleep(10)", "postgresql", "PG_SLEEP"),
    ("SELECT * FROM OPENROWSET('SQLNCLI', 'x', 'y')", "sqlserver", "OPENROWSET"),
    ("SELECT dbms_pipe.receive_message('x') FROM dual", "oracle", "DBMS_PIPE"),
    ("SELECT utl_http.request('http://x') FROM dual", "oracle", "UTL_HTTP"),
    ("SELECT * FROM t INTO OUTFILE '/tmp/x'", "mysql", "INTO"),
    ("SELECT load_file('/etc/passwd')", "mysql", "LOAD_FILE"),
    ("EXEC xp_cmdshell 'dir'", "sqlserver", "only SELECT"),
    ("SELECT 1 /* never closed", "", "not closed"),
    ("SELECT 'x", "", "not closed"),
    ("SELECT 'a\\\\'; DELETE FROM t", "mysql", "one statement"),            # MySQL: \\ ends in a backslash, the string closes
    ("SELECT 'a\\'; DELETE FROM t; -- '", "postgresql", "one statement"),   # standard strings: \ is not an escape
    ("UPDATE t SET a = 1", "", "only SELECT"),
]


def test_sql_check_accepts_reads_and_refuses_everything_else():
    for sql, eng in ACCEPTED:
        sqlcheck.check(sql, eng)
    for sql, eng, why in REFUSED:
        with pytest.raises(sqlcheck.SqlRejected) as e:
            sqlcheck.check(sql, eng)
        assert why.lower() in str(e.value).lower(), (sql, str(e.value))
    assert sqlcheck.uses_since("SELECT * FROM h WHERE ts > :since")
    assert not sqlcheck.uses_since("SELECT x::since FROM t") and not sqlcheck.uses_since("SELECT ':since' FROM t")


def test_engine_builders_and_guard():
    g = ReadOnlyGuard("sql", ALLOW["sql"])
    cfg = {"engine": "x", "host": "h", "database": "d", "username": "u"}
    ms = engines.SqlServer({**cfg, "engine": "sqlserver"}, "p", g)
    assert ms.first_rows("dbo", "Tank]s", 1, "ts") == "SELECT TOP 1 * FROM [dbo].[Tank]]s] ORDER BY [ts] DESC"
    assert engines.Postgres({**cfg, "engine": "postgresql"}, "p", g).first_rows("plant", 'we"ird', 1) == \
        'SELECT * FROM "plant"."we""ird" LIMIT 1'
    assert engines.MySql({**cfg, "engine": "mysql"}, "p", g).q("a`b") == "`a``b`"
    assert engines.Oracle({**cfg, "engine": "oracle"}, "p", g).first_rows("APP", "T", 1) == 'SELECT * FROM "APP"."T" FETCH FIRST 1 ROWS ONLY'
    assert engines.Engine.lit("O'Brien") == "'O''Brien'"
    since = datetime(2026, 11, 28, 10, 0, 0, 250000, tzinfo=timezone.utc)
    assert ms.bind_since("SELECT * FROM e WHERE ts > :since", since, timezone.utc)[0] == \
        "SELECT * FROM e WHERE ts > CAST('2026-11-28T10:00:00.250' AS DATETIME2)"
    blocked = []
    guard = ReadOnlyGuard("sql", ALLOW["sql"], on_block=blocked.append)
    eng = engines.Postgres({**cfg, "engine": "postgresql"}, "p", guard)
    for kind in ("INSERT", "EXEC", "COMMIT", "DDL"):
        with pytest.raises(ConnectorError) as e:
            eng.run("SELECT 1", kind=kind)
        assert e.value.code == "OP_FORBIDDEN"
    assert blocked == ["INSERT", "EXEC", "COMMIT", "DDL"]
    assert ALLOW["sql"] == {"CONNECT", "SESSION_READ_ONLY", "SELECT", "CATALOG", "ROLLBACK"}


def test_validation():
    bad = {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "s", "type": "sql", "name": "x", "enabled": True,
           "connection": {"engine": "postgresql", "host": "h", "database": "d", "username": "u", "password_ref": "p",
                          "time_zone": "Mars/Base"},
           "acquisition": {"queries": [{"id": "a", "sql": "DELETE FROM t"}, {"id": "n", "sql": "SELECT * FROM t", "shape": "narrow"},
                                       {"id": "h", "sql": "SELECT * FROM e", "shape": "history", "time_column": "ts"}]},
           "points": [{"tag_id": "hq-cairo.s.x", "address": {"query": "zz", "column": "c"}, "data_type": "float"},
                      {"tag_id": "hq-cairo.s.y", "address": {"query": "n", "column": "v"}, "data_type": "float"},
                      {"tag_id": "hq-cairo.s.z", "address": {"query": "h"}, "data_type": "float"}]}
    errs = asyncio.run(SqlConnector().validate(bad))
    for frag in ("IANA time zone", "only SELECT", "needs key_column", "needs :since", "unknown query 'zz'", "set the point's key",
                 "set the point's column"):
        assert any(frag in e for e in errs), (frag, errs)


# ===================================================================== end to end against real databases
def engines_available():
    return [pytest.param(n, marks=pytest.mark.skipif(dbsetup.settings(n) is None,
                                                     reason=f"{dbsetup.ENGINES[n]} not set (CI job sql-interop)"))
            for n in dbsetup.ENGINES]


def cfg(name: str, s: dict, schema: str, queries=None, points=None) -> dict:
    t = lambda x: dbsetup.table_name(name, x)  # noqa: E731
    first = {"sqlserver": f"SELECT TOP 1 * FROM {t('tanks')} ORDER BY updated_at DESC",
             "oracle": f"SELECT * FROM {t('tanks')} ORDER BY updated_at DESC FETCH FIRST 1 ROWS ONLY"}.get(
        name, f"SELECT * FROM {t('tanks')} ORDER BY updated_at DESC LIMIT 1")
    qs = queries or [
        {"id": "tank", "sql": first, "shape": "wide", "time_column": "updated_at"},
        {"id": "tags", "sql": f"SELECT tag, value, quality, ts FROM {t('tag_values')}", "shape": "narrow", "key_column": "tag",
         "value_column": "value", "time_column": "ts", "quality_column": "quality"},
        {"id": "events", "sql": f"SELECT ts, tag, value, message FROM {t('events')} WHERE ts > :since ORDER BY ts",
         "shape": "history", "key_column": "tag", "value_column": "value", "time_column": "ts", "history_backfill_s": 7200},
    ]
    pts = points or [
        ("level", {"query": "tank", "column": "level_m"}, "float"), ("temp", {"query": "tank", "column": "TEMP_C"}, "float"),
        ("running", {"query": "tank", "column": "running"}, "bool"), ("name", {"query": "tank", "column": "name"}, "string"),
        ("note", {"query": "tank", "column": "note"}, "string"), ("nocol", {"query": "tank", "column": "nope"}, "float"),
        ("fic", {"query": "tags", "key": "FIC101.PV"}, "float"), ("pic", {"query": "tags", "key": "PIC103.PV"}, "float"),
        ("missing", {"query": "tags", "key": "XX999.PV"}, "float"),
        ("tic-hist", {"query": "events", "key": "TIC102.PV"}, "float"), ("msg", {"query": "events", "column": "message"}, "string"),
    ]
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "sql", "name": f"{name} plant",
            "enabled": True,
            "connection": {"engine": dbsetup.engine_of(name), "host": s["host"], "port": s["port"], "database": s["database"],
                           "username": s["user"], "password_ref": "db-pw", "time_zone": "UTC", "query_timeout_s": 20},
            "acquisition": {"batch_max_ms": 100, "default_scan_ms": 500, "queries": qs},
            "points": [{"tag_id": f"hq-cairo.db.{n}", "address": a, "data_type": d} for n, a, d in pts]}


@pytest.mark.parametrize("name", engines_available())
def test_end_to_end_against_real_database(name):
    s = dbsetup.settings(name)
    schema = dbsetup.setup(name, s)

    async def run():
        async with Harness(SqlConnector(), site=SITE, secrets={"db-pw": s["password"]}) as h:
            conf = cfg(name, s, schema)
            h.config(conf)
            await h.wait_for(lambda: h.rt.state == "running", timeout=30, what="running")
            await h.wait_for(lambda: len(h.mq.latest()) == 11, timeout=30, what="11 tags")
            # Oracle refuses a read-only transaction on a table created moments before (ORA-01466) until its
            # snapshot is newer than the table: the first scan can fail; the next ones read normally
            rejected = lambda: [e["message"] for e in h.mq.msgs("event") if e["type"] == "config.rejected"]  # noqa: E731
            try:
                await h.wait_for(lambda: h.mq.latest()["hq-cairo.db.level"].get("v") == 3.25
                                 and h.mq.latest()["hq-cairo.db.fic"].get("v") == 42.5, timeout=30, what="good values")
            except AssertionError:
                raise AssertionError((h.mq.latest()["hq-cairo.db.level"], h.mq.latest()["hq-cairo.db.fic"], rejected())) from None
            v = h.mq.latest()
            assert v["hq-cairo.db.level"]["v"] == 3.25 and v["hq-cairo.db.temp"]["v"] == 21.5
            assert v["hq-cairo.db.running"]["v"] is True and v["hq-cairo.db.name"]["v"] == "Tank 1"
            assert v["hq-cairo.db.level"]["ts"].startswith(dbsetup.NOW.strftime("%Y-%m-%dT%H:%M:%S"))
            assert v["hq-cairo.db.note"]["q"] == 0 and v["hq-cairo.db.note"]["f"] == ["NULL"]
            assert v["hq-cairo.db.nocol"]["q"] == 4 and v["hq-cairo.db.nocol"]["f"] == ["NO_COLUMN"]
            assert v["hq-cairo.db.fic"]["v"] == 42.5 and v["hq-cairo.db.fic"]["q"] == 192, \
                (v["hq-cairo.db.fic"], [e["message"] for e in h.mq.msgs("event") if e["type"] == "config.rejected"])
            assert v["hq-cairo.db.pic"]["q"] == 0                                         # quality column says bad
            assert v["hq-cairo.db.missing"]["f"] == ["NOT_FOUND"]
            hist = [x for b in h.mq.msgs("data") for x in b["values"] if x["t"] == "hq-cairo.db.tic-hist" and x["q"] == 192]
            assert [x["v"] for x in hist[:2]] == [80.0, 80.5] and hist[0]["ts"] < hist[1]["ts"]   # all rows, in time order
            # new rows of the history table arrive once, with their own time
            when = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=1)
            dbsetup.add_event(name, s, "TIC102.PV", 85.75, when)
            await h.wait_for(lambda: h.mq.latest()["hq-cairo.db.tic-hist"]["v"] == 85.75, timeout=20, what="new history row")
            assert h.mq.latest()["hq-cairo.db.tic-hist"]["ts"] == when.strftime("%Y-%m-%dT%H:%M:%S.000Z")
            await asyncio.sleep(1.5)
            count = sum(1 for b in h.mq.msgs("data") for x in b["values"] if x["t"] == "hq-cairo.db.tic-hist" and x["v"] == 85.75)
            assert count == 1                                                              # not again on later runs
            dbsetup.execute(name, s, f"UPDATE {dbsetup.table_name(name, 'tanks')} SET level_m = 3.5")
            await h.wait_for(lambda: h.mq.latest()["hq-cairo.db.level"]["v"] == 3.5, timeout=20, what="changed level")

            res = (await h.admin("read_now", {"tag_ids": ["hq-cairo.db.fic", "hq-cairo.db.level"]}))["result"]
            assert [(x["v"], x["q"]) for x in res["values"]] == [(42.5, 192), (3.5, 192)]
            unsaved = (await h.admin("read_now", {"addresses": [{"address": {"query": "tags", "key": "TIC102.PV"}, "data_type": "float"}]}))["result"]
            assert unsaved["values"][0]["v"] == 81.25 and "address" in unsaved["values"][0]
            t = (await h.admin("test_connection", {}))["result"]["devices"][0]
            assert t["ok"] and t["info"]["tables"] >= 3 and len(t["info"]["queries"]) == 3, t
            schemas = (await h.admin("browse", {}))["result"]["items"]
            assert schema.lower() in [i["name"].lower() for i in schemas]
            real = next(i["path"] for i in schemas if i["name"].lower() == schema.lower())
            tables = (await h.admin("browse", {"path": real}))["result"]["items"]
            tank = next(i for i in tables if i["name"].lower() == "tanks")
            cols = (await h.admin("browse", {"path": tank["path"]}))["result"]["items"]
            lvl = next(i for i in cols if i["name"].lower() == "level_m")
            assert lvl["data_type"] == "float" and lvl["info"]["sample"] == "3.5" and lvl["query"]["time_column"].lower() == "updated_at"
            assert h.schema_errors() == []
        assert h.schema_errors() == []
    asyncio.run(run())

    if dbsetup.engine_of(name) in ("postgresql", "mysql"):
        # second layer: a function that writes is stopped by the read-only transaction
        async def sneaky():
            fn = "plant.sneaky()" if name == "postgresql" else "sneaky()"
            conf = cfg(name, s, schema, queries=[{"id": "x", "sql": f"SELECT {fn} AS v"}],
                       points=[("x", {"query": "x", "column": "v"}, "int")])
            async with Harness(SqlConnector(), site=SITE, secrets={"db-pw": s["password"]}) as h:
                h.config(conf)
                await h.wait_for(lambda: len(h.mq.latest()) == 1, timeout=30, what="sneaky result")
                assert h.mq.latest()["hq-cairo.db.x"]["f"] == ["QUERY_ERROR"]
                assert any("read-only" in e["message"].lower() or "read only" in e["message"].lower()
                           for e in h.mq.msgs("event") if e["type"] == "config.rejected")
        asyncio.run(sneaky())
        assert dbsetup.execute(name, s, f"SELECT COUNT(*) FROM {dbsetup.table_name(name, 'events')} WHERE message = 'sneaky'")[0][0] == 0

    # wrong password: AUTH_FAILED, values 24
    async def wrong():
        c = SqlConnector()
        c.secret = lambda ref: "not-the-password"
        res = (await c.test_connection(cfg(name, s, schema)))["devices"][0]
        assert res["error"]["code"] == "AUTH_FAILED", res
    asyncio.run(wrong())
