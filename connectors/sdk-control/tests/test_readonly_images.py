"""Spec 12a rule 1, the test of step 5.1 "read-only images unchanged".

- Every read-only image (connectors/*/Dockerfile) and every file it copies is exactly as recorded in
  docs/connector-spec/readonly-images.json, which was written from main before the control connectors existed.
- No read-only Dockerfile copies the control SDK, a *_control package or schemas-control.
- Each control image copies its read-only connector unchanged, plus the control parts, and validates against the
  manifest schema.

Run from the repository root:  python -m pytest connectors/sdk-control/tests -q
"""
import json
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "connectors" / "sdk-python"))
CONTROL = ("modbus", "opcua", "iec104", "dnp3")


def test_read_only_images_unchanged():
    out = subprocess.run([sys.executable, "docs/connector-spec/tools/readonly_manifest.py"], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "unchanged: 61 images" in out.stdout


def test_no_read_only_dockerfile_copies_control_parts():
    for df in (ROOT / "connectors").glob("*/Dockerfile"):
        text = df.read_text()
        for bad in ("sdk-control", "opcare_control", "_control", "schemas-control", "manifest.control"):
            assert bad not in text, f"{df.relative_to(ROOT)} copies {bad}"


def test_control_images_copy_the_read_only_connector_and_the_control_parts():
    from opcare_connector_sdk import SchemaValidator
    validate = SchemaValidator(ROOT / "docs" / "connector-spec" / "schemas")
    for t in CONTROL:
        text = (ROOT / "connectors" / t / "Dockerfile.control").read_text()
        for need in (f"connectors/{t}/{t}_connector ", f"connectors/{t}/{t}_control ", "connectors/sdk-control/opcare_control ",
                     "docs/connector-spec/schemas-control ", f'"-m", "{t}_control"'):
            assert need in text, (t, need)
        m = json.loads((ROOT / "connectors" / t / "opcare" / "manifest.control.json").read_text())
        assert validate("manifest.schema.json", m) == [] and m["type"] == t
        assert (ROOT / "connectors" / t / f"{t}_control" / "__main__.py").exists()
