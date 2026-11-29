"""Patient privacy for clinical connectors (spec section 14a, draft.8).

Medical messages carry patient identity next to the measurements. Connectors apply one rule at the edge,
before anything is published:

  pseudonymize (default)  patient identifiers become a keyed pseudonym "p-<16 hex>" (HMAC-SHA256 of the
                          identifier with the source's key); names, birth dates, addresses and phone numbers
                          are dropped. The same patient gives the same pseudonym on every node that shares the
                          key, and the identifier cannot be recovered without the key.
  drop                    no patient field leaves the connector at all.
  keep                    identifiers and names pass unchanged (only for systems cleared to hold patient data).

Tags never name a patient: they name a bed, a device or an analyzer. Patient pseudonyms appear only in event
attributes and browse results.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets as _secrets
from pathlib import Path

MODES = ("pseudonymize", "drop", "keep")


class Privacy:
    def __init__(self, mode: str = "pseudonymize", key: bytes | None = None):
        if mode not in MODES:
            raise ValueError(f"privacy mode {mode!r}")
        self.mode = mode
        self.key = key or b""

    @classmethod
    def from_config(cls, privacy: dict | None, secret, key_file: Path | None) -> "Privacy":
        """privacy: the connection's {mode, key_ref}. Without key_ref the key is generated once and kept in the
        source's /data folder (key_file), so pseudonyms stay stable across restarts."""
        p = privacy or {}
        mode = p.get("mode", "pseudonymize")
        if mode != "pseudonymize":
            return cls(mode)
        if p.get("key_ref"):
            return cls(mode, secret(p["key_ref"]).strip().encode())
        key = None
        if key_file is not None:
            try:
                key = bytes.fromhex(key_file.read_text().strip())
            except (OSError, ValueError):
                key = _secrets.token_bytes(32)
                try:
                    key_file.write_text(key.hex())
                    key_file.chmod(0o600)
                except OSError:
                    pass
        return cls(mode, key or _secrets.token_bytes(32))

    def patient_id(self, value) -> str | None:
        """An identifier (MRN, specimen patient ID, FHIR reference) as it may leave the connector."""
        if value in (None, ""):
            return None
        v = str(value).strip()
        if self.mode == "drop":
            return None
        if self.mode == "keep":
            return v
        return "p-" + hmac.new(self.key, v.upper().encode(), hashlib.sha256).hexdigest()[:16]

    def name(self, value) -> str | None:
        """Names, birth dates, addresses, phone numbers: only in keep mode."""
        return str(value) if self.mode == "keep" and value not in (None, "") else None

    def patient_attrs(self, pid=None, name=None) -> dict:
        out = {}
        p = self.patient_id(pid)
        if p:
            out["patient"] = p
        n = self.name(name)
        if n:
            out["patient_name"] = n
        return out
