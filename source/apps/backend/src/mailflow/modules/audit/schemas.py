"""Audit contracts."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from mailflow.modules.audit.models import ActorType, AuditOutcome


class AuditEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID | None
    actor_type: ActorType
    actor_user_id: uuid.UUID | None
    actor_label: str | None
    action: str
    resource_type: str | None
    resource_id: str | None
    outcome: AuditOutcome
    correlation_id: str | None
    metadata: dict[str, Any]
    source_ip_prefix: str | None
    created_at: datetime

    @classmethod
    def from_model(cls, event: Any) -> AuditEventResponse:
        return cls(
            id=event.id,
            tenant_id=event.tenant_id,
            actor_type=event.actor_type,
            actor_user_id=event.actor_user_id,
            actor_label=event.actor_label,
            action=event.action,
            resource_type=event.resource_type,
            resource_id=event.resource_id,
            outcome=event.outcome,
            correlation_id=event.correlation_id,
            metadata=event.metadata_json,
            # asyncpg returns INET as an ipaddress object.
            source_ip_prefix=(
                str(event.source_ip_prefix) if event.source_ip_prefix is not None else None
            ),
            created_at=event.created_at,
        )
