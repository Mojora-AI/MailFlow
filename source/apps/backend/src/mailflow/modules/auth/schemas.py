"""Auth request/response contracts.

Every request model sets ``extra="forbid"``.  That is the project-wide answer to
mass assignment: an unexpected field (``tenant_id``, ``role``, ``is_platform_admin``)
is rejected with 422 instead of being silently ignored or, worse, bound.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from mailflow.core.permissions import Permission, Role
from mailflow.modules.tenants.models import TenantStatus


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginRequest(StrictModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=512)


class TenantOptionResponse(BaseModel):
    tenant_id: uuid.UUID
    slug: str
    name: str
    role: Role
    status: TenantStatus
    via_platform_elevation: bool


class ActiveTenantRequest(StrictModel):
    tenant_id: uuid.UUID


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "Bearer"  # noqa: S105 - a scheme name, not a credential
    expires_in: int
    active_tenant_id: uuid.UUID | None = None
    requires_tenant_selection: bool = False


class LoginResponse(TokenResponse):
    tenants: list[TenantOptionResponse]


class ActiveTenantSummary(BaseModel):
    tenant_id: uuid.UUID
    slug: str
    name: str
    role: Role
    via_platform_elevation: bool
    permissions: list[Permission]


class CurrentUserResponse(BaseModel):
    id: uuid.UUID
    email: EmailStr
    display_name: str
    is_platform_admin: bool
    last_login_at: datetime | None
    active_tenant: ActiveTenantSummary | None
    tenants: list[TenantOptionResponse]


class LogoutResponse(BaseModel):
    revoked_sessions: int
