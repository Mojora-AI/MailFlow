"""Audit writer and reader.

Writing goes through :class:`AuditWriter`, which is the *only* place that inserts
into ``audit_events``.  It always redacts metadata and always drops keys that are
forbidden by policy, so a careless caller cannot smuggle a token or a mail body
into the trail.

Reading goes through :class:`AuditReader`, which is tenant scoped like every other
repository and additionally requires :data:`Permission.audit_read`.
"""

from __future__ import annotations

import ipaddress
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.core.correlation import current_correlation_id
from mailflow.core.pagination import PageParams
from mailflow.core.redaction import redact
from mailflow.db.repository import TenantScopedRepository
from mailflow.db.tenant_context import TenantContext
from mailflow.modules.audit.models import ActorType, AuditEvent, AuditOutcome

#: Metadata keys that are rejected outright, whatever a caller passes.
FORBIDDEN_METADATA_KEYS = frozenset(
    {
        "password",
        "password_hash",
        "access_token",
        "refresh_token",
        "id_token",
        "client_secret",
        "code",
        "authorization_code",
        "code_verifier",
        "delta_link",
        "deltalink",
        "body",
        "body_html",
        "body_text",
        "body_preview",
        "subject",
        "content",
        "content_bytes",
        "attachment_content",
        "to_recipients",
        "cc_recipients",
        "bcc_recipients",
        "recipients",
    }
)

MAX_METADATA_KEYS = 40
MAX_METADATA_VALUE_CHARS = 500


def sanitize_metadata(metadata: dict[str, Any] | None) -> dict[str, Any]:
    """Drop forbidden keys, redact the rest, and bound the size."""
    if not metadata:
        return {}
    cleaned: dict[str, Any] = {}
    for key, value in list(metadata.items())[:MAX_METADATA_KEYS]:
        if key.lower() in FORBIDDEN_METADATA_KEYS:
            continue
        reduced = redact({key: value})[key]
        if isinstance(reduced, str) and len(reduced) > MAX_METADATA_VALUE_CHARS:
            reduced = reduced[:MAX_METADATA_VALUE_CHARS] + "…"
        cleaned[key] = reduced
    return cleaned


def truncate_ip(raw: str | None) -> str | None:
    """Store a network prefix instead of a full address (GDPR minimisation)."""
    if not raw:
        return None
    try:
        address = ipaddress.ip_address(raw.split(",")[0].strip())
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv4Address):
        return str(ipaddress.ip_network(f"{address}/24", strict=False).network_address)
    return str(ipaddress.ip_network(f"{address}/48", strict=False).network_address)


class AuditWriter:
    """The only writer of ``audit_events``."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def record(
        self,
        *,
        action: str,
        tenant_id: uuid.UUID | None = None,
        actor_type: ActorType = ActorType.user,
        actor_user_id: uuid.UUID | None = None,
        actor_label: str | None = None,
        resource_type: str | None = None,
        resource_id: str | uuid.UUID | None = None,
        outcome: AuditOutcome = AuditOutcome.success,
        metadata: dict[str, Any] | None = None,
        source_ip: str | None = None,
    ) -> AuditEvent:
        # An entry with no user is not a user's action, whatever the caller
        # passed. Background jobs reuse the same services as requests, and
        # without this a scheduled run would be recorded as if a person had
        # done it - which is precisely the distinction the trail exists to make.
        if actor_user_id is None and actor_type is ActorType.user:
            actor_type = ActorType.system
            actor_label = actor_label or "system"

        event = AuditEvent(
            tenant_id=tenant_id,
            actor_type=actor_type,
            actor_user_id=actor_user_id,
            actor_label=actor_label,
            action=action,
            resource_type=resource_type,
            resource_id=str(resource_id) if resource_id is not None else None,
            outcome=outcome,
            correlation_id=current_correlation_id(),
            metadata_json=sanitize_metadata(metadata),
            source_ip_prefix=truncate_ip(source_ip),
        )
        # The audit table is append-only at the database level: its row level
        # security policy permits INSERT without a tenant binding (sign-in events
        # happen before a tenant is selected) but restricts SELECT/UPDATE/DELETE
        # to the active tenant.  The ``tenant_id`` written here always comes from
        # the server side context, never from a request payload.
        self.session.add(event)
        await self.session.flush()
        return event


class AuditRepository(TenantScopedRepository[AuditEvent]):
    model = AuditEvent


class AuditReader:
    def __init__(self, session: AsyncSession, context: TenantContext) -> None:
        self.repo = AuditRepository(session, context)
        self.session = session

    async def list_events(
        self,
        params: PageParams,
        *,
        action: str | None = None,
        resource_type: str | None = None,
        outcome: AuditOutcome | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> tuple[list[AuditEvent], int]:
        conditions = []
        if action:
            conditions.append(AuditEvent.action == action)
        if resource_type:
            conditions.append(AuditEvent.resource_type == resource_type)
        if outcome:
            conditions.append(AuditEvent.outcome == outcome)
        if since:
            conditions.append(AuditEvent.created_at >= since)
        if until:
            conditions.append(AuditEvent.created_at <= until)
        return await self.repo.list_page(
            params, *conditions, order_by=AuditEvent.created_at.desc()
        )

    async def get_event(self, event_id: uuid.UUID) -> AuditEvent:
        return await self.repo.get_or_404(event_id)

    async def distinct_actions(self) -> list[str]:
        statement = (
            select(AuditEvent.action)
            .where(AuditEvent.tenant_id == self.repo.tenant_id)
            .distinct()
            .order_by(AuditEvent.action)
            .limit(200)
        )
        result = await self.session.execute(statement)
        return list(result.scalars().all())
