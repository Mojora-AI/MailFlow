"""Operational notifications.

What this table is for: telling a person that something happened in *their*
tenant that they may need to act on.  An import finished, a document wants a
human, a connection expired.  It is not an activity stream and not a second
audit trail - the audit trail records every decision for governance, this
records the handful of events a person should notice.

Addressing is a fan-out: one row per recipient.  The alternative - one row per
event plus a join table for read state - keeps fewer rows but turns every read
into a join and makes "unread count" the expensive query on the busiest path.
Recipients are resolved at emit time from the active memberships, filtered by
the permission the notification's subject requires, so a member who may not read
documents never receives a document notification in the first place.

``dedupe_key`` is what keeps a worker that retries from producing five copies of
the same message.  It is unique per recipient.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from mailflow.db.base import Base, TenantScopedMixin, TimestampMixin, UUIDPrimaryKeyMixin
from mailflow.db.types import enum_type


class NotificationType(StrEnum):
    """What happened. The frontend maps these to an icon, never to a colour."""

    # --- mail import ------------------------------------------------------
    import_completed = "import_completed"
    import_failed = "import_failed"
    # --- documents --------------------------------------------------------
    document_needs_review = "document_needs_review"
    document_ready_to_archive = "document_ready_to_archive"
    document_archived = "document_archived"
    document_archive_failed = "document_archive_failed"
    # --- microsoft 365 ----------------------------------------------------
    connection_established = "connection_established"
    connection_lost = "connection_lost"
    reauthorization_required = "reauthorization_required"
    # --- automation -------------------------------------------------------
    automation_job_failed = "automation_job_failed"


class NotificationSeverity(StrEnum):
    """How it should read.

    Carried separately from the type so the UI never has to infer urgency from a
    string match, and so the same type can be raised in severity later without
    touching the frontend.
    """

    info = "info"
    success = "success"
    warning = "warning"
    error = "error"
    critical = "critical"


class Notification(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    __tablename__ = "notifications"
    __table_args__ = (
        # The unread badge polls this shape; it must be an index hit.
        Index(
            "ix_notifications_tenant_user_unread",
            "tenant_id",
            "user_id",
            "read_at",
            "created_at",
        ),
        Index("ix_notifications_tenant_user_created", "tenant_id", "user_id", "created_at"),
        UniqueConstraint(
            "tenant_id", "user_id", "dedupe_key", name="uq_notifications_recipient_dedupe"
        ),
    )

    #: The recipient. Never null: a notification without an addressee is one
    #: nobody is responsible for reading.
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    notification_type: Mapped[NotificationType] = mapped_column(
        enum_type(NotificationType, "notification_type"), nullable=False
    )
    severity: Mapped[NotificationSeverity] = mapped_column(
        enum_type(NotificationSeverity, "notification_severity"),
        nullable=False,
        default=NotificationSeverity.info,
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    message: Mapped[str] = mapped_column(String(1000), nullable=False)

    #: What the notification is about, for callers that want to correlate.
    entity_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    entity_id: Mapped[str | None] = mapped_column(String(128), nullable=True)

    #: An in-application route such as ``/documents/<id>``. Deliberately a path
    #: and not a URL: this value ends up in a router navigation, and accepting a
    #: full URL here would make the notification table an open redirect.
    action_path: Mapped[str | None] = mapped_column(String(500), nullable=True)

    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    dedupe_key: Mapped[str | None] = mapped_column(String(200), nullable=True)

    @property
    def is_read(self) -> bool:
        return self.read_at is not None
