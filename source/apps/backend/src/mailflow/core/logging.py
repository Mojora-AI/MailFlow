"""Structured logging with mandatory redaction.

``RedactingJsonFormatter`` is the only formatter used in the application.  It
scrubs the rendered message and every extra field through
:mod:`mailflow.core.redaction`, so a careless ``logger.info("token=%s", token)``
still cannot leak a credential.
"""

from __future__ import annotations

import json
import logging
import sys
from typing import Any

from mailflow.core.correlation import get_context
from mailflow.core.redaction import MASK, is_sensitive_key, redact, redact_text

#: Attributes present on every ``LogRecord``; anything else is treated as an extra.
_RESERVED = frozenset(
    {
        "args", "asctime", "created", "exc_info", "exc_text", "filename", "funcName",
        "levelname", "levelno", "lineno", "module", "msecs", "message", "msg", "name",
        "pathname", "process", "processName", "relativeCreated", "stack_info",
        "thread", "threadName", "taskName",
    }
)

#: Extra keys we want to see in every technical log line when present.
OBSERVABILITY_KEYS = (
    "correlation_id",
    "tenant_id",
    "user_id",
    "mailbox_id",
    "sync_run_id",
    "error_code",
    "duration_ms",
    "processed_count",
)


class RedactingJsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_text(record.getMessage()),
        }
        ctx = get_context()
        if ctx is not None:
            payload["correlation_id"] = ctx.correlation_id
            if ctx.tenant_id:
                payload["tenant_id"] = ctx.tenant_id
            if ctx.user_id:
                payload["user_id"] = ctx.user_id

        for key, value in record.__dict__.items():
            if key in _RESERVED or key.startswith("_"):
                continue
            # The extra's own name is checked as well - `logger.info(..., extra=
            # {"access_token": t})` must not survive just because the value is
            # a short string.
            payload[key] = MASK if is_sensitive_key(key) else redact(value)

        if record.exc_info:
            payload["exception"] = redact_text(self.formatException(record.exc_info))

        return json.dumps(payload, ensure_ascii=False, default=str)


class RedactingTextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ctx = get_context()
        prefix = f"[{ctx.correlation_id}] " if ctx else ""
        base = f"{record.levelname:<8} {record.name}: {prefix}{redact_text(record.getMessage())}"
        extras = {
            k: MASK if is_sensitive_key(k) else redact(v)
            for k, v in record.__dict__.items()
            if k not in _RESERVED and not k.startswith("_")
        }
        if extras:
            base = f"{base} | {json.dumps(extras, ensure_ascii=False, default=str)}"
        if record.exc_info:
            base = f"{base}\n{redact_text(self.formatException(record.exc_info))}"
        return base


def configure_logging(level: str = "INFO", fmt: str = "json") -> None:
    formatter: logging.Formatter = (
        RedactingJsonFormatter() if fmt == "json" else RedactingTextFormatter()
    )
    handler = logging.StreamHandler(stream=sys.stdout)
    handler.setFormatter(formatter)

    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(level.upper())

    # uvicorn installs its own colourised handlers; force them through ours.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers = []
        logger.propagate = True

    # SQLAlchemy echoes full statements including bound parameters.
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
