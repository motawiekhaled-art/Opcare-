"""Static analysis of the product's code (IEC 62443-4-1 SI-2; Gate 7).

Bandit scans the platform, the edge agent and every connector (tests left out). Each kind of finding that is not a
weakness here is skipped with its reason (SKIP below). The findings that remain were reviewed one by one on
2026-12-23 and are recorded in security/bandit-baseline.json, with the reasons in docs/security/static-analysis.md;
a finding that is not in the baseline fails the build. Fix it, or review it and add it with --update-baseline and a
line in the triage document.

    python tools/security/static_analysis.py                    # exit 1 on a new finding
    python tools/security/static_analysis.py --update-baseline  # after a review
"""
from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASELINE = ROOT / "security" / "bandit-baseline.json"
TARGETS = ["platform/daq_platform", "edge", "connectors"]
SKIP = {
    "B104": "binding to all interfaces: listeners (syslog, traps, HL7, OCPP …) must accept the field network; the compose file and the firewall decide what reaches them",
    "B110": "try/except/pass around best-effort clean-up and optional features; errors that matter are logged where they happen",
    "B112": "try/except/continue in loops over many devices: one bad device must not stop the others",
    "B311": "random for simulators, jitter and back-off, never for secrets (secrets use the secrets module)",
    "B405": "importing xml: each parse is reviewed under B314",
    "B406": "importing xml.sax: each parse is reviewed under B314",
}


def scan() -> list[dict]:
    p = subprocess.run([sys.executable, "-m", "bandit", "-q", "-r", *TARGETS, "-x", "*/tests/*", "-s", ",".join(SKIP),
                        "--severity-level", "medium", "--confidence-level", "medium", "-f", "json"],
                       cwd=ROOT, capture_output=True, text=True)
    if not p.stdout.strip().startswith("{"):
        raise SystemExit(f"bandit did not run: {p.stderr[-500:]}")
    return json.loads(p.stdout)["results"]


def key(r: dict) -> str:
    """A finding's identity that survives line moves: test, file and the flagged line's text."""
    line = next((ln for ln in r["code"].splitlines() if ln.startswith(f"{r['line_number']} ")), "")
    return f"{r['test_id']}|{pathlib.PurePosixPath(r['filename'].replace(chr(92), '/'))}|{line.split(' ', 1)[-1].strip()}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--update-baseline", action="store_true")
    a = ap.parse_args(argv)
    found = scan()
    keys = sorted({key(r) for r in found})
    if a.update_baseline:
        BASELINE.write_text(json.dumps({"reviewed": "2026-12-23", "triage": "docs/security/static-analysis.md", "findings": keys}, indent=1) + "\n",
                            encoding="utf-8")
        print(f"baseline: {len(keys)} reviewed findings")
        return 0
    known = set(json.loads(BASELINE.read_text(encoding="utf-8"))["findings"])
    new = [r for r in found if key(r) not in known]
    gone = known - set(keys)
    print(f"{len(found)} findings at medium severity and confidence or above, {len(found) - len(new)} reviewed, {len(new)} new"
          + (f"; {len(gone)} reviewed findings no longer occur (update the baseline)" if gone else ""))
    for r in new:
        print(f"NEW {r['test_id']} {r['issue_severity']} {r['filename']}:{r['line_number']}: {r['issue_text']}")
    return 1 if new else 0


if __name__ == "__main__":
    sys.exit(main())
