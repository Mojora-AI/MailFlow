"""Mailbox, message, attachment and synchronisation endpoints.

Read-only towards Microsoft 365. There is deliberately no endpoint that would
send, reply, move, delete or mark a message - not even as an unused route.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from mailflow.api.deps import PageDep, SessionDep, SettingsDep, require
from mailflow.core.errors import ConflictError, IntegrationNotConfiguredError
from mailflow.core.pagination import Page
from mailflow.core.permissions import Permission
from mailflow.db.tenant_context import TenantContext
from mailflow.modules.integrations.microsoft.service import MicrosoftIntegrationService
from mailflow.modules.mail.attachments import content_disposition
from mailflow.modules.mail.models import (
    AttachmentStorageStatus,
    ImportedMessage,
    MessageAttachment,
    SyncTrigger,
)
from mailflow.modules.mail.schemas import (
    AttachmentResponse,
    MailboxCreate,
    MailboxResponse,
    MailboxSyncStatus,
    MailboxUpdate,
    MessageDetail,
    MessageListItem,
    StartSyncRequest,
    SyncRunResponse,
)
from mailflow.modules.mail.service import (
    AttachmentDownloadService,
    MailboxService,
    MessageService,
    SyncRunService,
)
from mailflow.modules.mail.sync import MailSyncService, SyncError

router = APIRouter(tags=["mail"])


def _attachment_response(attachment: MessageAttachment) -> AttachmentResponse:
    return AttachmentResponse(
        id=attachment.id,
        message_id=attachment.message_id,
        name=attachment.name,
        safe_name=attachment.safe_name,
        content_type=attachment.content_type,
        size=attachment.size,
        is_inline=attachment.is_inline,
        content_id=attachment.content_id,
        attachment_type=attachment.attachment_type,
        storage_status=attachment.storage_status,
        checksum_sha256=attachment.checksum_sha256,
        downloaded_at=attachment.downloaded_at,
        storage_error_code=attachment.storage_error_code,
        downloadable=attachment.storage_status is AttachmentStorageStatus.quarantined,
    )


def _message_detail(
    message: ImportedMessage, attachments: list[MessageAttachment]
) -> MessageDetail:
    return MessageDetail(
        id=message.id,
        tenant_id=message.tenant_id,
        mailbox_id=message.mailbox_id,
        microsoft_message_id=message.microsoft_message_id,
        internet_message_id=message.internet_message_id,
        conversation_id=message.conversation_id,
        subject=message.subject,
        sender_name=message.sender_name,
        sender_address=message.sender_address,
        to_recipients=list(message.to_recipients),
        cc_recipients=list(message.cc_recipients),
        received_at=message.received_at,
        sent_at=message.sent_at,
        importance=message.importance,
        is_read=message.is_read,
        has_attachments=message.has_attachments,
        web_link=message.web_link,
        body_html=message.body,
        body_text=message.body_text,
        body_preview=message.body_preview,
        body_content_type=message.body_content_type,
        body_sanitized=message.body_sanitized,
        body_truncated=message.body_truncated,
        blocked_remote_content=message.blocked_remote_content,
        import_status=message.import_status,
        imported_at=message.imported_at,
        removed_at_source_at=message.removed_at_source_at,
        attachments=[_attachment_response(a) for a in attachments],
    )


# --------------------------------------------------------------------------- #
# Mailboxes
# --------------------------------------------------------------------------- #
@router.get("/mailboxes", response_model=Page[MailboxResponse])
async def list_mailboxes(
    session: SessionDep,
    params: PageDep,
    context: Annotated[TenantContext, Depends(require(Permission.mailbox_read))],
) -> Page[MailboxResponse]:
    items, total = await MailboxService(session, context).list_mailboxes(params)
    return Page.build([MailboxResponse.model_validate(m) for m in items], total, params)


@router.post("/mailboxes", response_model=MailboxResponse, status_code=status.HTTP_201_CREATED)
async def create_mailbox(
    payload: MailboxCreate,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.mailbox_manage))],
) -> MailboxResponse:
    """Register a mailbox for import.

    The mailbox is attached to the tenant's Microsoft connection, and it stays
    inert until ``processing_enabled`` is turned on.
    """
    integration = MicrosoftIntegrationService(session, context, settings)
    connection = await integration.get_connection()
    if connection is None or not connection.is_usable:
        raise ConflictError(
            "Connect Microsoft 365 before registering a mailbox.",
            code="connection_required",
        )
    mailbox = await MailboxService(session, context).create_mailbox(
        payload, connection_id=connection.id
    )
    return MailboxResponse.model_validate(mailbox)


@router.get("/mailboxes/{mailbox_id}", response_model=MailboxResponse)
async def get_mailbox(
    mailbox_id: uuid.UUID,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.mailbox_read))],
) -> MailboxResponse:
    mailbox = await MailboxService(session, context).get_mailbox(mailbox_id)
    return MailboxResponse.model_validate(mailbox)


@router.patch("/mailboxes/{mailbox_id}", response_model=MailboxResponse)
async def update_mailbox(
    mailbox_id: uuid.UUID,
    payload: MailboxUpdate,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.mailbox_manage))],
) -> MailboxResponse:
    mailbox = await MailboxService(session, context).update_mailbox(mailbox_id, payload)
    return MailboxResponse.model_validate(mailbox)


# --------------------------------------------------------------------------- #
# Synchronisation
# --------------------------------------------------------------------------- #
@router.post("/mailboxes/{mailbox_id}/sync", response_model=SyncRunResponse)
async def start_sync(
    mailbox_id: uuid.UUID,
    payload: StartSyncRequest,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.sync_trigger))],
) -> SyncRunResponse:
    """Run an import for one mailbox.

    Synchronous by design in this phase: there is no background scheduler, so an
    import only ever happens because a person asked for it and waited for the
    result. That is the controllable activation the sprint requires.
    """
    mailbox = await MailboxService(session, context).get_mailbox(mailbox_id)
    integration = MicrosoftIntegrationService(session, context, settings)
    if not integration.configured:
        raise IntegrationNotConfiguredError()

    connection = await integration.require_connection()
    if not connection.is_usable:
        raise ConflictError(
            "The Microsoft 365 connection is not usable. Reconnect it before importing.",
            code="connection_unusable",
        )

    runs = SyncRunService(session, context)
    if await runs.has_running(mailbox_id):
        raise ConflictError(
            "A synchronisation is already running for this mailbox.",
            code="sync_already_running",
        )

    async def access_token() -> str:
        return await integration.access_token(connection)

    service = MailSyncService(
        session,
        context,
        settings,
        message_provider=integration.adapters.messages,
        access_token_provider=access_token,
    )
    # A scheduler does not exist yet, so a request that claims to be scheduled is
    # recorded for what it actually is: a manual trigger.
    trigger = payload.trigger_type
    if trigger is SyncTrigger.scheduled:
        trigger = SyncTrigger.manual
    try:
        run = await service.run(mailbox, trigger=trigger)
    except SyncError as error:
        raise ConflictError(error.safe_message, code=error.code) from error
    return SyncRunResponse.model_validate(run)


@router.get("/mailboxes/{mailbox_id}/sync-status", response_model=MailboxSyncStatus)
async def get_sync_status(
    mailbox_id: uuid.UUID,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.sync_read))],
) -> MailboxSyncStatus:
    mailbox = await MailboxService(session, context).get_mailbox(mailbox_id)
    runs = SyncRunService(session, context)
    latest = await runs.latest_for_mailbox(mailbox_id)
    return MailboxSyncStatus(
        mailbox_id=mailbox.id,
        address=mailbox.address,
        processing_enabled=mailbox.processing_enabled,
        status=mailbox.status,
        initial_sync_completed=mailbox.initial_sync_completed_at is not None,
        last_successful_sync_at=mailbox.last_successful_sync_at,
        last_error_code=mailbox.last_error_code,
        running=await runs.has_running(mailbox_id),
        latest_run=SyncRunResponse.model_validate(latest) if latest else None,
    )


@router.get("/sync-runs", response_model=Page[SyncRunResponse])
async def list_sync_runs(
    session: SessionDep,
    params: PageDep,
    context: Annotated[TenantContext, Depends(require(Permission.sync_read))],
    mailbox_id: uuid.UUID | None = None,
) -> Page[SyncRunResponse]:
    items, total = await SyncRunService(session, context).list_runs(params, mailbox_id=mailbox_id)
    return Page.build([SyncRunResponse.model_validate(r) for r in items], total, params)


@router.get("/sync-runs/{run_id}", response_model=SyncRunResponse)
async def get_sync_run(
    run_id: uuid.UUID,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.sync_read))],
) -> SyncRunResponse:
    run = await SyncRunService(session, context).get_run(run_id)
    return SyncRunResponse.model_validate(run)


# --------------------------------------------------------------------------- #
# Messages
# --------------------------------------------------------------------------- #
@router.get("/messages", response_model=Page[MessageListItem])
async def list_messages(
    session: SessionDep,
    params: PageDep,
    context: Annotated[TenantContext, Depends(require(Permission.message_read))],
    mailbox_id: uuid.UUID | None = None,
    sender: Annotated[str | None, Query(max_length=320)] = None,
    since: datetime | None = None,
    until: datetime | None = None,
    search: Annotated[str | None, Query(max_length=200)] = None,
    has_attachments: bool | None = None,
) -> Page[MessageListItem]:
    service = MessageService(session, context)
    items, total = await service.list_messages(
        params,
        mailbox_id=mailbox_id,
        sender=sender,
        since=since,
        until=until,
        search=search,
        has_attachments=has_attachments,
    )
    counts = await service.attachment_counts([m.id for m in items])
    return Page.build(
        [
            MessageListItem(
                id=m.id,
                tenant_id=m.tenant_id,
                mailbox_id=m.mailbox_id,
                subject=m.subject,
                sender_name=m.sender_name,
                sender_address=m.sender_address,
                received_at=m.received_at,
                has_attachments=m.has_attachments,
                attachment_count=counts.get(m.id, 0),
                importance=m.importance,
                is_read=m.is_read,
                import_status=m.import_status,
                imported_at=m.imported_at,
            )
            for m in items
        ],
        total,
        params,
    )


@router.get("/messages/{message_id}", response_model=MessageDetail)
async def get_message(
    message_id: uuid.UUID,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.message_read))],
) -> MessageDetail:
    """One imported message.

    ``body_html`` is already sanitised - it was cleaned on the way in, so there is
    no raw payload anywhere in this response. ``blocked_remote_content`` tells the
    UI how many external references were removed, so it can say so honestly.
    """
    service = MessageService(session, context)
    message = await service.get_message(message_id)
    attachments = await service.list_attachments(message_id)
    return _message_detail(message, attachments)


@router.get("/messages/{message_id}/attachments", response_model=list[AttachmentResponse])
async def list_attachments(
    message_id: uuid.UUID,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.attachment_read))],
) -> list[AttachmentResponse]:
    attachments = await MessageService(session, context).list_attachments(message_id)
    return [_attachment_response(a) for a in attachments]


@router.get(
    "/messages/{message_id}/attachments/{attachment_id}/content",
    response_class=Response,
    responses={200: {"content": {"application/octet-stream": {}}}},
)
async def download_attachment(
    message_id: uuid.UUID,
    attachment_id: uuid.UUID,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.attachment_download))],
) -> Response:
    """Serve quarantined attachment bytes.

    Always as a download, never inline: a fixed ``application/octet-stream`` type,
    ``Content-Disposition: attachment``, ``nosniff`` and a restrictive CSP mean the
    browser cannot be talked into rendering or executing the file, whatever the
    sender claimed its type was.
    """
    downloads = AttachmentDownloadService(session, context, settings)
    attachment, payload = await downloads.download(message_id, attachment_id)
    return Response(
        content=payload,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": content_disposition(attachment.safe_name),
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cache-Control": "no-store",
        },
    )
