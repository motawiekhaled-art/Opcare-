"""Secrets kept in the database, encrypted at rest (roadmap step 9.0, review finding L7).

The data key is 32 random bytes in a file the platform reads but the database never holds: OPCARE_DATA_KEY_FILE
(/run/opcare/data_key in deploy/, written by setup.py), or OPCARE_DATA_KEY (base64) for tests. A sealed value is
"v1:" + base64(nonce + AES-256-GCM ciphertext); its purpose and record id are the associated data, so a sealed
value copied to another record or field does not open.

Without a data key (a development run), values are kept as they are and `plain` is True: the self-watch alarm and
the desk page say so. Values written before 9.0 (no "v1:") are read as they are and sealed at the next start.
"""
from __future__ import annotations

import base64
import logging
import os
import pathlib
import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

log = logging.getLogger("opcare.vault")
PREFIX = "v1:"
DEFAULT_FILE = "/run/opcare/data_key"


class VaultError(Exception):
    pass


def _load_key() -> bytes | None:
    raw = os.environ.get("OPCARE_DATA_KEY")
    if raw:
        key = base64.b64decode(raw)
    else:
        path = pathlib.Path(os.environ.get("OPCARE_DATA_KEY_FILE") or DEFAULT_FILE)
        try:
            key = base64.b64decode(path.read_text().strip())
        except OSError:
            return None
    if len(key) != 32:
        raise VaultError("the data key must be 32 bytes (base64)")
    return key


def new_key() -> str:
    """A fresh data key, base64: what setup.py writes to secrets/platform/data_key."""
    return base64.b64encode(secrets.token_bytes(32)).decode()


class Vault:
    def __init__(self, key: bytes | None = None, load: bool = True):
        self._aead = None
        k = key if key is not None else (_load_key() if load else None)
        if k:
            self._aead = AESGCM(k)

    @property
    def plain(self) -> bool:
        return self._aead is None

    @staticmethod
    def sealed(value) -> bool:
        return isinstance(value, str) and value.startswith(PREFIX)

    def seal(self, value: str, purpose: str) -> str:
        if self._aead is None or not value or self.sealed(value):
            return value
        nonce = secrets.token_bytes(12)
        ct = self._aead.encrypt(nonce, value.encode(), purpose.encode())
        return PREFIX + base64.b64encode(nonce + ct).decode()

    def open(self, value: str, purpose: str) -> str:
        if not self.sealed(value):
            return value or ""
        if self._aead is None:
            raise VaultError("a sealed secret but no data key (OPCARE_DATA_KEY_FILE)")
        raw = base64.b64decode(value[len(PREFIX):])
        try:
            return self._aead.decrypt(raw[:12], raw[12:], purpose.encode()).decode()
        except Exception as e:                                # noqa: BLE001 – wrong key, or moved to another record
            raise VaultError(f"the secret for {purpose} does not open with this data key") from e
