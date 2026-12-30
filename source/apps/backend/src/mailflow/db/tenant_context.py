"""Tenant context - the single gate through which tenant data is reached.

Two independent layers enforce isolation:

1. **Application layer.** Every tenant-scoped query is built through
   :class:`TenantScopedRepository`, which requires a :class:`TenantContext` and
   injects ``tenant_id = :active_tenant`` into the ``WHERE`` clause.  The context
   is derived from the authenticated session plus a live membership check - it is
   never read from a request body, query string or header.

2. **Database layer.** PostgreSQL row level security.  The runtime connects as the
   non-owning role ``mailflow_app`` which has neither ``BYPASSRLS`` nor table
   ownership, so the policy applies unconditionally.  The policy compares
   ``tenant_id`` against the session variable ``app.current_tenant_id`` which is
   set per transaction by :func:`bind_tenant`.  With no variable set, *no rows are
   visible at all* - a forgotten filter fails closed instead of leaking.

There is deliberately **no application-reachable bypass**.  An earlier draft used
a second session variable as an escape hatch; it was removed because anything the
application can set, an SQL injection can set too.  Instead the policies are
``ENABLE`` (not ``FORCE``) row level security, so the *table owner* - the separate
``mailflow`` role used only by Alembic and the seed script - is exempt by
PostgreSQL's own rules, while the runtime role never is.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.core.permissions import Permission, Role, permissions_for

TENANT_SETTING = "app.current_tenant_id"

_SET_CONFIG = text("SELECT set_config(:name, :value, true)")


@dataclass(frozen=True, slots=True)
class TenantContext:
    """The authenticated principal *within one tenant*."""

    tenant_id: uuid.UUID
    tenant_slug: str
    tenant_name: str
    #: ``None`` for a background job. A scheduled run is genuinely nobody's
    #: action, and inventing a user id for it would make the audit trail claim a
    #: person did something they did not. Every column that receives this value
    #: is nullable for the same reason.
    user_id: uuid.UUID | None
    role: Role
    is_platform_admin: bool
    membership_id: uuid.UUID | None
    via_platform_elevation: bool = False

    @property
    def is_system(self) -> bool:
        """True for a context created by the worker rather than by a request."""
        return self.user_id is None

    @property
    def permissions(self) -> frozenset[Permission]:
        return permissions_for(self.role)

    def has(self, permission: Permission) -> bool:
        return permission in self.permissions

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"TenantContext(tenant_id={self.tenant_id}, user_id={self.user_id}, "
            f"role={self.role.value})"
        )


async def bind_tenant(session: AsyncSession, tenant_id: uuid.UUID) -> None:
    """Activate row level security for the current transaction.

    ``set_config(..., is_local => true)`` scopes the value to the surrounding
    transaction, so a pooled connection cannot carry one request's tenant into
    the next.
    """
    await session.execute(_SET_CONFIG, {"name": TENANT_SETTING, "value": str(tenant_id)})


async def clear_tenant(session: AsyncSession) -> None:
    await session.execute(_SET_CONFIG, {"name": TENANT_SETTING, "value": ""})


async def current_tenant_setting(session: AsyncSession) -> str | None:
    result = await session.execute(
        text("SELECT nullif(current_setting(:name, true), '')"), {"name": TENANT_SETTING}
    )
    value = result.scalar_one_or_none()
    return str(value) if value else None
