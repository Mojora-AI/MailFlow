"""Microsoft 365 endpoints."""

from __future__ import annotations

from typing import Annotated
from urllib.parse import urlencode, parse_qs, urlparse

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.api.deps import SessionDep, SettingsDep, require
from mailflow.core.config import Settings
from mailflow.core.errors import AppError, ConflictError, IntegrationNotConfiguredError
from mailflow.core.logging import get_logger
from mailflow.core.pagination import PageParams
from mailflow.core.permissions import Permission, Role
from mailflow.db.tenant_context import TenantContext, bind_tenant
from mailflow.modules.integrations.microsoft.oauth import OAuthStateError, OAuthStateStore
from mailflow.modules.integrations.microsoft.provider import build_adapters
from mailflow.modules.integrations.microsoft.schemas import (
    MicrosoftMailboxCandidate,
    MicrosoftStatusResponse,
    StartConnectionRequest,
    StartConnectionResponse,
)
from mailflow.modules.integrations.microsoft.service import MicrosoftIntegrationService
from mailflow.modules.mail.models import Mailbox
from mailflow.modules.mail.service import MailboxRepository

router = APIRouter(prefix="/integrations/microsoft", tags=["integrations"])
logger = get_logger(__name__)


def _service(
    session: AsyncSession, settings: Settings, context: TenantContext
) -> MicrosoftIntegrationService:
    return MicrosoftIntegrationService(session, context, settings)


@router.get("/status", response_model=MicrosoftStatusResponse)
async def get_microsoft_status(
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.integration_read))],
) -> MicrosoftStatusResponse:
    """Current Microsoft 365 state of the active tenant.

    Always reports the truth: whether an app registration exists at all, the
    connection state, who authorised it, which permissions were granted, and what
    the caller can do next.
    """
    return await _service(session, settings, context).get_status()


@router.post("/connect", response_model=StartConnectionResponse)
async def start_connection(
    payload: StartConnectionRequest,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.integration_manage))],
) -> StartConnectionResponse:
    """Start the consent round trip.

    Only ``tenant_admin`` reaches this (``integration:manage``). The state is bound
    to this tenant and this user server-side before the URL is handed out.
    """
    service = _service(session, settings, context)
    url, connection_id = await service.start_connection(login_hint=payload.login_hint)
    if settings.env == "development" and settings.microsoft_mode == "mock":
        adapters = build_adapters(settings)
        if adapters is None:
            raise IntegrationNotConfiguredError()
        params = parse_qs(urlparse(url).query)
        code = adapters.auth.issue_code(nonce=params["nonce"][0])
        url = f"{settings.microsoft_redirect_uri}?{urlencode({'state': params['state'][0], 'code': code})}"

    return StartConnectionResponse(
        authorization_url=url,
        connection_id=connection_id,
        requested_scopes=list(settings.microsoft_scopes),
        expires_in_seconds=settings.microsoft_oauth_state_ttl_seconds,
    )


@router.get("/callback", include_in_schema=True)
async def oauth_callback(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    state: Annotated[str, Query(max_length=512)] = "",
    code: Annotated[str | None, Query(max_length=4096)] = None,
    error: Annotated[str | None, Query(max_length=200)] = None,
    error_description: Annotated[str | None, Query(max_length=1000)] = None,
) -> Response:
    """Microsoft redirects the browser here after consent.

    This endpoint is unauthenticated by necessity - the browser arrives from
    Microsoft, not from the SPA. Its security rests entirely on the state row:

    * the tenant and the user are read back from that row, never from the query
      string, so the callback cannot be pointed at another tenant;
    * the row is single use and short lived, so a captured URL cannot be replayed;
    * the redirect target afterwards comes from configuration, so this cannot be
      abused as an open redirect.
    """
    adapters = build_adapters(settings)
    if adapters is None:
        return _redirect(settings, status_value="not_configured")

    states = OAuthStateStore(session, settings)
    try:
        record = await states.peek(state)
    except OAuthStateError as exc:
        logger.warning("oauth callback with an unusable state", extra={"error_code": exc.code})
        return _redirect(settings, status_value="error", code=exc.code)

    # The state row is the authorisation for this call: it was created by a user
    # holding `integration:manage` in exactly this tenant. A context is built from
    # it so that row level security applies to everything that follows.
    context = TenantContext(
        tenant_id=record.tenant_id,
        tenant_slug="",
        tenant_name="",
        user_id=record.user_id,
        role=Role.tenant_admin,
        is_platform_admin=False,
        membership_id=None,
    )
    await bind_tenant(session, record.tenant_id)

    service = MicrosoftIntegrationService(session, context, settings, adapters)
    try:
        await service.complete_callback(
            state=state, code=code, error=error, error_description=error_description
        )
    except AppError as app_error:
        logger.info("oauth callback failed", extra={"error_code": app_error.code})
        return _redirect(settings, status_value="error", code=app_error.code)

    return _redirect(settings, status_value="connected")


