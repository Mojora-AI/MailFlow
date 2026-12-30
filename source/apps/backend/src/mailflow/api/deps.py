"""FastAPI dependencies.

The dependency chain is the security backbone:

``bearer token`` -> :func:`get_access_claims` -> :func:`get_current_principal`
-> :func:`get_tenant_context` -> :func:`require`

Each step fails closed.  In particular :func:`get_tenant_context` re-checks the
membership on *every* request (a revoked membership takes effect immediately,
not when the access token expires) and activates PostgreSQL row level security
for the request transaction.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.core import correlation
from mailflow.core.config import Settings, get_settings
from mailflow.core.errors import (
    AuthenticationError,
    AuthorizationError,
    TenantContextRequiredError,
)
from mailflow.core.pagination import PageParams, page_params
from mailflow.core.permissions import Permission, Role
from mailflow.core.security import TokenError, decode_access_token
from mailflow.db.session import get_db_session
from mailflow.db.tenant_context import TenantContext, bind_tenant, clear_tenant
from mailflow.modules.audit.service import AuditWriter
from mailflow.modules.auth.models import MembershipStatus, RefreshSession, User, UserStatus
from mailflow.modules.tenants.models import Tenant, TenantStatus

# auto_error=False so a missing header produces our own error envelope.
_bearer = HTTPBearer(auto_error=False, scheme_name="MailFlowAccessToken")


def get_app_settings(request: Request) -> Settings:
    """The settings this application instance was built with.

    Not the process-global cache: a test (or a second app in the same process)
    may run with a different configuration, and every dependency must see the one
    that belongs to *this* app.
    """
    settings: Settings | None = getattr(request.app.state, "settings", None)
    return settings or get_settings()


SettingsDep = Annotated[Settings, Depends(get_app_settings)]
SessionDep = Annotated[AsyncSession, Depends(get_db_session)]
PageDep = Annotated[PageParams, Depends(page_params)]


@dataclass(frozen=True, slots=True)
class Principal:
    """The authenticated user plus the session it authenticated with."""

    user: User
    session_id: uuid.UUID
    active_tenant_id: uuid.UUID | None

    @property
    def is_platform_admin(self) -> bool:
        return self.user.is_platform_admin


async def get_access_claims(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    settings: SettingsDep,
) -> dict[str, Any]:
    if credentials is None or not credentials.credentials:
        raise AuthenticationError()
    try:
        return decode_access_token(settings, credentials.credentials)
    except TokenError as exc:
        raise AuthenticationError() from exc


async def get_current_principal(
    claims: Annotated[dict[str, Any], Depends(get_access_claims)],
    session: SessionDep,
) -> Principal:
    try:
        user_id = uuid.UUID(str(claims["sub"]))
        session_id = uuid.UUID(str(claims["sid"]))
    except (KeyError, ValueError) as exc:
        raise AuthenticationError() from exc

    user = await session.get(User, user_id)
    if user is None or user.status is not UserStatus.active:
        raise AuthenticationError()

    # Server side revocation: a logged-out or rotated session must stop working
    # immediately rather than at access-token expiry.
    refresh_session = await session.get(RefreshSession, session_id)
    if refresh_session is None or refresh_session.revoked_at is not None:
        raise AuthenticationError()
    if refresh_session.user_id != user.id:
        raise AuthenticationError()

    correlation.bind(user_id=str(user.id))
    return Principal(
        user=user,
        session_id=session_id,
        active_tenant_id=refresh_session.active_tenant_id,
    )


CurrentPrincipal = Annotated[Principal, Depends(get_current_principal)]


async def get_tenant_context(
    principal: CurrentPrincipal,
    claims: Annotated[dict[str, Any], Depends(get_access_claims)],
    session: SessionDep,
) -> TenantContext:
    """Resolve and activate the tenant context.

    The tenant is taken from the server-side session record, cross-checked with
    the access-token claim.  It is never read from a body, query parameter or
    header - a request that tries to supply ``tenant_id`` simply has it ignored.
    """
    tenant_id = principal.active_tenant_id
    if tenant_id is None:
        raise TenantContextRequiredError()

    claim_tenant = claims.get("tid")
    if claim_tenant and str(claim_tenant) != str(tenant_id):
        # The session moved to a different tenant after this token was issued.
        raise TenantContextRequiredError(
            "The active tenant changed. Please refresh the access token.",
            code="tenant_context_stale",
        )

    tenant = await session.get(Tenant, tenant_id)
    if tenant is None or tenant.status is not TenantStatus.active:
        raise TenantContextRequiredError()

    membership = await _load_active_membership(session, principal.user.id, tenant_id)
    if membership is not None:
        role = membership.role
        membership_id = membership.id
        elevated = False
    elif principal.is_platform_admin:
        # Explicit, separate platform elevation - never implicit membership.
        role = Role.platform_admin
        membership_id = None
        elevated = True
    else:
        raise AuthorizationError()

    context = TenantContext(
        tenant_id=tenant.id,
        tenant_slug=tenant.slug,
        tenant_name=tenant.name,
        user_id=principal.user.id,
        role=role,
        is_platform_admin=principal.is_platform_admin,
        membership_id=membership_id,
        via_platform_elevation=elevated,
    )

    await bind_tenant(session, tenant.id)
    correlation.bind(tenant_id=str(tenant.id))
    return context


async def _load_active_membership(
    session: AsyncSession, user_id: uuid.UUID, tenant_id: uuid.UUID
) -> Any:
    from mailflow.modules.auth.models import TenantMembership

    result = await session.execute(
        select(TenantMembership).where(
            TenantMembership.user_id == user_id,
            TenantMembership.tenant_id == tenant_id,
            TenantMembership.status == MembershipStatus.active,
        )
    )
    return result.scalar_one_or_none()


TenantCtx = Annotated[TenantContext, Depends(get_tenant_context)]


def require(*permissions: Permission) -> Callable[..., Any]:
    """Dependency factory enforcing that the context holds *all* permissions."""

    async def _dependency(context: TenantCtx) -> TenantContext:
        missing = [p for p in permissions if not context.has(p)]
        if missing:
            raise AuthorizationError()
        return context

    return _dependency


def require_platform_admin() -> Callable[..., Any]:
    async def _dependency(principal: CurrentPrincipal) -> Principal:
        if not principal.is_platform_admin:
            raise AuthorizationError()
        return principal

    return _dependency


async def get_audit_writer(session: SessionDep) -> AuditWriter:
    return AuditWriter(session)


AuditDep = Annotated[AuditWriter, Depends(get_audit_writer)]


def client_ip(request: Request) -> str | None:
    """Best-effort client address.

    ``X-Forwarded-For`` is deliberately ignored: a client can set that header
    freely and would otherwise be able to rotate itself out of the login rate
    limit.  Behind a reverse proxy, configure the proxy to rewrite the peer
    address (uvicorn ``--proxy-headers`` with a trusted-hosts list) instead.
    """
    if request.client is None:
        return None
    return request.client.host


async def clear_tenant_binding(session: AsyncSession) -> None:
    await clear_tenant(session)
