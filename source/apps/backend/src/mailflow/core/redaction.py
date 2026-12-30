"""Redaction helpers.

Every value that leaves the process through a log record, an audit entry or an
error payload passes through here.  The rule is deliberately blunt: if a key
*looks* sensitive it is masked, and long opaque strings that look like tokens are
masked as well.  It is much cheaper to over-redact a debug log than to leak a
Microsoft refresh token into a log aggregator.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Final

MASK: Final = "[redacted]"

#: Substrings that mark a mapping key as secret.  Matched case-insensitively.
SENSITIVE_KEY_PARTS: Final[tuple[str, ...]] = (
    "password",
    "passwd",
    "secret",
    "token",
    "authorization",
    "auth_code",
    "authorization_code",
    "client_secret",
    "credential",
    "cookie",
    "delta_link",
    "deltalink",
    "code_verifier",
    "code_challenge",
    "private_key",
    "api_key",
    "apikey",
    "session_key",
    "encrypted",
    "body",
    "body_preview",
    "content_bytes",
    "contentbytes",
)

#: Keys that are explicitly allowed even though they match the list above.
SENSITIVE_KEY_ALLOWLIST: Final[frozenset[str]] = frozenset(
    {
        "body_content_type",
        "has_attachments",
        "token_type",
        "credential_reference_present",
    }
)

_JWT_RE: Final = re.compile(r"\beyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\b")
_BEARER_RE: Final = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{12,}")
_OPAQUE_TOKEN_RE: Final = re.compile(r"\b[A-Za-z0-9._~-]{40,}\b")
_MS_DELTA_RE: Final = re.compile(r"(?i)https?://[^\s\"']*(?:\$deltatoken|\$skiptoken)=[^\s\"'&]+")

_MAX_DEPTH: Final = 6


def is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    if lowered in SENSITIVE_KEY_ALLOWLIST:
        return False
    return any(part in lowered for part in SENSITIVE_KEY_PARTS)


def redact_text(value: str) -> str:
    """Mask token-shaped substrings inside free text."""
    value = _MS_DELTA_RE.sub(MASK, value)
    value = _JWT_RE.sub(MASK, value)
    value = _BEARER_RE.sub(f"Bearer {MASK}", value)
    return _OPAQUE_TOKEN_RE.sub(MASK, value)


def redact(value: Any, *, _depth: int = 0) -> Any:
    """Recursively redact a JSON-ish structure."""
    if _depth > _MAX_DEPTH:
        return MASK
    if isinstance(value, Mapping):
        return {
            str(k): MASK if is_sensitive_key(str(k)) else redact(v, _depth=_depth + 1)
            for k, v in value.items()
        }
    if isinstance(value, (str, bytes)):
        text = value.decode("utf-8", "replace") if isinstance(value, bytes) else value
        return redact_text(text)
    if isinstance(value, Sequence):
        return [redact(item, _depth=_depth + 1) for item in value]
    return value


def mask_secret(value: str | None, *, keep: int = 0) -> str:
    """Render a secret for human troubleshooting without disclosing it."""
    if not value:
        return MASK
    if keep <= 0 or len(value) <= keep:
        return MASK
    return f"{MASK}…{value[-keep:]}"


def redact_email(address: str | None) -> str:
    """Pseudonymise an address for audit metadata: ``a***@example.com``."""
    if not address or "@" not in address:
        return MASK
    local, _, domain = address.partition("@")
    head = local[0] if local else ""
    return f"{head}***@{domain}"
