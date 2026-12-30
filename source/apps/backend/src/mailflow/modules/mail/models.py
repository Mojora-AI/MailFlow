"""Mailboxes, folders, imported messages, attachments and synchronisation state.

Read-only mirror of Microsoft 365. Nothing in this module writes back: there is no
column that would be pushed to Graph, and ``is_read`` is stored as an *imported*
state, never as an instruction.

``processing_enabled`` defaults to ``False``. A mailbox is inert until a tenant
admin explicitly turns it on; no code path flips it implicitly.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from mailflow.db.base import Base, TenantScopedMixin, TimestampMixin, UUIDPrimaryKeyMixin
from mailflow.db.types import enum_type


# --------------------------------------------------------------------------- #
# Mailbox
# --------------------------------------------------------------------------- #
class MailboxStatus(StrEnum):
    pending = "pending"
    active = "active"
    disabled = "disabled"
    error = "error"


class MailboxType(StrEnum):
    user = "user"
    shared = "shared"
    unknown = "unknown"


class Mailbox(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    __tablename__ = "mailboxes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "address", name="uq_mailboxes_tenant_id_address"),
        Index("ix_mailboxes_tenant_id_status", "tenant_id", "status"),
        Index("ix_mailboxes_microsoft_connection_id", "microsoft_connection_id"),
    )

    microsoft_connection_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("microsoft_connections.id", ondelete="SET NULL"),
        nullable=True,
    )
    #: Graph's mailbox identifier. Never trusted as an authorization key: a row is
    #: always reached through its MailFlow id inside the tenant boundary.
    microsoft_mailbox_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    address: Mapped[str] = mapped_column(String(320), nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    mailbox_type: Mapped[MailboxType] = mapped_column(
        enum_type(MailboxType, "mailbox_type"), nullable=False, default=MailboxType.user
    )
    status: Mapped[MailboxStatus] = mapped_column(
        enum_type(MailboxStatus, "mailbox_status"), nullable=False, default=MailboxStatus.pending
    )
    processing_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    initial_sync_completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_sync_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_sync_completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_successful_sync_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)


# --------------------------------------------------------------------------- #
# Folder
# --------------------------------------------------------------------------- #
class FolderType(StrEnum):
    inbox = "inbox"
    archive = "archive"
    sent = "sent"
    other = "other"


class MailFolder(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """A synchronisation scope inside a mailbox.

    Only the inbox is supported in this sprint; the table exists so that widening
    the scope later is data, not schema.
    """

    __tablename__ = "mail_folders"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "mailbox_id",
            "microsoft_folder_id",
            name="uq_mail_folders_tenant_mailbox_folder",
        ),
        Index("ix_mail_folders_tenant_id_mailbox_id", "tenant_id", "mailbox_id"),
    )

    mailbox_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("mailboxes.id", ondelete="CASCADE"), nullable=False
    )
    microsoft_folder_id: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    folder_type: Mapped[FolderType] = mapped_column(
        enum_type(FolderType, "mail_folder_type"), nullable=False, default=FolderType.other
    )
    included_in_sync: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )


# --------------------------------------------------------------------------- #
# Imported message
# --------------------------------------------------------------------------- #
class MessageImportStatus(StrEnum):
    imported = "imported"
    updated = "updated"
    #: Reported as removed by a delta response. The row is kept - a delta
    #: notification is source state, not an instruction to destroy local data.
    removed_at_source = "removed_at_source"


class ImportedMessage(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    __tablename__ = "imported_messages"
    __table_args__ = (
        # The idempotency key of the whole import pipeline: a repeated sync
        # updates this row instead of creating a second one.
        UniqueConstraint(
            "tenant_id",
            "mailbox_id",
            "microsoft_message_id",
            name="uq_imported_messages_tenant_mailbox_message",
        ),
        Index("ix_imported_messages_tenant_received", "tenant_id", "received_at"),
        Index("ix_imported_messages_tenant_mailbox_received",
              "tenant_id", "mailbox_id", "received_at"),
        Index("ix_imported_messages_tenant_sender", "tenant_id", "sender_address"),
        Index("ix_imported_messages_conversation", "tenant_id", "conversation_id"),
    )

    mailbox_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("mailboxes.id", ondelete="CASCADE"), nullable=False
    )
    folder_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("mail_folders.id", ondelete="SET NULL"), nullable=True
    )
    microsoft_message_id: Mapped[str] = mapped_column(String(512), nullable=False)
    internet_message_id: Mapped[str | None] = mapped_column(String(512), nullable=True)
    conversation_id: Mapped[str | None] = mapped_column(String(512), nullable=True)
    parent_folder_id: Mapped[str | None] = mapped_column(String(255), nullable=True)

    subject: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    sender_name: Mapped[str | None] = mapped_column(String(320), nullable=True)
    sender_address: Mapped[str | None] = mapped_column(String(320), nullable=True)
    to_recipients: Mapped[list[str]] = mapped_column(
        ARRAY(String(320)), nullable=False, default=list, server_default="{}"
    )
    cc_recipients: Mapped[list[str]] = mapped_column(
        ARRAY(String(320)), nullable=False, default=list, server_default="{}"
    )

    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    importance: Mapped[str | None] = mapped_column(String(32), nullable=True)
    has_attachments: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )

    #: ``text`` or ``html`` as reported by Graph.
    body_content_type: Mapped[str | None] = mapped_column(String(16), nullable=True)
    #: Sanitised representation. HTML is stored **after** sanitising, so a raw
    #: payload never sits in the database waiting to be rendered by mistake.
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Plain-text projection used for previews and later analysis.
    body_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    body_preview: Mapped[str | None] = mapped_column(String(500), nullable=True)
    #: True when the sanitiser removed active content or external references.
    body_sanitized: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    body_truncated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    blocked_remote_content: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )

    #: The read state *as imported*. MailFlow never writes it back to Microsoft.
    is_read: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    web_link: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    change_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_last_modified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    import_status: Mapped[MessageImportStatus] = mapped_column(
        enum_type(MessageImportStatus, "message_import_status"),
        nullable=False,
        default=MessageImportStatus.imported,
    )
    #: Set when a delta response reported the message as removed at the source.
    removed_at_source_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


# --------------------------------------------------------------------------- #
# Attachment
# --------------------------------------------------------------------------- #
class AttachmentStorageStatus(StrEnum):
    metadata_only = "metadata_only"
    quarantined = "quarantined"
    blocked = "blocked"
    too_large = "too_large"
    failed = "failed"


class AttachmentProcessingStatus(StrEnum):
    """Where an attachment stands in the invoice workflow.

    Distinct from :class:`AttachmentStorageStatus`, which only answers "do we
    hold the bytes". This answers "how far has a human-supervised process got".
    """

    #: Metadata known, nothing fetched or looked at yet.
    discovered = "discovered"
    #: Bytes are in quarantine and hashed, analysis has not run.
    stored = "stored"
    #: Classification and extraction finished.
    analysed = "analysed"
    #: Analysis finished but a person has to decide before anything continues.
    needs_review = "needs_review"
    #: Reviewed and confirmed; the archive release is the only step left.
    ready_to_archive = "ready_to_archive"
    archived = "archived"
    #: The format is not one this phase looks inside. An honest terminal state,
    #: not a failure - the file is still downloadable and reviewable by hand.
    unsupported = "unsupported"
    failed = "failed"


class MessageAttachment(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    __tablename__ = "message_attachments"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "message_id",
            "microsoft_attachment_id",
            name="uq_message_attachments_tenant_message_attachment",
        ),
        Index("ix_message_attachments_tenant_message", "tenant_id", "message_id"),
        Index("ix_message_attachments_tenant_processing", "tenant_id", "processing_status"),
        # Duplicate detection is a per-tenant question, so the digest is indexed
        # together with the tenant rather than globally.
        Index("ix_message_attachments_tenant_checksum", "tenant_id", "checksum_sha256"),
    )

    message_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("imported_messages.id", ondelete="CASCADE"),
        nullable=False,
    )
    microsoft_attachment_id: Mapped[str] = mapped_column(String(512), nullable=False)
    #: The original name, kept verbatim for traceability.
    name: Mapped[str] = mapped_column(String(500), nullable=False)
    #: Normalised name: no path separators, no traversal, no control characters.
    safe_name: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str | None] = mapped_column(String(255), nullable=True)
    size: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    is_inline: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    content_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    #: ``file``, ``item`` or ``reference`` as reported by Graph.
    attachment_type: Mapped[str] = mapped_column(String(32), nullable=False, default="file")
    storage_status: Mapped[AttachmentStorageStatus] = mapped_column(
        enum_type(AttachmentStorageStatus, "attachment_storage_status"),
        nullable=False,
        default=AttachmentStorageStatus.metadata_only,
    )
    #: Relative object key inside the tenant's quarantine area. Never an absolute
    #: local path, so the storage root can move without a migration.
    quarantine_object_reference: Mapped[str | None] = mapped_column(String(500), nullable=True)
    checksum_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    downloaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Stable classification such as ``blocked_extension`` or ``too_large``.
    storage_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # ---- document workflow (Phase 3) ------------------------------------- #
    processing_status: Mapped[AttachmentProcessingStatus] = mapped_column(
        enum_type(AttachmentProcessingStatus, "attachment_processing_status"),
        nullable=False,
        default=AttachmentProcessingStatus.discovered,
        server_default=AttachmentProcessingStatus.discovered.value,
    )
    #: What the *bytes* say the file is, derived from its signature. Kept apart
    #: from ``content_type``, which is only what the sender claimed.
    detected_content_type: Mapped[str | None] = mapped_column(String(255), nullable=True)
    #: True once the signature was actually inspected.
    type_verified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    #: True when the signature contradicts the declared type or the extension.
    #: Not fatal by itself - it is shown to the reviewer as a warning.
    type_mismatch: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    #: Counts fetch attempts, so a repeatedly failing attachment is visible
    #: rather than silently retried forever.
    fetch_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    processing_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: A short German sentence for the UI. Never an exception text.
    processing_error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    #: Set when another attachment in the same tenant already holds these exact
    #: bytes. The duplicate is kept - it is evidence - but flagged.
    duplicate_of_attachment_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("message_attachments.id", ondelete="SET NULL"),
        nullable=True,
    )


# --------------------------------------------------------------------------- #
# Synchronisation state
# --------------------------------------------------------------------------- #
class CursorType(StrEnum):
    delta = "delta"


class SyncCursor(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """The Graph delta link for one synchronisation scope.

    A delta link is a bearer-like capability: it embeds a token that resumes a
    change feed. It is therefore stored encrypted and never returned to a client
    or written to a log.
    """

    __tablename__ = "sync_cursors"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "mailbox_id", "folder_id", "cursor_type",
            name="uq_sync_cursors_tenant_mailbox_folder_type",
        ),
    )

    mailbox_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("mailboxes.id", ondelete="CASCADE"), nullable=False
    )
    folder_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("mail_folders.id", ondelete="CASCADE"), nullable=True
    )
    cursor_type: Mapped[CursorType] = mapped_column(
        enum_type(CursorType, "sync_cursor_type"), nullable=False, default=CursorType.delta
    )
    #: AES-256-GCM envelope of the delta link, bound to the cursor id.
    delta_link_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    key_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    last_successful_sync_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class SyncTrigger(StrEnum):
    initial = "initial"
    manual = "manual"
    scheduled = "scheduled"


class SyncStatus(StrEnum):
    running = "running"
    succeeded = "succeeded"
    partial = "partial"
    failed = "failed"


class SyncRun(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    __tablename__ = "sync_runs"
    __table_args__ = (
        Index("ix_sync_runs_tenant_mailbox_started", "tenant_id", "mailbox_id", "started_at"),
        Index("ix_sync_runs_tenant_status", "tenant_id", "status"),
    )

    mailbox_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("mailboxes.id", ondelete="CASCADE"), nullable=False
    )
    trigger_type: Mapped[SyncTrigger] = mapped_column(
        enum_type(SyncTrigger, "sync_trigger_type"), nullable=False
    )
    status: Mapped[SyncStatus] = mapped_column(
        enum_type(SyncStatus, "sync_status"), nullable=False, default=SyncStatus.running
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    discovered_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    removed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    pages_fetched: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    throttled_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: A short, classified message. Never a raw exception and never mail content.
    safe_error_summary: Mapped[str | None] = mapped_column(String(500), nullable=True)
