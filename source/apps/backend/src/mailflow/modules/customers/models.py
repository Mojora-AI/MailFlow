"""Customers of a tenant."""

from __future__ import annotations

from enum import StrEnum

from sqlalchemy import Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from mailflow.db.base import Base, TenantScopedMixin, TimestampMixin, UUIDPrimaryKeyMixin
from mailflow.db.types import enum_type


class CustomerStatus(StrEnum):
    active = "active"
    inactive = "inactive"
    archived = "archived"


class Customer(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    __tablename__ = "customers"
    __table_args__ = (
        # Uniqueness is per tenant, never global: two tenants may legitimately use
        # the same customer number.
        UniqueConstraint(
            "tenant_id", "customer_number", name="uq_customers_tenant_id_customer_number"
        ),
        Index("ix_customers_tenant_id_name", "tenant_id", "name"),
        Index("ix_customers_tenant_id_status", "tenant_id", "status"),
    )

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    customer_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: Domains that later help attribute an incoming mail to this customer.
    known_email_domains: Mapped[list[str]] = mapped_column(
        ARRAY(String(255)), nullable=False, default=list, server_default="{}"
    )
    status: Mapped[CustomerStatus] = mapped_column(
        enum_type(CustomerStatus, "customer_status"),
        nullable=False,
        default=CustomerStatus.active,
    )
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)
