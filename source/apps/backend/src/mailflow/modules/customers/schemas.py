"""Customer contracts."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from mailflow.modules.customers.models import CustomerStatus

_DOMAIN_MAX = 20


def normalise_domains(value: list[str] | None) -> list[str] | None:
    if value is None:
        return None
    cleaned: list[str] = []
    for raw in value:
        domain = raw.strip().lower().lstrip("@")
        if not domain:
            continue
        if len(domain) > 255 or " " in domain or "." not in domain:
            raise ValueError(f"invalid email domain: {raw!r}")
        if domain not in cleaned:
            cleaned.append(domain)
    return cleaned


class CustomerCreate(BaseModel):
    """Note the absence of ``tenant_id``: it comes from the session, and
    ``extra="forbid"`` turns an attempt to supply one into a 422."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    customer_number: str | None = Field(default=None, max_length=64)
    known_email_domains: list[str] = Field(default_factory=list, max_length=_DOMAIN_MAX)
    status: CustomerStatus = CustomerStatus.active
    notes: str | None = Field(default=None, max_length=2000)

    _domains = field_validator("known_email_domains")(normalise_domains)

    @field_validator("name", "customer_number")
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        return value.strip() if value else value


class CustomerUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    customer_number: str | None = Field(default=None, max_length=64)
    known_email_domains: list[str] | None = Field(default=None, max_length=_DOMAIN_MAX)
    status: CustomerStatus | None = None
    notes: str | None = Field(default=None, max_length=2000)

    _domains = field_validator("known_email_domains")(normalise_domains)


class CustomerResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    name: str
    customer_number: str | None
    known_email_domains: list[str]
    status: CustomerStatus
    notes: str | None
    created_at: datetime
    updated_at: datetime
