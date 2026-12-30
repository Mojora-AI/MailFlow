"""Tenant and tenant configuration."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from sqlalchemy import JSON, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from mailflow.db.base import Base, TenantScopedMixin, TimestampMixin, UUIDPrimaryKeyMixin
from mailflow.db.types import enum_type


class TenantStatus(StrEnum):
    active = "active"
    suspended = "suspended"
    archived = "archived"


class Tenant(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One customer company.  The root of every isolation boundary."""

    __tablename__ = "tenants"

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    status: Mapped[TenantStatus] = mapped_column(
        enum_type(TenantStatus, "tenant_status"),
        nullable=False,
        default=TenantStatus.active,
    )
    default_locale: Mapped[str] = mapped_column(String(16), nullable=False, default="de-DE")
    default_timezone: Mapped[str] = mapped_column(
        String(64), nullable=False, default="Europe/Berlin"
    )

    @property
    def is_active(self) -> bool:
        return self.status is TenantStatus.active


class TenantSetting(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Key/value configuration per tenant.

    The value is a JSON document so that structured settings (for example the
    mail import window) do not need a schema migration per option.  Keys are
    namespaced with dots, e.g. ``mail.import.window_days``.
    """

    __tablename__ = "tenant_settings"
    __table_args__ = (
        UniqueConstraint("tenant_id", "key", name="uq_tenant_settings_tenant_id_key"),
        Index("ix_tenant_settings_tenant_id_key", "tenant_id", "key"),
    )

    key: Mapped[str] = mapped_column(String(128), nullable=False)
    value: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)
