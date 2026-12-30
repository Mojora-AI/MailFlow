"""Read-only mail synchronisation.

One import path, used by both the initial import and every incremental run.

Properties that the tests pin down, because each of them is a bug waiting to
happen:

* **Idempotent.** Messages are upserted on
  ``(tenant_id, mailbox_id, microsoft_message_id)``. Running the same import twice
  produces no duplicates.
* **Resumable.** The delta cursor is only advanced after the page that produced it
  has been processed and committed. An interrupted run resumes without gaps and
  without re-importing everything.
* **Bounded.** The initial import is limited by a time window *and* a message cap
  *and* a page cap. There is no unbounded historical sync.
* **Non-destructive.** A message reported as removed by a delta response is marked
  as removed *at the source*. The local row stays. A transient Graph answer must
  not destroy data.
* **Read-only.** Nothing in this module calls anything that modifies Microsoft
  365 - not even marking a message as read.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import TypeVar

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.core.config import Settings
from mailflow.core.correlation import current_correlation_id
from mailflow.core.crypto import CredentialCipher, CryptoError
from mailflow.core.logging import get_logger
from mailflow.core.permissions import Permission
from mailflow.db.tenant_context import TenantContext
from mailflow.modules.audit.actions import (
    SYNC_COMPLETED,
    SYNC_FAILED,
    SYNC_INITIAL_STARTED,
    SYNC_MANUAL_TRIGGERED,
)
from mailflow.modules.audit.models import ActorType, AuditOutcome
from mailflow.modules.audit.service import AuditWriter
from mailflow.modules.integrations.microsoft.errors import FailureKind, GraphApiError
from mailflow.modules.integrations.microsoft.ports import (
    GraphMessage,
    MailMessageProvider,
    MessagePage,
)
from mailflow.modules.mail.attachments import (
    AttachmentRejectedError,
    QuarantineStore,
    normalise_filename,
)
from mailflow.modules.mail.models import (
    AttachmentStorageStatus,
    CursorType,
    FolderType,
    ImportedMessage,
    Mailbox,
    MailboxStatus,
    MailFolder,
    MessageAttachment,
    MessageImportStatus,
    SyncCursor,
    SyncRun,
    SyncStatus,
    SyncTrigger,
)
from mailflow.modules.mail.retry import RetryOutcome, RetryPolicy
from mailflow.modules.mail.sanitize import sanitize_body
from mailflow.modules.notifications.models import NotificationSeverity, NotificationType
from mailflow.modules.notifications.service import NotificationWriter

logger = get_logger(__name__)

T = TypeVar("T")

#: Supplied by the connection service: returns a currently valid access token,
#: refreshing it first if it is about to expire.
AccessTokenProvider = Callable[[], Awaitable[str]]


def _cursor_context(cursor_id: uuid.UUID) -> str:
    return f"sync-cursor:{cursor_id}"


@dataclass
class SyncCounters:
    discovered: int = 0
    created: int = 0
    updated: int = 0
    removed: int = 0
    skipped: int = 0
    errors: int = 0
    pages: int = 0
    throttled: int = 0


class SyncError(Exception):
    """A classified synchronisation failure carrying a safe summary."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.safe_message = message
        super().__init__(f"{code}: {message}")


