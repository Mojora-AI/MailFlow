"""Project contracts."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from mailflow.modules.projects.models import ProjectStatus

_FORBIDDEN_PATH_PARTS = ("..", "\\", ":")


def validate_archive_hint(value: str | None) -> str | None:
    """Reject anything that could escape a future archive root."""
    if value is None:
        return None
    hint = value.strip().strip("/")
    if not hint:
        return None
    if any(part in hint for part in _FORBIDDEN_PATH_PARTS) or hint.startswith("/"):
        raise ValueError("archive_path_hint must be a relative path without '..', ':' or '\\'")
    return hint


class ProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    customer_id: uuid.UUID | None = None
    project_number: str | None = Field(default=None, max_length=64)
    description: str | None = Field(default=None, max_length=5000)
    status: ProjectStatus = ProjectStatus.active
    archive_path_hint: str | None = Field(default=None, max_length=500)

    _hint = field_validator("archive_path_hint")(validate_archive_hint)


class ProjectUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    customer_id: uuid.UUID | None = None
    project_number: str | None = Field(default=None, max_length=64)
    description: str | None = Field(default=None, max_length=5000)
    status: ProjectStatus | None = None
    archive_path_hint: str | None = Field(default=None, max_length=500)

    _hint = field_validator("archive_path_hint")(validate_archive_hint)


class ProjectResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    customer_id: uuid.UUID | None
    name: str
    project_number: str | None
    description: str | None
    status: ProjectStatus
    archive_path_hint: str | None
    created_at: datetime
    updated_at: datetime
