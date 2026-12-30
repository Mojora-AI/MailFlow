"""Append-only audit trail."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Index, String, func
from sqlalchemy.dialects.postgresql import INET
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from mailflow.db.base import Base, UUIDPrimaryKeyMixin, utcnow
from mailflow.db.types import enum_type


class ActorType(StrEnum):
    user = "user"
    system = "system"
    integration = "integration"


class AuditOutcome(StrEnum):
    success = "success"
    failure = "failure"
    denied = "denied"


class AuditEvent(UUIDPrimaryKeyMixin, Base):
    """One recorded decision.

    ``tenant_id`` is nullable on purpose: sign-in and sign-out happen before a
    tenant is selected.  Those platform-plane rows are only readable through an
    explicit row-level-security bypass and are never returned by the tenant audit
    endpoint.

    ``metadata_json`` is passed through :func:`mailflow.core.redaction.redact`
    before it is written.  Passwords, tokens, secrets, mail bodies, subjects and
    full recipient lists must never reach this table.
    """

    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_events_tenant_id_created_at", "tenant_id", "created_at"),
        Index("ix_audit_events_tenant_id_action", "tenant_id", "action"),
        Index("ix_audit_events_resource", "tenant_id", "resource_type", "resource_id"),
        Index("ix_audit_events_correlation_id", "correlation_id"),
    )

    tenant_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=True,
        index=True,
    )
    actor_type: Mapped[ActorType] = mapped_column(
        enum_type(ActorType, "audit_actor_type"), nullable=False, default=ActorType.user
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    actor_label: Mapped[str | None] = mapped_column(String(200), nullable=True)
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    resource_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resource_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    outcome: Mapped[AuditOutcome] = mapped_column(
        enum_type(AuditOutcome, "audit_outcome"), nullable=False, default=AuditOutcome.success
    )
    correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON, nullable=False, default=dict
    )
    # Truncated network prefix, never the full address (GDPR data minimisation).
    source_ip_prefix: Mapped[str | None] = mapped_column(INET, nullable=True)
    # A Python-side default is important here, not cosmetic: a server default
    # would force SQLAlchemy to read the row back after INSERT, and the audit
    # policy intentionally does not allow SELECT on platform-plane rows.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        server_default=func.now(),
        index=True,
    )
