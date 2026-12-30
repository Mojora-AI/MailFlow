"""Customer service - all access is tenant scoped by construction."""

from __future__ import annotations

import uuid

from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.core.errors import ConflictError
from mailflow.core.pagination import PageParams
from mailflow.db.repository import TenantScopedRepository
from mailflow.db.tenant_context import TenantContext
from mailflow.modules.audit.actions import (
    CUSTOMER_CREATED,
    CUSTOMER_DELETED,
    CUSTOMER_UPDATED,
)
from mailflow.modules.audit.service import AuditWriter
from mailflow.modules.customers.models import Customer, CustomerStatus
from mailflow.modules.customers.schemas import CustomerCreate, CustomerUpdate


class CustomerRepository(TenantScopedRepository[Customer]):
    model = Customer


class CustomerService:
    def __init__(self, session: AsyncSession, context: TenantContext) -> None:
        self.session = session
        self.context = context
        self.repo = CustomerRepository(session, context)
        self.audit = AuditWriter(session)

    async def list_customers(
        self,
        params: PageParams,
        *,
        search: str | None = None,
        status: CustomerStatus | None = None,
    ) -> tuple[list[Customer], int]:
        conditions = []
        if status is not None:
            conditions.append(Customer.status == status)
        if search:
            pattern = f"%{search.strip()}%"
            conditions.append(
                or_(Customer.name.ilike(pattern), Customer.customer_number.ilike(pattern))
            )
        return await self.repo.list_page(params, *conditions, order_by=Customer.name)

    async def get_customer(self, customer_id: uuid.UUID) -> Customer:
        return await self.repo.get_or_404(customer_id)

    async def create_customer(self, payload: CustomerCreate) -> Customer:
        customer = Customer(
            name=payload.name,
            customer_number=payload.customer_number,
            known_email_domains=payload.known_email_domains,
            status=payload.status,
            notes=payload.notes,
        )
        self.repo.add(customer)
        await self._flush("customer_number already exists in this tenant")
        await self.audit.record(
            action=CUSTOMER_CREATED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="customer",
            resource_id=customer.id,
            metadata={"name": customer.name, "status": customer.status.value},
        )
        return customer

    async def update_customer(self, customer_id: uuid.UUID, payload: CustomerUpdate) -> Customer:
        customer = await self.repo.get_or_404(customer_id)
        changes = payload.model_dump(exclude_unset=True)
        for field, value in changes.items():
            setattr(customer, field, value)
        await self._flush("customer_number already exists in this tenant")
        await self.audit.record(
            action=CUSTOMER_UPDATED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="customer",
            resource_id=customer.id,
            metadata={"changed_fields": sorted(changes)},
        )
        return customer

    async def delete_customer(self, customer_id: uuid.UUID) -> None:
        customer = await self.repo.get_or_404(customer_id)
        await self.session.delete(customer)
        await self.session.flush()
        await self.audit.record(
            action=CUSTOMER_DELETED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="customer",
            resource_id=customer_id,
        )

    async def _flush(self, conflict_message: str) -> None:
        try:
            await self.session.flush()
        except IntegrityError as exc:
            await self.session.rollback()
            raise ConflictError(conflict_message) from exc
