"""Password hashing, opaque secret generation and JWT handling."""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from argon2.low_level import Type

from mailflow.core.config import Settings

# Parameters follow the OWASP Password Storage Cheat Sheet recommendation for
# Argon2id (m=19 MiB, t=2, p=1) which is a good balance for an interactive login.
_hasher = PasswordHasher(
    time_cost=2,
    memory_cost=19456,
    parallelism=1,
    hash_len=32,
    salt_len=16,
    type=Type.ID,
)

#: A syntactically valid Argon2id hash of a random value.  Verified against when
#: the account does not exist so that the response time does not disclose whether
#: an email address is registered.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(32))

TOKEN_BYTES = 32


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    """Constant-ish time verification that also runs for unknown accounts."""
    if not password_hash:
        # Burn the same amount of CPU as a real verification would, so that the
        # response time does not reveal whether the account exists.
        with contextlib.suppress(VerifyMismatchError, VerificationError, InvalidHashError):
            _hasher.verify(_DUMMY_HASH, password)
        return False
    try:
        _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False
    return True


def needs_rehash(password_hash: str) -> bool:
    try:
        return _hasher.check_needs_rehash(password_hash)
    except InvalidHashError:
        return True


def generate_opaque_token() -> str:
    """A high entropy, url-safe secret handed to a client exactly once."""
    return secrets.token_urlsafe(TOKEN_BYTES)


def hash_opaque_token(token: str) -> str:
    """Store only the digest: a database dump must not yield usable tokens."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def constant_time_equals(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def utcnow() -> datetime:
    return datetime.now(UTC)


class TokenError(Exception):
    """Raised when an access token is missing, malformed, expired or forged."""


def encode_access_token(
    settings: Settings,
    *,
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    tenant_id: uuid.UUID | None,
    role: str | None,
    is_platform_admin: bool,
) -> tuple[str, int]:
    """Return ``(jwt, expires_in_seconds)``."""
    now = utcnow()
    expires_at = now + timedelta(seconds=settings.access_token_ttl_seconds)
    claims: dict[str, Any] = {
        "iss": settings.jwt_issuer,
        "sub": str(user_id),
        "sid": str(session_id),
        "jti": uuid.uuid4().hex,
        "typ": "access",
        "iat": int(now.timestamp()),
        "nbf": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
        "tid": str(tenant_id) if tenant_id else None,
        "role": role,
        "pa": is_platform_admin,
    }
    token = jwt.encode(claims, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    return token, settings.access_token_ttl_seconds


def decode_access_token(settings: Settings, token: str) -> dict[str, Any]:
    try:
        claims: dict[str, Any] = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            issuer=settings.jwt_issuer,
            options={"require": ["exp", "iat", "sub", "iss"]},
        )
    except jwt.PyJWTError as exc:
        raise TokenError(str(type(exc).__name__)) from exc
    if claims.get("typ") != "access":
        raise TokenError("wrong token type")
    return claims
