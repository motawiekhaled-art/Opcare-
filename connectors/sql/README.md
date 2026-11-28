# SQL database connector (`sql`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.11 (draft.7). Reads values from **Microsoft SQL Server,
PostgreSQL / TimescaleDB, MySQL / MariaDB and Oracle** with read-only queries: historian and SCADA archive tables,
MES and batch records, laboratory (LIMS) results, ERP and maintenance (CMMS) tables, energy-management databases.

Pure-Python drivers, all free for commercial use, so the image needs no vendor client and no ODBC driver:
pg8000 (BSD-3-Clause), PyMySQL (MIT), python-tds (MIT), python-oracledb in thin mode (Apache-2.0 / UPL-1.0).

| File | Content |
|---|---|
| `sqlcheck.py` | Read-only check of every query: one `SELECT` / `WITH` statement; comments, literals and quoted names are removed first (engine-aware: `$$`, `[x]`, backticks, MySQL backslash escapes), then writes, DDL, `INTO`, row locks, procedures, linked-server and file access and side-effect functions are refused |
| `engines.py` | One class per engine: read-only session and transaction, statement time-out, time zone, catalog queries, row limits, `:since` binding |
| `connector.py` | The connector: query scheduling, the three shapes, history high-water marks in `/data`, browse, test_connection, read_now |

**Query shapes** (`acquisition.queries[]`):

- `wide` — one row (the first, or the row whose `key_column` equals the point's `key`); each point names a column.
- `narrow` — tag / value tables: `key_column` holds the tag, `value_column` the value; each point has a `key`.
- `history` — rows newer than `:since` (`WHERE ts > :since`), all published in time order with their own time
  stamps; the newest time is kept in `/data`, so a restart neither repeats nor loses rows (`history_backfill_s`
  for the first run).

`time_column` gives the values the database's time stamps (naive times are in `time_zone`); `quality_column`
accepts OPC codes (192, 0, 64 …) or the words good / bad / uncertain.

- **Read-only (spec 12 and 15.11), three layers:** `sqlcheck` on every run, not only at configuration time; a
  read-only transaction where the engine has one (PostgreSQL, MySQL / MariaDB, Oracle — so even a function that
  writes fails) with a rollback after every query on every engine; and the spec asks for an account with read
  rights only (`db_datareader`, `SELECT` grants).
- **Quality:** a failing query sets its points to 4 with `QUERY_ERROR` and one `config.rejected` event; `NULL`
  gives 0, a missing key `NOT_FOUND`, a missing column `NO_COLUMN`; a lost connection gives 24 and reconnects
  with back-off (30 s at least after a refused login, so accounts are not locked).

Tests: `python -m pytest connectors/sql/tests -q` — the SQL check (accepted and refused queries), engine
builders, the guard, validation, and end-to-end runs against every engine whose `OPCARE_SQL_<ENGINE>` variable is
set (`tests/dbsetup.py`). The CI job *sql-interop* runs them against PostgreSQL with TimescaleDB, MySQL 8,
MariaDB 11, SQL Server 2022 and Oracle Database Free 23 containers (test-only).
