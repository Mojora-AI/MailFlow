"""Membership contracts."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from mailflow.core.permissions import ASSIGNABLE_ROLES, Role
from mailflow.modules.auth.models import MembershipStatus, UserStatus


def validate_assignable_role(role: Role) -> Role:
    """``platform_admin`` can never be granted through the tenant API."""
    if role not in ASSIGNABLE_ROLES:
        raise ValueError(
            "role must be one of: " + ", ".join(sorted(r.value for r in ASSIGNABLE_ROLES))
        )
    return role


class MembershipCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    display_name: str | None = Field(default=None, max_length=200)
    role: Role = Role.member

    _role = field_validator("role")(validate_assignable_role)


class MembershipUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Role | None = None
    status: MembershipStatus | None = None

    @field_validator("role")
    @classmethod
    def _role(cls, role: Role | None) -> Role | None:
        return validate_assignable_role(role) if role is not None else None


class MembershipUserSummary(BaseModel):
    id: uuid.UUID
    email: EmailStr
    display_name: str
    status: UserStatus
    last_login_at: datetime | None
    has_local_password: bool


class MembershipResponse(BaseModel):
    id: uuid.UUID
    tenant_id: uuid.UUID
    user: MembershipUserSummary
    role: Role
    status: MembershipStatus
    created_at: datetime
    updated_at: datetime
