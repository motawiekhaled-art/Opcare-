"""Roadmap step 7.3: the IEC 62443-4-1 / 4-2 certification pack, the SBOM and licence policy, the dependency audit.
Run from the repository root:  python -m pytest platform/tests/test_iec62443_pack.py -q
"""
import datetime as dt
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "security" / "iec62443"))
sys.path.insert(0, str(ROOT / "tools" / "security"))

import audit  # noqa: E402
import cert_pack  # noqa: E402
import sbom  # noqa: E402


def test_registers_complete_and_reports_current():
    r41, cr, sl2 = cert_pack.load()
    assert len(r41["requirements"]) == 47
    practices = [r["practice"] for r in r41["requirements"]]
    assert {p: practices.count(p) for p in r41["practices"]} == {"SM": 13, "SR": 5, "SD": 4, "SI": 2, "SVV": 5, "DM": 6, "SUM": 5, "SG": 7}
    ids = [r["id"] for r in r41["requirements"]]
    assert len(set(ids)) == 47
    items = cert_pack.resolve_42(cr, sl2)
    assert len({r["cr"] for r in items}) == len(items) >= 50
    for r in items:
        assert r["status"] in cert_pack.LABEL and r["implementation"], r["cr"]
    for r in r41["requirements"]:
        assert len(r["summary"]) < 160, r["id"]          # Opcare's own short summary, never the standard's text
    assert cert_pack.main(["--check"]) == 0              # evidence exists, Markdown matches the registers


def test_missing_evidence_is_caught():
    items = [{"id": "X-1", "status": "met", "evidence": ["T:platform/tests/test_users.py::no_such_test", "D:docs/nope.md", "J:no-job", "PT-99"]},
             {"id": "X-2", "status": "gap", "evidence": [], "action": ""}]
    problems = cert_pack.check_evidence("id", items)
    assert len(problems) == 5, problems


def test_sbom_lists_every_image_and_the_licence_policy():
    images = [sbom.parse(d) for d in sbom.dockerfiles()]
    names = {i["image"] for i in images}
    assert {"opcare/daq-platform", "opcare/edge", "opcare/connector-modbus", "opcare/connector-modbus-control"} <= names
    plat = next(i for i in images if i["image"] == "opcare/daq-platform")
    assert plat["base"].startswith("python:") and any(s.startswith("reportlab") for s in plat["pip"])
    doc, problems = sbom.bom(images, resolve=False)
    assert doc["bomFormat"] == "CycloneDX" and doc["specVersion"] == "1.5"
    refs = {c["bom-ref"] for c in doc["components"]}
    for d in doc["dependencies"]:
        assert set(d["dependsOn"]) <= refs
    assert "pypi:reportlab" in refs and "image:opcare/edge" in refs and not problems
    for bad in ("GNU Affero General Public License v3", "AGPL-3.0-only", "BSL-1.1", "Business Source License 1.1", "SSPL-1.0",
                "CC-BY-NC-4.0", "Free for non-commercial use", "MIT with Commons Clause"):
        assert sbom.FORBIDDEN.search(bad), bad
    for good in ("MIT", "BSD-3-Clause", "Apache-2.0", "LGPL-3.0-only", "EPL-2.0 OR BSD-3-Clause", "MPL-2.0", "PSF-2.0", "GNU Lesser General Public License v3 (LGPLv3)"):
        assert not sbom.FORBIDDEN.search(good), good
    req = sbom.main(["--requirements"])
    assert req == 0


def test_audit_needs_an_assessment_for_every_vulnerability():
    allow = json.loads((ROOT / "security" / "audit-allowlist.json").read_text(encoding="utf-8"))
    for e in allow["entries"]:
        assert e["reason"] and dt.date.fromisoformat(e["review_by"]) > dt.date.fromisoformat(e["assessed"])
    report = {"dependencies": [
        {"name": "pillow", "version": "13.0.0", "vulns": [{"id": "CVE-2026-137940", "aliases": ["GHSA-rr9w-vmjp-9cg9"], "fix_versions": []}]},
        {"name": "foo", "version": "1.0", "vulns": [{"id": "PYSEC-2026-1", "aliases": [], "fix_versions": ["1.1"]}]},
        {"name": "bar", "version": "2.0", "vulns": []}]}
    fail, ok = audit.judge(report, allow, dt.date(2027, 1, 15))
    assert len(ok) == 1 and len(fail) == 1 and "foo" in fail[0]
    fail, ok = audit.judge(report, allow, dt.date(2027, 6, 1))          # the assessment is due again
    assert len(fail) == 2 and any("due again" in f for f in fail)
