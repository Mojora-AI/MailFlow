"""Authentication endpoints.

Token delivery model (ADR-0003):

* the **access token** is a short lived JWT returned in the response body and
  held in memory by the SPA - never in ``localStorage``;
* the **refresh token** is an opaque secret delivered in an ``HttpOnly``,
  ``SameSite=Lax`` cookie so that JavaScript cannot read it, and it is stored
  server side as a SHA-256 digest so it can be revoked.
"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response, status

from mailflow.api.deps import CurrentPrincipal, SessionDep, SettingsDep, client_ip
from mailflow.core.config import Settings
from mailflow.core.errors import RateLimitedError, SessionExpiredError
from mailflow.core.permissions import Role, permissions_for
from mailflow.core.rate_limit import SlidingWindowRateLimiter
from mailflow.core.security import encode_access_token
from mailflow.modules.audit.actions import (
    AUTH_LOGIN_FAILED,
    AUTH_LOGIN_RATE_LIMITED,
    AUTH_LOGIN_SUCCEEDED,
    AUTH_LOGOUT,
    AUTH_TENANT_SWITCH_DENIED,
    AUTH_TENANT_SWITCHED,
    AUTH_TOKEN_REFRESHED,
)
from mailflow.modules.audit.models import ActorType, AuditOutcome
from mailflow.modules.audit.service import AuditWriter, truncate_ip
from mailflow.modules.auth.models import User
from mailflow.modules.auth.schemas import (
    ActiveTenantRequest,
    ActiveTenantSummary,
    CurrentUserResponse,
    LoginRequest,
    LoginResponse,
    LogoutResponse,
    TenantOptionResponse,
    TokenResponse,
)
from mailflow.modules.auth.service import AuthService, IssuedSession, TenantOption

router = APIRouter(prefix="/auth", tags=["auth"])

#: Process-local limiter; see mailflow.core.rate_limit for the scaling caveat.
_login_limiter: SlidingWindowRateLimiter | None = None


def get_login_limiter(settings: Settings) -> SlidingWindowRateLimiter:
    global _login_limiter
    if _login_limiter is None:
        _login_limiter = SlidingWindowRateLimiter(
            max_attempts=settings.login_rate_limit_attempts,
            window_seconds=settings.login_rate_limit_window_seconds,
        )
    return _login_limiter


def reset_login_limiter() -> None:
    """Test hook."""
    global _login_limiter
    _login_limiter = None


def _set_refresh_cookie(response: Response, settings: Settings, token: str) -> None:
    response.set_cookie(
        key=settings.refresh_cookie_name,
        value=token,
        max_age=settings.refresh_token_ttl_seconds,
        httponly=True,
        secure=settings.refresh_cookie_secure,
        samesite=settings.refresh_cookie_samesite,
        domain=settings.refresh_cookie_domain,
        path=f"{settings.api_prefix}/auth",
    )


def _clear_refresh_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        key=settings.refresh_cookie_name,
        domain=settings.refresh_cookie_domain,
        path=f"{settings.api_prefix}/auth",
    )


def _option_response(option: TenantOption) -> TenantOptionResponse:
    return TenantOptionResponse(
        tenant_id=option.tenant_id,
        slug=option.slug,
        name=option.name,
        role=option.role,
        status=option.status,
        via_platform_elevation=option.via_platform_elevation,
    )


def _issue_access_token(
    settings: Settings, user: User, issued: IssuedSession, role: Role | None
) -> TokenResponse:
    token, expires_in = encode_access_token(
        settings,
        user_id=user.id,
        session_id=issued.session.id,
        tenant_id=issued.session.active_tenant_id,
        role=role.value if role else None,
        is_platform_admin=user.is_platform_admin,
    )
    return TokenResponse(
        access_token=token,
        expires_in=expires_in,
        active_tenant_id=issued.session.active_tenant_id,
        requires_tenant_selection=issued.session.active_tenant_id is None,
    )


@router.post("/login", response_model=LoginResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    session: SessionDep,
    settings: SettingsDep,
) -> LoginResponse:
    """Sign in with email and password.

    All failure modes answer with the same 401 body so that the endpoint cannot
    be used to enumerate accounts.
    """
    service = AuthService(session, settings)
    audit = AuditWriter(session)
    ip = client_ip(request)
    ip_prefix = truncate_ip(ip)
    limiter = get_login_limiter(settings)

    # Rate limit per address *and* per account, so one attacker cannot lock out a
    # victim by hammering their address from many sources, and one source cannot
    # spray many accounts.
    normalized_email = payload.email.strip().lower()
    for scope, key in (("ip", ip or "unknown"), ("account", normalized_email)):
        decision = limiter.check(f"{scope}:{key}")
        if not decision.allowed:
            await audit.record(
                action=AUTH_LOGIN_RATE_LIMITED,
                actor_type=ActorType.system,
                outcome=AuditOutcome.denied,
                metadata={"scope": scope},
                source_ip=ip,
            )
            raise RateLimitedError(
                headers={"Retry-After": str(decision.retry_after_seconds)}
            )

    try:
        user = await service.authenticate(normalized_email, payload.password)
    except Exception:
        await audit.record(
            action=AUTH_LOGIN_FAILED,
            actor_type=ActorType.system,
            outcome=AuditOutcome.failure,
            resource_type="user",
            metadata={"reason": "invalid_credentials"},
            source_ip=ip,
        )
        raise

    limiter.reset(f"account:{normalized_email}")
    options = await service.list_tenant_options(user)
    # Auto-select when there is exactly one choice; otherwise the client must ask.
    active = options[0] if len(options) == 1 else None

    issued = await service.issue_session(
        user,
        active_tenant_id=active.tenant_id if active else None,
        source_ip_prefix=ip_prefix,
    )
    await audit.record(
        action=AUTH_LOGIN_SUCCEEDED,
        tenant_id=active.tenant_id if active else None,
        actor_user_id=user.id,
        resource_type="user",
        resource_id=user.id,
        metadata={"tenant_count": len(options), "auto_selected": active is not None},
        source_ip=ip,
    )

    token = _issue_access_token(settings, user, issued, active.role if active else None)
    _set_refresh_cookie(response, settings, issued.refresh_token)
    return LoginResponse(
        **token.model_dump(),
        tenants=[_option_response(option) for option in options],
    )


@router.post("/refresh", response_model=TokenResponse)
async def refresh(
    request: Request,
    response: Response,
    session: SessionDep,
    settings: SettingsDep,
) -> TokenResponse:
    """Rotate the refresh token and issue a fresh access token."""
    raw = request.cookies.get(settings.refresh_cookie_name)
    if not raw:
        raise SessionExpiredError()

    service = AuthService(session, settings)
    user, issued = await service.rotate_session(
        raw, source_ip_prefix=truncate_ip(client_ip(request))
    )

    role: Role | None = None
    if issued.session.active_tenant_id:
        option = await service.resolve_tenant_option(user, issued.session.active_tenant_id)
        role = option.role

    await AuditWriter(session).record(
        action=AUTH_TOKEN_REFRESHED,
        tenant_id=issued.session.active_tenant_id,
        actor_user_id=user.id,
        resource_type="refresh_session",
        resource_id=issued.session.id,
        source_ip=client_ip(request),
    )

    token = _issue_access_token(settings, user, issued, role)
    _set_refresh_cookie(response, settings, issued.refresh_token)
    return token


@router.post("/logout", response_model=LogoutResponse)
async def logout(
    request: Request,
    response: Response,
    session: SessionDep,
    settings: SettingsDep,
) -> LogoutResponse:
    """Revoke the presented refresh token family.

    Idempotent: an already revoked or absent cookie still returns 200 so that a
    client can always reach a clean signed-out state.
    """
    raw = request.cookies.get(settings.refresh_cookie_name)
    service = AuthService(session, settings)
    revoked = 0
    record = await service.revoke_token(raw, reason="logout") if raw else None
    if record is not None:
        revoked = 1
        await AuditWriter(session).record(
            action=AUTH_LOGOUT,
            tenant_id=record.active_tenant_id,
            actor_user_id=record.user_id,
            resource_type="refresh_session",
            resource_id=record.id,
            source_ip=client_ip(request),
        )
    _clear_refresh_cookie(response, settings)
    return LogoutResponse(revoked_sessions=revoked)


@router.get("/me", response_model=CurrentUserResponse)
async def me(
    principal: CurrentPrincipal,
    session: SessionDep,
    settings: SettingsDep,
) -> CurrentUserResponse:
    service = AuthService(session, settings)
    options = await service.list_tenant_options(principal.user)

    active_summary: ActiveTenantSummary | None = None
    if principal.active_tenant_id:
        for option in options:
            if option.tenant_id == principal.active_tenant_id:
                active_summary = ActiveTenantSummary(
                    tenant_id=option.tenant_id,
                    slug=option.slug,
                    name=option.name,
                    role=option.role,
                    via_platform_elevation=option.via_platform_elevation,
                    permissions=sorted(permissions_for(option.role)),
                )
                break

    return CurrentUserResponse(
        id=principal.user.id,
        email=principal.user.email,
        display_name=principal.user.display_name,
        is_platform_admin=principal.user.is_platform_admin,
        last_login_at=principal.user.last_login_at,
        active_tenant=active_summary,
        tenants=[_option_response(option) for option in options],
    )


@router.get("/tenants", response_model=list[TenantOptionResponse])
async def list_tenants(
    principal: CurrentPrincipal,
    session: SessionDep,
    settings: SettingsDep,
) -> list[TenantOptionResponse]:
    service = AuthService(session, settings)
    return [_option_response(o) for o in await service.list_tenant_options(principal.user)]


@router.put("/active-tenant", response_model=TokenResponse)
async def set_active_tenant(
    payload: ActiveTenantRequest,
    request: Request,
    principal: CurrentPrincipal,
    session: SessionDep,
    settings: SettingsDep,
) -> TokenResponse:
    """Switch the active tenant.

    Only works for a tenant the user actually belongs to (or, for a platform
    admin, through the explicit elevation path).  Anything else answers 404 -
    the response must not disclose that the tenant exists.
    """
    service = AuthService(session, settings)
    audit = AuditWriter(session)
    try:
        option = await service.resolve_tenant_option(principal.user, payload.tenant_id)
    except Exception:
        await audit.record(
            action=AUTH_TENANT_SWITCH_DENIED,
            actor_user_id=principal.user.id,
            resource_type="tenant",
            resource_id=payload.tenant_id,
            outcome=AuditOutcome.denied,
            source_ip=client_ip(request),
        )
        raise

    record = await service.set_active_tenant(principal.session_id, option.tenant_id)
    await audit.record(
        action=AUTH_TENANT_SWITCHED,
        tenant_id=option.tenant_id,
        actor_user_id=principal.user.id,
        resource_type="tenant",
        resource_id=option.tenant_id,
        metadata={
            "role": option.role.value,
            "platform_admin_elevation": option.via_platform_elevation,
        },
        source_ip=client_ip(request),
    )

    token, expires_in = encode_access_token(
        settings,
        user_id=principal.user.id,
        session_id=record.id,
        tenant_id=option.tenant_id,
        role=option.role.value,
        is_platform_admin=principal.user.is_platform_admin,
    )
    return TokenResponse(
        access_token=token,
        expires_in=expires_in,
        active_tenant_id=option.tenant_id,
        requires_tenant_selection=False,
    )


@router.delete("/sessions", response_model=LogoutResponse, status_code=status.HTTP_200_OK)
async def revoke_all_sessions(
    request: Request,
    response: Response,
    principal: CurrentPrincipal,
    session: SessionDep,
    settings: SettingsDep,
) -> LogoutResponse:
    """Revoke every refresh session of the current user ("sign out everywhere")."""
    service = AuthService(session, settings)
    revoked = await service.revoke_all_for_user(principal.user.id, reason="user_revoked_all")
    await AuditWriter(session).record(
        action=AUTH_LOGOUT,
        tenant_id=principal.active_tenant_id,
        actor_user_id=principal.user.id,
        resource_type="refresh_session",
        metadata={"scope": "all", "revoked": revoked},
        source_ip=client_ip(request),
    )
    _clear_refresh_cookie(response, settings)
    return LogoutResponse(revoked_sessions=revoked)
