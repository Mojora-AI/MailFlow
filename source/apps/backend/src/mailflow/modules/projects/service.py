"""Project service."""

from __future__ import annotations

import uuid

from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.core.errors import ConflictError, ValidationFailedError
from mailflow.core.pagination import PageParams
from mailflow.db.repository import TenantScopedRepository
from mailflow.db.tenant_context import TenantContext
from mailflow.modules.audit.actions import PROJECT_CREATED, PROJECT_DELETED, PROJECT_UPDATED
from mailflow.modules.audit.service import AuditWriter
from mailflow.modules.customers.service import CustomerRepository
from mailflow.modules.projects.models import Project, ProjectStatus
from mailflow.modules.projects.schemas import ProjectCreate, ProjectUpdate


class ProjectRepository(TenantScopedRepository[Project]):
    model = Project


class ProjectService:
    def __init__(self, session: AsyncSession, context: TenantContext) -> None:
        self.session = session
        self.context = context
        self.repo = ProjectRepository(session, context)
        self.customers = CustomerRepository(session, context)
        self.audit = AuditWriter(session)

    async def list_projects(
        self,
        params: PageParams,
        *,
        search: str | None = None,
        status: ProjectStatus | None = None,
        customer_id: uuid.UUID | None = None,
    ) -> tuple[list[Project], int]:
        conditions = []
        if status is not None:
            conditions.append(Project.status == status)
        if customer_id is not None:
            conditions.append(Project.customer_id == customer_id)
        if search:
            pattern = f"%{search.strip()}%"
            conditions.append(
                or_(Project.name.ilike(pattern), Project.project_number.ilike(pattern))
            )
        return await self.repo.list_page(params, *conditions, order_by=Project.name)

    async def get_project(self, project_id: uuid.UUID) -> Project:
        return await self.repo.get_or_404(project_id)

    async def create_project(self, payload: ProjectCreate) -> Project:
        await self._assert_customer_in_tenant(payload.customer_id)
        project = Project(
            name=payload.name,
            customer_id=payload.customer_id,
            project_number=payload.project_number,
            description=payload.description,
            status=payload.status,
            archive_path_hint=payload.archive_path_hint,
        )
        self.repo.add(project)
        await self._flush()
        await self.audit.record(
            action=PROJECT_CREATED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="project",
            resource_id=project.id,
            metadata={"name": project.name, "status": project.status.value},
        )
        return project

    async def update_project(self, project_id: uuid.UUID, payload: ProjectUpdate) -> Project:
        project = await self.repo.get_or_404(project_id)
        changes = payload.model_dump(exclude_unset=True)
        if "customer_id" in changes:
            await self._assert_customer_in_tenant(changes["customer_id"])
        for field, value in changes.items():
            setattr(project, field, value)
        await self._flush()
        await self.audit.record(
            action=PROJECT_UPDATED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="project",
            resource_id=project.id,
            metadata={"changed_fields": sorted(changes)},
        )
        return project

    async def delete_project(self, project_id: uuid.UUID) -> None:
        project = await self.repo.get_or_404(project_id)
        await self.session.delete(project)
        await self.session.flush()
        await self.audit.record(
            action=PROJECT_DELETED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="project",
            resource_id=project_id,
        )

    async def _assert_customer_in_tenant(self, customer_id: uuid.UUID | None) -> None:
        """A customer id from another tenant must not be linkable."""
        if customer_id is None:
            return
        if await self.customers.get(customer_id) is None:
            raise ValidationFailedError(
                details=[{"location": "body.customer_id", "message": "unknown customer"}]
            )

    async def _flush(self) -> None:
        try:
            await self.session.flush()
        except IntegrityError as exc:
            await self.session.rollback()
            raise ConflictError("project_number already exists in this tenant") from exc
