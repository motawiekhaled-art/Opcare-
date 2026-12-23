## What and why

## Tests

## Security checklist (IEC 62443-4-1 SR-5 / SD-3 / SI-1; docs/security/sdl-process.md)

- [ ] No new interface, role, request type to devices or dependency — or its security impact is described below.
- [ ] Read-only images unchanged (`readonly_manifest.py`); writing only in the control images.
- [ ] New handlers call `auth(...)`, and serve customers' people only with `tenant=True` and a scope filter.
- [ ] Inputs checked (schema or explicit validation); SQL parameterised; no secrets in logs, URLs or responses.
- [ ] Licences of new dependencies allowed (no AGPL, SSPL, BSL, non-commercial); SBOM job green.
- [ ] Threat model, hardening guide and manuals updated where the change affects them.

Security impact:
