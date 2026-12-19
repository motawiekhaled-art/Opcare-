"""The read-only connector images' contents, file by file (spec 12a rule 1: "read-only images unchanged").

Every connectors/*/Dockerfile is a read-only image. This lists each one, its Dockerfile, and every file its COPY lines
take from the repository (caches left out), with a SHA-256. The result is compared with
docs/connector-spec/readonly-images.json, which was written from main before the control connectors existed (step 5.1).
If the two differ, a read-only image has changed.

    python docs/connector-spec/tools/readonly_manifest.py            # check (exit 1 on a difference)
    python docs/connector-spec/tools/readonly_manifest.py --write    # rewrite the baseline (only with a spec change)
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
BASELINE = ROOT / "docs" / "connector-spec" / "readonly-images.json"
SKIP = ("__pycache__", ".pyc", ".pytest_cache")


def sha(p: pathlib.Path) -> str:
    """SHA-256 of the file with CRLF read as LF, so a Windows checkout (git autocrlf) gives the same answer."""
    return hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def files_of(src: str) -> list[pathlib.Path]:
    p = ROOT / src
    if p.is_file():
        return [p]
    return sorted(f for f in p.rglob("*") if f.is_file() and not any(s in str(f) for s in SKIP))


def copies(df: pathlib.Path) -> list[str]:
    out = []
    for line in df.read_text().splitlines():
        parts = line.split()
        if parts[:1] == ["COPY"] and not any(x.startswith("--from") for x in parts):
            out += parts[1:-1]
    return out


def manifest() -> dict:
    out = {}
    for df in sorted((ROOT / "connectors").glob("*/Dockerfile")):
        image = df.parent.name
        entry = {"Dockerfile": sha(df)}
        for src in copies(df):
            for f in files_of(src):
                entry[f.relative_to(ROOT).as_posix()] = sha(f)
        out[image] = entry
    return out


def pack(m: dict) -> dict:
    """Stored as each file's hash once, and each image's Dockerfile hash and COPY sources."""
    files = {f: h for e in m.values() for f, h in e.items() if f != "Dockerfile"}
    return {"files": files, "images": {i: {"Dockerfile": e["Dockerfile"], "copies": copies(ROOT / "connectors" / i / "Dockerfile")} for i, e in m.items()}}


def unpack(p: dict) -> dict:
    out = {}
    for i, e in p["images"].items():
        entry = {"Dockerfile": e["Dockerfile"]}
        for src in e["copies"]:
            entry.update({f: h for f, h in p["files"].items() if f == src or f.startswith(src.rstrip("/") + "/")})
        out[i] = entry
    return out


def diff(a: dict, b: dict) -> list[str]:
    out = []
    for image in sorted(set(a) | set(b)):
        x, y = a.get(image), b.get(image)
        if x is None or y is None:
            out.append(f"{image}: image {'added' if x is None else 'removed'}")
            continue
        for f in sorted(set(x) | set(y)):
            if x.get(f) != y.get(f):
                out.append(f"{image}: {f} {'added' if f not in x else 'removed' if f not in y else 'changed'}")
    return out


if __name__ == "__main__":
    now = manifest()
    if "--write" in sys.argv:
        BASELINE.write_text(json.dumps(pack(now), indent=1, sort_keys=True) + "\n")
        print(f"wrote {BASELINE.relative_to(ROOT)}: {len(now)} images, {sum(len(v) for v in now.values())} entries")
        sys.exit(0)
    d = diff(unpack(json.loads(BASELINE.read_text())), now)
    print("\n".join(d) if d else f"read-only images unchanged: {len(now)} images")
    sys.exit(1 if d else 0)
