"""Tenant and settings endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path, status

from mailflow.api.deps import PageDep, SessionDep, require
from mailflow.core.pagination import Page
from mailflow.core.permissions import Permission
from mailflow.db.tenant_context import TenantContext
from mailflow.modules.tenants.schemas import (
    TenantResponse,
    TenantSettingResponse,
    TenantSettingUpsert,
    TenantUpdate,
)
from mailflow.modules.tenants.service import TenantService

router = APIRouter(tags=["tenants"])


@router.get("/tenants/current", response_model=TenantResponse)
async def get_current_tenant(
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.tenant_read))],
) -> TenantResponse:
    """The active tenant. There is deliberately no ``GET /tenants`` list."""
    tenant = await TenantService(session, context).get_current_tenant()
    return TenantResponse.model_validate(tenant)


@router.patch("/tenants/current", response_model=TenantResponse)
async def update_current_tenant(
    payload: TenantUpdate,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.tenant_manage))],
) -> TenantResponse:
    tenant = await TenantService(session, context).update_current_tenant(payload)
    return TenantResponse.model_validate(tenant)


@router.get("/settings", response_model=Page[TenantSettingResponse])
async def list_settings(
    session: SessionDep,
    params: PageDep,
    context: Annotated[TenantContext, Depends(require(Permission.settings_read))],
) -> Page[TenantSettingResponse]:
    items, total = await TenantService(session, context).list_settings(params)
    return Page.build([TenantSettingResponse.model_validate(i) for i in items], total, params)


@router.get("/settings/{key}", response_model=TenantSettingResponse)
async def get_setting(
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.settings_read))],
    key: Annotated[str, Path(max_length=128)],
) -> TenantSettingResponse:
    setting = await TenantService(session, context).get_setting(key)
    return TenantSettingResponse.model_validate(setting)


@router.put("/settings/{key}", response_model=TenantSettingResponse)
async def upsert_setting(
    payload: TenantSettingUpsert,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.settings_manage))],
    key: Annotated[str, Path(max_length=128)],
) -> TenantSettingResponse:
    setting = await TenantService(session, context).upsert_setting(key, payload)
    return TenantSettingResponse.model_validate(setting)


@router.delete("/settings/{key}", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
async def delete_setting(
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.settings_manage))],
    key: Annotated[str, Path(max_length=128)],
) -> None:
    await TenantService(session, context).delete_setting(key)
