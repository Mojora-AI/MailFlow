"""What each job type actually does.

Every handler follows the same contract: it receives an activated tenant context
and a job, does one bounded piece of work, and returns counters. It never
catches its own failures - the worker decides what is retryable, because that is
where the attempt count lives.

The chain is built from small jobs rather than one long one on purpose. A mailbox
sync that also downloaded every attachment would hold a lease for minutes and
lose all of its progress on a restart; as separate rows, each step that finished
stays finished.

Idempotence is a property of each step, not of the queue:

* discovery upserts on ``(tenant, message, microsoft_attachment_id)``;
* processing reuses an existing current analysis unless forced;
* archiving is keyed on the content hash.

So a job delivered twice - which a lease-based queue permits - has an effect
exactly once.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.core.config import Settings
from mailflow.core.errors import AppError
from mailflow.core.logging import get_logger
from mailflow.db.tenant_context import TenantContext
from mailflow.modules.audit import actions
from mailflow.modules.audit.models import ActorType
from mailflow.modules.audit.service import AuditWriter
from mailflow.modules.automation import queue
from mailflow.modules.automation.attachments import AttachmentFacts, classify
from mailflow.modules.automation.models import (
    AutomationMode,
    DecisionState,
    JobType,
    ProcessingJob,
)
from mailflow.modules.automation.service import AutomationSettingsService, DecisionService
from mailflow.modules.documents.models import DocumentAnalysis
from mailflow.modules.documents.service import DocumentPipeline
from mailflow.modules.integrations.microsoft.errors import FailureKind, GraphApiError
from mailflow.modules.integrations.microsoft.service import MicrosoftIntegrationService
from mailflow.modules.mail.models import (
    AttachmentProcessingStatus,
    ImportedMessage,
    Mailbox,
    MailboxStatus,
    MessageAttachment,
    MessageImportStatus,
    SyncTrigger,
)
from mailflow.modules.mail.service import SyncRunService
from mailflow.modules.mail.sync import MailSyncService, SyncError

logger = get_logger(__name__)

#: How many messages one sync job schedules for discovery. Bounded so a mailbox
#: with a large backlog produces steady progress instead of one enormous job.
DISCOVERY_BATCH = 25
#: Likewise for the backfill.
BACKFILL_BATCH = 25


class PermanentJobError(Exception):
    """A failure that retrying cannot fix. Dead-letters immediately."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


@dataclass(slots=True)
class JobResult:
    counters: dict[str, int]
    #: Enqueued follow-up work, for the log line and the job row.
    scheduled: int = 0


async def _integration(
    session: AsyncSession, context: TenantContext, settings: Settings
) -> MicrosoftIntegrationService:
    integration = MicrosoftIntegrationService(session, context, settings)
    if not integration.configured:
        raise PermanentJobError(
            "integration_not_configured",
            "Die Microsoft-365-Integration ist auf dieser Installation nicht konfiguriert.",
        )
    return integration


async def _pipeline(
    session: AsyncSession, context: TenantContext, settings: Settings
) -> DocumentPipeline:
    integration = await _integration(session, context, settings)
    connection = await integration.get_connection()
    if connection is None:
        raise PermanentJobError(
            "connection_missing", "Für diesen Mandanten besteht keine Microsoft-Verbindung."
        )
    if not connection.is_usable:
        # Transient by nature: a re-authorisation restores it, so this retries.
        raise GraphApiError(401, "connection_unusable", kind=FailureKind.transient)

    async def access_token() -> str:
        return await integration.access_token(connection)

    return DocumentPipeline(
        session,
        context,
        settings,
        graph=integration.adapters.graph,
        messages=integration.adapters.messages,
        access_token_provider=access_token,
    )


