#!/usr/bin/env python3
"""Restore drill (roadmap step 9.0): prove that this server's backup can be restored, without touching the live
database. A backup nobody has restored is not a backup (admin manual, chapter 10).

    sudo python3 deploy/restore_drill.py                 # a fresh backup of the live database, restored and checked
    sudo python3 deploy/restore_drill.py --dump FILE     # an existing dump (e.g. the updater's, or one from another site)

What it does:
  1. counts the rows of the platform's main tables in the live database (schema version, people, equipment, audit
     trail, alarm journal, readings);
  2. takes a fresh backup with pg_dump (or uses --dump), checked with pg_restore --list;
  3. restores it into a scratch database, opcare_drill, as the updater's rollback would (TimescaleDB's pre/post
     restore, --exit-on-error), never into opcare;
  4. compares: the same schema version, every table there, at least the rows counted before the backup;
  5. drops opcare_drill and writes the result to /var/lib/opcare-updater/drills/drill-<time>.json (root only).
Exit status 0 when the drill passed. Run it at handover, after each upgrade and once a quarter.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import updater as upd  # noqa: E402

TABLES = ("schema_version", "users", "assets", "audit_log", "alarm_events", "readings")
SCRATCH = "opcare_drill"


class Drill:
    def __init__(self, deploy: pathlib.Path = HERE, host: upd.Host | None = None, state: pathlib.Path | None = None):
        self.deploy, self.host = deploy, host or upd.Host(deploy)
        self.state = state or upd.STATE
        self.log: list[str] = []

    def say(self, msg: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        self.log.append(line)
        print(line, flush=True)

    def psql(self, db: str, q: str, check: bool = True) -> str:
        return self.host.run(*self.host.compose, "exec", "-T", "db", "psql", "-U", "opcare", "-d", db, "-v", "ON_ERROR_STOP=1",
                             "-tAc", q, check=check)

    def counts(self, db: str) -> dict:
        out = {}
        for t in TABLES:
            q = "SELECT version FROM schema_version" if t == "schema_version" else f"SELECT count(*) FROM {t}"
            try:
                v = str(self.psql(db, q)).strip().splitlines()
                out[t] = int(v[0]) if v else None
            except (subprocess.CalledProcessError, ValueError):
                out[t] = None                               # missing table
        return out

    def run(self, dump: pathlib.Path | None = None) -> dict:
        drills = self.state / "drills"
        drills.mkdir(parents=True, exist_ok=True, mode=0o700)
        res = {"started": upd._now(), "dump": None, "live": {}, "restored": {}, "problems": []}
        c = self.host.compose
        try:
            res["live"] = self.counts("opcare")
            self.say(f"live database: {res['live']}")
            if dump is None:
                stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
                dump = drills / f"drill-{stamp}.dump"
                with upd.private_file(dump) as f:
                    self.host.run(*c, "exec", "-T", "db", "pg_dump", "-U", "opcare", "-Fc", "opcare", out=f)
                self.say(f"backed up the live database ({dump.stat().st_size:,} bytes)")
            res["dump"] = str(dump)
            if not str(self.host.run(*c, "exec", "-T", "db", "pg_restore", "--list", stdin=dump)).strip():
                raise upd.Refused("the backup cannot be read back (pg_restore --list)")
            self.psql("postgres", f"DROP DATABASE IF EXISTS {SCRATCH} WITH (FORCE)")
            self.psql("postgres", f"CREATE DATABASE {SCRATCH} OWNER opcare")
            self.psql(SCRATCH, "CREATE EXTENSION IF NOT EXISTS timescaledb; SELECT timescaledb_pre_restore();")
            t0 = time.time()
            self.host.run(*c, "exec", "-T", "db", "pg_restore", "-U", "opcare", "-d", SCRATCH, "--no-owner", "--exit-on-error", stdin=dump)
            self.psql(SCRATCH, "SELECT timescaledb_post_restore();")
            res["restore_seconds"] = round(time.time() - t0, 1)
            self.say(f"restored into {SCRATCH} in {res['restore_seconds']} s")
            res["restored"] = self.counts(SCRATCH)
            self.say(f"restored database: {res['restored']}")
            live, back = res["live"], res["restored"]
            if back.get("schema_version") != live.get("schema_version"):
                res["problems"].append(f"schema version {back.get('schema_version')} restored, {live.get('schema_version')} live")
            for t in TABLES[1:]:
                if live.get(t) is not None and back.get(t) is None:
                    res["problems"].append(f"table {t} missing after the restore")
                elif live.get(t) is not None and back[t] < live[t]:
                    res["problems"].append(f"{t}: {back[t]} rows restored, {live[t]} counted before the backup")
        except (subprocess.CalledProcessError, upd.Refused, OSError) as e:
            res["problems"].append(f"{type(e).__name__}: {e}")
        finally:
            self.psql("postgres", f"DROP DATABASE IF EXISTS {SCRATCH} WITH (FORCE)", check=False)
        res.update(passed=not res["problems"], finished=upd._now(), log=self.log)
        out = drills / f"drill-{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}.json"
        with upd.private_file(out) as f:
            f.write(json.dumps(res, indent=1).encode())
        self.say(("PASSED" if res["passed"] else "FAILED: " + "; ".join(res["problems"])) + f" (report: {out})")
        return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--deploy", default=str(HERE), help="the deploy folder (docker-compose.yml)")
    ap.add_argument("--dump", help="restore this pg_dump file instead of taking a fresh backup")
    a = ap.parse_args(argv)
    return 0 if Drill(pathlib.Path(a.deploy)).run(pathlib.Path(a.dump) if a.dump else None)["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
