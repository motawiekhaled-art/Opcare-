"""Known-vulnerability check of every Python dependency the images install (roadmap 7.3; IEC 62443-4-1 SVV-3, DM-1).

Runs pip-audit on the union of the images' requirements (tools/security/sbom.py --requirements) and fails on any
vulnerability that is not in security/audit-allowlist.json, or whose allow-list entry is past its review date.

    python tools/security/audit.py                 # needs pip-audit and network access to the vulnerability database
    python tools/security/audit.py --json out.json # also keep pip-audit's report
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
ALLOW = ROOT / "security" / "audit-allowlist.json"


def judge(report: dict, allow: dict, today: dt.date) -> tuple[list[str], list[str]]:
    entries = {}
    for e in allow["entries"]:
        for i in [e["id"], *e.get("aliases", [])]:
            entries[i] = e
    fail, ok = [], []
    for dep in report.get("dependencies", []):
        for v in dep.get("vulns", []):
            e = next((entries[i] for i in [v["id"], *v.get("aliases", [])] if i in entries), None)
            label = f"{dep['name']} {dep.get('version')} {v['id']} (fix: {', '.join(v.get('fix_versions') or []) or 'none yet'})"
            if e is None:
                fail.append(f"{label}: not assessed; add it to security/audit-allowlist.json with a reason, or update the package")
            elif dt.date.fromisoformat(e["review_by"]) < today:
                fail.append(f"{label}: the assessment was due again on {e['review_by']}")
            elif e["package"].lower() != dep["name"].lower():
                fail.append(f"{label}: the allow-list entry names {e['package']}")
            else:
                ok.append(f"{label}: assessed {e['assessed']}, review by {e['review_by']}")
    return fail, ok


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", type=pathlib.Path)
    a = ap.parse_args(argv)
    req = subprocess.run([sys.executable, str(ROOT / "tools" / "security" / "sbom.py"), "--requirements"], check=True,
                         capture_output=True, text=True).stdout
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
        f.write(req)
    p = subprocess.run([sys.executable, "-m", "pip_audit", "-r", f.name, "-f", "json", "--progress-spinner", "off"],
                       capture_output=True, text=True)
    if not p.stdout.strip().startswith("{"):
        print(p.stdout, p.stderr, file=sys.stderr)
        return 2
    report = json.loads(p.stdout)
    if a.json:
        a.json.write_text(json.dumps(report, indent=1), encoding="utf-8")
    fail, ok = judge(report, json.loads(ALLOW.read_text(encoding="utf-8")), dt.date.today())
    n = sum(len(d.get("vulns", [])) for d in report.get("dependencies", []))
    print(f"{len(report.get('dependencies', []))} packages, {n} known vulnerabilities, {len(ok)} assessed, {len(fail)} to act on")
    for line in ok:
        print("ASSESSED:", line)
    for line in fail:
        print("ACT:", line)
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
