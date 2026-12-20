"""RIG.1 – the test of roadmap step 5.2: the command service's hardware-in-the-loop test and FAT on the software rig.

All 15 FAT steps pass:
- permissions; set-points and starts;
- the value, alarm, lock-out and stale-data interlocks, checked again at approval;
- four-eyes approval with select-before-operate on IEC 104 and DNP3;
- the device's own refusal (LOCAL);
- expiry;
- the record and the audit;
- nothing unsafe and nothing unexpected on the wire.

The FAT record is written with its digest, and the digest checks out.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))


def test_fat_on_the_software_rig(tmp_path):
    import fat

    rec = asyncio.run(fat.run(out=tmp_path))
    failed = [(r["id"], r["observed"]) for r in rec["steps"] if r["result"] != "pass"]
    assert failed == [] and rec["passed"] == 15
    saved = json.loads((tmp_path / "fat-record.json").read_text())
    assert fat.verify(saved)
    saved["steps"][4]["observed"] = "edited after signing"
    assert not fat.verify(saved)
    md = (tmp_path / "fat-record.md").read_text()
    assert "FAT-15" in md and "Witnessed by (client)" in md and rec["sha256"] in md
