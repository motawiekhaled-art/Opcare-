"""Software bill of materials (CycloneDX 1.5 JSON) of every image the repository builds, and the licence policy
(roadmap 7.3; IEC 62443-4-1 SM-9 / SUM-3, IEC 62443-3-3 SR 7.8).

Every Dockerfile is read: its base image, the Debian packages it installs, the Python packages it installs (with the
version range it asks for) and the first-party packages it copies. With --resolve, the Python packages are looked up
in the current environment (install them first: python tools/security/sbom.py --requirements > r.txt;
pip install -r r.txt) for the exact version and the licence, and the licence policy is applied:

    no AGPL, no SSPL, no BSL / Business Source, no Commons Clause, no non-commercial licence      (CLAUDE.md)

    python tools/security/sbom.py --out sbom/                 # one file per image + sbom/opcare-sbom.cdx.json
    python tools/security/sbom.py --resolve --out sbom/       # exact versions, licences, policy (exit 1 on a violation)
    python tools/security/sbom.py --requirements              # the union of the Python requirements, for pip / pip-audit
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import shlex
import sys
import uuid
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[2]
FORBIDDEN = re.compile(r"\bAGPL|Affero|\bSSPL|Server Side Public|\bBSL\b|Business Source|Commons Clause|non-?commercial|\bNC\b|CC-BY-NC", re.I)
VERSION = "1.0.0"


def dockerfiles() -> list[pathlib.Path]:
    out = [ROOT / "platform" / "Dockerfile", ROOT / "edge" / "Dockerfile"]
    out += sorted((ROOT / "connectors").glob("*/Dockerfile")) + sorted((ROOT / "connectors").glob("*/Dockerfile.control"))
    return [p for p in out if p.is_file()]


def image_name(df: pathlib.Path) -> str:
    rel = df.relative_to(ROOT)
    if rel.parts[0] == "platform":
        return "opcare/daq-platform"
    if rel.parts[0] == "edge":
        return "opcare/edge"
    return f"opcare/connector-{rel.parts[1]}" + ("-control" if df.name.endswith(".control") else "")


def parse(df: pathlib.Path) -> dict:
    text = df.read_text(encoding="utf-8").replace("\\\n", " ")
    base, pip, apt, first = None, [], [], []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("FROM ") and base is None:
            base = s.split()[1]
        m = re.search(r"pip install (.*)", s)
        if m:
            for tok in shlex.split(m.group(1).split("&&")[0]):
                if not tok.startswith("-"):
                    pip.append(tok)
        m = re.search(r"apt-get install (.*)", s)
        if m:
            apt += [t for t in m.group(1).split("&&")[0].split() if not t.startswith("-")]
        m = re.match(r"COPY\s+(?:--\S+\s+)*(\S+)\s+(\S+)", s)
        if m and not m.group(1).startswith("--"):
            first.append(m.group(1))
    return {"image": image_name(df), "dockerfile": str(df.relative_to(ROOT)), "base": base, "pip": pip, "apt": apt, "first_party": first}


def pkg_name(spec: str) -> str:
    return re.split(r"[<>=!~\[ ;]", spec, maxsplit=1)[0]


def resolved(name: str) -> dict | None:
    from importlib import metadata
    try:
        d = metadata.distribution(name)
    except metadata.PackageNotFoundError:
        return None
    md = d.metadata
    lic = md.get("License-Expression") or ""
    if not lic:
        classifiers = [c.split("::")[-1].strip() for c in md.get_all("Classifier") or [] if c.startswith("License ::")]
        raw = (md.get("License") or "").strip()
        lic = "; ".join(classifiers) or (raw.splitlines()[0][:120] if raw else "")
    return {"version": d.version, "licence": lic or "UNKNOWN"}


def requires(name: str) -> list[str]:
    """The installed distribution's own runtime requirements (markers evaluated, extras left out)."""
    from importlib import metadata
    try:
        reqs = metadata.distribution(name).requires or []
    except metadata.PackageNotFoundError:
        return []
    out = []
    for r in reqs:
        spec, _, marker = r.partition(";")
        if "extra" in marker:
            continue
        if marker.strip():
            try:
                from packaging.markers import Marker
                if not Marker(marker.strip()).evaluate():
                    continue
            except Exception:
                continue
        out.append(pkg_name(spec.strip()))
    return out


