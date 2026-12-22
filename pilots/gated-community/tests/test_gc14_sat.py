"""GC.14 – Gate 5 dress rehearsal: the full site acceptance test on the twin, signed by Opcare and the client.

See sat_rehearsal.py for the steps. The SAT is made from the compound's configuration and run as on site: 173 points
read against the devices' own values, alarms brought about and cleared, the on-call people notified, every report
produced, a link loss and a power cut, the penetration test, a critical control command with a second person's
approval. Then it is issued, e-signed by both sides and uploaded; the platform verifies the signatures and Gate 5
is decided. The PDFs are written to pilots/gated-community/out/sat/ (a CI artifact).

Run from the repository root:  python -m pytest pilots/gated-community/tests/test_gc14_sat.py -s   (about 6 minutes)
"""
import asyncio
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))


def test_the_compound_passes_its_site_acceptance_test():
    from sat_rehearsal import rehearse
    res = asyncio.run(rehearse(HERE / "out" / "sat"))
    d, gate = res["sat"], res["gate"]
    r = {t["id"]: t for t in d["tests"]}
    points = [p for t in d["tests"] if t["kind"] == "points" for p in t["points"]]
    assert len(points) >= 150 and all(p["result"] == "pass" for p in points), [p for p in points if p["result"] != "pass"][:5]
    assert r["A.00"]["result"] == "pass"
    alarms = [t for t in d["tests"] if t["kind"] == "alarm"]
    assert sum(t["result"] == "pass" for t in alarms) >= 10 and all(t["result"] in ("pass", "na") for t in alarms)
    assert r["B.2"]["result"] == "pass" and r["B.4"]["result"] == "pass"
    assert all(t["result"] == "pass" for t in d["tests"] if t["kind"] == "report")
    assert r["C.01"]["result"] == "pass" and "outage seen after" in r["C.01"]["measured"], r["C.01"]
    assert r["C.02"]["result"] == "pass" and "configuration unchanged" in r["C.02"]["measured"], r["C.02"]
    assert r["C.03"]["result"] == "pass" and r["C.04"]["result"] == "pass"
    assert r["D.01"]["result"] == "pass" and r["D.02"]["result"] == "pass"
    assert r["D.3.01"]["result"] == "pass" and "approved by duty.engineer" in r["D.3.01"]["measured"], r["D.3.01"]
    assert d["status"] == "signed" and d["signature_check"]["ok"] and d["signature_check"]["certification"]["intact"]
    assert sorted(s["field"] for s in d["signature_check"]["signatures"]) == ["client_signature", "opcare_signature"]
    assert gate["passed"], gate
    for f in ("sat-protocol.pdf", "sat-issued.pdf", "sat-signed.pdf", "sat.json"):
        assert (HERE / "out" / "sat" / f).stat().st_size > 1000
    print("\n" + "\n".join(f"  {s['at']}  {s['text']}" for s in res["steps"]))
