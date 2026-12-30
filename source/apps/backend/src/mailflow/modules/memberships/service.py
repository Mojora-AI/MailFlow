"""Membership service.

``tenant_memberships`` is exempt from row level security (it is the table that
*establishes* the tenant context), so every statement in this module filters on
``self.context.tenant_id`` explicitly.  There is no code path here that reads a
tenant id from the caller.
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.core.errors import ConflictError, NotFoundError, ValidationFailedError
from mailflow.core.pagination import PageParams
from mailflow.core.permissions import Role
from mailflow.core.redaction import redact_email
from mailflow.core.security import utcnow
from mailflow.db.tenant_context import TenantContext
from mailflow.modules.audit.actions import (
    MEMBERSHIP_CREATED,
    MEMBERSHIP_DELETED,
    MEMBERSHIP_ROLE_CHANGED,
    MEMBERSHIP_STATUS_CHANGED,
    USER_CREATED,
)
from mailflow.modules.audit.service import AuditWriter
from mailflow.modules.auth.models import (
    MembershipStatus,
    RefreshSession,
    TenantMembership,
    User,
    UserStatus,
)
from mailflow.modules.memberships.schemas import MembershipCreate, MembershipUpdate


class MembershipService:
    def __init__(self, session: AsyncSession, context: TenantContext) -> None:
        self.session = session
        self.context = context
        self.audit = AuditWriter(session)

    async def _revoke_sessions_for_tenant(self, user_id: uuid.UUID) -> int:
        result = await self.session.execute(
            select(RefreshSession).where(
                RefreshSession.user_id == user_id,
                RefreshSession.active_tenant_id == self.context.tenant_id,
                RefreshSession.revoked_at.is_(None),
            )
        )
        now = utcnow()
        revoked = 0
        for record in result.scalars().all():
            record.revoked_at = now
            record.revoked_reason = "membership_disabled"
            revoked += 1
        return revoked

    async def list_memberships(
        self, params: PageParams, *, search: str | None = None
    ) -> tuple[list[tuple[TenantMembership, User]], int]:
        base = (
            select(TenantMembership, User)
            .join(User, User.id == TenantMembership.user_id)
            .where(TenantMembership.tenant_id == self.context.tenant_id)
        )
        count_stmt = (
            select(func.count())
            .select_from(TenantMembership)
            .join(User, User.id == TenantMembership.user_id)
            .where(TenantMembership.tenant_id == self.context.tenant_id)
        )
        if search:
            pattern = f"%{search.strip().lower()}%"
            base = base.where(
                func.lower(User.email).like(pattern) | func.lower(User.display_name).like(pattern)
            )
            count_stmt = count_stmt.where(
                func.lower(User.email).like(pattern) | func.lower(User.display_name).like(pattern)
            )

        total = int((await self.session.execute(count_stmt)).scalar_one())
        rows = await self.session.execute(
            base.order_by(User.display_name).offset(params.offset).limit(params.limit)
        )
        return [(m, u) for m, u in rows.all()], total

    async def get_membership(self, membership_id: uuid.UUID) -> tuple[TenantMembership, User]:
        result = await self.session.execute(
            select(TenantMembership, User)
            .join(User, User.id == TenantMembership.user_id)
            .where(
                TenantMembership.id == membership_id,
                TenantMembership.tenant_id == self.context.tenant_id,
            )
        )
        row = result.one_or_none()
        if row is None:
            # A membership of another tenant is indistinguishable from none.
            raise NotFoundError()
        return row[0], row[1]

    async def create_membership(self, payload: MembershipCreate) -> tuple[TenantMembership, User]:
        email = payload.email.strip().lower()
        result = await self.session.execute(select(User).where(User.email == email))
        user = result.scalar_one_or_none()

        if user is None:
            # An invited user has no password hash and therefore cannot sign in
            # until an operator provisions a credential.  Self-service invitation
            # mail is explicitly out of scope for this sprint.
            user = User(
                email=email,
                display_name=(payload.display_name or email.split("@")[0]).strip(),
                password_hash=None,
                status=UserStatus.invited,
            )
            self.session.add(user)
            await self.session.flush()
            await self.audit.record(
                action=USER_CREATED,
                tenant_id=self.context.tenant_id,
                actor_user_id=self.context.user_id,
                resource_type="user",
                resource_id=user.id,
                metadata={"email": redact_email(user.email), "status": user.status.value},
            )
        elif payload.display_name and not user.display_name:
            user.display_name = payload.display_name

        existing = await self.session.execute(
            select(TenantMembership).where(
                TenantMembership.tenant_id == self.context.tenant_id,
                TenantMembership.user_id == user.id,
            )
        )
        if existing.scalar_one_or_none() is not None:
            raise ConflictError("This user is already a member of the tenant.")

        membership = TenantMembership(
            tenant_id=self.context.tenant_id,
            user_id=user.id,
            role=payload.role,
            status=MembershipStatus.active,
        )
        self.session.add(membership)
        await self.session.flush()
        await self.audit.record(
            action=MEMBERSHIP_CREATED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="membership",
            resource_id=membership.id,
            metadata={"role": membership.role.value, "email": redact_email(user.email)},
        )
        return membership, user

    async def update_membership(
        self, membership_id: uuid.UUID, payload: MembershipUpdate
    ) -> tuple[TenantMembership, User]:
        membership, user = await self.get_membership(membership_id)
        changes = payload.model_dump(exclude_unset=True)

        if "role" in changes and changes["role"] is not None:
            await self._assert_not_last_admin(membership, new_role=changes["role"])
            previous = membership.role
            membership.role = changes["role"]
            await self.audit.record(
                action=MEMBERSHIP_ROLE_CHANGED,
                tenant_id=self.context.tenant_id,
                actor_user_id=self.context.user_id,
                resource_type="membership",
                resource_id=membership.id,
                metadata={"from": previous.value, "to": membership.role.value},
            )

        if "status" in changes and changes["status"] is not None:
            if changes["status"] is not MembershipStatus.active:
                await self._assert_not_last_admin(membership, new_role=None)
            previous_status = membership.status
            membership.status = changes["status"]
            if membership.status is not MembershipStatus.active:
                # Revoking access must also end sessions that already selected
                # this tenant, otherwise the current access token keeps working
                # until it expires.
                await self._revoke_sessions_for_tenant(user.id)
            await self.audit.record(
                action=MEMBERSHIP_STATUS_CHANGED,
                tenant_id=self.context.tenant_id,
                actor_user_id=self.context.user_id,
                resource_type="membership",
                resource_id=membership.id,
                metadata={"from": previous_status.value, "to": membership.status.value},
            )

        await self.session.flush()
        return membership, user

    async def delete_membership(self, membership_id: uuid.UUID) -> None:
        membership, user = await self.get_membership(membership_id)
        await self._assert_not_last_admin(membership, new_role=None)
        await self.session.delete(membership)
        await self.session.flush()
        await self.audit.record(
            action=MEMBERSHIP_DELETED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="membership",
            resource_id=membership_id,
            metadata={"email": redact_email(user.email)},
        )

    async def _assert_not_last_admin(
        self, membership: TenantMembership, *, new_role: Role | None
    ) -> None:
        """Never let a tenant end up without an administrator."""
        if membership.role is not Role.tenant_admin:
            return
        if new_role is Role.tenant_admin:
            return
        result = await self.session.execute(
            select(func.count())
            .select_from(TenantMembership)
            .where(
                TenantMembership.tenant_id == self.context.tenant_id,
                TenantMembership.role == Role.tenant_admin,
                TenantMembership.status == MembershipStatus.active,
            )
        )
        if int(result.scalar_one()) <= 1:
            raise ValidationFailedError(
                details=[
                    {
                        "location": "body.role",
                        "message": "the tenant must keep at least one active tenant_admin",
                    }
                ]
            )