class MailSyncService:
    """Drives one synchronisation run for one mailbox."""

    def __init__(
        self,
        session: AsyncSession,
        context: TenantContext,
        settings: Settings,
        *,
        message_provider: MailMessageProvider,
        access_token_provider: AccessTokenProvider,
        quarantine: QuarantineStore | None = None,
        retry: RetryPolicy | None = None,
    ) -> None:
        self.session = session
        self.context = context
        self.settings = settings
        self.messages = message_provider
        self._access_token = access_token_provider
        self.quarantine = quarantine or QuarantineStore(settings)
        self.retry = retry or RetryPolicy(settings)
        self.cipher = CredentialCipher(settings.credential_encryption_key)
        self.audit = AuditWriter(session)
        self.notifications = NotificationWriter(session)

    # ---- public entry points ----------------------------------------------
    async def run(
        self, mailbox: Mailbox, *, trigger: SyncTrigger = SyncTrigger.manual
    ) -> SyncRun:
        """Synchronise one mailbox and return the recorded run."""
        if not mailbox.processing_enabled:
            raise SyncError(
                "mailbox_disabled",
                "Processing is disabled for this mailbox. Enable it before importing.",
            )

        folder = await self._ensure_inbox_folder(mailbox)
        cursor = await self._get_or_create_cursor(mailbox, folder)
        initial = cursor.delta_link_encrypted is None

        run = SyncRun(
            tenant_id=self.context.tenant_id,
            mailbox_id=mailbox.id,
            trigger_type=SyncTrigger.initial if initial else trigger,
            status=SyncStatus.running,
            started_at=datetime.now(UTC),
            correlation_id=current_correlation_id(),
        )
        self.session.add(run)
        mailbox.last_sync_started_at = run.started_at
        await self.session.flush()

        await self.audit.record(
            action=SYNC_INITIAL_STARTED if initial else SYNC_MANUAL_TRIGGERED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="mailbox",
            resource_id=mailbox.id,
            metadata={"sync_run_id": str(run.id), "initial": initial},
        )

        counters = SyncCounters()
        try:
            if initial:
                await self._run_initial(mailbox, folder, cursor, counters)
            else:
                await self._run_delta(mailbox, folder, cursor, counters)
        except SyncError as error:
            await self._finish_failed(run, mailbox, error, counters)
            return run
        except GraphApiError as error:
            failure = error.as_failure()
            await self._finish_failed(
                run, mailbox, SyncError(failure.code, failure.message), counters
            )
            return run

        await self._finish_succeeded(run, mailbox, counters, initial=initial)
        return run

    # ---- the two strategies ------------------------------------------------
    async def _run_initial(
        self,
        mailbox: Mailbox,
        folder: MailFolder,
        cursor: SyncCursor,
        counters: SyncCounters,
    ) -> None:
        """Bounded backfill, then hand over to a delta cursor.

        The window and the cap exist so a first connection to a mailbox with ten
        years of history cannot run for hours or fill the disk.
        """
        received_after = datetime.now(UTC) - timedelta(days=self.settings.mail_initial_import_days)
        token = await self._access_token()

        page = await self._call(
            lambda: self.messages.list_messages(
                access_token=token,
                mailbox_id=mailbox.microsoft_mailbox_id or str(mailbox.id),
                folder_id=folder.microsoft_folder_id,
                received_after=received_after,
                page_size=self.settings.mail_page_size,
            ),
            counters,
        )
        await self._consume_pages(
            mailbox, folder, cursor, page, counters,
            limit=self.settings.mail_initial_import_max_messages,
        )

        # Start the change feed from now, so the next run is incremental.
        token = await self._access_token()
        delta_page = await self._call(
            lambda: self.messages.start_delta(
                access_token=token,
                mailbox_id=mailbox.microsoft_mailbox_id or str(mailbox.id),
                folder_id=folder.microsoft_folder_id,
                page_size=self.settings.mail_page_size,
            ),
            counters,
        )
        await self._consume_pages(mailbox, folder, cursor, delta_page, counters, limit=None)
        mailbox.initial_sync_completed_at = datetime.now(UTC)

    async def _run_delta(
        self,
        mailbox: Mailbox,
        folder: MailFolder,
        cursor: SyncCursor,
        counters: SyncCounters,
    ) -> None:
        link = self._read_cursor(cursor)
        token = await self._access_token()
        try:
            page = await self._call(
                lambda: self.messages.follow_link(access_token=token, link=link),
                counters,
            )
        except GraphApiError as error:
            if error.as_failure().kind is not FailureKind.resync_required:
                raise
            # The delta token expired. Drop it and fall back to a bounded initial
            # import rather than silently importing nothing.
            logger.info(
                "delta token expired, falling back to a bounded initial import",
                extra={"mailbox_id": str(mailbox.id), "error_code": error.code},
            )
            cursor.delta_link_encrypted = None
            await self.session.flush()
            await self._run_initial(mailbox, folder, cursor, counters)
            return

        await self._consume_pages(mailbox, folder, cursor, page, counters, limit=None)

    # ---- page loop ---------------------------------------------------------
    async def _consume_pages(
        self,
        mailbox: Mailbox,
        folder: MailFolder,
        cursor: SyncCursor,
        page: MessagePage,
        counters: SyncCounters,
        *,
        limit: int | None,
    ) -> None:
        pages = 0
        while True:
            pages += 1
            counters.pages += 1

            for message in page.messages:
                if limit is not None and counters.discovered >= limit:
                    counters.skipped += 1
                    continue
                counters.discovered += 1
                await self._apply_message(mailbox, folder, message, counters)

            # The cursor is written only after the page has been applied. If the
            # process dies here, the next run replays this page - which is safe,
            # because applying a message is idempotent.
            if page.delta_link:
                self._write_cursor(cursor, page.delta_link)
                cursor.last_successful_sync_at = datetime.now(UTC)
                await self.session.flush()
                return

            if not page.next_link:
                return

            if pages >= self.settings.mail_max_sync_pages:
                logger.warning(
                    "sync stopped at the configured page limit",
                    extra={"mailbox_id": str(mailbox.id), "processed_count": counters.discovered},
                )
                return

            if limit is not None and counters.discovered >= limit:
                # The cap is reached; stop paging rather than fetching pages we
                # would only skip.
                return

            next_token = await self._access_token()
            # `partial` rather than a lambda: the callable outlives this loop
            # iteration, and a late-bound closure would silently follow the wrong
            # link on the next page.
            page = await self._call(
                partial(
                    self.messages.follow_link,
                    access_token=next_token,
                    link=page.next_link,
                ),
                counters,
            )

    async def _call(
        self, operation: Callable[[], Awaitable[T]], counters: SyncCounters
    ) -> T:
        outcome = RetryOutcome()
        try:
            return await self.retry.run(operation, outcome=outcome)
        finally:
            counters.throttled += outcome.throttled

    # ---- per message -------------------------------------------------------
    async def _apply_message(
        self,
        mailbox: Mailbox,
        folder: MailFolder,
        message: GraphMessage,
        counters: SyncCounters,
    ) -> None:
        existing = await self._find_message(mailbox.id, message.microsoft_message_id)

        if message.removed:
            # Source state, never a local delete.
            if existing is not None and existing.removed_at_source_at is None:
                existing.import_status = MessageImportStatus.removed_at_source
                existing.removed_at_source_at = datetime.now(UTC)
                counters.removed += 1
            else:
                counters.skipped += 1
            await self.session.flush()
            return

        body = sanitize_body(
            message.body,
            content_type=message.body_content_type,
            max_chars=self.settings.mail_max_body_chars,
        )
        now = datetime.now(UTC)

        if existing is None:
            record = ImportedMessage(
                tenant_id=self.context.tenant_id,
                mailbox_id=mailbox.id,
                folder_id=folder.id,
                microsoft_message_id=message.microsoft_message_id,
                imported_at=now,
                import_status=MessageImportStatus.imported,
            )
            self.session.add(record)
            counters.created += 1
        else:
            record = existing
            if (
                message.change_key
                and record.change_key == message.change_key
                and record.import_status is not MessageImportStatus.removed_at_source
            ):
                # Nothing changed at the source - a repeated delta page.
                counters.skipped += 1
                return
            record.import_status = MessageImportStatus.updated
            record.removed_at_source_at = None
            counters.updated += 1

        record.internet_message_id = message.internet_message_id
        record.conversation_id = message.conversation_id
        record.parent_folder_id = message.parent_folder_id
        record.subject = (message.subject or "")[:1000] or None
        record.sender_name = message.sender_name
        record.sender_address = message.sender_address
        record.to_recipients = list(message.to_recipients)
        record.cc_recipients = list(message.cc_recipients)
        record.received_at = message.received_at
        record.sent_at = message.sent_at
        record.importance = message.importance
        record.has_attachments = message.has_attachments
        record.body_content_type = body.content_type
        record.body = body.html
        record.body_text = body.text
        record.body_preview = body.preview
        record.body_sanitized = body.sanitized
        record.body_truncated = body.truncated
        record.blocked_remote_content = body.blocked_remote_content
        # Imported state only. MailFlow never writes this back to Microsoft.
        record.is_read = message.is_read
        record.web_link = message.web_link
        record.change_key = message.change_key
        record.source_last_modified_at = message.last_modified_at

        await self.session.flush()
        await self._apply_attachments(mailbox, record, message)

    async def _apply_attachments(
        self, mailbox: Mailbox, record: ImportedMessage, message: GraphMessage
    ) -> None:
        for attachment in message.attachments:
            existing = await self._find_attachment(
                record.id, attachment.microsoft_attachment_id
            )
            safe_name = normalise_filename(attachment.name)

            if existing is None:
                existing = MessageAttachment(
                    tenant_id=self.context.tenant_id,
                    message_id=record.id,
                    microsoft_attachment_id=attachment.microsoft_attachment_id,
                    name=attachment.name[:500],
                    safe_name=safe_name,
                )
                self.session.add(existing)

            existing.safe_name = safe_name
            existing.content_type = attachment.content_type
            existing.size = attachment.size
            existing.is_inline = attachment.is_inline
            existing.content_id = attachment.content_id
            existing.attachment_type = attachment.attachment_type

            if not self.settings.attachment_download_enabled:
                # Honest state: metadata only, and the reason is visible.
                existing.storage_status = AttachmentStorageStatus.metadata_only
                existing.storage_error_code = None
                continue

            if existing.storage_status is AttachmentStorageStatus.quarantined:
                # Already downloaded; re-downloading would be wasted work and the
                # checksum already proves what we hold.
                continue

            await self._download_attachment(mailbox, record, existing, attachment.size)

        await self.session.flush()

    async def _download_attachment(
        self,
        mailbox: Mailbox,
        record: ImportedMessage,
        attachment: MessageAttachment,
        size: int,
    ) -> None:
        try:
            self.quarantine.validate(name=attachment.safe_name, size=size)
        except AttachmentRejectedError as rejected:
            attachment.storage_status = (
                AttachmentStorageStatus.too_large
                if rejected.code == "too_large"
                else AttachmentStorageStatus.blocked
            )
            attachment.storage_error_code = rejected.code
            return

        stored = None
        try:
            token = await self._access_token()
            payload = await self.retry.run(
                lambda: self.messages.download_attachment(
                    access_token=token,
                    mailbox_id=mailbox.microsoft_mailbox_id or str(mailbox.id),
                    message_id=record.microsoft_message_id,
                    attachment_id=attachment.microsoft_attachment_id,
                    max_bytes=self.settings.attachment_max_bytes,
                )
            )
            stored = self.quarantine.write(
                tenant_id=self.context.tenant_id,
                message_id=record.id,
                payload=payload,
                name=attachment.safe_name,
            )
        except (GraphApiError, AttachmentRejectedError, OSError) as error:
            # Clean up a partial write so a failed import leaves nothing behind.
            if stored is not None:
                self.quarantine.delete(stored.object_reference)
            attachment.storage_status = AttachmentStorageStatus.failed
            attachment.storage_error_code = getattr(error, "code", "download_failed")
            logger.info(
                "attachment could not be quarantined",
                extra={
                    "message_id": str(record.id),
                    "error_code": attachment.storage_error_code,
                },
            )
            return

        attachment.storage_status = AttachmentStorageStatus.quarantined
        attachment.quarantine_object_reference = stored.object_reference
        attachment.checksum_sha256 = stored.checksum_sha256
        attachment.size = stored.size
        attachment.downloaded_at = datetime.now(UTC)
        attachment.storage_error_code = None

    # ---- helpers -----------------------------------------------------------
    async def _find_message(
        self, mailbox_id: uuid.UUID, microsoft_message_id: str
    ) -> ImportedMessage | None:
        result = await self.session.execute(
            select(ImportedMessage).where(
                ImportedMessage.tenant_id == self.context.tenant_id,
                ImportedMessage.mailbox_id == mailbox_id,
                ImportedMessage.microsoft_message_id == microsoft_message_id,
            )
        )
        return result.scalar_one_or_none()

    async def _find_attachment(
        self, message_id: uuid.UUID, microsoft_attachment_id: str
    ) -> MessageAttachment | None:
        result = await self.session.execute(
            select(MessageAttachment).where(
                MessageAttachment.tenant_id == self.context.tenant_id,
                MessageAttachment.message_id == message_id,
                MessageAttachment.microsoft_attachment_id == microsoft_attachment_id,
            )
        )
        return result.scalar_one_or_none()

    async def _ensure_inbox_folder(self, mailbox: Mailbox) -> MailFolder:
        result = await self.session.execute(
            select(MailFolder).where(
                MailFolder.tenant_id == self.context.tenant_id,
                MailFolder.mailbox_id == mailbox.id,
                MailFolder.folder_type == FolderType.inbox,
            )
        )
        folder = result.scalar_one_or_none()
        if folder is None:
            # The inbox is the only supported scope in this sprint.
            folder = MailFolder(
                tenant_id=self.context.tenant_id,
                mailbox_id=mailbox.id,
                microsoft_folder_id="inbox",
                display_name="Inbox",
                folder_type=FolderType.inbox,
                included_in_sync=True,
            )
            self.session.add(folder)
            await self.session.flush()
        return folder

    async def _get_or_create_cursor(self, mailbox: Mailbox, folder: MailFolder) -> SyncCursor:
        result = await self.session.execute(
            select(SyncCursor).where(
                SyncCursor.tenant_id == self.context.tenant_id,
                SyncCursor.mailbox_id == mailbox.id,
                SyncCursor.folder_id == folder.id,
                SyncCursor.cursor_type == CursorType.delta,
            )
        )
        cursor = result.scalar_one_or_none()
        if cursor is None:
            cursor = SyncCursor(
                tenant_id=self.context.tenant_id,
                mailbox_id=mailbox.id,
                folder_id=folder.id,
                cursor_type=CursorType.delta,
            )
            self.session.add(cursor)
            await self.session.flush()
        return cursor

    def _write_cursor(self, cursor: SyncCursor, delta_link: str) -> None:
        envelope = self.cipher.encrypt(delta_link, context=_cursor_context(cursor.id))
        cursor.delta_link_encrypted = envelope.payload
        cursor.key_version = envelope.key_version

    def _read_cursor(self, cursor: SyncCursor) -> str:
        if not cursor.delta_link_encrypted:
            raise SyncError("cursor_missing", "No synchronisation cursor is stored.")
        try:
            return self.cipher.decrypt(
                cursor.delta_link_encrypted, context=_cursor_context(cursor.id)
            )
        except CryptoError as exc:
            raise SyncError(
                "cursor_unreadable",
                "The stored synchronisation cursor could not be read. A full import is required.",
            ) from exc

    # ---- run bookkeeping ---------------------------------------------------
    async def _finish_succeeded(
        self, run: SyncRun, mailbox: Mailbox, counters: SyncCounters, *, initial: bool
    ) -> None:
        now = datetime.now(UTC)
        self._apply_counters(run, counters)
        run.status = SyncStatus.partial if counters.errors else SyncStatus.succeeded
        run.completed_at = now

        mailbox.last_sync_completed_at = now
        mailbox.last_successful_sync_at = now
        mailbox.last_error_code = None
        if mailbox.status is not MailboxStatus.active:
            mailbox.status = MailboxStatus.active
        await self.session.flush()

        await self.audit.record(
            action=SYNC_COMPLETED,
            tenant_id=self.context.tenant_id,
            actor_type=ActorType.system,
            actor_user_id=self.context.user_id,
            resource_type="sync_run",
            resource_id=run.id,
            metadata={
                "mailbox_id": str(mailbox.id),
                "initial": initial,
                "created": counters.created,
                "updated": counters.updated,
                "removed": counters.removed,
                "skipped": counters.skipped,
                "throttled": counters.throttled,
            },
        )
        # Only worth telling a person about when the run actually brought
        # something in. A notification per empty poll is how a notification
        # centre becomes something people stop opening.
        if counters.created:
            await self.notifications.emit(
                tenant_id=self.context.tenant_id,
                notification_type=NotificationType.import_completed,
                severity=NotificationSeverity.success,
                title="Import abgeschlossen",
                message=(
                    f"{counters.created} neue E-Mail(s) aus {mailbox.address} importiert."
                ),
                required_permission=Permission.message_read,
                entity_type="sync_run",
                entity_id=run.id,
                action_path="/messages",
                dedupe_key=f"sync_run:{run.id}",
            )

        logger.info(
            "sync completed",
            extra={
                "mailbox_id": str(mailbox.id),
                "sync_run_id": str(run.id),
                "processed_count": counters.discovered,
                "duration_ms": round((now - run.started_at).total_seconds() * 1000, 2),
            },
        )

    async def _finish_failed(
        self, run: SyncRun, mailbox: Mailbox, error: SyncError, counters: SyncCounters
    ) -> None:
        now = datetime.now(UTC)
        self._apply_counters(run, counters)
        run.status = SyncStatus.failed
        run.completed_at = now
        run.error_code = error.code
        run.safe_error_summary = error.safe_message[:500]

        mailbox.last_sync_completed_at = now
        mailbox.last_error_code = error.code
        if error.code in {"invalid_grant", "forbidden", "unauthenticated"}:
            mailbox.status = MailboxStatus.error
        await self.session.flush()

        await self.audit.record(
            action=SYNC_FAILED,
            tenant_id=self.context.tenant_id,
            actor_type=ActorType.system,
            actor_user_id=self.context.user_id,
            resource_type="sync_run",
            resource_id=run.id,
            outcome=AuditOutcome.failure,
            metadata={"mailbox_id": str(mailbox.id), "error_code": error.code},
        )

        # The safe summary is what the sync layer already deemed showable; the
        # raw error never leaves the log.
        await self.notifications.emit(
            tenant_id=self.context.tenant_id,
            notification_type=NotificationType.import_failed,
            severity=NotificationSeverity.error,
            title="Import fehlgeschlagen",
            message=f"{mailbox.address}: {error.safe_message}",
            required_permission=Permission.mailbox_read,
            entity_type="sync_run",
            entity_id=run.id,
            action_path="/mailboxes",
            dedupe_key=f"sync_run:{run.id}",
        )

        logger.warning(
            "sync failed",
            extra={
                "mailbox_id": str(mailbox.id),
                "sync_run_id": str(run.id),
                "error_code": error.code,
            },
        )

    @staticmethod
    def _apply_counters(run: SyncRun, counters: SyncCounters) -> None:
        run.discovered_count = counters.discovered
        run.created_count = counters.created
        run.updated_count = counters.updated
        run.removed_count = counters.removed
        run.skipped_count = counters.skipped
        run.error_count = counters.errors
        run.pages_fetched = counters.pages
        run.throttled_count = counters.throttled
