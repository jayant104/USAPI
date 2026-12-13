"""AES-256-GCM authenticated encryption vault for session credentials."""

from __future__ import annotations

import json
import os
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import get_settings


class SessionVault:
    """Encrypts and decrypts session payloads (cookies, storage_state, tokens)."""

    def __init__(self, key: bytes | None = None) -> None:
        self._key = key or get_settings().resolve_master_key()
        if len(self._key) != 32:
            raise ValueError("Vault key must be 32 bytes for AES-256-GCM.")
        self._aesgcm = AESGCM(self._key)

    def encrypt_json(self, payload: dict[str, Any], aad: str = "") -> tuple[bytes, bytes]:
        """Serialize payload to JSON and encrypt with AES-256-GCM.

        Returns (nonce, ciphertext).
        """
        nonce = os.urandom(12)
        plaintext = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        aad_bytes = aad.encode("utf-8") if aad else None
        ciphertext = self._aesgcm.encrypt(nonce, plaintext, aad_bytes)
        return nonce, ciphertext

    def decrypt_json(self, nonce: bytes, ciphertext: bytes, aad: str = "") -> dict[str, Any]:
        """Decrypt AES-256-GCM ciphertext and parse JSON payload."""
        aad_bytes = aad.encode("utf-8") if aad else None
        plaintext = self._aesgcm.decrypt(nonce, ciphertext, aad_bytes)
        return json.loads(plaintext.decode("utf-8"))


def get_vault() -> SessionVault:
    return SessionVault()
