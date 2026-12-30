"""Customer endpoints."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from mailflow.api.deps import PageDep, SessionDep, require
from mailflow.core.pagination import Page
from mailflow.core.permissions import Permission
from mailflow.db.tenant_context import TenantContext
from mailflow.modules.customers.models import CustomerStatus
from mailflow.modules.customers.schemas import (
    CustomerCreate,
    CustomerResponse,
    CustomerUpdate,
)
from mailflow.modules.customers.service import CustomerService

router = APIRouter(prefix="/customers", tags=["customers"])


@router.get("", response_model=Page[CustomerResponse])
async def list_customers(
    session: SessionDep,
    params: PageDep,
    context: Annotated[TenantContext, Depends(require(Permission.customer_read))],
    search: Annotated[str | None, Query(max_length=200)] = None,
    customer_status: Annotated[CustomerStatus | None, Query(alias="status")] = None,
) -> Page[CustomerResponse]:
    items, total = await CustomerService(session, context).list_customers(
        params, search=search, status=customer_status
    )
    return Page.build([CustomerResponse.model_validate(i) for i in items], total, params)


@router.post("", response_model=CustomerResponse, status_code=status.HTTP_201_CREATED)
async def create_customer(
    payload: CustomerCreate,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.customer_manage))],
) -> CustomerResponse:
    customer = await CustomerService(session, context).create_customer(payload)
    return CustomerResponse.model_validate(customer)


@router.get("/{customer_id}", response_model=CustomerResponse)
async def get_customer(
    customer_id: uuid.UUID,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.customer_read))],
) -> CustomerResponse:
    customer = await CustomerService(session, context).get_customer(customer_id)
    return CustomerResponse.model_validate(customer)


@router.patch("/{customer_id}", response_model=CustomerResponse)
async def update_customer(
    customer_id: uuid.UUID,
    payload: CustomerUpdate,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.customer_manage))],
) -> CustomerResponse:
    customer = await CustomerService(session, context).update_customer(customer_id, payload)
    return CustomerResponse.model_validate(customer)


@router.delete("/{customer_id}", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
async def delete_customer(
    customer_id: uuid.UUID,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.customer_manage))],
) -> None:
    await CustomerService(session, context).delete_customer(customer_id)
