"""Request-scoped correlation context.

The correlation id is generated per request (or taken from a trusted inbound
header) and is attached to log records, error responses and audit events so that
a support case can be traced end to end without touching message content.
"""

from __future__ import annotations

import uuid
from contextvars import ContextVar
from dataclasses import dataclass, replace

CORRELATION_HEADER = "X-Correlation-ID"
_MAX_INBOUND_LENGTH = 64


@dataclass(frozen=True, slots=True)
class RequestContext:
    correlation_id: str
    tenant_id: str | None = None
    user_id: str | None = None


_ctx: ContextVar[RequestContext | None] = ContextVar("mailflow_request_context", default=None)


def new_correlation_id() -> str:
    return uuid.uuid4().hex


def sanitize_inbound_correlation_id(raw: str | None) -> str:
    """Accept a caller supplied id only when it is short and alphanumeric."""
    if not raw:
        return new_correlation_id()
    candidate = raw.strip()
    if 0 < len(candidate) <= _MAX_INBOUND_LENGTH and all(
        c.isalnum() or c in "-_" for c in candidate
    ):
        return candidate
    return new_correlation_id()


def set_context(context: RequestContext) -> object:
    return _ctx.set(context)


def reset_context(token: object) -> None:
    _ctx.reset(token)  # type: ignore[arg-type]


def get_context() -> RequestContext | None:
    return _ctx.get()


def current_correlation_id() -> str | None:
    ctx = _ctx.get()
    return ctx.correlation_id if ctx else None


def bind(*, tenant_id: str | None = None, user_id: str | None = None) -> None:
    """Enrich the active context once authentication resolved the principal."""
    ctx = _ctx.get()
    if ctx is None:
        return
    _ctx.set(
        replace(
            ctx,
            tenant_id=tenant_id if tenant_id is not None else ctx.tenant_id,
            user_id=user_id if user_id is not None else ctx.user_id,
        )
    )
