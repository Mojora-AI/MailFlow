"""Mail contracts.

Two things are deliberately absent from every response model here:

* the raw, unsanitised mail body - only the sanitised HTML and the plain-text
  projection leave the backend;
* the synchronisation cursor - a delta link is a bearer-like capability and is
  never sent to a client.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from mailflow.modules.mail.models import (
    AttachmentStorageStatus,
    MailboxStatus,
    MailboxType,
    MessageImportStatus,
    SyncStatus,
    SyncTrigger,
)


# --------------------------------------------------------------------------- #
# Mailbox
# --------------------------------------------------------------------------- #
class MailboxCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    address: EmailStr
    display_name: str | None = Field(default=None, max_length=200)
    microsoft_mailbox_id: str | None = Field(default=None, max_length=255)
    mailbox_type: MailboxType = MailboxType.user
    #: Off by default on purpose - a new mailbox is inert until it is enabled.
    processing_enabled: bool = False


class MailboxUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str | None = Field(default=None, max_length=200)
    processing_enabled: bool | None = None
    status: MailboxStatus | None = None


class MailboxResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    microsoft_connection_id: uuid.UUID | None
    microsoft_mailbox_id: str | None
    address: str
    display_name: str | None
    mailbox_type: MailboxType
    status: MailboxStatus
    processing_enabled: bool
    initial_sync_completed_at: datetime | None
    last_sync_started_at: datetime | None
    last_sync_completed_at: datetime | None
    last_successful_sync_at: datetime | None
    last_error_code: str | None
    created_at: datetime
    updated_at: datetime


# --------------------------------------------------------------------------- #
# Messages
# --------------------------------------------------------------------------- #
class AttachmentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    message_id: uuid.UUID
    #: The original name, kept for traceability.
    name: str
    #: The normalised name used for any download.
    safe_name: str
    content_type: str | None
    size: int
    is_inline: bool
    content_id: str | None
    attachment_type: str
    storage_status: AttachmentStorageStatus
    checksum_sha256: str | None
    downloaded_at: datetime | None
    storage_error_code: str | None
    #: True when bytes are actually available for download.
    downloadable: bool = False


class MessageListItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    mailbox_id: uuid.UUID
    subject: str | None
    sender_name: str | None
    sender_address: str | None
    received_at: datetime | None
    has_attachments: bool
    attachment_count: int = 0
    importance: str | None
    is_read: bool
    import_status: MessageImportStatus
    imported_at: datetime


class MessageDetail(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    mailbox_id: uuid.UUID
    microsoft_message_id: str
    internet_message_id: str | None
    conversation_id: str | None
    subject: str | None
    sender_name: str | None
    sender_address: str | None
    to_recipients: list[str]
    cc_recipients: list[str]
    received_at: datetime | None
    sent_at: datetime | None
    importance: str | None
    is_read: bool
    has_attachments: bool
    web_link: str | None

    #: Sanitised HTML. ``None`` when the source was plain text.
    body_html: str | None
    #: Always present, always safe to render as text.
    body_text: str | None
    body_preview: str | None
    body_content_type: str | None
    body_sanitized: bool
    body_truncated: bool
    #: How many external images or remote references were removed.
    blocked_remote_content: int

    import_status: MessageImportStatus
    imported_at: datetime
    removed_at_source_at: datetime | None
    attachments: list[AttachmentResponse] = []


# --------------------------------------------------------------------------- #
# Synchronisation
# --------------------------------------------------------------------------- #
class SyncRunResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    mailbox_id: uuid.UUID
    trigger_type: SyncTrigger
    status: SyncStatus
    started_at: datetime
    completed_at: datetime | None
    discovered_count: int
    created_count: int
    updated_count: int
    removed_count: int
    skipped_count: int
    error_count: int
    pages_fetched: int
    throttled_count: int
    correlation_id: str | None
    error_code: str | None
    safe_error_summary: str | None


class MailboxSyncStatus(BaseModel):
    mailbox_id: uuid.UUID
    address: str
    processing_enabled: bool
    status: MailboxStatus
    initial_sync_completed: bool
    last_successful_sync_at: datetime | None
    last_error_code: str | None
    running: bool
    latest_run: SyncRunResponse | None = None


class StartSyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Reserved for a future scheduler. A manual trigger is the only option now.
    trigger_type: SyncTrigger = SyncTrigger.manual
