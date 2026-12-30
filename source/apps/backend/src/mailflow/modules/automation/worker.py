"""The background worker.

**Architecture decision, recorded here because it is the load-bearing one:** the
worker is an asyncio task inside the existing FastAPI process, started from the
lifespan hook and switched off by default. Coordination is a lease on a
PostgreSQL row.

That is the smallest solution that satisfies the requirements, and the
requirements are the reason for each part of it:

* *Several backend processes must not run the same job.* They cannot: claiming
  uses ``FOR UPDATE SKIP LOCKED`` and a lease, so a second process simply sees no
  due rows. This works whether there is one process or ten.
* *A restart must resume.* Jobs are rows. A killed process leaves leases that
  expire and are then reclaimed; nothing is held in memory that a restart loses.
* *No new infrastructure.* A broker would add an operational component for a
  workload of a few dozen jobs an hour, and it would sit outside the row level
  security that protects everything else here.

The cost, accepted and stated: the worker only runs while a backend process
runs. If the deployment later needs work to continue with the API stopped, the
same handlers can be driven by a separate entry point without changing them -
they take a session, a context and a job, and know nothing about who called.

Two invariants the loop maintains:

* **No Graph call inside a long transaction.** Each job gets its own short-lived
  session, and the session is committed before the next job starts.
* **Every job runs in a verified tenant context.** A job whose tenant cannot be
  established is skipped, never run with an unbound context.
* **The worker never reads across tenants.** It iterates the tenant list - the
  one table that is not tenant-scoped - and does everything else inside a bound
  context. Row level security therefore applies to background work exactly as it
  applies to a request; there is no privileged path.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.core import correlation
from mailflow.core.config import Settings
from mailflow.core.logging import get_logger
from mailflow.core.permissions import Permission
from mailflow.db.session import session_scope
from mailflow.db.tenant_context import bind_tenant
from mailflow.modules.audit import actions
from mailflow.modules.audit.models import ActorType, AuditOutcome
from mailflow.modules.audit.service import AuditWriter
from mailflow.modules.automation import queue
from mailflow.modules.automation.context import (
    TenantContextUnavailableError,
    system_context,
)
from mailflow.modules.automation.handlers import HANDLERS, PermanentJobError
from mailflow.modules.automation.models import (
    AutomationMode,
    JobStatus,
    JobType,
    ProcessingJob,
    TenantAutomationSettings,
)
from mailflow.modules.integrations.microsoft.errors import FailureKind, GraphApiError
from mailflow.modules.mail.models import Mailbox, MailboxStatus
from mailflow.modules.notifications.models import NotificationSeverity, NotificationType
from mailflow.modules.notifications.service import NotificationWriter
from mailflow.modules.tenants.models import Tenant, TenantStatus

logger = get_logger(__name__)


def worker_identity() -> str:
    """Who holds a lease. Diagnostic only - never an authorisation."""
    return f"{socket.gethostname()}:{os.getpid()}"


# --------------------------------------------------------------------------- #
# Scheduling
# --------------------------------------------------------------------------- #
async def active_tenant_ids(session: AsyncSession) -> list[uuid.UUID]:
    """Every active tenant.

    ``tenants`` is the one table with no tenant column and no policy - it is the
    directory, not tenant data. Reading it is what lets the worker bind each
    tenant in turn instead of scanning tenant-owned tables globally.
    """
    rows = await session.execute(
        select(Tenant.id).where(Tenant.status == TenantStatus.active).order_by(Tenant.id)
    )
    return [row[0] for row in rows.all()]


async def due_mailboxes(
    session: AsyncSession, settings: Settings, tenant_id: uuid.UUID
) -> list[uuid.UUID]:
    """Mailboxes of **one** tenant whose synchronisation interval has elapsed.

    The caller binds the tenant first, so row level security is in force here
    exactly as it is for a request.
    """
    now = datetime.now(UTC)
    automation = (
        await session.execute(
            select(TenantAutomationSettings).where(
                TenantAutomationSettings.tenant_id == tenant_id
            )
        )
    ).scalar_one_or_none()
    if automation is None or not automation.sync_enabled:
        return []
    # Safe mode still synchronises: fetching mail is not a business decision.
    if automation.mode not in {
        AutomationMode.safe, AutomationMode.assisted, AutomationMode.automatic
    }:
        return []

    interval = max(
        int(automation.sync_interval_minutes),
        settings.automation_min_sync_interval_minutes,
    )
    rows = await session.execute(
        select(Mailbox.id, Mailbox.last_sync_started_at).where(
            Mailbox.tenant_id == tenant_id,
            Mailbox.processing_enabled.is_(True),
            Mailbox.status != MailboxStatus.disabled,
        )
    )
    return [
        mailbox_id
        for mailbox_id, last_started in rows.all()
        if last_started is None or last_started <= now - timedelta(minutes=interval)
    ]


async def schedule_due_syncs(
    session: AsyncSession, settings: Settings, tenant_id: uuid.UUID
) -> int:
    """Enqueue a sync job per due mailbox of one tenant.

    Idempotent through the job key, so a tick that runs while the previous job
    is still queued adds nothing.
    """
    await bind_tenant(session, tenant_id)
    scheduled = 0
    for mailbox_id in await due_mailboxes(session, settings, tenant_id):
        job = await queue.enqueue(
            session,
            tenant_id=tenant_id,
            job_type=JobType.mailbox_sync,
            target_type="mailbox",
            target_id=mailbox_id,
        )
        if job is not None:
            scheduled += 1
    return scheduled


# --------------------------------------------------------------------------- #
# Execution
# --------------------------------------------------------------------------- #
async def run_job(job_id: uuid.UUID, settings: Settings, tenant_id: uuid.UUID) -> None:
    """Execute one leased job in its own transaction.

    Its own transaction on purpose: a Graph call can take seconds, and holding a
    database transaction open across it would pin a connection and a snapshot
    for no reason.

    ``tenant_id`` is passed in rather than read from the job, because the job row
    is itself behind row level security and the binding therefore has to come
    first. It is verified against the row afterwards, so a wrong pairing cannot
    execute anything.
    """
    async with session_scope() as session:
        try:
            context = await system_context(session, tenant_id)
        except TenantContextUnavailableError as error:
            logger.warning(
                "job skipped: tenant unavailable",
                extra={"job_id": str(job_id), "error_code": error.reason},
            )
            return

        job = await session.get(ProcessingJob, job_id)
        if job is None or job.status is not JobStatus.leased:
            return
        if job.tenant_id != tenant_id:  # pragma: no cover - defensive
            logger.error("job/tenant mismatch", extra={"job_id": str(job_id)})
            return

        # A job is its own unit of work, so it gets its own correlation
        # context rather than inheriting whichever request happened to enqueue
        # it. The id from the enqueuing request is carried forward when there
        # was one, which is what links a manual trigger to its execution.
        correlation.set_context(
            correlation.RequestContext(
                correlation_id=job.correlation_id or str(job.id),
                tenant_id=str(job.tenant_id),
            )
        )

        handler = HANDLERS.get(job.job_type)
        if handler is None:
            await queue.fail(
                session, job, settings=settings, code="unknown_job_type",
                message="Unbekannter Jobtyp.", permanent=True,
            )
            return

        try:
            result = await handler(session, context, settings, job)
        except PermanentJobError as error:
            await queue.fail(
                session, job, settings=settings, code=error.code,
                message=error.message, permanent=True,
            )
            await _audit_failure(session, job, context.tenant_id, error.code, dead=True)
            logger.info(
                "job dead-lettered",
                extra={"job_id": str(job.id), "error_code": error.code},
            )
            return
        except GraphApiError as error:
            permanent = error.kind is FailureKind.permanent
            await queue.fail(
                session, job, settings=settings, code=str(error.code),
                message="Microsoft 365 hat den Aufruf abgelehnt.", permanent=permanent,
            )
            await _audit_failure(
                session, job, context.tenant_id, str(error.code),
                dead=permanent or job.attempts >= job.max_attempts,
            )
            return
        except Exception as error:  # one job must not stop the worker
            # Deliberately broad: an unexpected failure in one tenant's job must
            # not end the loop for every other tenant. The detail goes to the log,
            # a stable code goes to the row.
            await queue.fail(
                session, job, settings=settings, code="unexpected_error",
                message="Bei der Verarbeitung ist ein unerwarteter Fehler aufgetreten.",
            )
            await _audit_failure(
                session, job, context.tenant_id, "unexpected_error",
                dead=job.attempts >= job.max_attempts,
            )
            logger.error(
                "job failed unexpectedly",
                extra={"job_id": str(job.id), "job_type": job.job_type.value},
                exc_info=error,
            )
            return

        await queue.succeed(
            session, job, result={**result.counters, "scheduled": result.scheduled}
        )
        logger.info(
            "job completed",
            extra={
                "job_id": str(job.id),
                "job_type": job.job_type.value,
                "scheduled": result.scheduled,
            },
        )


async def _audit_failure(
    session: AsyncSession,
    job: ProcessingJob,
    tenant_id: uuid.UUID,
    code: str,
    *,
    dead: bool,
) -> None:
    await AuditWriter(session).record(
        action=actions.AUTOMATION_JOB_DEAD if dead else actions.AUTOMATION_JOB_FAILED,
        tenant_id=tenant_id,
        actor_type=ActorType.system,
        actor_label="automation",
        outcome=AuditOutcome.failure,
        resource_type="processing_job",
        resource_id=job.id,
        metadata={
            "job_type": job.job_type.value,
            "error_code": code,
            "attempts": job.attempts,
        },
    )
    # Only the final failure is worth a notification. A job that will be retried
    # is the queue working as designed; a dead one needs a person.
    if dead:
        await NotificationWriter(session).emit(
            tenant_id=tenant_id,
            notification_type=NotificationType.automation_job_failed,
            severity=NotificationSeverity.error,
            title="Automatisierung fehlgeschlagen",
            message=(
                f"Der Vorgang „{job.job_type.value}“ ist nach {job.attempts} Versuchen "
                f"endgültig fehlgeschlagen ({code})."
            ),
            required_permission=Permission.automation_read,
            entity_type="processing_job",
            entity_id=job.id,
            action_path="/automation",
            dedupe_key=f"job_dead:{job.id}",
        )


# --------------------------------------------------------------------------- #
# The loop
# --------------------------------------------------------------------------- #
class AutomationWorker:
    """Owns the polling loop and its lifecycle."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.identity = worker_identity()
        self._task: asyncio.Task[None] | None = None
        self._stopping = asyncio.Event()
        self.started_at: datetime | None = None
        self.last_tick_at: datetime | None = None
        self.ticks = 0
        self.jobs_run = 0
        self.last_error: str | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self.running:
            return
        self._stopping.clear()
        self.started_at = datetime.now(UTC)
        # Reclaim what a previous process died holding, so a restart does not
        # wait out every lease before doing anything.
        async with session_scope() as session:
            released = 0
            for tenant_id in await active_tenant_ids(session):
                released += await queue.release_stale_leases(session, tenant_id)
        if released:
            logger.info("released stale job leases", extra={"count": released})
        self._task = asyncio.create_task(self._run(), name="mailflow-automation-worker")
        logger.info("automation worker started", extra={"worker": self.identity})

    async def stop(self) -> None:
        """Ask the loop to finish the current step and end.

        The current job is allowed to complete rather than cancelled mid-write:
        a cancelled archive would be exactly the half-finished state the whole
        design avoids.
        """
        self._stopping.set()
        if self._task is not None:
            with contextlib.suppress(asyncio.CancelledError, TimeoutError):
                await asyncio.wait_for(self._task, timeout=30)
            self._task = None
        logger.info("automation worker stopped", extra={"worker": self.identity})

    async def _run(self) -> None:
        while not self._stopping.is_set():
            try:
                await self.tick()
            except Exception as error:  # the loop must survive any single tick
                self.last_error = type(error).__name__
                logger.error("automation worker tick failed", exc_info=error)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    self._stopping.wait(), timeout=self.settings.automation_worker_poll_seconds
                )

    async def tick(self) -> int:
        """One pass: schedule what is due, then run what is claimable."""
        self.ticks += 1
        self.last_tick_at = datetime.now(UTC)

        async with session_scope() as session:
            tenant_ids = await active_tenant_ids(session)

        claimed: list[tuple[uuid.UUID, uuid.UUID]] = []
        for tenant_id in tenant_ids:
            # One transaction per tenant: a tenant whose scheduling fails is
            # skipped and the others still get their turn.
            try:
                async with session_scope() as session:
                    await schedule_due_syncs(session, self.settings, tenant_id)
                async with session_scope() as session:
                    for job in await queue.claim(
                        session,
                        owner=self.identity,
                        settings=self.settings,
                        limit=self.settings.automation_job_batch_size,
                        tenant_id=tenant_id,
                    ):
                        claimed.append((job.id, tenant_id))
            except Exception as error:  # one tenant must not stop the others
                self.last_error = type(error).__name__
                logger.error(
                    "tenant tick failed",
                    extra={"tenant_id": str(tenant_id)},
                    exc_info=error,
                )

        # Outside the claiming transaction: each job gets its own session, so a
        # slow Graph call never holds the claim transaction open.
        for job_id, tenant_id in claimed:
            if self._stopping.is_set():
                # Leave the rest leased; the lease expires and another tick or
                # another process picks them up.
                break
            await run_job(job_id, self.settings, tenant_id)
            self.jobs_run += 1
        return len(claimed)

    def status(self) -> dict[str, object]:
        return {
            "running": self.running,
            "worker": self.identity,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "last_tick_at": self.last_tick_at.isoformat() if self.last_tick_at else None,
            "ticks": self.ticks,
            "jobs_run": self.jobs_run,
            "poll_seconds": self.settings.automation_worker_poll_seconds,
            "last_error": self.last_error,
        }
