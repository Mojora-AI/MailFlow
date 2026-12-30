"""Dashboard summary.

The rule this endpoint exists to enforce: a counter is either a real measurement
or it is reported as unavailable with a reason. A `0` that actually means "we
cannot know yet" is a small lie that undermines every other number on the page.

Now that the import exists, message and sync counters are real once a mailbox is
connected and enabled - and honestly unavailable before that.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.sql import ColumnExpressionArgument

from mailflow.api.deps import SessionDep, SettingsDep, require
from mailflow.core.permissions import Permission
from mailflow.db.tenant_context import TenantContext
from mailflow.modules.customers.models import Customer
from mailflow.modules.integrations.microsoft.service import MicrosoftIntegrationService
from mailflow.modules.mail.models import (
    ImportedMessage,
    Mailbox,
    MessageAttachment,
    SyncRun,
    SyncStatus,
)
from mailflow.modules.projects.models import Project

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


class Metric(BaseModel):
    key: str
    #: ``None`` means "not measurable yet", never "zero".
    value: int | None
    available: bool
    reason: str | None = None


class DashboardSummary(BaseModel):
    tenant_name: str
    microsoft_status: str
    microsoft_configured: bool
    integration_activated: bool
    connected_mailboxes: int
    last_successful_sync_at: datetime | None
    metrics: list[Metric]
    notice: str
    phase: Literal["foundation", "mail_import"] = "mail_import"


_NOT_CONNECTED = "Microsoft 365 is not connected yet."
_NO_MAILBOX = "No mailbox has been enabled for import yet."


@router.get("/summary", response_model=DashboardSummary)
async def get_summary(
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.tenant_read))],
) -> DashboardSummary:
    integration = MicrosoftIntegrationService(session, context, settings)
    status = await integration.get_status()
    connected = status.status.value == "connected"

    async def _count(
        model: type[Mailbox] | type[Customer] | type[Project] | type[ImportedMessage]
        | type[MessageAttachment] | type[SyncRun],
        *conditions: ColumnExpressionArgument[bool],
    ) -> int:
        statement = (
            select(func.count())
            .select_from(model)
            .where(model.tenant_id == context.tenant_id)
        )
        for condition in conditions:
            statement = statement.where(condition)
        result = await session.execute(statement)
        return int(result.scalar_one())

    mailbox_count = await _count(Mailbox)
    enabled_mailboxes = await _count(Mailbox, Mailbox.processing_enabled.is_(True))

    last_sync = (
        await session.execute(
            select(func.max(Mailbox.last_successful_sync_at)).where(
                Mailbox.tenant_id == context.tenant_id
            )
        )
    ).scalar_one_or_none()

    metrics: list[Metric] = [
        Metric(key="mailboxes", value=mailbox_count, available=True),
        Metric(key="mailboxes_enabled", value=enabled_mailboxes, available=True),
        Metric(key="customers", value=await _count(Customer), available=True),
        Metric(key="projects", value=await _count(Project), available=True),
    ]

    if not connected or enabled_mailboxes == 0:
        reason = _NOT_CONNECTED if not connected else _NO_MAILBOX
        metrics += [
            Metric(key="messages_imported_today", value=None, available=False, reason=reason),
            Metric(key="messages_total", value=None, available=False, reason=reason),
            Metric(key="attachments_total", value=None, available=False, reason=reason),
            Metric(key="sync_errors", value=None, available=False, reason=reason),
        ]
    else:
        since = datetime.now(UTC) - timedelta(days=1)
        metrics += [
            Metric(
                key="messages_imported_today",
                value=await _count(ImportedMessage, ImportedMessage.imported_at >= since),
                available=True,
            ),
            Metric(key="messages_total", value=await _count(ImportedMessage), available=True),
            Metric(key="attachments_total", value=await _count(MessageAttachment), available=True),
            Metric(
                key="sync_errors",
                value=await _count(SyncRun, SyncRun.status == SyncStatus.failed),
                available=True,
            ),
        ]

    # Review, classification and archiving do not exist yet in any form.
    not_implemented = "Document analysis is not part of this phase."
    metrics += [
        Metric(key="pending_reviews", value=None, available=False, reason=not_implemented),
        Metric(key="documents_detected", value=None, available=False, reason=not_implemented),
    ]

    notice = (
        "Mail is imported read-only. MailFlow never sends, replies, moves or deletes anything "
        "in Microsoft 365. Classification and archiving are not part of this phase."
    )

    return DashboardSummary(
        tenant_name=context.tenant_name,
        microsoft_status=status.status.value,
        microsoft_configured=status.configured,
        integration_activated=status.integration_activated,
        connected_mailboxes=enabled_mailboxes,
        last_successful_sync_at=last_sync,
        metrics=metrics,
        notice=notice,
    )
