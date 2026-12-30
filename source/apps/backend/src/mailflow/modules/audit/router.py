"""Audit endpoints - tenant scoped and permission gated."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from mailflow.api.deps import PageDep, SessionDep, require
from mailflow.core.pagination import Page
from mailflow.core.permissions import Permission
from mailflow.db.tenant_context import TenantContext
from mailflow.modules.audit.actions import ALL_ACTIONS
from mailflow.modules.audit.models import AuditOutcome
from mailflow.modules.audit.schemas import AuditEventResponse
from mailflow.modules.audit.service import AuditReader

router = APIRouter(prefix="/audit-events", tags=["audit"])


@router.get("", response_model=Page[AuditEventResponse])
async def list_audit_events(
    session: SessionDep,
    params: PageDep,
    context: Annotated[TenantContext, Depends(require(Permission.audit_read))],
    action: Annotated[str | None, Query(max_length=100)] = None,
    resource_type: Annotated[str | None, Query(max_length=64)] = None,
    outcome: AuditOutcome | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> Page[AuditEventResponse]:
    """Audit events of the active tenant.

    Platform-plane rows (sign-in before a tenant was selected, ``tenant_id IS
    NULL``) are not visible here by design - they belong to the platform
    operator, not to a customer.
    """
    items, total = await AuditReader(session, context).list_events(
        params,
        action=action,
        resource_type=resource_type,
        outcome=outcome,
        since=since,
        until=until,
    )
    return Page.build([AuditEventResponse.from_model(i) for i in items], total, params)


@router.get("/actions", response_model=list[str])
async def list_known_actions(
    _: Annotated[TenantContext, Depends(require(Permission.audit_read))],
) -> list[str]:
    """The vocabulary the filter can use, independent of what already happened."""
    return list(ALL_ACTIONS)


@router.get("/{event_id}", response_model=AuditEventResponse)
async def get_audit_event(
    event_id: uuid.UUID,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.audit_read))],
) -> AuditEventResponse:
    event = await AuditReader(session, context).get_event(event_id)
    return AuditEventResponse.from_model(event)
