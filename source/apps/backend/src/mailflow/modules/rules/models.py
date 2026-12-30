"""Processing rules - prepared data model, no evaluation engine yet.

The rule engine is scheduled for the classification sprint.  The table exists now
so that the tenant model and the isolation guarantees are complete and so that
rules can be seeded and reviewed before any automation acts on them.

``conditions`` and ``actions`` are JSON documents.  They are validated for shape
on write (see :mod:`mailflow.modules.rules.schemas`) but are never executed in
this sprint - ``enabled`` has no runtime effect yet.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from sqlalchemy import JSON, Boolean, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from mailflow.db.base import Base, TenantScopedMixin, TimestampMixin, UUIDPrimaryKeyMixin
from mailflow.db.types import enum_type


class RuleType(StrEnum):
    sender_domain = "sender_domain"
    subject_pattern = "subject_pattern"
    attachment_type = "attachment_type"
    composite = "composite"


class ProcessingRule(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    __tablename__ = "processing_rules"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_processing_rules_tenant_id_name"),
        Index("ix_processing_rules_tenant_id_priority", "tenant_id", "priority"),
    )

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    rule_type: Mapped[RuleType] = mapped_column(
        enum_type(RuleType, "processing_rule_type"), nullable=False
    )
    conditions: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    actions: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