# --------------------------------------------------------------------------- #
# Mailbox synchronisation
# --------------------------------------------------------------------------- #
async def handle_mailbox_sync(
    session: AsyncSession,
    context: TenantContext,
    settings: Settings,
    job: ProcessingJob,
) -> JobResult:
    """Import new mail for one mailbox, then schedule attachment discovery.

    The import itself is the *same* service a person triggers - there is one
    import path in this product, and a scheduled run must not be a second one
    that behaves subtly differently.
    """
    if job.target_id is None:
        raise PermanentJobError("no_target", "Dem Job fehlt das Zielpostfach.")

    mailbox = await session.get(Mailbox, job.target_id)
    if mailbox is None or mailbox.tenant_id != context.tenant_id:
        raise PermanentJobError("mailbox_missing", "Das Postfach existiert nicht mehr.")
    if not mailbox.processing_enabled or mailbox.status is MailboxStatus.disabled:
        raise PermanentJobError(
            "mailbox_disabled", "Für dieses Postfach ist die Verarbeitung deaktiviert."
        )

    runs = SyncRunService(session, context)
    if await runs.has_running(mailbox.id):
        # A person started an import a moment ago. Not an error - the work is
        # already happening, and doing it twice is exactly what must not happen.
        return JobResult(counters={"skipped_already_running": 1})

    audit = AuditWriter(session)
    await audit.record(
        action=actions.AUTOMATION_SYNC_SCHEDULED,
        tenant_id=context.tenant_id,
        actor_type=ActorType.system,
        actor_label="automation",
        resource_type="mailbox",
        resource_id=mailbox.id,
        metadata={"job_id": str(job.id), "trigger": "scheduled"},
    )

    integration = await _integration(session, context, settings)
    connection = await integration.get_connection()
    if connection is None or not connection.is_usable:
        raise GraphApiError(401, "connection_unusable", kind=FailureKind.transient)

    async def access_token() -> str:
        return await integration.access_token(connection)

    service = MailSyncService(
        session,
        context,
        settings,
        message_provider=integration.adapters.messages,
        access_token_provider=access_token,
    )
    try:
        run = await service.run(mailbox, trigger=SyncTrigger.scheduled)
    except SyncError as error:
        if error.code == "mailbox_disabled":
            raise PermanentJobError(error.code, error.safe_message) from error
        raise

    scheduled = await schedule_pending_discovery(
        session, context, limit=DISCOVERY_BATCH, mailbox_id=mailbox.id
    )
    scheduled += await schedule_pending_processing(
        session, context, settings, limit=DISCOVERY_BATCH, mailbox_id=mailbox.id
    )
    return JobResult(
        counters={
            "discovered": run.discovered_count,
            "created": run.created_count,
            "updated": run.updated_count,
            "errors": run.error_count,
        },
        scheduled=scheduled,
    )


async def messages_needing_discovery(
    session: AsyncSession,
    context: TenantContext,
    *,
    limit: int,
    mailbox_id: uuid.UUID | None = None,
) -> list[uuid.UUID]:
    """Imported messages that carry attachments nobody has looked at yet.

    Expressed as a query rather than tracked as a flag, so it is automatically
    correct for mail imported before this feature existed - which is what makes
    the backfill and the live path the same code.
    """
    known = (
        select(MessageAttachment.message_id)
        .where(MessageAttachment.tenant_id == context.tenant_id)
        .distinct()
    )
    statement = (
        select(ImportedMessage.id)
        .where(
            ImportedMessage.tenant_id == context.tenant_id,
            ImportedMessage.has_attachments.is_(True),
            ImportedMessage.import_status != MessageImportStatus.removed_at_source,
            ImportedMessage.id.not_in(known),
        )
        .order_by(ImportedMessage.received_at.desc().nullslast())
        .limit(limit)
    )
    if mailbox_id is not None:
        statement = statement.where(ImportedMessage.mailbox_id == mailbox_id)
    result = await session.execute(statement)
    return [row[0] for row in result.all()]


async def schedule_pending_discovery(
    session: AsyncSession,
    context: TenantContext,
    *,
    limit: int,
    mailbox_id: uuid.UUID | None = None,
) -> int:
    scheduled = 0
    for message_id in await messages_needing_discovery(
        session, context, limit=limit, mailbox_id=mailbox_id
    ):
        job = await queue.enqueue(
            session,
            tenant_id=context.tenant_id,
            job_type=JobType.attachment_discovery,
            target_type="message",
            target_id=message_id,
        )
        if job is not None:
            scheduled += 1
    return scheduled


