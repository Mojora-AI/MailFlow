"""OAuth state handling and scope validation.

The security of the whole connection flow rests on one idea: **the callback tells
us nothing we trust.** It carries a `code` and a `state`, and the `state` is only
a lookup key. Tenant, user, PKCE verifier, nonce and redirect URI all come back
from a server-side row that was written before the browser left.

That is what makes "a callback cannot be redirected to another tenant" a
structural property rather than a check someone might forget.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.core.config import Settings
from mailflow.core.correlation import current_correlation_id
from mailflow.core.crypto import CredentialCipher, CryptoError
from mailflow.core.logging import get_logger
from mailflow.core.security import constant_time_equals
from mailflow.modules.integrations.microsoft.models import OAuthState

logger = get_logger(__name__)

STATE_BYTES = 32
VERIFIER_BYTES = 48
NONCE_BYTES = 16


class OAuthStateError(Exception):
    """Raised when a state cannot be created or validated.

    ``code`` is a stable classification for the audit trail; the message is safe
    to show to an administrator.
    """

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True, slots=True)
class IssuedState:
    """What the caller needs after a state has been created."""

    state: str
    nonce: str
    code_verifier: str
    code_challenge: str
    record_id: uuid.UUID

    def __repr__(self) -> str:  # pragma: no cover - never render the secrets
        return f"IssuedState(record_id={self.record_id}, state=[redacted])"

    __str__ = __repr__


@dataclass(frozen=True, slots=True)
class ResolvedState:
    """The trusted binding recovered from a callback."""

    record: OAuthState
    code_verifier: str

    def __repr__(self) -> str:  # pragma: no cover - never render the verifier
        return f"ResolvedState(tenant_id={self.record.tenant_id}, user_id={self.record.user_id})"

    __str__ = __repr__


def hash_state(state: str) -> str:
    return hashlib.sha256(state.encode("utf-8")).hexdigest()


def make_code_challenge(verifier: str) -> str:
    """PKCE S256 challenge: base64url(sha256(verifier)) without padding."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def _verifier_context(state_hash: str) -> str:
    return f"microsoft-oauth-state:{state_hash}"


