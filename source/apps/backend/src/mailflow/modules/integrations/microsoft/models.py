"""Microsoft 365 connection state.

Sprint 1 created ``microsoft_connections`` as an inactive placeholder. Sprint 2
(migration ``0002``) extended it for the real OAuth flow and added the two tables
that make the flow safe: the short-lived OAuth state and the encrypted credential
store.

The invariant that survived both sprints: **no column of a domain table ever
holds a credential in clear text.** ``encrypted_credential_reference`` is an
opaque handle into ``microsoft_stored_credentials``, not the secret itself, and
even that table holds only AES-256-GCM ciphertext.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from mailflow.db.base import Base, TenantScopedMixin, TimestampMixin, UUIDPrimaryKeyMixin
from mailflow.db.types import enum_type


class ConnectionType(StrEnum):
    """How the connection was authorised.

    ``delegated`` is the only type Sprint 2 implements - see ADR-0007 for why
    application permissions are deliberately not chosen yet.
    """

    delegated = "delegated"
    application = "application"


class ConnectionStatus(StrEnum):
    not_connected = "not_connected"
    pending_consent = "pending_consent"
    connected = "connected"
    degraded = "degraded"
    reauthorization_required = "reauthorization_required"
    revoked = "revoked"
    error = "error"


#: States in which the connection may still be used for Graph calls.
USABLE_STATUSES = frozenset({ConnectionStatus.connected, ConnectionStatus.degraded})

#: States from which a new consent round trip makes sense.
CONNECTABLE_STATUSES = frozenset(
    {
        ConnectionStatus.not_connected,
        ConnectionStatus.pending_consent,
        ConnectionStatus.reauthorization_required,
        ConnectionStatus.revoked,
        ConnectionStatus.error,
        ConnectionStatus.degraded,
    }
)


class MicrosoftConnection(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    __tablename__ = "microsoft_connections"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "connection_type",
            "microsoft_tenant_id",
            name="uq_microsoft_connections_tenant_type_ms_tenant",
        ),
        Index("ix_microsoft_connections_tenant_id_status", "tenant_id", "status"),
    )

    connection_type: Mapped[ConnectionType] = mapped_column(
        enum_type(ConnectionType, "microsoft_connection_type"),
        nullable=False,
        default=ConnectionType.delegated,
    )
    #: The Microsoft Entra tenant GUID.  Never used as a MailFlow tenant id and
    #: never used to derive authorization - it arrives in an OAuth callback and is
    #: therefore attacker-influenceable data.
    microsoft_tenant_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    microsoft_tenant_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    #: UPN or object id of the account that granted consent.
    microsoft_account_identifier: Mapped[str | None] = mapped_column(String(320), nullable=True)
    status: Mapped[ConnectionStatus] = mapped_column(
        enum_type(ConnectionStatus, "microsoft_connection_status"),
        nullable=False,
        default=ConnectionStatus.not_connected,
    )
    granted_scopes: Mapped[list[str]] = mapped_column(
        ARRAY(String(128)), nullable=False, default=list, server_default="{}"
    )
    #: Opaque handle into ``microsoft_stored_credentials``. Contains no secret.
    encrypted_credential_reference: Mapped[str | None] = mapped_column(String(128), nullable=True)
    connected_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    connected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_validated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: Expiry of the currently stored access token, for display only.
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Stable, non-sensitive classification such as ``invalid_grant``.
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)

    @property
    def is_usable(self) -> bool:
        return self.status in USABLE_STATUSES and self.encrypted_credential_reference is not None

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<MicrosoftConnection id={self.id} tenant_id={self.tenant_id} {self.status}>"


class OAuthState(UUIDPrimaryKeyMixin, Base):
    """Single-use binding between an OAuth round trip and a principal.

    This row *is* the proof of which MailFlow tenant and user started the flow.
    The callback carries only ``code`` and ``state``; the tenant is read back from
    here, never from the callback, so a redirect cannot be pointed at a different
    tenant.

    Not tenant-scoped at the database level because the callback arrives without a
    session context. Every read filters by the state digest, which is
    unguessable (256 bits).
    """

    __tablename__ = "microsoft_oauth_states"
    __table_args__ = (
        Index("ix_microsoft_oauth_states_expires_at", "expires_at"),
        Index("ix_microsoft_oauth_states_tenant_id", "tenant_id"),
    )

    #: SHA-256 of the value that travelled through the browser.
    state_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    connection_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("microsoft_connections.id", ondelete="CASCADE"),
        nullable=True,
    )
    #: PKCE verifier, encrypted with the credential key and bound to the digest.
    code_verifier_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    nonce: Mapped[str] = mapped_column(String(64), nullable=False)
    redirect_uri: Mapped[str] = mapped_column(String(500), nullable=False)
    requested_scopes: Mapped[list[str]] = mapped_column(
        ARRAY(String(128)), nullable=False, default=list, server_default="{}"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    def __repr__(self) -> str:  # pragma: no cover - never render the state
        return f"<OAuthState id={self.id} tenant_id={self.tenant_id}>"


class StoredCredential(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Encrypted credential envelope.

    Kept in its own table so the domain tables can be dumped, replicated or handed
    to a support engineer without carrying token material. The ciphertext binds
    the connection id as additional authenticated data, so a row cannot be moved
    to a different connection.
    """

    __tablename__ = "microsoft_stored_credentials"

    reference: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    connection_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("microsoft_connections.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    key_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    #: Expiry of the access token inside the envelope; the refresh token outlives it.
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    def __repr__(self) -> str:  # pragma: no cover - never render the ciphertext
        return f"<StoredCredential reference={self.reference} connection_id={self.connection_id}>"
