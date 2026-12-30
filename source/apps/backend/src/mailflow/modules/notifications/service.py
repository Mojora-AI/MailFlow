"""Notification writer and reader.

:class:`NotificationWriter` is the only place that inserts notifications.  It
resolves recipients itself rather than taking a user list, because the decision
"who should hear about this" is a permission question and belongs next to the
permission model, not in every calling service.

:class:`NotificationReader` is scoped twice over: by tenant, like every
repository, and by the requesting user.  One member of a tenant can never read,
count or dismiss another member's notifications.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.core.pagination import PageParams
from mailflow.core.permissions import Permission, role_has
from mailflow.db.base import utcnow
from mailflow.db.repository import TenantScopedRepository
from mailflow.db.tenant_context import TenantContext
from mailflow.modules.auth.models import MembershipStatus, TenantMembership, User, UserStatus
from mailflow.modules.notifications.models import (
    Notification,
    NotificationSeverity,
    NotificationType,
)

#: Bound on a single fan-out. A tenant with more members than this still gets
#: notified; the cap exists so one event can never write an unbounded batch.
MAX_RECIPIENTS = 500


class NotificationWriter:
    """The only writer of ``notifications``."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def emit(
        self,
        *,
        tenant_id: uuid.UUID,
        notification_type: NotificationType,
        title: str,
        message: str,
        severity: NotificationSeverity = NotificationSeverity.info,
        required_permission: Permission | None = None,
        entity_type: str | None = None,
        entity_id: str | uuid.UUID | None = None,
        action_path: str | None = None,
        dedupe_key: str | None = None,
    ) -> int:
        """Deliver one event to everyone entitled to hear it.

        Returns the number of rows written.  A recipient who already holds a
        notification with the same ``dedupe_key`` is skipped, so a worker that
        retries a job does not produce a second copy.

        Failure to notify must never fail the operation being notified about: a
        caller that cannot resolve recipients gets ``0`` back, not an exception.
        """
        recipients = await self._recipients(tenant_id, required_permission)
        if not recipients:
            return 0

        existing: set[uuid.UUID] = set()
        if dedupe_key:
            existing = await self._already_notified(tenant_id, dedupe_key)

        written = 0
        for user_id in recipients:
            if user_id in existing:
                continue
            notification = Notification(
                tenant_id=tenant_id,
                user_id=user_id,
                notification_type=notification_type,
                severity=severity,
                title=title[:200],
                message=message[:1000],
                entity_type=entity_type,
                entity_id=str(entity_id) if entity_id is not None else None,
                action_path=action_path,
                dedupe_key=dedupe_key,
            )
            self.session.add(notification)
            written += 1

        if written == 0:
            return 0

        try:
            await self.session.flush()
        except IntegrityError:
            # Two workers raced on the same dedupe key. The other one won, which
            # is exactly the outcome the key exists to produce.
            await self.session.rollback()
            return 0
        return written

    async def _recipients(
        self, tenant_id: uuid.UUID, required_permission: Permission | None
    ) -> list[uuid.UUID]:
        """Active members of the tenant that hold the required permission.

        Permission filtering happens here rather than at read time on purpose: a
        notification that a member is not allowed to act on should never have
        been addressed to them, and filtering on read would leave the row - and
        its title - sitting in their unread count.
        """
        statement = (
            select(TenantMembership.user_id, TenantMembership.role)
            .join(User, User.id == TenantMembership.user_id)
            .where(
                TenantMembership.tenant_id == tenant_id,
                TenantMembership.status == MembershipStatus.active,
                User.status == UserStatus.active,
            )
            .limit(MAX_RECIPIENTS)
        )
        result = await self.session.execute(statement)
        return [
            user_id
            for user_id, role in result.all()
            if required_permission is None or role_has(role, required_permission)
        ]

    async def _already_notified(self, tenant_id: uuid.UUID, dedupe_key: str) -> set[uuid.UUID]:
        result = await self.session.execute(
            select(Notification.user_id).where(
                Notification.tenant_id == tenant_id,
                Notification.dedupe_key == dedupe_key,
            )
        )
        return set(result.scalars().all())


class NotificationRepository(TenantScopedRepository[Notification]):
    model = Notification


class NotificationReader:
    """Read and dismiss - always for exactly one user."""

    def __init__(self, session: AsyncSession, context: TenantContext) -> None:
        self.session = session
        self.context = context
        self.repo = NotificationRepository(session, context)

    @property
    def _mine(self) -> Any:
        return Notification.user_id == self.context.user_id

    async def list_notifications(
        self, params: PageParams, *, unread_only: bool = False
    ) -> tuple[list[Notification], int]:
        conditions = [self._mine]
        if unread_only:
            conditions.append(Notification.read_at.is_(None))
        return await self.repo.list_page(
            params, *conditions, order_by=Notification.created_at.desc()
        )

    async def unread_count(self) -> int:
        return await self.repo.count(self._mine, Notification.read_at.is_(None))

    async def mark_read(self, notification_id: uuid.UUID) -> Notification:
        """A foreign recipient's notification is indistinguishable from a missing one."""
        notification = await self.repo.get_or_404(notification_id)
        if notification.user_id != self.context.user_id:
            from mailflow.core.errors import NotFoundError

            raise NotFoundError()
        if notification.read_at is None:
            notification.read_at = utcnow()
            await self.session.flush()
        return notification

    async def mark_all_read(self) -> int:
        statement = (
            update(Notification)
            .where(
                Notification.tenant_id == self.context.tenant_id,
                Notification.user_id == self.context.user_id,
                Notification.read_at.is_(None),
            )
            .values(read_at=utcnow())
        )
        result = await self.session.execute(statement)
        await self.session.flush()
        return int(result.rowcount or 0)  # type: ignore[attr-defined]

    async def latest_created_at(self) -> Any:
        result = await self.session.execute(
            select(func.max(Notification.created_at)).where(
                Notification.tenant_id == self.context.tenant_id, self._mine
            )
        )
        return result.scalar_one_or_none()
