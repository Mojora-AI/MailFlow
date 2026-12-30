"""The job queue.

PostgreSQL is the queue. That is a deliberate choice over adding a broker: the
volume is small, the database is already there with row level security on it,
and a job that lives in the same transaction as the data it describes cannot
drift out of sync with it.

Claiming uses ``SELECT … FOR UPDATE SKIP LOCKED``, which is the standard way to
let several workers share a queue without any of them waiting on the others. A
lease with an expiry sits on top, so a worker that dies mid-job releases its work
by simply not renewing.

On tenant isolation: the queue is a tenant-scoped table with a row level
security policy like every other, and this module does **not** work around that.
Claiming is always done inside a bound tenant context and always filters on the
tenant explicitly, so the policy and the query agree.

The scheduler therefore iterates tenants rather than scanning the queue
globally. That costs one small query per tenant per tick and buys the property
that no code path in this product can read another tenant's rows - not even the
worker. The only thing read across tenants anywhere is the `tenants` table
itself, which is not tenant-scoped and holds no customer data.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.core.config import Settings
from mailflow.core.correlation import current_correlation_id
from mailflow.core.logging import get_logger
from mailflow.db.tenant_context import bind_tenant
from mailflow.modules.automation.models import JobStatus, JobType, ProcessingJob

logger = get_logger(__name__)


def job_key(job_type: JobType, target_id: uuid.UUID | str | None) -> str:
    """The identity of a unit of work.

    Enqueuing the same work twice - once by the scheduler, once by an import -
    must produce one row, not two.
    """
    return f"{job_type.value}:{target_id or 'tenant'}"


def backoff_delay(settings: Settings, attempts: int) -> timedelta:
    """Exponential, capped. Never unbounded, never zero."""
    seconds = settings.automation_job_backoff_base_seconds * (2 ** max(0, attempts - 1))
    return timedelta(seconds=min(seconds, settings.automation_job_backoff_max_seconds))


async def enqueue(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    job_type: JobType,
    target_type: str,
    target_id: uuid.UUID | None = None,
    payload: dict | None = None,
    run_at: datetime | None = None,
    requested_by_user_id: uuid.UUID | None = None,
    max_attempts: int | None = None,
) -> ProcessingJob | None:
    """Add a job, or leave an equivalent pending one alone.

    Returns ``None`` when the work was already queued. The upsert is done in the
    database rather than by a read-then-write so that two workers enqueuing at
    the same instant cannot both win.
    """
    key = job_key(job_type, target_id)
    now = datetime.now(UTC)
    values = {
        "id": uuid.uuid4(),
        "tenant_id": tenant_id,
        "job_type": job_type.value,
        "status": JobStatus.pending.value,
        "target_type": target_type,
        "target_id": target_id,
        "idempotency_key": key,
        "payload": payload or {},
        "attempts": 0,
        "max_attempts": max_attempts or 5,
        "next_attempt_at": run_at or now,
        "correlation_id": current_correlation_id(),
        "requested_by_user_id": requested_by_user_id,
        "created_at": now,
        "updated_at": now,
    }

    statement = (
        pg_insert(ProcessingJob)
        .values(**values)
        # A finished job is not a reason to refuse new work: the same attachment
        # can legitimately be reprocessed later. The conflict target therefore
        # updates a *terminal* row back into a pending one and leaves an
        # in-flight row untouched.
        .on_conflict_do_update(
            index_elements=[ProcessingJob.tenant_id, ProcessingJob.idempotency_key],
            set_={
                "status": JobStatus.pending.value,
                "attempts": 0,
                "next_attempt_at": run_at or now,
                "error_code": None,
                "error_message": None,
                "lease_owner": None,
                "leased_until": None,
                "updated_at": now,
            },
            where=ProcessingJob.status.in_(
                [JobStatus.succeeded.value, JobStatus.dead.value, JobStatus.cancelled.value]
            ),
        )
        .returning(ProcessingJob.id)
    )
    result = await session.execute(statement)
    inserted = result.scalar_one_or_none()
    if inserted is None:
        return None
    await session.flush()
    return await session.get(ProcessingJob, inserted)


async def claim(
    session: AsyncSession,
    *,
    owner: str,
    settings: Settings,
    limit: int,
    tenant_id: uuid.UUID,
) -> list[ProcessingJob]:
    """Lease up to ``limit`` due jobs **of one tenant**.

    ``SKIP LOCKED`` is what makes several workers safe: a row another worker is
    already claiming is passed over rather than waited for, so no worker blocks
    on another's transaction.

    The tenant is bound first and named in the predicate as well. Either alone
    would do; both together mean the query cannot silently start returning
    foreign rows if one of them is ever removed.
    """
    await bind_tenant(session, tenant_id)
    now = datetime.now(UTC)
    lease_until = now + timedelta(seconds=settings.automation_job_lease_seconds)

    # Raw SQL because SQLAlchemy's ORM update does not express
    # `FOR UPDATE SKIP LOCKED` inside a CTE. Every value is a bound parameter.
    statement = text(
        """
        WITH due AS (
            SELECT id
            FROM processing_jobs
            WHERE tenant_id = :tenant_id
              AND (
                    (status = 'pending' AND next_attempt_at <= :now)
                 OR (status = 'failed'  AND next_attempt_at <= :now)
                 OR (status = 'leased'  AND leased_until < :now)
            )
            ORDER BY next_attempt_at
            LIMIT :limit
            FOR UPDATE SKIP LOCKED
        )
        UPDATE processing_jobs AS j
           SET status = 'leased',
               lease_owner = :owner,
               leased_until = :lease_until,
               started_at = COALESCE(j.started_at, :now),
               attempts = j.attempts + 1,
               updated_at = :now
          FROM due
         WHERE j.id = due.id
        RETURNING j.id
        """
    )
    result = await session.execute(
        statement,
        {
            "now": now,
            "limit": limit,
            "owner": owner,
            "lease_until": lease_until,
            "tenant_id": tenant_id,
        },
    )
    ids = [row[0] for row in result.all()]
    if not ids:
        return []

    rows = await session.execute(
        select(ProcessingJob).where(
            ProcessingJob.tenant_id == tenant_id, ProcessingJob.id.in_(ids)
        )
    )
    return list(rows.scalars().all())


async def succeed(
    session: AsyncSession, job: ProcessingJob, *, result: dict | None = None
) -> None:
    now = datetime.now(UTC)
    job.status = JobStatus.succeeded
    job.finished_at = now
    job.duration_ms = _duration_ms(job, now)
    job.result = result or {}
    job.error_code = None
    job.error_message = None
    job.lease_owner = None
    job.leased_until = None
    await session.flush()


async def fail(
    session: AsyncSession,
    job: ProcessingJob,
    *,
    settings: Settings,
    code: str,
    message: str,
    permanent: bool = False,
) -> None:
    """Record a failure and decide whether it is worth another attempt.

    A permanent failure - a file type we will never support, a target that no
    longer exists - is dead-lettered immediately. Retrying it would only produce
    the same answer more slowly.
    """
    now = datetime.now(UTC)
    job.error_code = code[:64]
    job.error_message = message[:500]
    job.lease_owner = None
    job.leased_until = None
    job.duration_ms = _duration_ms(job, now)

    if permanent or job.attempts >= job.max_attempts:
        job.status = JobStatus.dead
        job.finished_at = now
    else:
        job.status = JobStatus.failed
        job.next_attempt_at = now + backoff_delay(settings, job.attempts)
    await session.flush()


def _duration_ms(job: ProcessingJob, now: datetime) -> int | None:
    if job.started_at is None:
        return None
    return int((now - job.started_at).total_seconds() * 1000)


async def release_stale_leases(session: AsyncSession, tenant_id: uuid.UUID) -> int:
    """Hand back one tenant's leases whose holder never came home.

    Called at worker start-up: a process killed mid-job leaves rows that would
    otherwise wait for the lease to expire on its own.
    """
    await bind_tenant(session, tenant_id)
    now = datetime.now(UTC)
    result = await session.execute(
        text(
            """
            UPDATE processing_jobs
               SET status = 'pending', lease_owner = NULL, leased_until = NULL,
                   updated_at = :now
             WHERE tenant_id = :tenant_id
               AND status = 'leased' AND leased_until < :now
            """
        ),
        {"now": now, "tenant_id": tenant_id},
    )
    return int(getattr(result, "rowcount", 0) or 0)
