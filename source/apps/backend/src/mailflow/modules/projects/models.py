"""Projects of a tenant, optionally attached to a customer."""

from __future__ import annotations

import uuid
from enum import StrEnum

from sqlalchemy import ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from mailflow.db.base import Base, TenantScopedMixin, TimestampMixin, UUIDPrimaryKeyMixin
from mailflow.db.types import enum_type


class ProjectStatus(StrEnum):
    active = "active"
    on_hold = "on_hold"
    completed = "completed"
    archived = "archived"


class Project(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    __tablename__ = "projects"
    __table_args__ = (
        # Project numbers are unique inside a tenant, not across the platform.
        UniqueConstraint(
            "tenant_id", "project_number", name="uq_projects_tenant_id_project_number"
        ),
        Index("ix_projects_tenant_id_customer_id", "tenant_id", "customer_id"),
        Index("ix_projects_tenant_id_status", "tenant_id", "status"),
    )

    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("customers.id", ondelete="SET NULL"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    project_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[ProjectStatus] = mapped_column(
        enum_type(ProjectStatus, "project_status"), nullable=False, default=ProjectStatus.active
    )
    #: Relative hint for the *later* SharePoint/OneDrive archive. Never an
    #: absolute local path and never used to write anything in this sprint.
    archive_path_hint: Mapped[str | None] = mapped_column(String(500), nullable=True)
