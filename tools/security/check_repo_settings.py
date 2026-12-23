"""Development-environment controls on GitHub (IEC 62443-4-1 SM-7): main is protected, changes need a reviewed pull
request with green CI, and history cannot be rewritten. Needs a token with admin rights on the repository (Khaled's),
so it is run by hand before each release and at the yearly process review, not in CI.

    python tools/security/check_repo_settings.py [owner/repo]
"""
from __future__ import annotations

import json
import subprocess
import sys

REQUIRED_CHECKS = ["Linux · all tests with real Mosquitto + TimescaleDB"]


def gh(path: str):
    p = subprocess.run(["gh", "api", path], capture_output=True, text=True)
    return p.returncode, (json.loads(p.stdout) if p.stdout.strip().startswith(("{", "[")) else p.stdout + p.stderr)


def check(repo: str) -> list[tuple[str, bool, str]]:
    out = []
    code, prot = gh(f"repos/{repo}/branches/main/protection")
    if code != 0:
        return [("main is protected", False, "no branch protection on main (GitHub: Settings → Branches → Add rule)")]
    rev = prot.get("required_pull_request_reviews") or {}
    checks = (prot.get("required_status_checks") or {}).get("contexts") or []
    out.append(("main is protected", True, "branch protection present"))
    out.append(("changes need a pull request with a review", bool(rev) and rev.get("required_approving_review_count", 0) >= 1,
                f"approving reviews required: {rev.get('required_approving_review_count', 0)}"))
    out.append(("CI must pass", all(c in checks for c in REQUIRED_CHECKS), f"required checks: {checks or 'none'}"))
    out.append(("no force pushes", not (prot.get("allow_force_pushes") or {}).get("enabled", False), ""))
    out.append(("no deletion of main", not (prot.get("allow_deletions") or {}).get("enabled", False), ""))
    out.append(("rules apply to admins too", (prot.get("enforce_admins") or {}).get("enabled", False), ""))
    code, repo_doc = gh(f"repos/{repo}")
    out.append(("repository is private", code == 0 and repo_doc.get("private") is True, ""))
    return out


def main(argv=None) -> int:
    repo = (argv or sys.argv[1:] or ["motawiekhaled-art/Opcare-"])[0]
    res = check(repo)
    for name, ok, detail in res:
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail else ""))
    return 0 if all(ok for _, ok, _ in res) else 1


if __name__ == "__main__":
    sys.exit(main())
