"""Project endpoints."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from mailflow.api.deps import PageDep, SessionDep, require
from mailflow.core.pagination import Page
from mailflow.core.permissions import Permission
from mailflow.db.tenant_context import TenantContext
from mailflow.modules.projects.models import ProjectStatus
from mailflow.modules.projects.schemas import ProjectCreate, ProjectResponse, ProjectUpdate
from mailflow.modules.projects.service import ProjectService

router = APIRouter(prefix="/projects", tags=["projects"])


@router.get("", response_model=Page[ProjectResponse])
async def list_projects(
    session: SessionDep,
    params: PageDep,
    context: Annotated[TenantContext, Depends(require(Permission.project_read))],
    search: Annotated[str | None, Query(max_length=200)] = None,
    project_status: Annotated[ProjectStatus | None, Query(alias="status")] = None,
    customer_id: uuid.UUID | None = None,
) -> Page[ProjectResponse]:
    items, total = await ProjectService(session, context).list_projects(
        params, search=search, status=project_status, customer_id=customer_id
    )
    return Page.build([ProjectResponse.model_validate(i) for i in items], total, params)


@router.post("", response_model=ProjectResponse, status_code=status.HTTP_201_CREATED)
async def create_project(
    payload: ProjectCreate,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.project_manage))],
) -> ProjectResponse:
    project = await ProjectService(session, context).create_project(payload)
    return ProjectResponse.model_validate(project)


@router.get("/{project_id}", response_model=ProjectResponse)
async def get_project(
    project_id: uuid.UUID,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.project_read))],
) -> ProjectResponse:
    project = await ProjectService(session, context).get_project(project_id)
    return ProjectResponse.model_validate(project)


@router.patch("/{project_id}", response_model=ProjectResponse)
async def update_project(
    project_id: uuid.UUID,
    payload: ProjectUpdate,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.project_manage))],
) -> ProjectResponse:
    project = await ProjectService(session, context).update_project(project_id, payload)
    return ProjectResponse.model_validate(project)


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
async def delete_project(
    project_id: uuid.UUID,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.project_manage))],
) -> None:
    await ProjectService(session, context).delete_project(project_id)
