"""Membership endpoints - users and roles inside the active tenant."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from mailflow.api.deps import PageDep, SessionDep, require
from mailflow.core.pagination import Page
from mailflow.core.permissions import Permission
from mailflow.db.tenant_context import TenantContext
from mailflow.modules.auth.models import TenantMembership, User
from mailflow.modules.memberships.schemas import (
    MembershipCreate,
    MembershipResponse,
    MembershipUpdate,
    MembershipUserSummary,
)
from mailflow.modules.memberships.service import MembershipService

router = APIRouter(prefix="/memberships", tags=["memberships"])


def _to_response(membership: TenantMembership, user: User) -> MembershipResponse:
    return MembershipResponse(
        id=membership.id,
        tenant_id=membership.tenant_id,
        role=membership.role,
        status=membership.status,
        created_at=membership.created_at,
        updated_at=membership.updated_at,
        user=MembershipUserSummary(
            id=user.id,
            email=user.email,
            display_name=user.display_name,
            status=user.status,
            last_login_at=user.last_login_at,
            has_local_password=user.password_hash is not None,
        ),
    )


@router.get("", response_model=Page[MembershipResponse])
async def list_memberships(
    session: SessionDep,
    params: PageDep,
    context: Annotated[TenantContext, Depends(require(Permission.membership_read))],
    search: Annotated[str | None, Query(max_length=200)] = None,
) -> Page[MembershipResponse]:
    rows, total = await MembershipService(session, context).list_memberships(
        params, search=search
    )
    return Page.build([_to_response(m, u) for m, u in rows], total, params)


@router.post("", response_model=MembershipResponse, status_code=status.HTTP_201_CREATED)
async def create_membership(
    payload: MembershipCreate,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.membership_manage))],
) -> MembershipResponse:
    membership, user = await MembershipService(session, context).create_membership(payload)
    return _to_response(membership, user)


@router.get("/{membership_id}", response_model=MembershipResponse)
async def get_membership(
    membership_id: uuid.UUID,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.membership_read))],
) -> MembershipResponse:
    membership, user = await MembershipService(session, context).get_membership(membership_id)
    return _to_response(membership, user)


@router.patch("/{membership_id}", response_model=MembershipResponse)
async def update_membership(
    membership_id: uuid.UUID,
    payload: MembershipUpdate,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.membership_manage))],
) -> MembershipResponse:
    membership, user = await MembershipService(session, context).update_membership(
        membership_id, payload
    )
    return _to_response(membership, user)


@router.delete("/{membership_id}", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
async def delete_membership(
    membership_id: uuid.UUID,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.membership_manage))],
) -> None:
    await MembershipService(session, context).delete_membership(membership_id)
