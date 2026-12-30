"""Notification endpoints.

No dedicated permission guards these: a notification is addressed to one user,
and that user may always read their own. Entitlement was decided when the
notification was addressed - see :class:`NotificationWriter`. The dependency is
still :data:`TenantCtx`, so an authenticated request without an active tenant is
rejected like everywhere else.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Query

from mailflow.api.deps import PageDep, SessionDep, TenantCtx
from mailflow.core.pagination import Page
from mailflow.modules.notifications.schemas import (
    MarkAllReadResponse,
    NotificationResponse,
    UnreadCountResponse,
)
from mailflow.modules.notifications.service import NotificationReader

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("", response_model=Page[NotificationResponse])
async def list_notifications(
    session: SessionDep,
    params: PageDep,
    context: TenantCtx,
    unread: Annotated[bool, Query()] = False,
) -> Page[NotificationResponse]:
    items, total = await NotificationReader(session, context).list_notifications(
        params, unread_only=unread
    )
    return Page.build(
        [NotificationResponse.model_validate(item) for item in items], total, params
    )


@router.get("/unread-count", response_model=UnreadCountResponse)
async def unread_count(session: SessionDep, context: TenantCtx) -> UnreadCountResponse:
    return UnreadCountResponse(unread=await NotificationReader(session, context).unread_count())


@router.post("/read-all", response_model=MarkAllReadResponse)
async def mark_all_read(session: SessionDep, context: TenantCtx) -> MarkAllReadResponse:
    updated = await NotificationReader(session, context).mark_all_read()
    return MarkAllReadResponse(updated=updated)


@router.post("/{notification_id}/read", response_model=NotificationResponse)
async def mark_read(
    notification_id: uuid.UUID, session: SessionDep, context: TenantCtx
) -> NotificationResponse:
    notification = await NotificationReader(session, context).mark_read(notification_id)
    return NotificationResponse.model_validate(notification)