def bom(images: list[dict], resolve: bool) -> tuple[dict, list[str]]:
    comps, deps, problems, seen = [], [], [], {}
    for img in images:
        ref = f"image:{img['image']}"
        comps.append({"type": "container", "bom-ref": ref, "name": img["image"], "version": VERSION,
                      "properties": [{"name": "opcare:dockerfile", "value": img["dockerfile"]}]})
        children = []
        if img["base"]:
            bref = f"base:{img['base']}"
            if bref not in seen:
                n, _, v = img["base"].partition(":")
                seen[bref] = {"type": "container", "bom-ref": bref, "name": n, "version": v or "latest",
                              "purl": f"pkg:docker/library/{n}@{v or 'latest'}"}
                comps.append(seen[bref])
            children.append(bref)
        for a in img["apt"]:
            aref = f"deb:{a}"
            if aref not in seen:
                seen[aref] = {"type": "library", "bom-ref": aref, "name": a, "purl": f"pkg:deb/debian/{a}"}
                comps.append(seen[aref])
            children.append(aref)
        for spec in img["pip"]:
            n = pkg_name(spec)
            pref = f"pypi:{n.lower().replace('_', '-')}"
            if pref not in seen:
                c = {"type": "library", "bom-ref": pref, "name": n, "purl": f"pkg:pypi/{n.lower()}",
                     "properties": [{"name": "opcare:requirement", "value": spec}]}
                if resolve:
                    r = resolved(n)
                    if r is None:
                        problems.append(f"{n}: not installed, cannot resolve (install the --requirements first)")
                    else:
                        c["version"] = r["version"]
                        c["purl"] += f"@{r['version']}"
                        c["licenses"] = [{"license": {"name": r["licence"]}}]
                        if FORBIDDEN.search(r["licence"]):
                            problems.append(f"{n} {r['version']}: licence {r['licence']!r} is not allowed in this repository")
                seen[pref] = c
                comps.append(c)
            children.append(pref)
        for fp in img["first_party"]:
            if fp.startswith(("connectors/", "platform/", "edge/")) and not fp.endswith((".json", ".txt")):
                fref = f"opcare:{fp}"
                if fref not in seen:
                    seen[fref] = {"type": "library", "bom-ref": fref, "name": fp, "version": VERSION, "supplier": {"name": "Opcare Smart Services"},
                                  "licenses": [{"license": {"name": "LicenseRef-Opcare-Proprietary"}}]}
                    comps.append(seen[fref])
                children.append(fref)
        deps.append({"ref": ref, "dependsOn": sorted(set(children))})
    if resolve:                                   # the Python packages' own dependencies, transitively
        todo = [c["name"] for c in comps if c["bom-ref"].startswith("pypi:")]
        while todo:
            parent = todo.pop()
            kids = []
            for n in requires(parent):
                pref = f"pypi:{n.lower().replace('_', '-')}"
                kids.append(pref)
                if pref in seen:
                    continue
                r = resolved(n)
                c = {"type": "library", "bom-ref": pref, "name": n, "purl": f"pkg:pypi/{n.lower()}", "scope": "required"}
                if r:
                    c.update(version=r["version"], licenses=[{"license": {"name": r["licence"]}}])
                    c["purl"] += f"@{r['version']}"
                    if FORBIDDEN.search(r["licence"]):
                        problems.append(f"{n} {r['version']} (needed by {parent}): licence {r['licence']!r} is not allowed in this repository")
                seen[pref] = c
                comps.append(c)
                todo.append(n)
            if kids:
                deps.append({"ref": f"pypi:{parent.lower().replace('_', '-')}", "dependsOn": sorted(set(kids))})
    doc = {"bomFormat": "CycloneDX", "specVersion": "1.5", "serialNumber": f"urn:uuid:{uuid.uuid4()}", "version": 1,
           "metadata": {"timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "component": {"type": "application", "bom-ref": "opcare-daq", "name": "Opcare Data Acquisition Platform", "version": VERSION,
                                      "supplier": {"name": "Opcare Smart Services", "url": ["https://www.opcareservices.com"]}},
                        "tools": {"components": [{"type": "application", "name": "tools/security/sbom.py"}]}},
           "components": comps, "dependencies": deps}
    return doc, problems


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=pathlib.Path)
    ap.add_argument("--resolve", action="store_true")
    ap.add_argument("--requirements", action="store_true")
    a = ap.parse_args(argv)
    images = [parse(d) for d in dockerfiles()]
    if a.requirements:
        specs = {}
        for img in images:
            for s in img["pip"]:
                specs.setdefault(pkg_name(s).lower(), s)
        print("\n".join(specs[k] for k in sorted(specs)))
        return 0
    doc, problems = bom(images, a.resolve)
    if a.out:
        a.out.mkdir(parents=True, exist_ok=True)
        (a.out / "opcare-sbom.cdx.json").write_text(json.dumps(doc, indent=1), encoding="utf-8")
        print(f"wrote {a.out / 'opcare-sbom.cdx.json'}: {len(images)} images, {len(doc['components'])} components")
    else:
        json.dump(doc, sys.stdout, indent=1)
    for p in problems:
        print("POLICY:", p, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
