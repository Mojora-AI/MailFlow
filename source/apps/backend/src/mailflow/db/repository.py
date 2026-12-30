"""Tenant scoped repository base.

Constructing one without a :class:`TenantContext` is impossible, and every
statement it produces carries the tenant predicate.  Services never build raw
``select()`` statements against tenant tables; they go through here.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import Select, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import ColumnExpressionArgument

from mailflow.core.errors import NotFoundError
from mailflow.core.pagination import PageParams
from mailflow.db.base import Base
from mailflow.db.tenant_context import TenantContext


class TenantScopedRepository[ModelT: Base]:
    model: type[ModelT]

    def __init__(self, session: AsyncSession, context: TenantContext) -> None:
        if context is None:  # pragma: no cover - defensive, typing already forbids it
            raise RuntimeError("a tenant context is mandatory for tenant scoped access")
        if not hasattr(self.model, "tenant_id"):
            raise RuntimeError(f"{self.model.__name__} is not tenant scoped")
        self.session = session
        self.context = context

    # ---- statement builders ------------------------------------------------
    @property
    def tenant_id(self) -> uuid.UUID:
        return self.context.tenant_id

    def base_select(self) -> Select[tuple[ModelT]]:
        return select(self.model).where(self.model.tenant_id == self.tenant_id)  # type: ignore[attr-defined]

    def scoped(self, statement: Select[Any]) -> Select[Any]:
        return statement.where(self.model.tenant_id == self.tenant_id)  # type: ignore[attr-defined]

    # ---- reads -------------------------------------------------------------
    async def get(self, entity_id: uuid.UUID) -> ModelT | None:
        result = await self.session.execute(self.base_select().where(self.model.id == entity_id))  # type: ignore[attr-defined]
        return result.scalar_one_or_none()

    async def get_or_404(self, entity_id: uuid.UUID) -> ModelT:
        """A foreign-tenant id and an unknown id produce the identical error."""
        entity = await self.get(entity_id)
        if entity is None:
            raise NotFoundError()
        return entity

    async def find_one(self, *conditions: ColumnExpressionArgument[bool]) -> ModelT | None:
        result = await self.session.execute(self.base_select().where(*conditions))
        return result.scalar_one_or_none()

    async def count(self, *conditions: ColumnExpressionArgument[bool]) -> int:
        statement = (
            select(func.count())
            .select_from(self.model)
            .where(self.model.tenant_id == self.tenant_id)  # type: ignore[attr-defined]
            .where(*conditions)
        )
        result = await self.session.execute(statement)
        return int(result.scalar_one())

    async def list_page(
        self,
        params: PageParams,
        *conditions: ColumnExpressionArgument[bool],
        order_by: Any | None = None,
    ) -> tuple[list[ModelT], int]:
        total = await self.count(*conditions)
        statement = self.base_select().where(*conditions)
        if order_by is not None:
            statement = statement.order_by(order_by)
        statement = statement.offset(params.offset).limit(params.limit)
        result = await self.session.execute(statement)
        return list(result.scalars().all()), total

    # ---- writes ------------------------------------------------------------
    def add(self, entity: ModelT) -> ModelT:
        """Force the tenant id: a client supplied value can never win."""
        entity.tenant_id = self.tenant_id  # type: ignore[attr-defined]
        self.session.add(entity)
        return entity

    async def delete(self, entity_id: uuid.UUID) -> None:
        entity = await self.get_or_404(entity_id)
        await self.session.delete(entity)

    async def delete_where(self, *conditions: ColumnExpressionArgument[bool]) -> int:
        statement = (
            delete(self.model)
            .where(self.model.tenant_id == self.tenant_id)  # type: ignore[attr-defined]
            .where(*conditions)
        )
        result = await self.session.execute(statement)
        return int(result.rowcount or 0)  # type: ignore[attr-defined]