async def schedule_pending_processing(
    session: AsyncSession,
    context: TenantContext,
    settings: Settings,
    *,
    limit: int,
    mailbox_id: uuid.UUID | None = None,
) -> int:
    """Queue analysis for attachments that are known but not yet looked at.

    Deliberately independent of *how* the attachment row appeared. Depending on
    the mailbox and the Graph response an import may already carry attachment
    metadata, or discovery may have to fetch it separately - and a chain that
    only worked for one of those would be a chain that worked by accident.

    The relevance filter runs here too, so a signature graphic that arrived with
    the import is marked and skipped rather than queued.
    """
    rows = await session.execute(
        select(MessageAttachment)
        .where(
            MessageAttachment.tenant_id == context.tenant_id,
            MessageAttachment.processing_status == AttachmentProcessingStatus.discovered,
        )
        .order_by(MessageAttachment.created_at)
        .limit(limit)
    )
    candidates = list(rows.scalars().all())
    if mailbox_id is not None and candidates:
        allowed = {
            row[0]
            for row in (
                await session.execute(
                    select(ImportedMessage.id).where(
                        ImportedMessage.tenant_id == context.tenant_id,
                        ImportedMessage.mailbox_id == mailbox_id,
                    )
                )
            ).all()
        }
        candidates = [a for a in candidates if a.message_id in allowed]

    audit = AuditWriter(session)
    scheduled = 0
    for attachment in candidates:
        verdict = classify(
            AttachmentFacts(
                name=attachment.name,
                safe_name=attachment.safe_name,
                size=attachment.size,
                is_inline=attachment.is_inline,
                content_id=attachment.content_id,
                content_type=attachment.content_type,
                attachment_type=attachment.attachment_type,
            ),
            settings,
        )
        if not verdict.relevant:
            attachment.processing_status = AttachmentProcessingStatus.unsupported
            attachment.processing_error_code = verdict.code
            attachment.processing_error_message = verdict.reason
            await audit.record(
                action=actions.ATTACHMENT_EXCLUDED,
                tenant_id=context.tenant_id,
                actor_type=ActorType.system,
                actor_label="automation",
                resource_type="attachment",
                resource_id=attachment.id,
                metadata={"code": verdict.code, "size": attachment.size},
            )
            continue

        job = await queue.enqueue(
            session,
            tenant_id=context.tenant_id,
            job_type=JobType.document_processing,
            target_type="attachment",
            target_id=attachment.id,
        )
        if job is not None:
            scheduled += 1
            await audit.record(
                action=actions.ATTACHMENT_SCHEDULED,
                tenant_id=context.tenant_id,
                actor_type=ActorType.system,
                actor_label="automation",
                resource_type="attachment",
                resource_id=attachment.id,
                metadata={"job_id": str(job.id)},
            )
    await session.flush()
    return scheduled


# --------------------------------------------------------------------------- #
# Attachment discovery
# --------------------------------------------------------------------------- #
async def handle_attachment_discovery(
    session: AsyncSession,
    context: TenantContext,
    settings: Settings,
    job: ProcessingJob,
) -> JobResult:
    """Fetch attachment metadata and decide what is worth processing.

    Read-only towards Graph: the only call is ``list_attachments``. Nothing is
    downloaded here - the relevance decision is made on metadata first, so a
    signature graphic never costs a fetch.
    """
    if job.target_id is None:
        raise PermanentJobError("no_target", "Dem Job fehlt die Zielnachricht.")

    message = await session.get(ImportedMessage, job.target_id)
    if message is None or message.tenant_id != context.tenant_id:
        raise PermanentJobError("message_missing", "Die Nachricht existiert nicht mehr.")

    pipeline = await _pipeline(session, context, settings)
    attachments = await pipeline.discover(message.id)

    audit = AuditWriter(session)
    relevant = 0
    excluded = 0
    scheduled = 0

    for attachment in attachments:
        verdict = classify(
            AttachmentFacts(
                name=attachment.name,
                safe_name=attachment.safe_name,
                size=attachment.size,
                is_inline=attachment.is_inline,
                content_id=attachment.content_id,
                content_type=attachment.content_type,
                attachment_type=attachment.attachment_type,
            ),
            settings,
        )
        if not verdict.relevant:
            excluded += 1
            # Recorded on the row, not dropped: an operator can see why, and a
            # person can still process it by hand.
            if attachment.processing_status is AttachmentProcessingStatus.discovered:
                attachment.processing_status = AttachmentProcessingStatus.unsupported
                attachment.processing_error_code = verdict.code
                attachment.processing_error_message = verdict.reason
            await audit.record(
                action=actions.ATTACHMENT_EXCLUDED,
                tenant_id=context.tenant_id,
                actor_type=ActorType.system,
                actor_label="automation",
                resource_type="attachment",
                resource_id=attachment.id,
                metadata={"code": verdict.code, "size": attachment.size},
            )
            continue

        relevant += 1
        if attachment.processing_status in {
            AttachmentProcessingStatus.archived,
            AttachmentProcessingStatus.ready_to_archive,
        }:
            # Already decided or filed. Re-processing would overwrite a human
            # decision, which this phase must never do.
            continue

        enqueued = await queue.enqueue(
            session,
            tenant_id=context.tenant_id,
            job_type=JobType.document_processing,
            target_type="attachment",
            target_id=attachment.id,
        )
        if enqueued is not None:
            scheduled += 1
            await audit.record(
                action=actions.ATTACHMENT_SCHEDULED,
                tenant_id=context.tenant_id,
                actor_type=ActorType.system,
                actor_label="automation",
                resource_type="attachment",
                resource_id=attachment.id,
                metadata={"job_id": str(enqueued.id)},
            )

    await session.flush()
    return JobResult(
        counters={"found": len(attachments), "relevant": relevant, "excluded": excluded},
        scheduled=scheduled,
    )



