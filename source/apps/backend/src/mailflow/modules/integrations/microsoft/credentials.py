"""Server-side credential store.

Microsoft access and refresh tokens never touch a domain table, an API response
or a log. They live here, AES-256-GCM encrypted, addressed by an opaque
reference, with the connection id bound in as additional authenticated data.

The abstraction is deliberately small - :class:`CredentialStore` has four methods -
so that swapping the local encrypted backend for an external secret store (Azure
Key Vault, HashiCorp Vault) is a single-class change.
"""

from __future__ import annotations

import json
import secrets
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.core.config import Settings
from mailflow.core.crypto import CredentialCipher, CryptoError
from mailflow.core.logging import get_logger
from mailflow.modules.integrations.microsoft.models import StoredCredential
from mailflow.modules.integrations.microsoft.ports import TokenSet

logger = get_logger(__name__)

REFERENCE_BYTES = 24


class CredentialStoreError(Exception):
    """Raised when a credential cannot be stored or retrieved."""


def _context(connection_id: uuid.UUID) -> str:
    """Additional authenticated data.

    Binding the connection id means a ciphertext moved to another connection's row
    fails to decrypt rather than silently authorising the wrong tenant's mailbox.
    """
    return f"microsoft-connection:{connection_id}"


def _serialise(token_set: TokenSet) -> str:
    return json.dumps(
        {
            "access_token": token_set.access_token,
            "refresh_token": token_set.refresh_token,
            "expires_at": token_set.expires_at.isoformat(),
            "granted_scopes": list(token_set.granted_scopes),
            "token_type": token_set.token_type,
        }
    )


def _deserialise(payload: str) -> TokenSet:
    data: dict[str, Any] = json.loads(payload)
    return TokenSet(
        access_token=data["access_token"],
        refresh_token=data.get("refresh_token"),
        expires_at=datetime.fromisoformat(data["expires_at"]),
        granted_scopes=tuple(data.get("granted_scopes", ())),
        token_type=data.get("token_type", "Bearer"),
    )


class CredentialStore:
    """Encrypted storage for one connection's token set."""

    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.cipher = CredentialCipher(settings.credential_encryption_key)

    async def store(
        self, *, connection_id: uuid.UUID, token_set: TokenSet, reference: str | None = None
    ) -> str:
        """Write (or replace) the credential and return its reference.

        Rotation is atomic in the sense that matters: the row is updated inside
        the caller's transaction, so a crash between "Microsoft invalidated the
        old refresh token" and "we stored the new one" cannot leave a committed
        row pointing at a dead token.
        """
        envelope = self.cipher.encrypt(_serialise(token_set), context=_context(connection_id))
        reference = reference or f"cred_{secrets.token_urlsafe(REFERENCE_BYTES)}"

        existing = await self._load_row(reference)
        if existing is None:
            self.session.add(
                StoredCredential(
                    reference=reference,
                    connection_id=connection_id,
                    key_version=envelope.key_version,
                    ciphertext=envelope.payload,
                    expires_at=token_set.expires_at,
                )
            )
        else:
            if existing.connection_id != connection_id:
                # Should be impossible; treat it as corruption rather than
                # overwriting another connection's credential.
                raise CredentialStoreError("credential reference belongs to another connection")
            existing.ciphertext = envelope.payload
            existing.key_version = envelope.key_version
            existing.expires_at = token_set.expires_at

        await self.session.flush()
        return reference

    async def load(self, *, connection_id: uuid.UUID, reference: str) -> TokenSet:
        row = await self._load_row(reference)
        if row is None or row.connection_id != connection_id:
            raise CredentialStoreError("credential not found")
        try:
            payload = self.cipher.decrypt(row.ciphertext, context=_context(connection_id))
            return _deserialise(payload)
        except (CryptoError, KeyError, ValueError) as exc:
            logger.error(
                "stored credential could not be opened",
                extra={"connection_id": str(connection_id), "error_code": "credential_unreadable"},
            )
            raise CredentialStoreError("credential could not be read") from exc

    async def delete(self, *, connection_id: uuid.UUID, reference: str | None = None) -> int:
        """Remove the credential.

        Disconnecting must leave nothing usable behind, so this deletes the row
        rather than marking it. The ciphertext is gone with it.
        """
        statement = delete(StoredCredential).where(
            StoredCredential.connection_id == connection_id
        )
        if reference:
            statement = statement.where(StoredCredential.reference == reference)
        result = await self.session.execute(statement)
        await self.session.flush()
        return int(result.rowcount or 0)  # type: ignore[attr-defined]

    async def expires_at(self, *, reference: str) -> datetime | None:
        row = await self._load_row(reference)
        return row.expires_at if row else None

    async def _load_row(self, reference: str) -> StoredCredential | None:
        result = await self.session.execute(
            select(StoredCredential).where(StoredCredential.reference == reference)
        )
        return result.scalar_one_or_none()


def token_needs_refresh(token_set: TokenSet, *, skew_seconds: int = 120) -> bool:
    """True shortly *before* expiry, so a long request does not fail mid-flight."""
    remaining = (token_set.expires_at - datetime.now(UTC)).total_seconds()
    return remaining <= skew_seconds
