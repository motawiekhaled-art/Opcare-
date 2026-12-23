"""GC.22 – the launch (Gate 7).

The full twin runs. Gate 7 starts with every criterion open. Opcare records the release (refused until its address is
the repository's release and the signatures were checked), books the IEC 62443 audit, and has three partners: two
certified, each with two people who pass the commissioning-engineer exam, and one registered (it does not count).
The compound's developer becomes the first paying customer: a development licence is refused as proof; a licence
signed with a production key, with its invoice, is accepted and also installs on the compound. Gate 7 is then ready,
cannot be signed by an engineer, and is signed by the admin. Revoking a certificate drops a partner below two
certified engineers, and the gate says so at once.

The production key here is made for the test (the platform trusts it only inside this run); Opcare's real one is
made by Khaled offline (tools/licensing/opcare_licence.py keygen).

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import base64
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "platform" / "tests"))

DEV_KEY = (ROOT / "tools" / "licensing" / "development-signing-key.pem").read_bytes()
PW = "Gc22-launch-2026"


def test_the_launch_gate():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from pilot import Pilot
    from daq_platform import licence_keys
    from daq_platform.licensing import sign
    from test_config_screens import http
    from test_partners import right_answers

    prod = Ed25519PrivateKey.generate()
    prod_pem = prod.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    pub = base64.b64encode(prod.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
    licence_keys.TRUSTED["opcare-test-prod"] = (pub, "production")

    def lic(key, kid, until="2027-02-20"):
        return sign({"format": 1, "licence_id": "OPC-GC-2027-001", "customer": "Compound developer", "issued": "2026-12-23", "valid_from": "2026-12-23",
                     "valid_until": until, "sites": [{"site": "gc", "tier": "5k"}], "add_ons": ["analytics", "predictive", "assistant", "multisite"],
                     "grace_days": 30}, key, kid)

    async def run():
        async with Pilot(cameras=False, chargers=False, screens=False, login_hint=False) as p:
            call = lambda m, path, tok=None, body=None: asyncio.to_thread(http, m, p.base + path, tok, body)   # noqa: E731
            st, r = await call("POST", "/api/login", None, {"username": "admin", "password": p.admin_password})
            staff = r["token"]
            st, g = await call("GET", "/api/gate7", staff)
            assert st == 200 and not g["ready"] and [c["passed"] for c in g["criteria"]] == [False] * 4, g
            assert g["version"] == "1.0.0"
            # the release
            st, r = await call("POST", "/api/gate7/evidence", staff, {"kind": "release", "url": "https://example.com/opcare-1.0.0.zip", "signatures_checked": True})
            assert st == 400
            st, r = await call("POST", "/api/gate7/evidence", staff, {"kind": "release", "url": "https://github.com/motawiekhaled-art/Opcare-/releases/tag/v1.0.0"})
            assert st == 400                                        # the signatures must have been checked
            st, g = await call("POST", "/api/gate7/evidence", staff, {"kind": "release", "url": "https://github.com/motawiekhaled-art/Opcare-/releases/tag/v1.0.0",
                                                                     "signatures_checked": True})
            assert st == 200 and g["criteria"][0]["passed"], g["criteria"][0]
            # the audit
            st, g = await call("POST", "/api/gate7/evidence", staff, {"kind": "audit", "status": "booked", "body": "Example Certification GmbH",
                                                                     "date": "2027-03-15", "reference": "IEC62443-2027-117"})
            assert st == 200 and g["criteria"][1]["passed"] and "booked" in g["criteria"][1]["detail"]
            # the partners: two certified with two certified engineers each, one registered
            st, r = await call("PUT", "/api/tenants/gc-dev", staff, {"name": "Compound developer", "sites": ["gc"], "roots": ["gc"]})
            assert st == 200, r
            for pid, tier, owns in (("nile", "certified", ["gc-dev"]), ("delta", "premier", []), ("sinai", "registered", [])):
                st, r = await call("PUT", f"/api/partners/{pid}", staff, {"name": pid.title() + " Integrators", "tier": tier, "tenants": owns})
                assert st == 200, r
                for n in (1, 2):
                    u = f"{pid}.eng{n}"
                    st, r = await call("POST", f"/api/partners/{pid}/people", staff, {"username": u, "name": f"{pid} engineer {n}", "password": PW,
                                                                                     "partner_role": "engineer", "must_change_password": False})
                    assert st == 201, r
                    st, r = await call("POST", "/api/login", None, {"username": u, "password": PW})
                    tok = r["token"]
                    st, paper = await call("POST", "/api/training/exams/engineer/start", tok)
                    answers = await p.store.run(right_answers, p.store, paper["attempt_id"])
                    st, r = await call("POST", f"/api/training/attempts/{paper['attempt_id']}/submit", tok, {"answers": answers})
                    assert st == 200 and r["state"] == "passed", r
            st, g = await call("GET", "/api/gate7", staff)
            parts = g["criteria"][3]
            assert parts["passed"] and parts["detail"].startswith("2 of 2"), parts
            assert {x["partner_id"]: x["counts"] for x in parts["evidence"]["partners"]} == {"nile": True, "delta": True, "sinai": False}
            # the first paying customer: a development licence is no proof; a production-signed one with its invoice is
            st, r = await call("POST", "/api/gate7/evidence", staff, {"kind": "customer", "licence": lic(DEV_KEY, "opcare-dev-1"), "invoice": "INV-2026-0042"})
            assert st == 400 and r["error"]["code"] == "DEVELOPMENT_LICENCE"
            prod_lic = lic(prod_pem, "opcare-test-prod", until="2027-12-22")
            forged = {**prod_lic, "licence": {**prod_lic["licence"], "sites": [{"site": "gc", "tier": "unlimited"}]}}
            st, r = await call("POST", "/api/gate7/evidence", staff, {"kind": "customer", "licence": forged, "invoice": "INV-2026-0042"})
            assert st == 400 and r["error"]["code"] == "LICENCE_INVALID"
            st, g = await call("POST", "/api/gate7/evidence", staff, {"kind": "customer", "licence": prod_lic, "invoice": "INV-2026-0042"})
            assert st == 200 and g["criteria"][2]["passed"] and "INV-2026-0042" in g["criteria"][2]["detail"]
            st, state = await call("PUT", "/api/licence", staff, prod_lic)          # it is also the compound's licence
            assert st == 200 and state["licence"]["licence_id"] == "OPC-GC-2027-001" and not state["development"], state
            # ready: an engineer cannot sign, the admin can
            assert g["ready"] and not g["signed"]
            st, r = await call("POST", "/api/users", staff, {"username": "eng.omar", "name": "Omar", "role": "engineer", "password": PW, "must_change_password": False})
            st, r = await call("POST", "/api/login", None, {"username": "eng.omar", "password": PW})
            st, r = await call("POST", "/api/gate7/sign", r["token"], {"name": "Omar"})
            assert st == 403
            st, g = await call("POST", "/api/gate7/sign", staff, {"name": "Khaled", "title": "CEO, Opcare Smart Services", "comment": "Launched"})
            assert st == 200 and g["signed"] and g["signoffs"][0]["name"] == "Khaled"
            # a revoked certificate drops a partner below two: the gate says so
            st, certs = await call("GET", "/api/training/certificates", staff)
            nile = next(c for c in certs["certificates"] if c["holder"] == "nile.eng1")
            st, r = await call("POST", f"/api/training/certificates/{nile['cert_id']}/revoke", staff, {"reason": "left the company"})
            assert st == 200
            st, g = await call("GET", "/api/gate7", staff)
            assert not g["criteria"][3]["passed"] and not g["signed"], g["criteria"][3]
            st, log = await call("GET", "/api/audit?limit=500", staff)
            assert {"gate7.evidence", "gate7.sign"} <= {e["action"] for e in log}
            print("\n  Gate 7: release recorded, audit booked, first paying customer OPC-GC-2027-001 (production key), "
                  "partners Nile + Delta certified (Sinai registered) → signed; a revoked certificate reopens it")
    try:
        asyncio.run(run())
    finally:
        licence_keys.TRUSTED.pop("opcare-test-prod", None)