def _redirect(
    settings: Settings, *, status_value: str, code: str | None = None
) -> RedirectResponse:
    params = {"microsoft": status_value}
    if code:
        params["code"] = code
    target = f"{settings.microsoft_post_connect_redirect}?{urlencode(params)}"
    return RedirectResponse(url=target, status_code=status.HTTP_303_SEE_OTHER)


@router.post("/validate", response_model=MicrosoftStatusResponse)
async def validate_connection(
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.integration_manage))],
) -> MicrosoftStatusResponse:
    """Confirm the stored credential still works, refreshing it if needed."""
    service = _service(session, settings, context)
    if not service.configured:
        raise IntegrationNotConfiguredError()
    await service.validate_connection()
    return await service.get_status()


@router.post("/disconnect", response_model=MicrosoftStatusResponse)
async def disconnect(
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.integration_manage))],
) -> MicrosoftStatusResponse:
    """Revoke the connection and destroy the stored credential."""
    service = _service(session, settings, context)
    await service.revoke_connection()
    return await service.get_status()


@router.get("/mailboxes", response_model=list[MicrosoftMailboxCandidate])
async def list_available_mailboxes(
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.mailbox_manage))],
) -> list[MicrosoftMailboxCandidate]:
    """Mailboxes the connection can actually reach.

    With delegated permissions this is the consenting user's own mailbox.
    Enumerating others would need a directory permission we deliberately do not
    request.
    """
    service = _service(session, settings, context)
    if not service.configured:
        raise IntegrationNotConfiguredError()
    candidates = await service.list_available_mailboxes()

    repo = MailboxRepository(session, context)
    existing_page, _ = await repo.list_page(_all_pages(), order_by=Mailbox.address)
    known = {mailbox.address.lower() for mailbox in existing_page}

    return [
        MicrosoftMailboxCandidate(
            microsoft_mailbox_id=candidate.microsoft_mailbox_id,
            address=candidate.address,
            display_name=candidate.display_name,
            mailbox_type=candidate.mailbox_type,
            already_configured=candidate.address.lower() in known,
        )
        for candidate in candidates
    ]


def _all_pages() -> PageParams:
    return PageParams(page=1, page_size=200)


@router.post("/connection/reset", response_model=MicrosoftStatusResponse)
async def reset_pending_connection(
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.integration_manage))],
) -> MicrosoftStatusResponse:
    """Abandon a consent round trip that was started but never finished.

    Without this a browser that was closed on the Microsoft page would leave the
    connection stuck in ``pending_consent`` with no way back through the UI.
    """
    service = _service(session, settings, context)
    connection = await service.get_connection()
    if connection is None:
        raise ConflictError("There is no connection to reset.")
    await service.states.purge_expired()
    if connection.encrypted_credential_reference is None:
        from mailflow.modules.integrations.microsoft.models import ConnectionStatus

        connection.status = ConnectionStatus.not_connected
        connection.error_code = None
        await session.flush()
    return await service.get_status()
