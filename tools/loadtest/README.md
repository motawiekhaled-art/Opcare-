# Load tests

`residents_load.py`: 300 residents at once (Gate 9). Each virtual resident has its own connection and session; they
sign in over 30 seconds, then all use the residents' app at the same moment (home, meters, alerts, notices, passes,
requests, a visitor pass made and cancelled), three visits each. The targets: no errors, 95 % of answers within 1 s,
95 % of sign-ins within 3 s. Standard library only.

```bash
python tools/loadtest/residents_load.py --url http://127.0.0.1:8080 \
    --admin-password-file deploy/secrets/platform/admin_password --setup --gate9
```

`--setup` adds one test resident per villa (`loadtest+…@example.invalid`), accepts their invitations and deletes them at
the end: run it on a staging copy (no public address, so invitations come back as links) or the twin, never on a live
compound. `--accounts file.json` uses residents who already have a password instead. `--gate9` records the result as
Gate 9's load evidence; the server checks it against the residents it answered itself during the run.

On the twin (GC.31, 2-core runner, twin running in the same machine) it measures about 7,500 requests in 36 s with no
errors, 95 % within 0.5–0.7 s and sign-ins within 0.1 s.
