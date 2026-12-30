"""Tenant and settings contracts."""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from mailflow.modules.tenants.models import TenantStatus

_KEY_RE = re.compile(r"^[a-z0-9]+(?:[._-][a-z0-9]+)*$")
MAX_SETTING_BYTES = 16 * 1024


class TenantResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    status: TenantStatus
    default_locale: str
    default_timezone: str
    created_at: datetime
    updated_at: datetime


class TenantUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    default_locale: str | None = Field(default=None, max_length=16)
    default_timezone: str | None = Field(default=None, max_length=64)
    # `slug` and `status` are platform-level and deliberately not editable here.


class TenantSettingUpsert(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: dict[str, Any]
    description: str | None = Field(default=None, max_length=500)

    @field_validator("value")
    @classmethod
    def _bounded(cls, value: dict[str, Any]) -> dict[str, Any]:
        import json

        if len(json.dumps(value)) > MAX_SETTING_BYTES:
            raise ValueError(f"setting value must stay below {MAX_SETTING_BYTES} bytes")
        return value


class TenantSettingResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    key: str
    value: dict[str, Any]
    description: str | None
    created_at: datetime
    updated_at: datetime


def validate_setting_key(key: str) -> str:
    normalized = key.strip().lower()
    if not _KEY_RE.match(normalized) or len(normalized) > 128:
        raise ValueError("setting key must match ^[a-z0-9]+([._-][a-z0-9]+)*$")
    return normalized
