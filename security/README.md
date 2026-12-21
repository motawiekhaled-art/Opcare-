# Security (roadmap step 5.3)

| What | Where |
|---|---|
| Zones and conduits design | [docs/security/zones-and-conduits.md](../docs/security/zones-and-conduits.md) |
| Hardening guide (every setting and its default) | [docs/security/hardening.md](../docs/security/hardening.md) |
| IEC 62443-3-3 SL 2 gap assessment | [docs/security/iec62443-3-3-gap-assessment.md](../docs/security/iec62443-3-3-gap-assessment.md), generated from [iec62443/sl2-register.json](iec62443/sl2-register.json) by `python security/iec62443/gap_report.py` |
| Automated penetration test | [pentest/](pentest/): `pentest.py` (the checks PT-xx), `run.py` (command line) |
| Scope for an external tester | [pentest/scope-external.md](pentest/scope-external.md) |

## Running the penetration test against an installation

From the platform computer of a `deploy/` installation:

```bash
pip install "paho-mqtt>=2.1,<3"
python security/pentest/run.py --url http://127.0.0.1:8080 --https-url https://localhost:8443 \
    --secrets deploy/secrets --site <site-id> --mqtt 127.0.0.1:1883 --mqtt-tls 127.0.0.1:8883 --report pentest.md
```

The test creates throwaway `pt-*` accounts and deletes them at the end, and it never writes to a device. The
brute-force checks block the tester's address at the platform for five minutes (`--no-brute-force` skips them).
Exit code 1 means at least one check failed; `pentest.md` lists them. During a site acceptance test, add
`--sat <SAT id>` to attach the results to its test D.01 (Gate 5, `docs/sat/site-acceptance-test.md`).

## Where it runs automatically

- `platform/tests/test_security_pentest.py`: every check against a test platform with HTTPS, and the broker ACL on a
  real Mosquitto.
- `platform/tests/test_security_gui.py`: every screen under the real Content-Security-Policy, with stored-XSS payloads.
- `pilots/gated-community/tests/test_gc13_security.py` (GC.13): the full compound twin attacked.
- CI "Release install check": `run.py` against the real single-box installation (HTTPS, broker accounts, ACL, TLS).
