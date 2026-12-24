"""One real rollback of the host's updater (deploy/updater.py, step 8.3) against TimescaleDB: backup with pg_dump,
a "new version" that migrates and writes, then the rollback: restore into opcare_restore, the swap in one
transaction while TimescaleDB's background workers run, restore mode ended after it.

It runs where CI's TimescaleDB service container is reachable with docker (the Linux job); elsewhere it is skipped.
The database tools run inside that container, as on a customer's server (docker compose exec db …).

Run from the repository root:  python -m pytest platform/tests/test_updater_real_db.py -q
"""
import importlib.util
import os
import pathlib
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("updater_real", ROOT / "deploy" / "updater.py")
upd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(upd)


def _container() -> str | None:
    if not os.environ.get("OPCARE_TEST_PG_DSN") or not shutil.which("docker"):
        return None
    try:
        out = subprocess.run(["docker", "ps", "-q", "--filter", "ancestor=timescale/timescaledb:latest-pg16"],
                             capture_output=True, text=True, timeout=20).stdout.split()
    except (OSError, subprocess.SubprocessError):
        return None
    return out[0] if out else None


CID = _container()
pytestmark = pytest.mark.skipif(not CID, reason="needs CI's TimescaleDB service container (docker) and OPCARE_TEST_PG_DSN")


class DockerHost(upd.Host):
    """docker compose exec -T db <tool> … becomes docker exec -i <the service container> <tool> …; the
    platform's own containers are not there, so stop and up do nothing."""

    def run(self, *cmd, out=None, stdin=None, check=True):
        c = list(cmd)
        if "exec" in c and "db" in c:
            tool = c[c.index("db") + 1:]
            argv = ["docker", "exec", "-i", CID, *tool]
        elif "stop" in c or "up" in c:
            return ""
        else:
            argv = c
        src = open(stdin, "rb") if stdin else None
        try:
            p = subprocess.run(argv, stdin=src, stdout=out or subprocess.PIPE, stderr=subprocess.PIPE, timeout=300)
        finally:
            if src:
                src.close()
        if check and p.returncode:
            raise subprocess.CalledProcessError(p.returncode, argv, stderr=p.stderr)
        return "" if out else p.stdout.decode()


def psql(db: str, q: str, user: str = "opcare") -> str:
    return subprocess.run(["docker", "exec", "-i", CID, "psql", "-U", user, "-d", db, "-v", "ON_ERROR_STOP=1", "-tAc", q],
                          check=True, capture_output=True, text=True, timeout=120).stdout.strip()


def test_a_real_rollback_on_timescaledb(tmp_path):
    for q in ("DO $$BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'opcare') THEN CREATE ROLE opcare LOGIN SUPERUSER; END IF; END$$;",):
        psql("postgres", q, "postgres")
    for name in psql("postgres", "SELECT datname FROM pg_database WHERE datname = 'opcare' OR datname LIKE 'opcare\\_restore' OR datname LIKE 'opcare\\_failed\\_%'",
                     "postgres").split():
        psql("postgres", f"DROP DATABASE IF EXISTS {name} WITH (FORCE)", "postgres")
    psql("postgres", "CREATE DATABASE opcare OWNER opcare", "postgres")
    # version 1.0.0's database: schema 17, a hypertable with a day of readings
    psql("opcare", "CREATE EXTENSION IF NOT EXISTS timescaledb; CREATE TABLE schema_version (version int); INSERT INTO schema_version VALUES (17);"
                   "CREATE TABLE readings (ts timestamptz NOT NULL, tag text, v double precision);"
                   "SELECT create_hypertable('readings', 'ts', chunk_time_interval => interval '1 hour');"
                   "INSERT INTO readings SELECT now() - g * interval '1 minute', 'gc.ps1.p1.flow', g FROM generate_series(1, 1440) g;")
    d = tmp_path / "deploy"
    (d / "updates").mkdir(parents=True)
    (d / ".env").write_text("OPCARE_VERSION=1.0.0\n")
    u = upd.Updater(d, DockerHost(d), wait_s=1, state=tmp_path / "state")
    u.prepare()
    schema = u.schema()
    assert schema == 17
    dump = u.backup("1.0.0")
    # "1.0.1" migrates and writes, then fails its health check: roll back
    psql("opcare", "UPDATE schema_version SET version = 18; ALTER TABLE readings ADD COLUMN q int;"
                   "INSERT INTO readings SELECT now(), 'written.by.1.0.1', 1, 0 FROM generate_series(1, 10);")
    u.healthy_on = lambda version: True
    assert u.rollback("1.0.0", dump, schema), u.log
    # the database is 1.0.0's again, with TimescaleDB out of restore mode and its hypertable working
    assert psql("opcare", "SELECT version FROM schema_version") == "17"
    assert psql("opcare", "SELECT count(*) FROM readings") == "1440"
    assert psql("opcare", "SELECT count(*) FROM information_schema.columns WHERE table_name = 'readings' AND column_name = 'q'") == "0"
    assert psql("opcare", "SHOW timescaledb.restoring") == "off"
    psql("opcare", "INSERT INTO readings VALUES (now(), 'after.rollback', 1)")
    assert psql("opcare", "SELECT count(*) FROM timescaledb_information.hypertables WHERE hypertable_name = 'readings'") == "1"
    # what 1.0.1 left is kept for the admin, and nothing half-done remains
    kept = psql("postgres", "SELECT datname FROM pg_database WHERE datname LIKE 'opcare\\_failed\\_%'", "postgres").split()
    assert len(kept) == 1 and psql(kept[0], "SELECT version FROM schema_version") == "18"
    assert psql("postgres", "SELECT count(*) FROM pg_database WHERE datname = 'opcare_restore'", "postgres") == "0"
    assert "OPCARE_VERSION=1.0.0" in (d / ".env").read_text()
    for name in kept + ["opcare"]:
        psql("postgres", f"DROP DATABASE IF EXISTS {name} WITH (FORCE)", "postgres")


