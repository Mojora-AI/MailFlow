"""Mailbox, message and synchronisation-run services.

All read paths, all tenant scoped by construction. The only write paths are
mailbox configuration and the synchronisation itself; nothing here modifies
anything in Microsoft 365.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.core.config import Settings
from mailflow.core.errors import ConflictError, NotFoundError, ValidationFailedError
from mailflow.core.pagination import PageParams
from mailflow.db.repository import TenantScopedRepository
from mailflow.db.tenant_context import TenantContext
from mailflow.modules.audit.actions import (
    ATTACHMENT_DOWNLOADED_BY_USER,
    MAILBOX_CREATED,
    MAILBOX_DISABLED,
    MAILBOX_ENABLED,
    MAILBOX_UPDATED,
)
from mailflow.modules.audit.service import AuditWriter
from mailflow.modules.mail.attachments import AttachmentRejectedError, QuarantineStore
from mailflow.modules.mail.models import (
    AttachmentStorageStatus,
    ImportedMessage,
    Mailbox,
    MailboxStatus,
    MessageAttachment,
    SyncRun,
    SyncStatus,
)
from mailflow.modules.mail.schemas import MailboxCreate, MailboxUpdate


class MailboxRepository(TenantScopedRepository[Mailbox]):
    model = Mailbox


class MessageRepository(TenantScopedRepository[ImportedMessage]):
    model = ImportedMessage


class AttachmentRepository(TenantScopedRepository[MessageAttachment]):
    model = MessageAttachment


class SyncRunRepository(TenantScopedRepository[SyncRun]):
    model = SyncRun


class MailboxService:
    def __init__(self, session: AsyncSession, context: TenantContext) -> None:
        self.session = session
        self.context = context
        self.repo = MailboxRepository(session, context)
        self.audit = AuditWriter(session)

    async def list_mailboxes(self, params: PageParams) -> tuple[list[Mailbox], int]:
        return await self.repo.list_page(params, order_by=Mailbox.address)

    async def get_mailbox(self, mailbox_id: uuid.UUID) -> Mailbox:
        return await self.repo.get_or_404(mailbox_id)

    async def create_mailbox(
        self, payload: MailboxCreate, *, connection_id: uuid.UUID | None
    ) -> Mailbox:
        mailbox = Mailbox(
            microsoft_connection_id=connection_id,
            microsoft_mailbox_id=payload.microsoft_mailbox_id,
            address=str(payload.address).strip().lower(),
            display_name=payload.display_name,
            mailbox_type=payload.mailbox_type,
            status=MailboxStatus.pending,
            processing_enabled=payload.processing_enabled,
        )
        self.repo.add(mailbox)
        try:
            await self.session.flush()
        except IntegrityError as exc:
            await self.session.rollback()
            raise ConflictError("This mailbox is already registered in this tenant.") from exc

        await self.audit.record(
            action=MAILBOX_CREATED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="mailbox",
            resource_id=mailbox.id,
            metadata={
                "processing_enabled": mailbox.processing_enabled,
                "mailbox_type": mailbox.mailbox_type.value,
            },
        )
        return mailbox

    async def update_mailbox(self, mailbox_id: uuid.UUID, payload: MailboxUpdate) -> Mailbox:
        mailbox = await self.repo.get_or_404(mailbox_id)
        changes = payload.model_dump(exclude_unset=True)

        toggled = "processing_enabled" in changes and (
            changes["processing_enabled"] != mailbox.processing_enabled
        )
        for field, value in changes.items():
            if value is not None or field == "display_name":
                setattr(mailbox, field, value)
        await self.session.flush()

        if toggled:
            await self.audit.record(
                action=MAILBOX_ENABLED if mailbox.processing_enabled else MAILBOX_DISABLED,
                tenant_id=self.context.tenant_id,
                actor_user_id=self.context.user_id,
                resource_type="mailbox",
                resource_id=mailbox.id,
            )
        else:
            await self.audit.record(
                action=MAILBOX_UPDATED,
                tenant_id=self.context.tenant_id,
                actor_user_id=self.context.user_id,
                resource_type="mailbox",
                resource_id=mailbox.id,
                metadata={"changed_fields": sorted(changes)},
            )
        return mailbox


class MessageService:
    def __init__(self, session: AsyncSession, context: TenantContext) -> None:
        self.session = session
        self.context = context
        self.repo = MessageRepository(session, context)
        self.attachments = AttachmentRepository(session, context)

    async def list_messages(
        self,
        params: PageParams,
        *,
        mailbox_id: uuid.UUID | None = None,
        sender: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        search: str | None = None,
        has_attachments: bool | None = None,
    ) -> tuple[list[ImportedMessage], int]:
        conditions = []
        if mailbox_id is not None:
            conditions.append(ImportedMessage.mailbox_id == mailbox_id)
        if sender:
            conditions.append(ImportedMessage.sender_address.ilike(f"%{sender.strip()}%"))
        if since is not None:
            conditions.append(ImportedMessage.received_at >= since)
        if until is not None:
            conditions.append(ImportedMessage.received_at <= until)
        if has_attachments is not None:
            conditions.append(ImportedMessage.has_attachments.is_(has_attachments))
        if search:
            pattern = f"%{search.strip()}%"
            conditions.append(
                or_(
                    ImportedMessage.subject.ilike(pattern),
                    ImportedMessage.sender_address.ilike(pattern),
                )
            )
        return await self.repo.list_page(
            params, *conditions, order_by=ImportedMessage.received_at.desc()
        )

    async def get_message(self, message_id: uuid.UUID) -> ImportedMessage:
        return await self.repo.get_or_404(message_id)

    async def attachment_counts(self, message_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
        if not message_ids:
            return {}
        result = await self.session.execute(
            select(MessageAttachment.message_id, func.count())
            .where(
                MessageAttachment.tenant_id == self.context.tenant_id,
                MessageAttachment.message_id.in_(message_ids),
            )
            .group_by(MessageAttachment.message_id)
        )
        return {row[0]: int(row[1]) for row in result.all()}

    async def list_attachments(self, message_id: uuid.UUID) -> list[MessageAttachment]:
        # Reaching the message first proves the tenant boundary before the
        # attachments are even queried.
        await self.repo.get_or_404(message_id)
        result = await self.session.execute(
            select(MessageAttachment)
            .where(
                MessageAttachment.tenant_id == self.context.tenant_id,
                MessageAttachment.message_id == message_id,
            )
            .order_by(MessageAttachment.is_inline, MessageAttachment.safe_name)
        )
        return list(result.scalars().all())

    async def get_attachment(
        self, message_id: uuid.UUID, attachment_id: uuid.UUID
    ) -> MessageAttachment:
        await self.repo.get_or_404(message_id)
        attachment = await self.attachments.find_one(
            MessageAttachment.id == attachment_id,
            MessageAttachment.message_id == message_id,
        )
        if attachment is None:
            raise NotFoundError()
        return attachment


class AttachmentDownloadService:
    def __init__(
        self,
        session: AsyncSession,
        context: TenantContext,
        settings: Settings,
        quarantine: QuarantineStore | None = None,
    ) -> None:
        self.messages = MessageService(session, context)
        self.context = context
        self.settings = settings
        self.quarantine = quarantine or QuarantineStore(settings)
        self.audit = AuditWriter(session)

    async def download(
        self, message_id: uuid.UUID, attachment_id: uuid.UUID
    ) -> tuple[MessageAttachment, bytes]:
        attachment = await self.messages.get_attachment(message_id, attachment_id)

        if (
            attachment.storage_status is not AttachmentStorageStatus.quarantined
            or not attachment.quarantine_object_reference
        ):
            raise ValidationFailedError(
                "The attachment content is not available for download.",
                code="attachment_not_stored",
                details=[{"location": "attachment", "message": attachment.storage_status.value}],
            )

        try:
            payload = self.quarantine.read(attachment.quarantine_object_reference)
        except AttachmentRejectedError as exc:
            raise NotFoundError() from exc

        await self.audit.record(
            action=ATTACHMENT_DOWNLOADED_BY_USER,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="attachment",
            resource_id=attachment.id,
            # The file name is business data; only its size and digest are logged.
            metadata={
                "size": attachment.size,
                "checksum_sha256": attachment.checksum_sha256,
                "message_id": str(message_id),
            },
        )
        return attachment, payload


class SyncRunService:
    def __init__(self, session: AsyncSession, context: TenantContext) -> None:
        self.session = session
        self.context = context
        self.repo = SyncRunRepository(session, context)

    async def list_runs(
        self, params: PageParams, *, mailbox_id: uuid.UUID | None = None
    ) -> tuple[list[SyncRun], int]:
        conditions = []
        if mailbox_id is not None:
            conditions.append(SyncRun.mailbox_id == mailbox_id)
        return await self.repo.list_page(params, *conditions, order_by=SyncRun.started_at.desc())

    async def get_run(self, run_id: uuid.UUID) -> SyncRun:
        return await self.repo.get_or_404(run_id)

    async def latest_for_mailbox(self, mailbox_id: uuid.UUID) -> SyncRun | None:
        result = await self.session.execute(
            select(SyncRun)
            .where(
                SyncRun.tenant_id == self.context.tenant_id,
                SyncRun.mailbox_id == mailbox_id,
            )
            .order_by(SyncRun.started_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def has_running(self, mailbox_id: uuid.UUID) -> bool:
        result = await self.session.execute(
            select(func.count())
            .select_from(SyncRun)
            .where(
                SyncRun.tenant_id == self.context.tenant_id,
                SyncRun.mailbox_id == mailbox_id,
                SyncRun.status == SyncStatus.running,
            )
        )
        return int(result.scalar_one()) > 0
