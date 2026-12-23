"""Verify a fresh installation of any deployment target (roadmap step 7.2): edge, on-premise, cloud, Windows server.

With tools/soak/devices.py running where the edge agent can reach it:

    python tools/deploy/verify_install.py --target on-premise --url http://127.0.0.1:8080 --password-file deploy/secrets/platform/admin_password \
        --site ci-plant [--edge-id edge-02] [--modbus-host 127.0.0.1] --started <unix time the install began> --report verify.md

It proves, from the outside, what a person would check on the day:
  1. the platform answers, and the first admin signs in
  2. a Modbus device configured on the screens delivers good values within 90 s — run by the main edge agent, or by
     the named edge gateway (--edge-id), which also reports its status
  3. the licence: the evaluation runs; a development licence file installs and covers the site
  4. the time from --started to now: the fresh install's length (the target is under a day; CI does it in minutes)
Writes the summary (Markdown) and <report>.json; exit code 0 when everything passed.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "soak"))
from client import Api, soak_sources  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", required=True, choices=["edge", "on-premise", "cloud", "windows"])
    ap.add_argument("--url", required=True)
    ap.add_argument("--user", default="admin")
    ap.add_argument("--password")
    ap.add_argument("--password-file")
    ap.add_argument("--site", required=True)
    ap.add_argument("--edge-id", help="the source runs on this edge gateway (else the main edge agent)")
    ap.add_argument("--modbus-host", default="127.0.0.1", help="where the edge agent reaches tools/soak/devices.py")
    ap.add_argument("--modbus-port", type=int, default=15020)
    ap.add_argument("--started", type=float, help="unix time the install began")
    ap.add_argument("--report", default="verify.md")
    ap.add_argument("--skip-licence", action="store_true", help="the licence was checked by an earlier run on this installation")
    a = ap.parse_args()
    pw = a.password or pathlib.Path(a.password_file).read_text().strip()
    rows: list[tuple[str, bool, str]] = []

    def check(name, ok, detail=""):
        rows.append((name, bool(ok), detail))
        print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}", flush=True)
        return ok

    api = Api(a.url, a.user, pw)
    t = time.time()
    try:
        api.wait_health(600)
        api.login()
        check("the platform answers and the first admin signs in", True, f"{time.time() - t:.0f} s to healthy")
    except Exception as e:                                         # noqa: BLE001
        check("the platform answers and the first admin signs in", False, str(e))
        return finish(a, rows)
    src = soak_sources(a.site, a.modbus_port)[0]
    src["connection"]["host"] = a.modbus_host
    if a.edge_id:
        src["edge_id"] = a.edge_id
        src["source_id"] = f"soak-modbus-{a.edge_id}"
        for pnt in src["points"]:                          # its own tags (a tag belongs to one source)
            pnt["tag_id"] = pnt["tag_id"].replace(".soak.", f".soak-{a.edge_id}.")
    st, r = api.call("POST", "/api/sources", src)
    if st == 409:
        st, r = api.call("PUT", f"/api/sources/{src['source_id']}", src)
    check("a Modbus device is configured", st in (200, 201), f"{st}" + ("" if st in (200, 201) else f" {r}"))
    tags = [p["tag_id"] for p in src["points"]]
    end, got = time.time() + 120, {}
    while time.time() < end:
        st, v = api.call("GET", "/api/values?tags=" + ",".join(tags))
        got = {k: x for k, x in (v or {}).items() if isinstance(x, dict) and (x.get("q") or 0) >= 192 and x.get("ts") and time.time() * 1000 - _ms(x) < 30_000}
        if len(got) == len(tags):
            break
        time.sleep(3)
    where = f"edge gateway {a.edge_id}" if a.edge_id else "the main edge agent"
    check(f"good values arrive through {where}", len(got) == len(tags), f"{len(got)} of {len(tags)} tags fresh")
    if a.edge_id:
        st, srcs = api.call("GET", "/api/sources")
        mine = next((s for s in srcs or [] if s["source_id"] == src["source_id"]), {})
        body = (mine.get("status") or {})
        check(f"edge gateway {a.edge_id} reports the source's status", mine.get("state") == "running",
              f"state {mine.get('state') or body.get('state')}")
    if a.skip_licence:
        return finish(a, rows)
    st, lic = api.call("GET", "/api/licence")
    check("the licence starts as the evaluation", st == 200 and lic.get("evaluation"), f"{st} {lic.get('state') if isinstance(lic, dict) else lic}")
    sys.path.insert(0, str(ROOT / "platform"))
    sys.path.insert(0, str(ROOT / "connectors" / "sdk-python"))
    st, srcs = api.call("GET", "/api/sources")
    sites = sorted({x["site"] for x in srcs or [] if x.get("site")} | {a.site})
    try:
        out = pathlib.Path(a.report).with_suffix(".opcare-licence")
        subprocess.run([sys.executable, str(ROOT / "tools" / "licensing" / "opcare_licence.py"), "issue", "--id", f"OPC-CI-{a.target}",
                        "--customer", f"CI {a.target}", "--until", time.strftime("%Y-%m-%d", time.gmtime(time.time() + 60 * 86400)),
                        *[x for site in sites for x in ("--site", f"{site}=5k")], "--add-on", "analytics", "--deployment", a.target,
                        "--out", str(out)], check=True, capture_output=True)
        st, lic = api.call("PUT", "/api/licence", json.loads(out.read_text()))
        ok = st == 200 and not lic["evaluation"] and lic["state"] in ("ok", "warning") and any(s["site"] == a.site and s["tier"] == "5k" for s in lic["sites"])
        check("a licence file installs and covers the site", ok, f"{st} {lic.get('state') if isinstance(lic, dict) else lic}")
    except Exception as e:                                         # noqa: BLE001
        check("a licence file installs and covers the site", False, str(e))
    return finish(a, rows)


def _ms(x: dict) -> float:
    from datetime import datetime
    ts = x.get("ts")
    if isinstance(ts, (int, float)):
        return ts
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp() * 1000
    except ValueError:
        return 0


def finish(a, rows) -> int:
    minutes = round((time.time() - a.started) / 60, 1) if a.started else None
    ok = all(r[1] for r in rows) and bool(rows)
    if minutes is not None:
        rows.append((f"fresh install under a day ({minutes} min from nothing to verified)", minutes < 24 * 60 and ok, ""))
        ok = ok and minutes < 24 * 60
    md = [f"# Fresh install — {a.target}", "", f"**{'PASSED' if ok else 'FAILED'}**" + (f" · {minutes} minutes from nothing to verified" if minutes else ""), "",
          "| Check | Result | Detail |", "|---|---|---|"] + [f"| {n} | {'pass' if p else 'FAIL'} | {d} |" for n, p, d in rows]
    pathlib.Path(a.report).write_text("\n".join(md) + "\n")
    pathlib.Path(a.report).with_suffix(".json").write_text(json.dumps({"target": a.target, "passed": ok, "minutes": minutes,
                                                                        "checks": [{"check": n, "passed": p, "detail": d} for n, p, d in rows]}, indent=1))
    print("\n".join(md))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
