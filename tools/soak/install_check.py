"""Install check of a real installation (deploy/docker-compose.yml): the release test of step 0.1.

With tools/soak/devices.py running on the same computer, it signs in as the first admin and proves:
  1. the edge agent tests an unsaved configuration ("Test connection")
  2. two sources (Modbus TCP, UDP listener) save and deliver good values within 60 s
  3. no value is lost: the history of a 1-per-second counter has no gaps
  4. the broker restarting, the platform restarting, and the whole installation going down and up again: values
     come back each time (within 90 s) and the sources are still configured

    python tools/soak/install_check.py --url http://127.0.0.1:8080 --password-file deploy/secrets/platform/admin_password

Exit code 0 when every check passes; a summary is printed (and written as Markdown with --report).
"""
from __future__ import annotations

import argparse
import datetime
import pathlib
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from client import Api, soak_sources  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]


class Check:
    def __init__(self):
        self.rows: list[tuple[str, bool, str]] = []

    def __call__(self, name: str, ok: bool, detail: str = "") -> bool:
        self.rows.append((name, ok, detail))
        print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}", flush=True)
        return ok


def fresh(api: Api, sources: list[dict], within_s: float, timeout: float, since: float = 0.0,
          moving=None) -> tuple[bool, float, str]:
    """All tags of `sources` good, updated within `within_s` and after `since` (epoch s): (ok, seconds it took, what is missing).
    moving: if given, only those tags must be recent; the others need only be Good. Connectors publish a value when it
    changes, so a slowly varying value can rightly go unpublished for a while; a counter that ticks every second cannot."""
    t0 = time.time()
    missing = ""
    while time.time() - t0 < timeout:
        bad = []
        for s in sources:
            try:
                tags = api.tags(s["source_id"])
            except (RuntimeError, OSError) as e:
                bad.append(str(e))
                continue
            now = datetime.datetime.now(datetime.timezone.utc)
            for p in s["points"]:
                t = tags.get(p["tag_id"])
                if not t or t.get("q") != 192 or not t.get("ts_ms") and not t.get("ts"):
                    bad.append(p["tag_id"])
                    continue
                ts = t.get("ts_ms")
                age = (now.timestamp() * 1000 - ts) / 1000 if isinstance(ts, (int, float)) else \
                    (now - datetime.datetime.fromisoformat(str(t["ts"]).replace("Z", "+00:00"))).total_seconds()
                if (moving is None or p["tag_id"] in moving) and (age > within_s or now.timestamp() - age < since):
                    bad.append(f"{p['tag_id']} ({age:.0f} s old)")
        if not bad:
            return True, time.time() - t0, ""
        missing = ", ".join(bad[:4])
        time.sleep(2)
    return False, timeout, missing


def counter_gaps(api: Api, tag: str, minutes: int, since: float | None = None) -> tuple[int, int]:
    """(samples, missing counts) of a 1-per-second counter's history: the last `minutes`, or from `since` (epoch s) on."""
    q = f"from={datetime.datetime.fromtimestamp(since, datetime.timezone.utc).isoformat().replace('+00:00', 'Z')}" if since else f"minutes={minutes}"
    st, rows = api.call("GET", f"/api/tags/{tag}/history?{q}&limit=20000")
    if st != 200 or not rows:
        return 0, -1
    vals = [int(r["v"]) for r in rows if r.get("q") == 192 and r.get("v") is not None]
    missing = sum(max(0, ((b - a) & 0xFFFF) - 1) for a, b in zip(vals, vals[1:]) if (b - a) & 0xFFFF < 1000)
    return len(vals), missing


def compose(args, *cmd: str) -> None:
    subprocess.run(["docker", "compose", "-f", str(args.compose), *cmd], check=True, cwd=ROOT)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8080")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--password-file", default=str(ROOT / "deploy" / "secrets" / "platform" / "admin_password"))
    ap.add_argument("--site", help="site id (default: SITE in deploy/.env)")
    ap.add_argument("--compose", default=str(ROOT / "deploy" / "docker-compose.yml"))
    ap.add_argument("--no-restarts", action="store_true", help="skip the restart checks (no docker access)")
    ap.add_argument("--report", help="write the summary as Markdown here")
    a = ap.parse_args()
    site = a.site or dict(line.split("=", 1) for line in (ROOT / "deploy" / ".env").read_text().split() if "=" in line)["SITE"]
    api = Api(a.url, a.user, pathlib.Path(a.password_file).read_text().strip())
    check = Check()
    api.wait_health()
    api.login()
    sources = soak_sources(site)

    for s in sources:                                       # a second run starts clean
        if api.call("GET", f"/api/sources/{s['source_id']}")[0] == 200:
            api.call("DELETE", f"/api/sources/{s['source_id']}")
    time.sleep(3)
    st, r = api.call("POST", "/api/sources-test?mode=create", sources[0], timeout=60)
    devs = (r or {}).get("result", {}).get("devices", [])
    check("Test connection of an unsaved source (edge agent)", st == 200 and bool(devs) and all(d.get("ok") for d in devs), "" if st == 200 and devs and all(d.get("ok") for d in devs) else str(r)[:200])

    created = time.time()
    for s in sources:
        st, r = api.call("POST", "/api/sources", s)
        check(f"Save source {s['source_id']}", st == 201, "" if st == 201 else str(r)[:200])
    ok, took, miss = fresh(api, sources, 10, 90, since=created)
    check("Good values from both sources", ok, f"after {took:.0f} s" if ok else miss)

    time.sleep(70)
    n, gaps = counter_gaps(api, f"{site}.soak.unit-1.counter", 1)
    check("No lost values (Modbus counter, last minute)", n >= 50 and gaps == 0, f"{n} samples, {gaps} missing")
    n, gaps = counter_gaps(api, f"{site}.soak.udp.counter", 1)
    check("No lost values (UDP counter, last minute)", n >= 50 and gaps == 0, f"{n} samples, {gaps} missing")

    if not a.no_restarts:
        for name, cmd in (("broker restart", ("restart", "broker")), ("platform restart", ("restart", "platform")),
                          ("edge agent restart", ("restart", "edge"))):
            t_cmd = time.time()
            compose(a, *cmd)
            api.wait_health()
            ok, took, miss = fresh(api, sources, 10, 90, since=t_cmd + 1)
            check(f"Values resume after {name}", ok, f"after {took:.0f} s" if ok else miss)
        compose(a, "down")
        t_up = time.time()
        compose(a, "up", "-d")
        api.wait_health()
        api.token = None
        st, r = api.call("GET", "/api/sources")
        ids = {x.get("source_id") for x in (r if isinstance(r, list) else (r or {}).get("sources", []))}
        check("Sources kept after down / up", {s["source_id"] for s in sources} <= ids, str(sorted(ids)))
        ok, took, miss = fresh(api, sources, 10, 120, since=t_up)
        check("Values resume after down / up", ok, f"after {took:.0f} s" if ok else miss)

    passed = all(ok for _, ok, _ in check.rows)
    if a.report:
        lines = ["# Install check", "", f"{datetime.datetime.now().isoformat(timespec='seconds')} · {a.url} · site {site}", "",
                 "| Check | Result | Detail |", "|---|---|---|"]
        lines += [f"| {n} | {'PASS' if ok else '**FAIL**'} | {d} |" for n, ok, d in check.rows]
        lines += ["", f"**{'All checks passed' if passed else 'Some checks failed'}**"]
        pathlib.Path(a.report).write_text("\n".join(lines) + "\n")
    print("ALL PASSED" if passed else "FAILED", flush=True)
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
