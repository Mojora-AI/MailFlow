"""Automation endpoints for Part 2.

Read-only towards Microsoft 365, like everything else in this product: the only
commands here enqueue local work, and the work they enqueue performs the same
read-only import a person can trigger by hand.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select

from mailflow.api.deps import PageDep, SessionDep, SettingsDep, require
from mailflow.core.errors import ConflictError, NotFoundError
from mailflow.core.pagination import Page
from mailflow.core.permissions import Permission
from mailflow.db.repository import TenantScopedRepository
from mailflow.db.tenant_context import TenantContext
from mailflow.modules.audit import actions
from mailflow.modules.audit.models import ActorType
from mailflow.modules.audit.service import AuditWriter
from mailflow.modules.automation import queue
from mailflow.modules.automation.handlers import (
    messages_needing_discovery,
    pending_job_counts,
)
from mailflow.modules.automation.models import (
    JobStatus,
    JobType,
    ProcessingJob,
    TenantAutomationSettings,
)
from mailflow.modules.automation.schemas import (
    AutomationSettingsResponse,
    AutomationSettingsUpdate,
    AutomationStatusResponse,
    CommandResponse,
    JobResponse,
    MailboxSyncSummary,
    StartBackfillRequest,
    StartSyncRequest,
)
from mailflow.modules.automation.service import AutomationSettingsService
from mailflow.modules.mail.models import Mailbox, MailboxStatus
from mailflow.modules.mail.service import SyncRunService

router = APIRouter(prefix="/automation", tags=["automation"])


class JobRepository(TenantScopedRepository[ProcessingJob]):
    model = ProcessingJob


def _settings_response(
    row: TenantAutomationSettings, service: AutomationSettingsService
) -> AutomationSettingsResponse:
    response = AutomationSettingsResponse.model_validate(row)
    response.effective_min_confidence = service.effective_min_confidence(row)
    response.minimum_sync_interval_minutes = (
        service.settings.automation_min_sync_interval_minutes
    )
    return response


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #
@router.get("/settings", response_model=AutomationSettingsResponse)
async def get_settings_endpoint(
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.automation_read))],
) -> AutomationSettingsResponse:
    service = AutomationSettingsService(session, context, settings)
    return _settings_response(await service.get_or_create(), service)


@router.patch("/settings", response_model=AutomationSettingsResponse)
async def update_settings_endpoint(
    payload: AutomationSettingsUpdate,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.automation_manage))],
) -> AutomationSettingsResponse:
    """Change the automation configuration.

    Switching to the automatic mode requires ``confirm_automatic``; the service
    refuses it otherwise. Everything else is an ordinary partial update.
    """
    service = AutomationSettingsService(session, context, settings)
    changes = payload.model_dump(
        exclude_unset=True, exclude={"mode", "confirm_automatic"}
    )
    row = await service.update(
        mode=payload.mode, confirm_automatic=payload.confirm_automatic, changes=changes
    )
    return _settings_response(row, service)


# --------------------------------------------------------------------------- #
# Status
# --------------------------------------------------------------------------- #
@router.get("/status", response_model=AutomationStatusResponse)
async def get_status(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.automation_read))],
) -> AutomationStatusResponse:
    """What the automation is doing for this tenant, from real rows only."""
    service = AutomationSettingsService(session, context, settings)
    automation = await service.get_or_create()
    interval = service.effective_sync_interval(automation)

    mailboxes = (
        await session.execute(
            select(Mailbox)
            .where(Mailbox.tenant_id == context.tenant_id)
            .order_by(Mailbox.address)
        )
    ).scalars().all()

    runs = SyncRunService(session, context)
    summaries: list[MailboxSyncSummary] = []
    for mailbox in mailboxes:
        due = None
        if (
            automation.sync_enabled
            and mailbox.processing_enabled
            and mailbox.status is not MailboxStatus.disabled
        ):
            due = (
                mailbox.last_sync_started_at + timedelta(minutes=interval)
                if mailbox.last_sync_started_at
                else datetime.now(UTC)
            )
        summaries.append(
            MailboxSyncSummary(
                mailbox_id=mailbox.id,
                address=mailbox.address,
                processing_enabled=mailbox.processing_enabled,
                last_sync_started_at=mailbox.last_sync_started_at,
                last_successful_sync_at=mailbox.last_successful_sync_at,
                last_error_code=mailbox.last_error_code,
                running=await runs.has_running(mailbox.id),
                next_due_at=due,
            )
        )

    worker = getattr(request.app.state, "automation_worker", None)
    return AutomationStatusResponse(
        mode=automation.mode,
        sync_enabled=automation.sync_enabled,
        sync_interval_minutes=interval,
        worker_enabled=settings.automation_worker_enabled,
        worker_running=bool(worker and worker.running),
        worker=worker.status() if worker else {},
        mailboxes=summaries,
        job_counts=await pending_job_counts(session, context),
        pending_discovery=len(
            await messages_needing_discovery(session, context, limit=500)
        ),
    )


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #
@router.post("/sync", response_model=CommandResponse)
async def start_sync(
    payload: StartSyncRequest,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.sync_trigger))],
) -> CommandResponse:
    """Queue a synchronisation now.

    Idempotent through the job key: pressing the button twice queues one job, so
    a double click cannot start two imports of the same mailbox.
    """
    statement = select(Mailbox).where(
        Mailbox.tenant_id == context.tenant_id,
        Mailbox.processing_enabled.is_(True),
        Mailbox.status != MailboxStatus.disabled,
    )
    if payload.mailbox_id is not None:
        statement = statement.where(Mailbox.id == payload.mailbox_id)
    mailboxes = (await session.execute(statement)).scalars().all()

    if payload.mailbox_id is not None and not mailboxes:
        # A foreign or unknown id is indistinguishable, as everywhere else.
        raise NotFoundError()
    if not mailboxes:
        raise ConflictError(
            "Es ist kein aktives Postfach für die Verarbeitung eingerichtet.",
            code="no_active_mailbox",
        )

    job_ids: list[uuid.UUID] = []
    for mailbox in mailboxes:
        job = await queue.enqueue(
            session,
            tenant_id=context.tenant_id,
            job_type=JobType.mailbox_sync,
            target_type="mailbox",
            target_id=mailbox.id,
            requested_by_user_id=context.user_id,
        )
        if job is not None:
            job_ids.append(job.id)

    return CommandResponse(
        accepted=True,
        scheduled=len(job_ids),
        job_ids=job_ids,
        message=(
            f"{len(job_ids)} Synchronisation(en) eingeplant."
            if job_ids
            else "Die Synchronisation ist bereits eingeplant."
        ),
    )


@router.post("/backfill", response_model=CommandResponse)
async def start_backfill(
    payload: StartBackfillRequest,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.automation_manage))],
) -> CommandResponse:
    """Catch up on mail imported before the automation existed.

    Analysis only. A backfill never archives retroactively - the ordinary gates
    decide afterwards, which in assisted mode means a review.
    """
    del payload  # validated for its explicit confirmation only
    job = await queue.enqueue(
        session,
        tenant_id=context.tenant_id,
        job_type=JobType.backfill,
        target_type="tenant",
        target_id=None,
        requested_by_user_id=context.user_id,
    )
    return CommandResponse(
        accepted=True,
        scheduled=1 if job else 0,
        job_ids=[job.id] if job else [],
        message=(
            "Nachverarbeitung eingeplant."
            if job
            else "Eine Nachverarbeitung läuft bereits."
        ),
    )


# --------------------------------------------------------------------------- #
# Jobs
# --------------------------------------------------------------------------- #
@router.get("/jobs", response_model=Page[JobResponse])
async def list_jobs(
    session: SessionDep,
    params: PageDep,
    context: Annotated[TenantContext, Depends(require(Permission.automation_read))],
    status: Annotated[JobStatus | None, Query()] = None,
    job_type: Annotated[JobType | None, Query()] = None,
) -> Page[JobResponse]:
    repo = JobRepository(session, context)
    conditions = []
    if status is not None:
        conditions.append(ProcessingJob.status == status)
    if job_type is not None:
        conditions.append(ProcessingJob.job_type == job_type)
    items, total = await repo.list_page(
        params, *conditions, order_by=ProcessingJob.updated_at.desc()
    )
    return Page.build([JobResponse.model_validate(job) for job in items], total, params)


@router.post("/jobs/{job_id}/retry", response_model=JobResponse)
async def retry_job(
    job_id: uuid.UUID,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.automation_manage))],
) -> JobResponse:
    """Put a dead-lettered job back in the queue.

    Only a terminal job can be retried; re-queuing one that is running would be
    the double execution the lease exists to prevent.
    """
    repo = JobRepository(session, context)
    job = await repo.get_or_404(job_id)

    if job.status not in {JobStatus.dead, JobStatus.failed, JobStatus.cancelled}:
        raise ConflictError(
            "Nur dauerhaft fehlgeschlagene Jobs können erneut eingeplant werden.",
            code="job_not_retryable",
        )

    job.status = JobStatus.pending
    job.attempts = 0
    job.next_attempt_at = datetime.now(UTC)
    job.error_code = None
    job.error_message = None
    job.lease_owner = None
    job.leased_until = None
    job.finished_at = None
    await session.flush()

    await AuditWriter(session).record(
        action=actions.AUTOMATION_JOB_RETRIED,
        tenant_id=context.tenant_id,
        actor_type=ActorType.user,
        actor_user_id=context.user_id,
        resource_type="processing_job",
        resource_id=job.id,
        metadata={"job_type": job.job_type.value},
    )
    return JobResponse.model_validate(job)


@router.get("/jobs/{job_id}", response_model=JobResponse)
async def get_job(
    job_id: uuid.UUID,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.automation_read))],
) -> JobResponse:
    job = await JobRepository(session, context).get_or_404(job_id)
    return JobResponse.model_validate(job)


@router.get("/pending-count")
async def pending_count(
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.automation_read))],
) -> dict[str, int]:
    """How much work is queued. Real counts, never an estimate."""
    result = await session.execute(
        select(func.count())
        .select_from(ProcessingJob)
        .where(
            ProcessingJob.tenant_id == context.tenant_id,
            ProcessingJob.status.in_([JobStatus.pending, JobStatus.leased, JobStatus.failed]),
        )
    )
    return {"open_jobs": int(result.scalar_one())}
