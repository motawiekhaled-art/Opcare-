"""Soak test of a real installation (step 0.2): runs for hours or days against deploy/docker-compose.yml with
tools/soak/devices.py feeding it, and writes a report with a pass / fail verdict.

    python tools/soak/soak.py --hours 168 --faults-every-min 240 --report soak-report.md

Every --interval-s (60) it records, per source, how fresh the values are; per 1-per-second counter, how many values
reached the history (completeness); the platform's batch sequence gaps; and each container's memory (docker stats).
With --faults-every-min it injects, in turn, a broker restart, an edge agent restart, a platform restart and a
network cut of the edge agent (docker pause for 60 s), and measures how long values take to come back.

Verdict (all must hold):
  * completeness >= 99.9 % of the counters' values outside the fault windows
  * values back within 90 s after every fault
  * no batch sequence gaps outside the fault windows
  * memory of each container in the last tenth of the run within 25 % (and 50 MB) of the second tenth
Samples go to <report>.jsonl as they are taken, so a stopped run still leaves its data.
"""
from __future__ import annotations

import argparse
import datetime
import json
import pathlib
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from client import Api, soak_sources  # noqa: E402
from install_check import counter_gaps, fresh  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
FAULTS = ["broker restart", "edge agent restart", "platform restart", "edge agent network cut (60 s)"]


def docker_mem() -> dict[str, float]:
    """Container name -> memory in MB (docker stats), empty without docker."""
    try:
        out = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.Name}} {{.MemUsage}}"], capture_output=True, text=True,
                             timeout=60).stdout
    except (OSError, subprocess.TimeoutExpired):
        return {}
    mem = {}
    for line in out.splitlines():
        name, _, use = line.partition(" ")
        v = use.split("/")[0].strip()
        num = float("".join(c for c in v if c.isdigit() or c == ".") or 0)
        mem[name] = num * {"GiB": 1024, "MiB": 1, "KiB": 1 / 1024, "kB": 1 / 1000, "MB": 1, "GB": 1000, "B": 1e-6}.get(v.lstrip("0123456789."), 1)
    return mem


