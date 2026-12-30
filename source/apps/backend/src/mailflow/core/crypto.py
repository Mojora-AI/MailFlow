"""Authenticated encryption for credential material.

AES-256-GCM with a random 96-bit nonce. Two properties matter here beyond
"it is encrypted":

* **Additional authenticated data.** Every envelope binds a context string - the
  connection id, or the OAuth state digest. A ciphertext copied from one row to
  another therefore fails to decrypt instead of silently yielding the wrong
  tenant's token.
* **A version prefix.** The envelope carries a key version so that a rotation
  pass can re-encrypt while both keys are available, without guessing which key
  produced which row.

Envelope format (all url-safe base64, joined by ``.``)::

    v<key_version>.<nonce>.<ciphertext||tag>
"""

from __future__ import annotations

import base64
import os
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

NONCE_BYTES = 12
KEY_BYTES = 32
CURRENT_KEY_VERSION = 1


class CryptoError(Exception):
    """Raised when an envelope cannot be produced or opened.

    The message is deliberately generic: a decryption failure must not tell an
    attacker whether the key, the nonce or the additional data was wrong.
    """


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _unb64(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    try:
        return base64.urlsafe_b64decode(value + padding)
    except Exception as exc:  # pragma: no cover - defensive
        raise CryptoError("malformed envelope") from exc


def load_key(encoded: str) -> bytes:
    raw = _unb64(encoded)
    if len(raw) != KEY_BYTES:
        raise CryptoError("encryption key must be exactly 32 bytes")
    return raw


@dataclass(frozen=True, slots=True)
class Envelope:
    key_version: int
    payload: str

    def __repr__(self) -> str:  # pragma: no cover - never render the ciphertext
        return f"Envelope(key_version={self.key_version}, payload=[redacted])"

    __str__ = __repr__


class CredentialCipher:
    """Encrypt and decrypt short secrets bound to a context."""

    def __init__(self, key: str, *, key_version: int = CURRENT_KEY_VERSION) -> None:
        self._aead = AESGCM(load_key(key))
        self.key_version = key_version

    def encrypt(self, plaintext: str, *, context: str) -> Envelope:
        if not context:
            raise CryptoError("an encryption context is mandatory")
        nonce = os.urandom(NONCE_BYTES)
        ciphertext = self._aead.encrypt(
            nonce, plaintext.encode("utf-8"), context.encode("utf-8")
        )
        payload = f"v{self.key_version}.{_b64(nonce)}.{_b64(ciphertext)}"
        return Envelope(key_version=self.key_version, payload=payload)

    def decrypt(self, payload: str, *, context: str) -> str:
        try:
            version_part, nonce_part, cipher_part = payload.split(".", 2)
            if not version_part.startswith("v"):
                raise ValueError("missing version prefix")
            int(version_part[1:])
        except ValueError as exc:
            raise CryptoError("malformed envelope") from exc

        nonce = _unb64(nonce_part)
        ciphertext = _unb64(cipher_part)
        try:
            plaintext = self._aead.decrypt(nonce, ciphertext, context.encode("utf-8"))
        except InvalidTag as exc:
            # Wrong key, tampered ciphertext or a mismatched context all end here,
            # and the caller must not be able to tell them apart.
            raise CryptoError("credential could not be decrypted") from exc
        return plaintext.decode("utf-8")

    @staticmethod
    def envelope_version(payload: str) -> int:
        head = payload.split(".", 1)[0]
        try:
            return int(head[1:])
        except (ValueError, IndexError) as exc:
            raise CryptoError("malformed envelope") from exc


def generate_key() -> str:
    """Convenience for operators: a fresh, correctly encoded key."""
    return _b64(os.urandom(KEY_BYTES))
