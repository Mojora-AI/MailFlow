"""Microsoft Graph error classification.

Graph reports a lot of different failures. What the sync engine actually needs to
know is three things: is it worth retrying, how long to wait, and does the
connection need human attention. This module reduces every failure to those, and
to a stable, non-sensitive ``code`` that is safe to store and to show.

Nothing here ever carries a Graph response body forward - a body can contain mail
content or a token.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class FailureKind(StrEnum):
    #: Worth retrying after a wait: throttling or a transient server error.
    transient = "transient"
    #: The credential must be refreshed or renewed.
    authentication = "authentication"
    #: Consent is missing or was revoked. A human has to act.
    authorization = "authorization"
    #: The resource is gone. Retrying will not help.
    not_found = "not_found"
    #: The delta token is no longer usable; a full resync is required.
    resync_required = "resync_required"
    #: Anything else. Fail the run, do not retry.
    permanent = "permanent"


@dataclass(frozen=True, slots=True)
class GraphFailure:
    kind: FailureKind
    code: str
    retry_after_seconds: int | None = None
    #: A short, human readable sentence. Never a raw Graph message.
    message: str = ""

    @property
    def retryable(self) -> bool:
        return self.kind is FailureKind.transient


class GraphApiError(Exception):
    """A classified Graph failure.

    ``__str__`` renders only the classification, so an accidental log line or a
    traceback cannot leak a response body.
    """

    def __init__(
        self,
        status_code: int,
        code: str,
        *,
        kind: FailureKind | None = None,
        retry_after: int | None = None,
        message: str | None = None,
    ) -> None:
        self.status_code = status_code
        self.code = code
        self.kind = kind or classify(status_code, code).kind
        self.retry_after = retry_after
        self.safe_message = message or SAFE_MESSAGES.get(self.kind, "Microsoft Graph error.")
        super().__init__(f"graph {status_code} {code}")

    def __str__(self) -> str:
        return f"graph {self.status_code} {self.code}"

    __repr__ = __str__

    def as_failure(self) -> GraphFailure:
        return GraphFailure(
            kind=self.kind,
            code=self.code,
            retry_after_seconds=self.retry_after,
            message=self.safe_message,
        )


SAFE_MESSAGES: dict[FailureKind, str] = {
    FailureKind.transient: "Microsoft 365 is temporarily unavailable or throttling requests.",
    FailureKind.authentication: "The Microsoft access token expired and had to be renewed.",
    FailureKind.authorization: (
        "Microsoft 365 refused the request. The connection may need to be re-authorised, "
        "or the required read permission was not granted."
    ),
    FailureKind.not_found: "The mailbox or folder no longer exists in Microsoft 365.",
    FailureKind.resync_required: (
        "The incremental synchronisation token expired. A bounded full import will run instead."
    ),
    FailureKind.permanent: "Microsoft 365 reported an error that will not resolve by retrying.",
}

#: Graph error codes that mean "the grant is gone", regardless of status.
_INVALID_GRANT_CODES = frozenset(
    {
        "invalid_grant",
        "interaction_required",
        "consent_required",
        "invalid_client",
        "unauthorized_client",
    }
)


def classify(status_code: int, code: str = "") -> GraphFailure:
    normalized = (code or "").strip()
    lowered = normalized.lower()

    if lowered in _INVALID_GRANT_CODES:
        return GraphFailure(
            kind=FailureKind.authorization,
            code=normalized or "invalid_grant",
            message=SAFE_MESSAGES[FailureKind.authorization],
        )

    if status_code == 401:
        return GraphFailure(
            kind=FailureKind.authentication,
            code=normalized or "unauthenticated",
            message=SAFE_MESSAGES[FailureKind.authentication],
        )
    if status_code == 403:
        return GraphFailure(
            kind=FailureKind.authorization,
            code=normalized or "forbidden",
            message=SAFE_MESSAGES[FailureKind.authorization],
        )
    if status_code == 404:
        return GraphFailure(
            kind=FailureKind.not_found,
            code=normalized or "not_found",
            message=SAFE_MESSAGES[FailureKind.not_found],
        )
    if status_code == 410 or lowered in {"resyncrequired", "syncstatenotfound"}:
        return GraphFailure(
            kind=FailureKind.resync_required,
            code=normalized or "resync_required",
            message=SAFE_MESSAGES[FailureKind.resync_required],
        )
    if status_code == 429:
        return GraphFailure(
            kind=FailureKind.transient,
            code=normalized or "too_many_requests",
            message=SAFE_MESSAGES[FailureKind.transient],
        )
    if status_code >= 500:
        return GraphFailure(
            kind=FailureKind.transient,
            code=normalized or f"server_error_{status_code}",
            message=SAFE_MESSAGES[FailureKind.transient],
        )
    if status_code == 0:
        # Our own convention for a transport failure: no response was received.
        return GraphFailure(
            kind=FailureKind.transient,
            code=normalized or "network_error",
            message="Microsoft 365 could not be reached.",
        )

    return GraphFailure(
        kind=FailureKind.permanent,
        code=normalized or f"http_{status_code}",
        message=SAFE_MESSAGES[FailureKind.permanent],
    )


def parse_retry_after(value: str | None, *, maximum: int = 300) -> int | None:
    """Interpret a ``Retry-After`` header.

    Only the delta-seconds form is honoured. An HTTP-date would require trusting
    the server's clock against ours, and a wrong answer there means either
    hammering a throttled endpoint or stalling for hours - neither is acceptable,
    so the caller falls back to its own backoff instead.
    """
    if not value:
        return None
    try:
        seconds = int(value.strip())
    except ValueError:
        return None
    if seconds < 0:
        return None
    return min(seconds, maximum)
