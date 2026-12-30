"""The reviewer's side of the automation decision.

This is a thin layer over services that already exist - ``DocumentService``
owns the document, ``DecisionService`` owns the verdict - and adds the two
things a working queue needs and neither of them had: a guard against a stale
browser writing over someone else's edit, and an explicit re-check.

The guard is the interesting part. ``AutomationDecision.lock_version`` is
bumped by every evaluation and every correction, and a client sends back the
number it rendered. If the numbers differ, the page the person is looking at no
longer describes the document, and their write is refused rather than applied
on top of whatever changed. That is deliberately a different question from
``snapshot_fingerprint``, which asks whether the *inputs* moved: a colleague
correcting the customer changes the fingerprint too, but a worker re-running
the same analysis does not, and both must invalidate an open form.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.core.errors import ConflictError
from mailflow.modules.automation.models import AutomationDecision, DecisionState

#: Decisions nobody may write to any more.
TERMINAL_STATES = (DecisionState.archived,)


class StaleDecisionError(ConflictError):
    """The caller's view of the document is out of date.

    Carries the current version so a client can reload without a second round
    trip, and nothing else: the reason it is stale may be another tenant's
    business, and it is certainly not the caller's.
    """

    code = "decision_out_of_date"


async def guard(
    session: AsyncSession,
    decision: AutomationDecision | None,
    expected: int | None,
    *,
    action: str,
) -> None:
    """Refuse a write whose author was looking at an older version.

    The check runs against a row this transaction has *locked*, not against the
    copy the request happened to load a moment ago. That distinction is the
    whole guard: comparing two in-memory numbers lets two requests that arrive
    together both find their version current, both proceed, and the second one
    quietly overwrite the first - which is the exact failure the version exists
    to prevent. ``SELECT … FOR UPDATE`` makes the second writer wait, and when
    it wakes up it reads the version the first one left behind and is refused.

    The lock is held until the request's transaction ends, so everything the
    caller does afterwards is serialised against other writers on the same
    document.

    ``expected is None`` is accepted on purpose: not every caller has a decision
    to quote yet - a document can be corrected before it was ever evaluated -
    and demanding a version that does not exist would block the very first
    correction. What is *not* accepted is a number that disagrees.
    """
    if decision is None:
        return

    locked = (
        await session.execute(
            select(AutomationDecision.state, AutomationDecision.lock_version)
            .where(AutomationDecision.id == decision.id)
            .with_for_update()
        )
    ).one_or_none()
    if locked is None:
        # The decision disappeared between the read and the lock. Nothing to
        # guard, and the caller's own tenant-scoped lookups will answer for it.
        return
    state, current = locked

    if state in TERMINAL_STATES:
        raise ConflictError(
            "Das Dokument ist bereits archiviert und kann nicht mehr geändert werden.",
            code="document_archived",
            details=[{"location": "analysis_id", "message": "archived"}],
        )
    if expected is not None and expected != (current or 1):
        raise StaleDecisionError(
            "Das Dokument wurde inzwischen von jemand anderem geändert. "
            "Bitte laden Sie die Ansicht neu.",
            details=[
                {
                    "location": "expected_lock_version",
                    "message": f"current={current or 1}",
                },
                {"location": "action", "message": action},
            ],
        )
    # The in-memory copy may predate whatever the other writer committed, and
    # everything after this point reads it.
    await session.refresh(decision)


def is_stale(decision: AutomationDecision | None, fingerprint: str) -> bool:
    """Whether the recorded verdict still describes the document's inputs."""
    if decision is None:
        return True
    return decision.snapshot_fingerprint != fingerprint


def queue_summary(decision: AutomationDecision | None) -> dict[str, Any]:
    """The decision fields a list row may carry.

    Counts and ids, never the gate details: a queue row is read a hundred at a
    time and the reasons belong on the detail page.
    """
    if decision is None:
        return {
            "decision_state": None,
            "blocking_reason_count": 0,
            "applied_rule_id": None,
            "applied_rule_version": None,
            "lock_version": None,
        }
    return {
        "decision_state": decision.state,
        "blocking_reason_count": len(decision.blocking_reasons or []),
        "applied_rule_id": decision.applied_rule_id,
        "applied_rule_version": decision.applied_rule_version,
        "lock_version": decision.lock_version or 1,
    }


def bump(decision: AutomationDecision | None) -> int | None:
    """Invalidate every open form on this document.

    Called after a correction. Without it two reviewers could each load version
    3, and the second one's save would quietly overwrite the first.
    """
    if decision is None:
        return None
    decision.lock_version = (decision.lock_version or 0) + 1
    return decision.lock_version


def analysis_ids_of(rows: list[Any]) -> list[uuid.UUID]:
    """The analysis ids of a queue page, for the decision lookup."""
    return [row[0].id for row in rows]