class OAuthStateStore:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self.cipher = CredentialCipher(settings.credential_encryption_key)

    async def issue(
        self,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        connection_id: uuid.UUID | None,
        redirect_uri: str,
        scopes: tuple[str, ...],
    ) -> IssuedState:
        state = secrets.token_urlsafe(STATE_BYTES)
        verifier = secrets.token_urlsafe(VERIFIER_BYTES)
        nonce = secrets.token_urlsafe(NONCE_BYTES)
        digest = hash_state(state)
        now = datetime.now(UTC)

        envelope = self.cipher.encrypt(verifier, context=_verifier_context(digest))
        record = OAuthState(
            state_hash=digest,
            tenant_id=tenant_id,
            user_id=user_id,
            connection_id=connection_id,
            code_verifier_encrypted=envelope.payload,
            nonce=nonce,
            redirect_uri=redirect_uri,
            requested_scopes=list(scopes),
            created_at=now,
            expires_at=now + timedelta(seconds=self.settings.microsoft_oauth_state_ttl_seconds),
            correlation_id=current_correlation_id(),
        )
        self.session.add(record)
        await self.session.flush()

        return IssuedState(
            state=state,
            nonce=nonce,
            code_verifier=verifier,
            code_challenge=make_code_challenge(verifier),
            record_id=record.id,
        )

    async def peek(self, state: str) -> OAuthState:
        """Look up a state without consuming it.

        The callback arrives without a session, so the tenant context has to be
        built *before* the state can be consumed - and the tenant can only come
        from this row. Peeking does not validate expiry or replay; :meth:`consume`
        does that, and it is what actually authorises the exchange.
        """
        if not state or len(state) > 512:
            raise OAuthStateError("invalid_state", "The authorization state is invalid.")
        result = await self.session.execute(
            select(OAuthState).where(OAuthState.state_hash == hash_state(state))
        )
        record = result.scalar_one_or_none()
        if record is None:
            raise OAuthStateError("unknown_state", "The authorization state is invalid.")
        return record

    async def consume(self, state: str) -> ResolvedState:
        """Resolve a callback state exactly once.

        Every failure mode raises the same shape of error with a distinct code, so
        the audit trail can tell "expired" from "replayed" while the caller's
        response stays uniform.
        """
        if not state or len(state) > 512:
            raise OAuthStateError("invalid_state", "The authorization state is invalid.")

        digest = hash_state(state)
        result = await self.session.execute(
            select(OAuthState).where(OAuthState.state_hash == digest)
        )
        record = result.scalar_one_or_none()
        if record is None:
            raise OAuthStateError("unknown_state", "The authorization state is invalid.")

        # Defence in depth: the lookup already used the digest, but comparing it
        # again in constant time keeps the property explicit if the query changes.
        if not constant_time_equals(record.state_hash, digest):  # pragma: no cover
            raise OAuthStateError("invalid_state", "The authorization state is invalid.")

        now = datetime.now(UTC)
        if record.consumed_at is not None:
            logger.warning(
                "oauth state replay detected",
                extra={"tenant_id": str(record.tenant_id), "error_code": "state_replayed"},
            )
            raise OAuthStateError("state_replayed", "The authorization state was already used.")
        if record.expires_at <= now:
            raise OAuthStateError("state_expired", "The authorization request expired.")

        try:
            verifier = self.cipher.decrypt(
                record.code_verifier_encrypted, context=_verifier_context(digest)
            )
        except CryptoError as exc:
            raise OAuthStateError(
                "state_unreadable", "The authorization request could not be verified."
            ) from exc

        record.consumed_at = now
        await self.session.flush()
        return ResolvedState(record=record, code_verifier=verifier)

    async def purge_expired(self, *, now: datetime | None = None) -> int:
        """Housekeeping: expired states are useless and should not linger."""
        cutoff = now or datetime.now(UTC)
        result = await self.session.execute(
            delete(OAuthState).where(OAuthState.expires_at <= cutoff)
        )
        return int(result.rowcount or 0)  # type: ignore[attr-defined]


# --------------------------------------------------------------------------- #
# Scope validation
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class ScopeVerdict:
    granted: tuple[str, ...]
    missing: tuple[str, ...]
    forbidden: tuple[str, ...]

    @property
    def acceptable(self) -> bool:
        return not self.missing and not self.forbidden


#: Scopes Microsoft returns that are not worth demanding back verbatim - the
#: directory may normalise or expand them.
_IGNORED_WHEN_MISSING = frozenset({"openid", "profile", "email", "offline_access"})


def validate_scopes(
    granted: tuple[str, ...], required: tuple[str, ...], forbidden: frozenset[str]
) -> ScopeVerdict:
    """Compare what Microsoft granted with what we asked for.

    Two failure directions matter and they are not symmetric:

    * **missing** - the connection would silently not work, or would work until
      the first mail read. Better to refuse it now with a clear message.
    * **forbidden** - we received *more* than we asked for. That is a
      misconfiguration of the app registration, and continuing would mean holding
      a token with write access to a customer's mailbox. Refuse.
    """
    granted_normalised = {scope.strip() for scope in granted if scope.strip()}
    # Graph returns fully qualified scopes such as
    # "https://graph.microsoft.com/Mail.Read"; compare on the last segment.
    short = {scope.rsplit("/", 1)[-1] for scope in granted_normalised}

    missing = tuple(
        scope
        for scope in required
        if scope not in short and scope not in _IGNORED_WHEN_MISSING
    )
    forbidden_found = tuple(sorted(short & forbidden))

    return ScopeVerdict(
        granted=tuple(sorted(granted_normalised)),
        missing=missing,
        forbidden=forbidden_found,
    )
