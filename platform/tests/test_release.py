"""Gate 7: the release — one version everywhere, the release workflow, signature checks at install.
Run from the repository root:  python -m pytest platform/tests/test_release.py -q
"""
import pathlib
import re
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "deploy"))
sys.path.insert(0, str(ROOT / "platform"))

import release_verify  # noqa: E402
from daq_platform import __version__  # noqa: E402

V = (ROOT / "VERSION").read_text(encoding="utf-8").strip()


def test_one_version_everywhere():
    assert re.fullmatch(r"\d+\.\d+\.\d+", V) and __version__ == V
    places = {"platform/Dockerfile": rf'org.opencontainers.image.version="{V}"', "edge/Dockerfile": rf'org.opencontainers.image.version="{V}"',
              "deploy/helm/opcare/Chart.yaml": rf'appVersion: "{V}"', "deploy/helm/opcare/values.yaml": rf'tag: "{V}"',
              "deploy/offline.py": rf'VERSION = "{V}"', "deploy/setup.py": rf'VERSION = "{V}"',
              "deploy/docker-compose.yml": rf"OPCARE_VERSION:-{V}", "deploy/edge/docker-compose.yml": rf"OPCARE_VERSION:-{V}",
              "deploy/windows/build_bundle.ps1": rf"opcare-{V}-windows", "deploy/helm/edge_bundle.py": rf'default="{V}"'}
    for path, pat in places.items():
        assert re.search(re.escape(pat).replace(r"\\d", r"\d"), (ROOT / path).read_text(encoding="utf-8")), (path, pat)
    assert (ROOT / "docs" / "release" / f"{V}.md").is_file()


def test_release_workflow():
    yaml = pytest.importorskip("yaml")
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8"))
    on = wf.get("on") or wf.get(True)
    assert on["push"]["tags"] == ["v*"] and "publish" in on["workflow_dispatch"]["inputs"]
    assert wf["permissions"] == {"contents": "read"}                              # least privilege; jobs widen only what they need
    jobs = wf["jobs"]
    assert set(jobs) == {"version", "images", "offline", "windows", "sbom", "feed", "release"}
    assert jobs["images"]["permissions"]["id-token"] == "write" and jobs["images"]["permissions"]["packages"] == "write"
    names = {m["name"] for m in jobs["images"]["strategy"]["matrix"]["include"]}
    assert {"daq-platform", "edge-agent", "connector-modbus-control"} <= names
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert text.count("cosign sign") >= 3 and "release_verify.py" in text
    assert set(jobs["release"]["needs"]) == {"version", "images", "offline", "windows", "sbom", "feed"}
    # the update feed (step 8.3): signed with Opcare's release key; a publishing run without the key stops
    feed = "\n".join(st.get("run", "") for st in jobs["feed"]["steps"])
    assert "OPCARE_RELEASE_KEY secret is missing" in feed and 'if [ "$PUBLISH" = "true" ]' in feed and "opcare_release.py package" in feed
    assert "opcare_release.py check-keys" in feed and "update-images.tar" in feed          # sites can verify it; Opcare's images only
    sign_step = next(st for st in jobs["feed"]["steps"] if "opcare_release.py package" in st.get("run", ""))
    assert "pipefail" in sign_step.get("shell", "") and "| head" not in sign_step["run"]    # a failed verify fails the job


def test_signature_identity_is_the_release_workflow_only():
    rx = re.compile(release_verify.IDENTITY)
    good = ["https://github.com/motawiekhaled-art/Opcare-/.github/workflows/release.yml@refs/tags/v1.0.0",
            "https://github.com/motawiekhaled-art/Opcare-/.github/workflows/release.yml@refs/heads/main"]
    bad = ["https://github.com/motawiekhaled-art/Opcare-/.github/workflows/ci.yml@refs/heads/main",
           "https://github.com/someone/Opcare-/.github/workflows/release.yml@refs/tags/v1.0.0",
           "https://github.com/motawiekhaled-art/Opcare-/.github/workflows/release.yml@refs/heads/feature",
           "https://github.com/motawiekhaled-art/Opcare-/.github/workflows/release.yml@refs/pull/9/merge"]
    assert all(rx.match(g) for g in good) and not any(rx.match(b) for b in bad)
    assert release_verify.ISSUER == "https://token.actions.githubusercontent.com"


@pytest.mark.skipif(sys.platform == "win32", reason="runs the media's loader with an empty PATH (Linux servers)")
def test_offline_media_refuses_damage_and_can_insist_on_a_signature(tmp_path):
    media = tmp_path / "media"
    (media / "deploy").mkdir(parents=True)
    (media / "deploy" / "release_verify.py").write_text((ROOT / "deploy" / "release_verify.py").read_text(encoding="utf-8"), encoding="utf-8")
    (media / "images.tar").write_bytes(b"not really images")
    import hashlib
    sums = "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(media).as_posix()}\n" for p in sorted(media.rglob("*")) if p.is_file())
    (media / "SHA256SUMS").write_text(sums)
    run = lambda *a: subprocess.run([sys.executable, str(ROOT / "deploy" / "offline.py"), "load", str(media), *a],   # noqa: E731
                                    capture_output=True, text=True, env={"PATH": "/nonexistent"})
    p = run("--require-signature")
    assert p.returncode != 0 and "signature could not be checked" in p.stderr + p.stdout
    (media / "images.tar").write_bytes(b"changed")
    p = run()
    assert p.returncode != 0 and "damaged or changed: images.tar" in p.stderr + p.stdout