def inject(compose: str, n: int) -> str:
    kind = FAULTS[n % len(FAULTS)]
    run = lambda *c: subprocess.run(["docker", "compose", "-f", compose, *c], check=False, cwd=ROOT)  # noqa: E731
    if kind == "broker restart":
        run("restart", "broker")
    elif kind == "edge agent restart":
        run("restart", "edge")
    elif kind == "platform restart":
        run("restart", "platform")
    else:
        run("pause", "edge")
        time.sleep(60)
        run("unpause", "edge")
    return kind


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8080")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--password-file", default=str(ROOT / "deploy" / "secrets" / "platform" / "admin_password"))
    ap.add_argument("--site")
    ap.add_argument("--hours", type=float, default=168)
    ap.add_argument("--interval-s", type=int, default=60)
    ap.add_argument("--faults-every-min", type=float, default=0)
    ap.add_argument("--compose", default=str(ROOT / "deploy" / "docker-compose.yml"))
    ap.add_argument("--report", default="soak-report.md")
    ap.add_argument("--setup", action="store_true", help="create the soak sources first (as the install check does)")
    a = ap.parse_args()
    site = a.site or dict(line.split("=", 1) for line in (ROOT / "deploy" / ".env").read_text().split() if "=" in line)["SITE"]
    api = Api(a.url, a.user, pathlib.Path(a.password_file).read_text().strip())
    api.wait_health()
    sources = soak_sources(site)
    if a.setup:
        for s in sources:
            if api.call("GET", f"/api/sources/{s['source_id']}")[0] != 200:
                st, r = api.call("POST", "/api/sources", s)
                if st != 201:
                    sys.exit(f"cannot create {s['source_id']}: {st} {r}")
    ok, _, miss = fresh(api, sources, 10, 120)
    if not ok:
        sys.exit(f"the soak sources are not delivering values: {miss}")
    counters = [p["tag_id"] for s in sources for p in s["points"] if p["tag_id"].endswith(".counter")]
    jsonl = pathlib.Path(a.report).with_suffix(".jsonl")
    out = jsonl.open("a")
    start = time.time()
    end = start + a.hours * 3600
    next_fault = start + a.faults_every_min * 60 if a.faults_every_min else None
    n_fault = 0
    faults: list[dict] = []
    samples: list[dict] = []
    fault_until = 0.0
    last_gaps = None
    last_t = 0.0
    print(f"soak: {a.hours} h, sample every {a.interval_s} s, faults every {a.faults_every_min or '-'} min", flush=True)
    while time.time() < end:
        t_sample = time.time()
        in_fault = t_sample < fault_until
        try:
            ok, _, miss = fresh(api, sources, 10, 1, moving=set(counters))   # counters tick every second; the rest must be Good
            comp = {}
            for tag in counters:                            # this interval only (one value before it joins the count)
                got, missing = counter_gaps(api, tag, 0, since=last_t - 1.5) if last_t else (0, 0)
                comp[tag] = [max(0, got - 1), missing]
            last_t = t_sample
            st, stats = api.call("GET", "/api/stats")
            gaps = sum(v.get("missing_batches", 0) for v in (stats or {}).get("sequences", {}).values()) if st == 200 else None
            s = {"t": round(t_sample - start), "fresh": ok, "stale": miss, "counters": comp, "batch_gaps": gaps,
                 "new_batch_gaps": None if last_gaps is None or gaps is None else gaps - last_gaps, "mem_mb": docker_mem(), "in_fault": in_fault}
            last_gaps = gaps if gaps is not None else last_gaps
        except (RuntimeError, OSError) as e:
            s = {"t": round(t_sample - start), "error": str(e)[:200], "in_fault": in_fault}
        samples.append(s)
        out.write(json.dumps(s) + "\n")
        out.flush()
        if next_fault and time.time() >= next_fault:
            t_f = time.time()
            kind = inject(a.compose, n_fault)
            n_fault += 1
            api.token = None
            try:
                api.wait_health(300)
                ok, took, miss = fresh(api, sources, 10, 300)
            except RuntimeError as e:
                ok, took, miss = False, 300, str(e)
            rec = time.time() - t_f
            faults.append({"t": round(t_f - start), "fault": kind, "recovered": ok, "recovery_s": round(rec, 1), "detail": miss})
            out.write(json.dumps({"fault": faults[-1]}) + "\n")
            out.flush()
            print(f"fault {kind}: {'back' if ok else 'NOT back'} after {rec:.0f} s", flush=True)
            fault_until = time.time() + a.interval_s * 1.5      # the next window still holds the fault's gap
            last_t = t_f
            next_fault = t_f + a.faults_every_min * 60
        time.sleep(max(0.0, t_sample + a.interval_s - time.time()))
    out.close()

    # ------------------------------------------------------------------ verdict
    clean = [s for s in samples if not s.get("in_fault") and "counters" in s]
    got = sum(c[0] for s in clean for c in s["counters"].values())
    missing = sum(max(0, c[1]) for s in clean for c in s["counters"].values())
    completeness = 100.0 * got / max(1, got + missing)
    errors = [s for s in samples if "error" in s and not s.get("in_fault")]
    stale = [s for s in clean if not s["fresh"]]
    new_gaps = sum(s["new_batch_gaps"] or 0 for s in clean if s.get("new_batch_gaps"))
    mem_rows = []
    mem_ok = True
    n = len(samples)
    if n >= 20:
        early, late = samples[n // 10: n // 5], samples[-(n // 10):]
        names = {k for s in samples for k in (s.get("mem_mb") or {})}
        for name in sorted(names):
            e = [s["mem_mb"][name] for s in early if name in (s.get("mem_mb") or {})]
            l_ = [s["mem_mb"][name] for s in late if name in (s.get("mem_mb") or {})]
            if e and l_:
                ea, la = sum(e) / len(e), sum(l_) / len(l_)
                good = la <= max(ea * 1.25, ea + 50)
                mem_ok &= good
                mem_rows.append(f"| {name} | {ea:.0f} | {la:.0f} | {'ok' if good else '**grew**'} |")
    checks = [("Completeness outside faults >= 99.9 %", completeness >= 99.9, f"{completeness:.3f} % ({missing} of {got + missing} values missing)"),
              ("Values fresh at every sample outside faults", not stale and not errors, f"{len(stale)} stale, {len(errors)} errors in {len(clean)} samples"),
              ("Recovery within 90 s after every fault", all(f["recovered"] and f["recovery_s"] <= 90 for f in faults),
               ", ".join(f"{f['fault']} {f['recovery_s']} s" for f in faults) or "no faults injected"),
              ("No batch sequence gaps outside faults", new_gaps == 0, f"{new_gaps} new gaps"),
              ("Memory stable", mem_ok, "see table" if mem_rows else "too short a run or no docker stats")]
    passed = all(ok for _, ok, _ in checks)
    lines = ["# Soak test report", "",
             f"Run {datetime.datetime.fromtimestamp(start).isoformat(timespec='minutes')} for {(time.time() - start) / 3600:.1f} h · {a.url} · site {site} · "
             f"{len(samples)} samples · {len(faults)} faults", "", "| Check | Result | Detail |", "|---|---|---|"]
    lines += [f"| {c} | {'PASS' if ok else '**FAIL**'} | {d} |" for c, ok, d in checks]
    if mem_rows:
        lines += ["", "| Container | Memory early (MB) | Memory late (MB) | |", "|---|---|---|---|", *mem_rows]
    if faults:
        lines += ["", "| At (min) | Fault | Values back after (s) |", "|---|---|---|"]
        lines += [f"| {f['t'] // 60} | {f['fault']} | {f['recovery_s'] if f['recovered'] else '**not back** ' + f['detail']} |" for f in faults]
    lines += ["", f"**Verdict: {'PASS' if passed else 'FAIL'}**", "", f"Samples: `{jsonl.name}`"]
    pathlib.Path(a.report).write_text("\n".join(lines) + "\n")
    print("\n".join(lines), flush=True)
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
