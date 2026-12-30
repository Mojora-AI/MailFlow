"""Hexagonal ports for the Microsoft 365 integration.

Nothing in this module talks to Microsoft.  These are the contracts that the
application core depends on; adapters (live Graph, mock, future SharePoint) are
plugged in behind them.  ADR-0004 explains why the integration is an adapter
rather than a set of calls scattered through the services.

Sprint 1 ships the ports plus a mock adapter only.  No live adapter is wired
into any production path.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol, runtime_checkable


# --------------------------------------------------------------------------- #
# Data transfer objects
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class AuthorizationRequest:
    """Everything needed to send a user to the Microsoft consent screen."""

    authorization_url: str
    state: str
    nonce: str
    code_verifier: str
    scopes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TokenSet:
    """Result of a token endpoint call.

    Deliberately not a pydantic model and deliberately never serialised into an
    API response.  ``__repr__`` is overridden so an accidental log line or a
    traceback cannot print the tokens.
    """

    access_token: str
    refresh_token: str | None
    expires_at: datetime
    granted_scopes: tuple[str, ...]
    token_type: str = "Bearer"  # noqa: S105 - a type name, not a credential
    id_token_claims: dict[str, object] = field(default_factory=dict)

    def __repr__(self) -> str:
        return (
            f"TokenSet(expires_at={self.expires_at.isoformat()}, "
            f"granted_scopes={self.granted_scopes}, access_token=[redacted], "
            "refresh_token=[redacted])"
        )

    __str__ = __repr__


@dataclass(frozen=True, slots=True)
class MicrosoftIdentity:
    """The signed-in Microsoft account and its organisation."""

    account_id: str
    user_principal_name: str | None
    display_name: str | None
    mail: str | None
    microsoft_tenant_id: str | None


@dataclass(frozen=True, slots=True)
class GraphMailbox:
    microsoft_mailbox_id: str
    address: str
    display_name: str | None
    mailbox_type: str = "user"


@dataclass(frozen=True, slots=True)
class GraphFolder:
    microsoft_folder_id: str
    display_name: str
    folder_type: str = "other"
    total_item_count: int | None = None


@dataclass(frozen=True, slots=True)
class GraphAttachment:
    microsoft_attachment_id: str
    name: str
    content_type: str | None
    size: int
    is_inline: bool = False
    content_id: str | None = None
    attachment_type: str = "file"


@dataclass(frozen=True, slots=True)
class GraphMessage:
    microsoft_message_id: str
    internet_message_id: str | None
    conversation_id: str | None
    parent_folder_id: str | None
    subject: str | None
    sender_name: str | None
    sender_address: str | None
    to_recipients: tuple[str, ...]
    cc_recipients: tuple[str, ...]
    received_at: datetime | None
    sent_at: datetime | None
    importance: str | None
    has_attachments: bool
    body_content_type: str | None
    body: str | None
    body_preview: str | None
    is_read: bool
    web_link: str | None
    change_key: str | None
    last_modified_at: datetime | None
    attachments: tuple[GraphAttachment, ...] = ()
    removed: bool = False


@dataclass(frozen=True, slots=True)
class MessagePage:
    """One page of a list or delta response."""

    messages: tuple[GraphMessage, ...]
    next_link: str | None = None
    delta_link: str | None = None


# --------------------------------------------------------------------------- #
# Ports
# --------------------------------------------------------------------------- #
@runtime_checkable
class MicrosoftAuthProvider(Protocol):
    """OAuth 2.0 authorization-code flow with PKCE.

    ``state``, ``nonce`` and ``code_challenge`` are supplied by the caller: they
    belong to the server-side state record, so no adapter holds security-relevant
    state of its own.
    """

    def build_authorization_request(
        self,
        *,
        redirect_uri: str,
        scopes: tuple[str, ...],
        login_hint: str | None = None,
        state: str | None = None,
        nonce: str | None = None,
        code_challenge: str | None = None,
    ) -> AuthorizationRequest: ...

    async def exchange_code(
        self, *, code: str, code_verifier: str, redirect_uri: str
    ) -> TokenSet: ...

    async def refresh(self, *, refresh_token: str, scopes: tuple[str, ...]) -> TokenSet: ...


@runtime_checkable
class MicrosoftGraphClient(Protocol):
    """Read-only Microsoft Graph surface used by this application."""

    async def get_identity(self, *, access_token: str) -> MicrosoftIdentity: ...

    async def list_mailboxes(self, *, access_token: str) -> tuple[GraphMailbox, ...]: ...

    async def list_folders(
        self, *, access_token: str, mailbox_id: str
    ) -> tuple[GraphFolder, ...]: ...

    async def list_attachments(
        self, *, access_token: str, mailbox_id: str, message_id: str
    ) -> tuple[GraphAttachment, ...]: ...


@runtime_checkable
class MailMessageProvider(Protocol):
    """Message retrieval, including delta based incremental synchronisation."""

    async def list_messages(
        self,
        *,
        access_token: str,
        mailbox_id: str,
        folder_id: str,
        received_after: datetime | None = None,
        page_size: int = 50,
    ) -> MessagePage: ...

    async def follow_link(self, *, access_token: str, link: str) -> MessagePage: ...

    async def start_delta(
        self, *, access_token: str, mailbox_id: str, folder_id: str, page_size: int = 50
    ) -> MessagePage: ...

    async def download_attachment(
        self,
        *,
        access_token: str,
        mailbox_id: str,
        message_id: str,
        attachment_id: str,
        max_bytes: int,
    ) -> bytes: ...


@runtime_checkable
class MailboxSubscriptionService(Protocol):
    """Graph change notifications.

    Not used before the webhook sprint.  The port exists so that the sync engine
    can be driven by either polling or notifications without changing callers.
    """

    async def create_subscription(
        self, *, access_token: str, mailbox_id: str, resource: str, notification_url: str
    ) -> str: ...

    async def renew_subscription(
        self, *, access_token: str, subscription_id: str
    ) -> datetime: ...

    async def delete_subscription(self, *, access_token: str, subscription_id: str) -> None: ...

    def validate_notification(self, *, client_state: str, received_state: str) -> bool: ...


@runtime_checkable
class MicrosoftFileStorageProvider(Protocol):
    """SharePoint / OneDrive target selection.

    **Read-only placeholder.**  No implementation in this repository writes to
    SharePoint or OneDrive, and no write scope is requested anywhere.  The port is
    declared now so the archiving sprint has a contract to implement against.
    """

    async def list_drives(self, *, access_token: str, site_id: str | None = None) -> tuple[
        dict[str, str], ...
    ]: ...

    async def resolve_folder(
        self, *, access_token: str, drive_id: str, path: str
    ) -> dict[str, str]: ...
