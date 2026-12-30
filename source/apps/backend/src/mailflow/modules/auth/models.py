"""Identity: users, tenant memberships and refresh sessions.

Design note for the later Microsoft Entra ID rollout (ADR-0003): ``User`` holds
no assumption that a password exists.  ``password_hash`` is nullable, and an
external identity is modelled by ``external_idp`` / ``external_subject``.  Adding
Entra ID means creating users with ``password_hash = NULL`` and populating those
two columns - memberships, roles and every downstream table stay untouched.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import INET
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from mailflow.core.permissions import Role
from mailflow.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from mailflow.db.types import enum_type


class UserStatus(StrEnum):
    active = "active"
    invited = "invited"
    disabled = "disabled"


class MembershipStatus(StrEnum):
    active = "active"
    invited = "invited"
    disabled = "disabled"


class User(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A person.  Users are platform-level and may belong to several tenants."""

    __tablename__ = "users"

    email: Mapped[str] = mapped_column(String(320), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    # NULL for federated identities that never had a local password.
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[UserStatus] = mapped_column(
        enum_type(UserStatus, "user_status"), nullable=False, default=UserStatus.active
    )
    # Platform-wide elevation lives here, deliberately separate from tenant roles.
    is_platform_admin: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    external_idp: Mapped[str | None] = mapped_column(String(64), nullable=True)
    external_subject: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "external_idp", "external_subject", name="uq_users_external_idp_external_subject"
        ),
    )

    @property
    def is_active(self) -> bool:
        return self.status is UserStatus.active

    def __repr__(self) -> str:  # pragma: no cover - never render the hash
        return f"<User id={self.id} status={self.status}>"


class TenantMembership(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Binds a user to a tenant with exactly one role.

    Not tenant-scoped in the row-level-security sense: this is the auth plane that
    *establishes* the tenant context, so it must be readable before a context
    exists.  Access is guarded in :mod:`mailflow.modules.memberships.service`.
    """

    __tablename__ = "tenant_memberships"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", name="uq_tenant_memberships_tenant_id_user_id"),
        Index("ix_tenant_memberships_user_id_status", "user_id", "status"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False,
        index=True,
    )
    role: Mapped[Role] = mapped_column(
        enum_type(Role, "membership_role"), nullable=False, default=Role.member
    )
    status: Mapped[MembershipStatus] = mapped_column(
        enum_type(MembershipStatus, "membership_status"),
        nullable=False,
        default=MembershipStatus.active,
    )

    @property
    def is_active(self) -> bool:
        return self.status is MembershipStatus.active


class RefreshSession(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Server side record of a refresh token.

    Only the SHA-256 digest is stored, so a database dump yields nothing usable.
    Rotation creates a new row in the same ``family_id``; presenting an already
    rotated token is treated as theft and revokes the whole family.
    """

    __tablename__ = "refresh_sessions"
    __table_args__ = (
        Index("ix_refresh_sessions_user_id_revoked_at", "user_id", "revoked_at"),
        Index("ix_refresh_sessions_family_id", "family_id"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    family_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    active_tenant_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("tenants.id", ondelete="SET NULL"), nullable=True
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    replaced_by_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    # Truncated to /24 (IPv4) or /48 (IPv6) before storage - see redaction docs.
    source_ip_prefix: Mapped[str | None] = mapped_column(INET, nullable=True)
    user_agent_family: Mapped[str | None] = mapped_column(String(64), nullable=True)

    def __repr__(self) -> str:  # pragma: no cover - never render the digest
        return f"<RefreshSession id={self.id} user_id={self.user_id}>"
