"""Establishing a tenant context for background work.

A request gets its tenant from an authenticated session plus a live membership
check. A job has neither, so this module is the *only* place a tenant context is
created without a user - and it does so from the job's own ``tenant_id``, read
back from the database and verified to be an active tenant.

Two properties matter:

* **The tenant is verified, not asserted.** A job row carrying a tenant id that
  no longer exists, or one that is suspended, yields no context at all and the
  job is refused rather than run against nothing.
* **The context carries no user.** ``user_id`` is ``None``, which is what makes
  every audit entry the worker writes a system entry. There is no way for a
  background action to be recorded as a person's.
"""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.core.permissions import Role
from mailflow.db.tenant_context import TenantContext, bind_tenant
from mailflow.modules.tenants.models import Tenant, TenantStatus


class TenantContextUnavailableError(Exception):
    """The job's tenant cannot be established, so the job must not run.

    Deliberately not a subclass of the API error hierarchy: this is never
    rendered to a caller, it stops a job.
    """

    def __init__(self, tenant_id: uuid.UUID, reason: str) -> None:
        self.tenant_id = tenant_id
        self.reason = reason
        super().__init__(f"{tenant_id}: {reason}")


async def system_context(
    session: AsyncSession, tenant_id: uuid.UUID, *, bind: bool = True
) -> TenantContext:
    """Build and activate a tenant context for background work.

    ``bind`` additionally sets the row-level-security session variable, which is
    what makes the second isolation layer apply to the worker exactly as it
    applies to a request.

    The role is ``tenant_admin`` because the worker acts with the tenant's own
    authority over the tenant's own data. That authority is bounded by the
    tenant's automation settings and by the decision gates, not by a role check:
    role checks are a routing concern and there is no route here.
    """
    tenant = await session.get(Tenant, tenant_id)
    if tenant is None:
        raise TenantContextUnavailableError(tenant_id, "tenant_missing")
    if tenant.status is not TenantStatus.active:
        raise TenantContextUnavailableError(tenant_id, "tenant_inactive")

    context = TenantContext(
        tenant_id=tenant.id,
        tenant_slug=tenant.slug,
        tenant_name=tenant.name,
        user_id=None,
        role=Role.tenant_admin,
        is_platform_admin=False,
        membership_id=None,
        via_platform_elevation=False,
    )
    if bind:
        await bind_tenant(session, tenant.id)
    return context
