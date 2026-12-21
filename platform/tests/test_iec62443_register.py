"""Step 5.3: the IEC 62443-3-3 SL 2 register is complete, its evidence exists, and the published gap assessment
is generated from it (edit security/iec62443/sl2-register.json, then run security/iec62443/gap_report.py)."""
import importlib.util
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("gap_report", ROOT / "security" / "iec62443" / "gap_report.py")
gap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gap)

ALL_SR = (["1.%d" % i for i in range(1, 14)] + ["2.%d" % i for i in range(1, 13)] + ["3.%d" % i for i in range(1, 10)]
          + ["4.1", "4.2", "4.3"] + ["5.%d" % i for i in range(1, 5)] + ["6.1", "6.2"] + ["7.%d" % i for i in range(1, 9)])


def test_every_system_requirement_is_assessed_once():
    reg = gap.load()
    assert [r["sr"] for r in reg["requirements"]] == [f"SR {s}" for s in ALL_SR]
    assert reg["target"] == "SL 2"


def test_evidence_exists_and_open_items_have_actions():
    assert gap.evidence_problems(gap.load()) == []


def test_published_assessment_is_generated_from_the_register():
    assert gap.OUT.read_text(encoding="utf-8") == gap.markdown(gap.load()), "run python security/iec62443/gap_report.py"