# --------------------------------------------------------------------------- #
# Document processing
# --------------------------------------------------------------------------- #
async def handle_document_processing(
    session: AsyncSession,
    context: TenantContext,
    settings: Settings,
    job: ProcessingJob,
) -> JobResult:
    """Download, analyse and evaluate one attachment.

    Reuses the Phase 3 pipeline unchanged - the download, the signature check,
    the extraction, the classification and the matching are the same code a
    person triggers. What this adds is only that nobody had to ask.
    """
    if job.target_id is None:
        raise PermanentJobError("no_target", "Dem Job fehlt der Zielanhang.")

    attachment = await session.get(MessageAttachment, job.target_id)
    if attachment is None or attachment.tenant_id != context.tenant_id:
        raise PermanentJobError("attachment_missing", "Der Anhang existiert nicht mehr.")

    if attachment.processing_status is AttachmentProcessingStatus.archived:
        return JobResult(counters={"skipped_archived": 1})

    automation = await AutomationSettingsService(session, context, settings).get_or_create()
    if not automation.auto_process_attachments:
        return JobResult(counters={"skipped_disabled": 1})

    audit = AuditWriter(session)
    await audit.record(
        action=actions.AUTOMATION_DOCUMENT_PROCESSING_STARTED,
        tenant_id=context.tenant_id,
        actor_type=ActorType.system,
        actor_label="automation",
        resource_type="attachment",
        resource_id=attachment.id,
        metadata={"job_id": str(job.id)},
    )

    pipeline = await _pipeline(session, context, settings)
    try:
        # `force=False`: an existing current analysis is reused rather than
        # recomputed, which is what makes a repeated delivery harmless.
        analysis = await pipeline.process(attachment.id, force=False)
    except AppError as error:
        # The pipeline already recorded the failure on the attachment in its own
        # transaction. Classifying it here decides only whether to try again.
        permanent = error.code in {
            "too_large", "blocked_extension", "attachment_gone", "unsupported_format",
        }
        if permanent:
            raise PermanentJobError(error.code, error.message) from error
        raise

    decisions = DecisionService(session, context, settings)
    decision = await decisions.evaluate(analysis)

    await audit.record(
        action=actions.AUTOMATION_DOCUMENT_PROCESSING_COMPLETED,
        tenant_id=context.tenant_id,
        actor_type=ActorType.system,
        actor_label="automation",
        resource_type="document_analysis",
        resource_id=analysis.id,
        metadata={
            "document_type": analysis.document_type.value,
            "decision_state": decision.state.value,
        },
    )

    scheduled = 0
    if decision.state is DecisionState.auto_archivable:
        # Archiving is its own job: it must re-check the gates immediately
        # before writing, and a separate row is what lets that happen after this
        # transaction has committed.
        enqueued = await queue.enqueue(
            session,
            tenant_id=context.tenant_id,
            job_type=JobType.auto_archive,
            target_type="document_analysis",
            target_id=analysis.id,
        )
        scheduled = 1 if enqueued is not None else 0

    return JobResult(
        counters={
            "analysed": 1,
            "document_type": 0,
            "requires_review": int(decision.state is DecisionState.ready_for_review),
        },
        scheduled=scheduled,
    )