def test_the_restore_drill_on_timescaledb(tmp_path):
    """deploy/restore_drill.py: a fresh backup restored into opcare_drill and checked; the live database untouched;
    a damaged dump fails the drill."""
    import sys
    sys.path.insert(0, str(ROOT / "deploy"))
    import restore_drill
    psql("postgres", "DO $$BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'opcare') THEN CREATE ROLE opcare LOGIN SUPERUSER; END IF; END$$;", "postgres")
    psql("postgres", "DROP DATABASE IF EXISTS opcare WITH (FORCE)", "postgres")
    psql("postgres", "CREATE DATABASE opcare OWNER opcare", "postgres")
    psql("opcare", "CREATE EXTENSION IF NOT EXISTS timescaledb; CREATE TABLE schema_version (version int); INSERT INTO schema_version VALUES (17);"
                   "CREATE TABLE users (username text); INSERT INTO users VALUES ('admin'), ('op1');"
                   "CREATE TABLE assets (asset_id text); INSERT INTO assets SELECT 'a' || g FROM generate_series(1, 40) g;"
                   "CREATE TABLE audit_log (id serial, action text); INSERT INTO audit_log (action) SELECT 'x' FROM generate_series(1, 25);"
                   "CREATE TABLE alarm_events (id serial); INSERT INTO alarm_events DEFAULT VALUES;"
                   "CREATE TABLE readings (ts timestamptz NOT NULL, tag text, v double precision);"
                   "SELECT create_hypertable('readings', 'ts', chunk_time_interval => interval '1 hour');"
                   "INSERT INTO readings SELECT now() - g * interval '1 minute', 't', g FROM generate_series(1, 600) g;")
    d = tmp_path / "deploy"
    d.mkdir()
    res = restore_drill.Drill(d, DockerHost(d), state=tmp_path / "state").run()
    assert res["passed"], res["problems"]
    assert res["restored"]["readings"] == 600 and res["restored"]["assets"] == 40 and res["restored"]["schema_version"] == 17
    assert psql("postgres", "SELECT count(*) FROM pg_database WHERE datname = 'opcare_drill'", "postgres") == "0"
    assert psql("opcare", "SELECT count(*) FROM readings") == "600"                  # the live database untouched
    report = sorted((tmp_path / "state" / "drills").glob("drill-*.json"))
    assert report and '"passed": true' in report[-1].read_text()
    bad = tmp_path / "bad.dump"
    good = pathlib.Path(res["dump"]).read_bytes()
    bad.write_bytes(good[: len(good) // 2])                                           # cut in half
    res = restore_drill.Drill(d, DockerHost(d), state=tmp_path / "state2").run(bad)
    assert not res["passed"] and res["problems"]
    psql("postgres", "DROP DATABASE IF EXISTS opcare WITH (FORCE)", "postgres")
