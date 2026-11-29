"""Read-only check of user SQL (spec 15.11): one SELECT (or WITH … SELECT) statement, nothing that writes, locks,
runs procedures, reads server files or changes the session. Comments, string literals and quoted identifiers are
removed before the check, so keywords inside them do not count, and nothing can hide behind them.

This is the first of three layers: the connector also runs every query inside a read-only transaction where the
engine has one (PostgreSQL, MySQL / MariaDB, Oracle) and always rolls back; and the spec asks for a database
account with read rights only (db_datareader, SELECT grants).
"""
from __future__ import annotations

import re

# The query must start with SELECT or WITH and be one statement, so statements such as DROP or EXEC cannot run on
# their own. What remains dangerous inside one SELECT: data-changing CTEs and SELECT … INTO, row locks, linked-server
# and file access, and functions with side effects. Only those words are refused, so ordinary column names such as
# load, comment or status keep working.
WRITE_OR_DDL = {"INSERT", "UPDATE", "DELETE", "MERGE", "UPSERT", "INTO", "OUTFILE", "DUMPFILE", "DROP", "ALTER",
                "CREATE", "TRUNCATE", "GRANT", "REVOKE"}
PROCEDURAL = {"EXEC", "EXECUTE", "CALL", "WAITFOR"}
SESSION_AND_ADMIN = {"OPENROWSET", "OPENQUERY", "OPENDATASOURCE", "SHUTDOWN", "KILL"}
FUNCTIONS = {"NEXTVAL", "SETVAL", "SET_CONFIG", "PG_SLEEP", "PG_SLEEP_FOR", "PG_SLEEP_UNTIL", "PG_TERMINATE_BACKEND",
             "PG_CANCEL_BACKEND", "PG_RELOAD_CONF", "PG_ROTATE_LOGFILE", "PG_READ_FILE", "PG_READ_BINARY_FILE",
             "PG_LS_DIR", "PG_STAT_FILE", "PG_FILE_WRITE", "LO_IMPORT", "LO_EXPORT", "LO_UNLINK", "LO_CREATE",
             "DBLINK", "DBLINK_EXEC", "PG_ADVISORY_LOCK", "PG_ADVISORY_XACT_LOCK", "PG_TRY_ADVISORY_LOCK",
             "TXID_CURRENT", "PG_CURRENT_XACT_ID", "SLEEP", "BENCHMARK", "LOAD_FILE", "GET_LOCK", "RELEASE_LOCK",
             "RELEASE_ALL_LOCKS", "SYS_EXEC", "SYS_EVAL", "MASTER_POS_WAIT"}
PREFIXES = ("XP_", "SP_", "DBMS_", "UTL_", "SYS_EXEC")
PHRASES = [r"\bFOR\s+(NO\s+KEY\s+)?UPDATE\b", r"\bFOR\s+(KEY\s+)?SHARE\b", r"\bLOCK\s+IN\s+SHARE\s+MODE\b"]
FORBIDDEN = WRITE_OR_DDL | PROCEDURAL | SESSION_AND_ADMIN | FUNCTIONS


class SqlRejected(ValueError):
    def __init__(self, reason: str, word: str = ""):
        self.reason, self.word = reason, word
        super().__init__(reason)


def strip(sql: str, engine: str = "") -> str:
    """SQL without comments; string literals become '' and quoted identifiers become IDENT."""
    out, i, n = [], 0, len(sql)
    while i < n:
        c, nxt = sql[i], sql[i + 1] if i + 1 < n else ""
        if c == "-" and nxt == "-" or (c == "#" and engine == "mysql"):
            j = sql.find("\n", i)
            i = n if j < 0 else j
            out.append(" ")
        elif c == "/" and nxt == "*":
            depth, i = 1, i + 2
            while i < n and depth:
                if sql.startswith("/*", i):
                    depth, i = depth + 1, i + 2
                elif sql.startswith("*/", i):
                    depth, i = depth - 1, i + 2
                else:
                    i += 1
            if depth:
                raise SqlRejected("a /* comment is not closed")
            out.append(" ")
        elif c == "'" or (c in "eEnN" and nxt == "'" and (i == 0 or not (sql[i - 1].isalnum() or sql[i - 1] == "_"))):
            i += 1 if c == "'" else 2
            while True:
                if i >= n:
                    raise SqlRejected("a ' string is not closed")
                if sql[i] == "\\" and engine == "mysql":
                    i += 2
                    continue
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            out.append("''")
        elif c == "$" and engine in ("postgresql", ""):
            m = re.match(r"\$([A-Za-z_][A-Za-z0-9_]*)?\$", sql[i:])
            if not m or (i and (sql[i - 1].isalnum() or sql[i - 1] == "_")):
                out.append(c)
                i += 1
                continue
            end = sql.find(m.group(0), i + len(m.group(0)))
            if end < 0:
                raise SqlRejected("a $$ string is not closed")
            i = end + len(m.group(0))
            out.append("''")
        elif c in '"`[':
            close = {'"': '"', "`": "`", "[": "]"}[c]
            if c == "[" and engine not in ("sqlserver", ""):
                out.append(c)
                i += 1
                continue
            i += 1
            while True:
                if i >= n:
                    raise SqlRejected(f"a {c} quoted name is not closed")
                if sql[i] == close:
                    if i + 1 < n and sql[i + 1] == close:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            out.append(" IDENT ")
        else:
            out.append(c)
            i += 1
    return "".join(out)


def check(sql: str, engine: str = "") -> None:
    """Raises SqlRejected unless sql is one read-only query."""
    body = strip(sql, engine).strip()
    while body.endswith(";"):
        body = body[:-1].rstrip()
    if ";" in body:
        raise SqlRejected("only one statement is allowed (remove the ';')", ";")
    words = re.findall(r"[A-Za-z_][A-Za-z0-9_$#@]*", body)
    if not words or words[0].upper() not in ("SELECT", "WITH"):
        raise SqlRejected(f"only SELECT queries are allowed (this starts with {words[0].upper() if words else 'nothing'})",
                          words[0].upper() if words else "")
    upper = body.upper()
    for p in PHRASES:
        m = re.search(p, upper)
        if m:
            phrase = " ".join(m.group(0).split())
            raise SqlRejected(f"'{phrase}' locks rows: not allowed", phrase)
    for w in words:
        u = w.upper()
        if u in FORBIDDEN or u.startswith(PREFIXES):
            raise SqlRejected(f"'{w}' is not allowed in a read-only query (quote it if it is a column name)", u)


def uses_since(sql: str, engine: str = "") -> bool:
    """True when the query has the :since marker (outside literals, not a ::cast)."""
    return bool(re.search(r"(?<![:\w]):since\b", strip(sql, engine)))