# --------------------------------------------------------------------------- #
# Automatic archiving
# --------------------------------------------------------------------------- #
async def handle_auto_archive(
    session: AsyncSession,
    context: TenantContext,
    settings: Settings,
    job: ProcessingJob,
) -> JobResult:
    """Archive a document without a person - if, and only if, it still qualifies.

    Three independent conditions, all re-checked here rather than trusted from
    the earlier evaluation: the tenant is in confirmed automatic mode, every gate
    still passes, and the decision fingerprint is unchanged.
    """
    if job.target_id is None:
        raise PermanentJobError("no_target", "Dem Job fehlt das Zieldokument.")

    analysis = await session.get(DocumentAnalysis, job.target_id)
    if analysis is None or analysis.tenant_id != context.tenant_id:
        raise PermanentJobError("analysis_missing", "Das Dokument existiert nicht mehr.")

    automation = await AutomationSettingsService(session, context, settings).get_or_create()
    if (
        automation.mode is not AutomationMode.automatic
        or automation.automatic_mode_confirmed_at is None
        or not automation.auto_archive_enabled
    ):
        # The tenant left automatic mode after the job was queued. Not a failure
        # - the correct outcome is simply not to archive.
        return JobResult(counters={"skipped_mode": 1})

    outcome = await DecisionService(session, context, settings).auto_archive(analysis.id)
    return JobResult(counters={f"result_{outcome['status']}": 1})


# --------------------------------------------------------------------------- #
# Backfill
# --------------------------------------------------------------------------- #
async def handle_backfill(
    session: AsyncSession,
    context: TenantContext,
    settings: Settings,
    job: ProcessingJob,
) -> JobResult:
    """Catch up on mail that was imported before the automation existed.

    Bounded and resumable: one run schedules at most a batch and re-queues itself
    when more remains, so an inbox with thousands of old messages makes steady
    progress instead of one job that never finishes.

    It only ever *schedules analysis*. Archiving an old document automatically
    would be a retroactive action on data nobody reviewed, and the spec forbids
    it - so the backfill enqueues discovery and processing, and the ordinary
    gates then decide, which in assisted mode means review.
    """
    audit = AuditWriter(session)
    cursor = int(job.payload.get("processed", 0))
    if cursor == 0:
        await audit.record(
            action=actions.AUTOMATION_BACKFILL_STARTED,
            tenant_id=context.tenant_id,
            actor_type=ActorType.system if job.requested_by_user_id is None else ActorType.user,
            actor_user_id=job.requested_by_user_id,
            resource_type="tenant",
            resource_id=context.tenant_id,
            metadata={"job_id": str(job.id)},
        )

    discovery = await schedule_pending_discovery(session, context, limit=BACKFILL_BATCH)
    processing = await schedule_pending_processing(
        session, context, settings, limit=BACKFILL_BATCH
    )

    await session.flush()
    total = cursor + discovery + processing

    if discovery + processing >= BACKFILL_BATCH:
        # More to do. Re-queue with the running total so progress is visible and
        # a restart resumes rather than starts over.
        await queue.enqueue(
            session,
            tenant_id=context.tenant_id,
            job_type=JobType.backfill,
            target_type="tenant",
            target_id=None,
            payload={"processed": total},
            run_at=datetime.now(UTC) + timedelta(seconds=5),
            requested_by_user_id=job.requested_by_user_id,
        )
    else:
        await audit.record(
            action=actions.AUTOMATION_BACKFILL_COMPLETED,
            tenant_id=context.tenant_id,
            actor_type=ActorType.system,
            actor_label="automation",
            resource_type="tenant",
            resource_id=context.tenant_id,
            metadata={"scheduled_total": total},
        )

    return JobResult(
        counters={"discovery_scheduled": discovery, "processing_scheduled": processing,
                  "processed_total": total},
        scheduled=discovery + processing,
    )


HANDLERS = {
    JobType.mailbox_sync: handle_mailbox_sync,
    JobType.attachment_discovery: handle_attachment_discovery,
    JobType.document_processing: handle_document_processing,
    JobType.auto_archive: handle_auto_archive,
    JobType.backfill: handle_backfill,
}


async def pending_job_counts(
    session: AsyncSession, context: TenantContext
) -> dict[str, int]:
    """Per-status job counts for one tenant, for the status endpoint."""
    result = await session.execute(
        select(ProcessingJob.status, func.count())
        .where(ProcessingJob.tenant_id == context.tenant_id)
        .group_by(ProcessingJob.status)
    )
    return {str(status.value): int(count) for status, count in result.all()}
