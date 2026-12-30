"""Authentication and session management."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.core.config import Settings
from mailflow.core.errors import (
    AuthorizationError,
    InvalidCredentialsError,
    NotFoundError,
    SessionExpiredError,
)
from mailflow.core.logging import get_logger
from mailflow.core.permissions import Role
from mailflow.core.security import (
    generate_opaque_token,
    hash_opaque_token,
    hash_password,
    needs_rehash,
    utcnow,
    verify_password,
)
from mailflow.modules.audit.actions import AUTH_TOKEN_REUSE_DETECTED
from mailflow.modules.audit.models import ActorType, AuditOutcome
from mailflow.modules.audit.service import AuditWriter
from mailflow.modules.auth.models import (
    MembershipStatus,
    RefreshSession,
    TenantMembership,
    User,
    UserStatus,
)
from mailflow.modules.tenants.models import Tenant, TenantStatus

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class TenantOption:
    """One tenant the authenticated user may switch to."""

    tenant_id: uuid.UUID
    slug: str
    name: str
    role: Role
    status: TenantStatus
    via_platform_elevation: bool


@dataclass(frozen=True, slots=True)
class IssuedSession:
    session: RefreshSession
    refresh_token: str


class AuthService:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self.audit = AuditWriter(session)

    # ---- credentials -------------------------------------------------------
    async def authenticate(self, email: str, password: str) -> User:
        """Verify a local password.

        Every failure path raises the *same* error.  Unknown address, wrong
        password and disabled account are indistinguishable to the caller, and a
        dummy hash verification keeps the timing comparable.
        """
        normalized = email.strip().lower()
        result = await self.session.execute(select(User).where(User.email == normalized))
        user = result.scalar_one_or_none()

        if not verify_password(password, user.password_hash if user else None):
            raise InvalidCredentialsError()
        assert user is not None

        if user.status is not UserStatus.active:
            logger.info("login rejected for non-active user", extra={"user_id": str(user.id)})
            raise InvalidCredentialsError()

        if user.password_hash and needs_rehash(user.password_hash):
            user.password_hash = hash_password(password)

        user.last_login_at = utcnow()
        return user

    # ---- memberships -------------------------------------------------------
    async def list_tenant_options(self, user: User) -> list[TenantOption]:
        """Tenants the user may select.

        Ordinary users see their active memberships in active tenants.  A
        platform admin additionally sees every active tenant - that elevation is
        explicit, flagged in the result and audited when used.
        """
        statement = (
            select(TenantMembership, Tenant)
            .join(Tenant, Tenant.id == TenantMembership.tenant_id)
            .where(
                TenantMembership.user_id == user.id,
                TenantMembership.status == MembershipStatus.active,
                Tenant.status == TenantStatus.active,
            )
            .order_by(Tenant.name)
        )
        result = await self.session.execute(statement)
        options: dict[uuid.UUID, TenantOption] = {}
        for membership, tenant in result.all():
            options[tenant.id] = TenantOption(
                tenant_id=tenant.id,
                slug=tenant.slug,
                name=tenant.name,
                role=membership.role,
                status=tenant.status,
                via_platform_elevation=False,
            )

        if user.is_platform_admin:
            all_tenants = await self.session.execute(
                select(Tenant).where(Tenant.status == TenantStatus.active).order_by(Tenant.name)
            )
            for tenant in all_tenants.scalars().all():
                options.setdefault(
                    tenant.id,
                    TenantOption(
                        tenant_id=tenant.id,
                        slug=tenant.slug,
                        name=tenant.name,
                        role=Role.platform_admin,
                        status=tenant.status,
                        via_platform_elevation=True,
                    ),
                )

        return sorted(options.values(), key=lambda option: option.name)

    async def resolve_tenant_option(self, user: User, tenant_id: uuid.UUID) -> TenantOption:
        """Return the option for ``tenant_id`` or raise a plain 404.

        A tenant the user is not a member of is reported as "not found", never as
        "forbidden" - the response must not reveal that the tenant exists.
        """
        for option in await self.list_tenant_options(user):
            if option.tenant_id == tenant_id:
                return option
        raise NotFoundError()

    async def load_membership(
        self, user_id: uuid.UUID, tenant_id: uuid.UUID
    ) -> TenantMembership | None:
        result = await self.session.execute(
            select(TenantMembership).where(
                TenantMembership.user_id == user_id,
                TenantMembership.tenant_id == tenant_id,
            )
        )
        return result.scalar_one_or_none()

    # ---- refresh sessions --------------------------------------------------
    async def issue_session(
        self,
        user: User,
        *,
        active_tenant_id: uuid.UUID | None,
        family_id: uuid.UUID | None = None,
        source_ip_prefix: str | None = None,
        user_agent_family: str | None = None,
    ) -> IssuedSession:
        token = generate_opaque_token()
        record = RefreshSession(
            user_id=user.id,
            family_id=family_id or uuid.uuid4(),
            token_hash=hash_opaque_token(token),
            active_tenant_id=active_tenant_id,
            expires_at=utcnow() + timedelta(seconds=self.settings.refresh_token_ttl_seconds),
            source_ip_prefix=source_ip_prefix,
            user_agent_family=user_agent_family,
        )
        self.session.add(record)
        await self.session.flush()
        return IssuedSession(session=record, refresh_token=token)

    async def load_session_by_token(self, token: str) -> RefreshSession | None:
        result = await self.session.execute(
            select(RefreshSession).where(RefreshSession.token_hash == hash_opaque_token(token))
        )
        return result.scalar_one_or_none()

    async def rotate_session(
        self, token: str, *, source_ip_prefix: str | None = None
    ) -> tuple[User, IssuedSession]:
        """Exchange a refresh token for a new one.

        Presenting an already-rotated or revoked token is treated as compromise:
        the entire family is revoked and the event is audited.
        """
        record = await self.load_session_by_token(token)
        if record is None:
            raise SessionExpiredError()

        now = utcnow()
        if record.revoked_at is not None:
            # Replaying a rotated token means the token leaked.  The containment
            # must survive the rollback that the raised error triggers on the
            # request transaction, so it is committed in its own session.
            await self._contain_token_reuse(record.family_id, record.user_id, record.id)
            raise SessionExpiredError()

        if record.expires_at <= now:
            record.revoked_at = now
            record.revoked_reason = "expired"
            raise SessionExpiredError()

        user = await self.session.get(User, record.user_id)
        if user is None or user.status is not UserStatus.active:
            record.revoked_at = now
            record.revoked_reason = "user_inactive"
            raise SessionExpiredError()

        # If the previously selected tenant is no longer permitted, silently drop
        # the selection instead of carrying a stale privilege forward.
        active_tenant_id = record.active_tenant_id
        if active_tenant_id is not None:
            allowed = {option.tenant_id for option in await self.list_tenant_options(user)}
            if active_tenant_id not in allowed:
                active_tenant_id = None

        issued = await self.issue_session(
            user,
            active_tenant_id=active_tenant_id,
            family_id=record.family_id,
            source_ip_prefix=source_ip_prefix or record.source_ip_prefix,
            user_agent_family=record.user_agent_family,
        )
        record.revoked_at = now
        record.revoked_reason = "rotated"
        record.replaced_by_id = issued.session.id
        return user, issued

    async def _contain_token_reuse(
        self, family_id: uuid.UUID, user_id: uuid.UUID, session_id: uuid.UUID
    ) -> None:
        from mailflow.db.session import session_scope

        async with session_scope() as isolated:
            service = AuthService(isolated, self.settings)
            revoked = await service.revoke_family(
                family_id, reason="reuse_detected", user_id=user_id
            )
            await AuditWriter(isolated).record(
                action=AUTH_TOKEN_REUSE_DETECTED,
                actor_type=ActorType.system,
                actor_user_id=user_id,
                resource_type="refresh_session",
                resource_id=session_id,
                outcome=AuditOutcome.denied,
                metadata={"revoked_sessions": revoked},
            )
        logger.warning(
            "refresh token reuse detected, session family revoked",
            extra={"user_id": str(user_id), "revoked_sessions": revoked},
        )

    async def revoke_token(self, token: str, *, reason: str = "logout") -> RefreshSession | None:
        record = await self.load_session_by_token(token)
        if record is None:
            return None
        await self.revoke_family(record.family_id, reason=reason, user_id=record.user_id)
        return record

    async def revoke_family(
        self, family_id: uuid.UUID, *, reason: str, user_id: uuid.UUID
    ) -> int:
        result = await self.session.execute(
            select(RefreshSession).where(
                RefreshSession.family_id == family_id,
                RefreshSession.user_id == user_id,
                RefreshSession.revoked_at.is_(None),
            )
        )
        revoked = 0
        now = utcnow()
        for record in result.scalars().all():
            record.revoked_at = now
            record.revoked_reason = reason
            revoked += 1
        return revoked

    async def revoke_all_for_user(self, user_id: uuid.UUID, *, reason: str) -> int:
        result = await self.session.execute(
            select(RefreshSession).where(
                RefreshSession.user_id == user_id, RefreshSession.revoked_at.is_(None)
            )
        )
        now = utcnow()
        revoked = 0
        for record in result.scalars().all():
            record.revoked_at = now
            record.revoked_reason = reason
            revoked += 1
        return revoked

    async def set_active_tenant(
        self, session_id: uuid.UUID, tenant_id: uuid.UUID | None
    ) -> RefreshSession:
        record = await self.session.get(RefreshSession, session_id)
        if record is None or record.revoked_at is not None:
            raise SessionExpiredError()
        record.active_tenant_id = tenant_id
        return record

    # ---- guards ------------------------------------------------------------
    @staticmethod
    def ensure_membership_active(membership: TenantMembership | None) -> TenantMembership:
        if membership is None or membership.status is not MembershipStatus.active:
            # A disabled membership must look exactly like no membership at all.
            raise AuthorizationError()
        return membership
