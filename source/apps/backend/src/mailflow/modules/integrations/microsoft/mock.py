"""In-memory Microsoft adapters used by tests and by ``MAILFLOW_MICROSOFT_MODE=mock``.

The mock is not a stub that returns empty lists: it models the parts of Graph
that actually cause bugs - pagination, delta links, throttling with
``Retry-After``, expired access tokens and permanently invalid refresh tokens.
Anything the sync engine must survive in production is reproducible here.

It never performs network I/O and it holds no real credential.
"""

from __future__ import annotations

import secrets
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

from mailflow.modules.integrations.microsoft.errors import GraphApiError
from mailflow.modules.integrations.microsoft.ports import (
    AuthorizationRequest,
    GraphAttachment,
    GraphFolder,
    GraphMailbox,
    GraphMessage,
    MessagePage,
    MicrosoftIdentity,
    TokenSet,
)

#: The mock raises the *real* error type, so the sync engine's handling is
#: exercised rather than a parallel code path that only exists in tests.
MockGraphError = GraphApiError


@dataclass
class MockMailboxState:
    """One simulated mailbox.

    Graph exposes two different things and conflating them produces tests that
    pass while the real integration breaks, so the mock keeps them apart:

    * ``messages`` - the *current snapshot* of a folder, what a plain list query
      returns;
    * ``changes`` - an append-only *change log*, what the delta feed replays. A
      delta cursor is a position in this log, so a modified or deleted item is
      re-delivered because it is appended again, not because it moved.
    """

    mailbox: GraphMailbox
    folders: list[GraphFolder] = field(default_factory=list)
    messages: dict[str, list[GraphMessage]] = field(default_factory=lambda: defaultdict(list))
    changes: dict[str, list[GraphMessage]] = field(default_factory=lambda: defaultdict(list))

    def apply_change(self, message: GraphMessage, *, folder_id: str = "inbox") -> None:
        """Model a create, update or delete at the source."""
        snapshot = self.messages.setdefault(folder_id, [])
        for index, existing in enumerate(snapshot):
            if existing.microsoft_message_id == message.microsoft_message_id:
                if message.removed:
                    del snapshot[index]
                else:
                    snapshot[index] = message
                break
        else:
            if not message.removed:
                snapshot.append(message)

        self.changes.setdefault(folder_id, []).append(message)


@dataclass
class MockTenantState:
    """One simulated Microsoft organisation."""

    microsoft_tenant_id: str
    identity: MicrosoftIdentity
    mailboxes: dict[str, MockMailboxState] = field(default_factory=dict)
    granted_scopes: tuple[str, ...] = ("openid", "profile", "offline_access", "User.Read",
                                       "Mail.Read")


class MockMicrosoftBackend:
    """Shared state behind the mock auth provider and the mock Graph client."""

    def __init__(self) -> None:
        self.tenants: dict[str, MockTenantState] = {}
        #: authorization code -> (microsoft tenant id, code_verifier expectation)
        #: code -> (tenant, expected PKCE verifier, id_token claims)
        self._codes: dict[str, tuple[str, str | None, dict[str, object]]] = {}
        #: access token -> (microsoft tenant id, expiry)
        self._access_tokens: dict[str, tuple[str, datetime]] = {}
        #: refresh token -> microsoft tenant id
        self._refresh_tokens: dict[str, str] = {}
        self.invalid_refresh_tokens: set[str] = set()
        #: number of remaining 429 responses to emit before succeeding
        self.throttle_responses: int = 0
        self.retry_after_seconds: int = 1
        #: force the next Graph call to fail with this error
        self.next_error: MockGraphError | None = None
        self.calls: list[str] = []
        #: every mutation attempt is recorded so tests can assert read-only-ness
        self.write_attempts: list[str] = []

    # ---- setup helpers -----------------------------------------------------
    def add_tenant(self, state: MockTenantState) -> MockTenantState:
        self.tenants[state.microsoft_tenant_id] = state
        return state

    def issue_tokens(
        self, microsoft_tenant_id: str, *, ttl_seconds: int = 3600
    ) -> tuple[str, str]:
        access = f"mock-access-{secrets.token_urlsafe(12)}"
        refresh = f"mock-refresh-{secrets.token_urlsafe(12)}"
        self._access_tokens[access] = (
            microsoft_tenant_id,
            datetime.now(UTC) + timedelta(seconds=ttl_seconds),
        )
        self._refresh_tokens[refresh] = microsoft_tenant_id
        return access, refresh

    def expire_access_token(self, access_token: str) -> None:
        if access_token in self._access_tokens:
            tenant_id, _ = self._access_tokens[access_token]
            self._access_tokens[access_token] = (tenant_id, datetime.now(UTC) - timedelta(1))

    def resolve(self, access_token: str) -> MockTenantState:
        entry = self._access_tokens.get(access_token)
        if entry is None:
            raise MockGraphError(401, "InvalidAuthenticationToken")
        tenant_id, expires_at = entry
        if expires_at <= datetime.now(UTC):
            raise MockGraphError(401, "InvalidAuthenticationToken")
        return self.tenants[tenant_id]

    def _guard(self, call: str) -> None:
        self.calls.append(call)
        if self.next_error is not None:
            error, self.next_error = self.next_error, None
            raise error
        if self.throttle_responses > 0:
            self.throttle_responses -= 1
            raise MockGraphError(429, "TooManyRequests", retry_after=self.retry_after_seconds)


class MockMicrosoftAuthProvider:
    """Implements :class:`~...ports.MicrosoftAuthProvider`."""

    def __init__(self, backend: MockMicrosoftBackend, *, microsoft_tenant_id: str) -> None:
        self.backend = backend
        self.microsoft_tenant_id = microsoft_tenant_id
        self.issued_codes: list[str] = []
        #: Every PKCE verifier the caller presented, so a test can assert that one
        #: was sent and that it matches the challenge in the authorization URL.
        self.received_verifiers: list[str] = []
        self.authorization_urls: list[str] = []
        #: The nonce of the most recent authorization request. A code issued
        #: afterwards answers that request, exactly as Microsoft would.
        self.last_nonce: str | None = None

    def build_authorization_request(
        self,
        *,
        redirect_uri: str,
        scopes: tuple[str, ...],
        login_hint: str | None = None,
        state: str | None = None,
        nonce: str | None = None,
        code_challenge: str | None = None,
    ) -> AuthorizationRequest:
        state = state or secrets.token_urlsafe(32)
        nonce = nonce or secrets.token_urlsafe(16)
        query = urlencode(
            {
                "client_id": "mock-client-id",
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "scope": " ".join(scopes),
                "state": state,
                "nonce": nonce,
                "code_challenge": code_challenge or "",
                "code_challenge_method": "S256",
            }
        )
        url = f"https://login.microsoftonline.test/authorize?{query}"
        self.authorization_urls.append(url)
        self.last_nonce = nonce
        return AuthorizationRequest(
            authorization_url=url,
            state=state,
            nonce=nonce,
            code_verifier="",
            scopes=scopes,
        )

    def issue_code(
        self,
        *,
        code_verifier: str | None = None,
        microsoft_tenant_id: str | None = None,
        nonce: str | None = None,
        id_token_claims: dict[str, object] | None = None,
    ) -> str:
        """Simulate Microsoft handing an authorization code to the browser.

        ``microsoft_tenant_id`` lets one mock serve several simulated
        organisations, which is what a two-tenant isolation test needs.
        ``code_verifier`` pins the expected PKCE verifier when a test wants to
        prove the exchange actually validates it.

        The exchange answers with the claims of a verified ``id_token``: the
        tenant, and the nonce of the authorization request this code answers
        (the latest one unless ``nonce`` says otherwise). ``id_token_claims``
        replaces them wholesale - ``{}`` simulates a response without one.
        """
        code = f"mock-code-{secrets.token_urlsafe(8)}"
        tenant = microsoft_tenant_id or self.microsoft_tenant_id
        if id_token_claims is None:
            now = int(datetime.now(UTC).timestamp())
            id_token_claims = {
                "iss": f"https://login.microsoftonline.com/{tenant}/v2.0",
                "aud": "mock-client-id",
                "tid": tenant,
                "nonce": nonce if nonce is not None else (self.last_nonce or ""),
                "iat": now,
                "exp": now + 3600,
            }
        self.backend._codes[code] = (tenant, code_verifier, dict(id_token_claims))
        self.issued_codes.append(code)
        return code

    async def exchange_code(
        self, *, code: str, code_verifier: str, redirect_uri: str
    ) -> TokenSet:
        self.received_verifiers.append(code_verifier)
        entry = self.backend._codes.pop(code, None)
        if entry is None:
            raise MockGraphError(400, "invalid_grant")
        tenant_id, expected_verifier, claims = entry
        if expected_verifier is not None and expected_verifier != code_verifier:
            raise MockGraphError(400, "invalid_grant")
        access, refresh = self.backend.issue_tokens(tenant_id)
        state = self.backend.tenants[tenant_id]
        return TokenSet(
            access_token=access,
            refresh_token=refresh,
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            granted_scopes=state.granted_scopes,
            id_token_claims=claims,
        )

    async def refresh(self, *, refresh_token: str, scopes: tuple[str, ...]) -> TokenSet:
        if refresh_token in self.backend.invalid_refresh_tokens:
            raise MockGraphError(400, "invalid_grant")
        tenant_id = self.backend._refresh_tokens.get(refresh_token)
        if tenant_id is None:
            raise MockGraphError(400, "invalid_grant")
        access, new_refresh = self.backend.issue_tokens(tenant_id)
        # Microsoft rotates refresh tokens; the old one stops working.
        self.backend._refresh_tokens.pop(refresh_token, None)
        self.backend.invalid_refresh_tokens.add(refresh_token)
        state = self.backend.tenants[tenant_id]
        return TokenSet(
            access_token=access,
            refresh_token=new_refresh,
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            granted_scopes=state.granted_scopes,
        )


class MockMicrosoftGraphClient:
    """Implements :class:`~...ports.MicrosoftGraphClient` and
    :class:`~...ports.MailMessageProvider`."""

    def __init__(self, backend: MockMicrosoftBackend, *, page_size: int = 2) -> None:
        self.backend = backend
        self.default_page_size = page_size
        #: continuation token -> (mailbox, folder, offset, kind)
        self._links: dict[str, tuple[str, str, int, str]] = {}
        self._attachment_bytes: dict[str, bytes] = {}

    # ---- identity / structure ---------------------------------------------
    async def get_identity(self, *, access_token: str) -> MicrosoftIdentity:
        state = self.backend.resolve(access_token)
        self.backend._guard("get_identity")
        return state.identity

    async def list_mailboxes(self, *, access_token: str) -> tuple[GraphMailbox, ...]:
        state = self.backend.resolve(access_token)
        self.backend._guard("list_mailboxes")
        return tuple(m.mailbox for m in state.mailboxes.values())

    async def list_folders(
        self, *, access_token: str, mailbox_id: str
    ) -> tuple[GraphFolder, ...]:
        state = self.backend.resolve(access_token)
        self.backend._guard("list_folders")
        mailbox = state.mailboxes.get(mailbox_id)
        if mailbox is None:
            raise MockGraphError(404, "ResourceNotFound")
        return tuple(mailbox.folders)

    # ---- messages ----------------------------------------------------------
    def _page(
        self, tenant: str, mailbox_id: str, folder_id: str, offset: int, kind: str, size: int
    ) -> MessagePage:
        """One page of either the snapshot or the change log.

        ``kind`` is:

        * ``list`` - a plain query over the current snapshot;
        * ``delta_initial`` - the first delta call, which Graph answers with the
          current snapshot and then hands out a delta link;
        * ``delta`` - a continuation, which reads the append-only change log.
        """
        state = self.backend.tenants[tenant]
        mailbox = state.mailboxes.get(mailbox_id)
        if mailbox is None:
            raise MockGraphError(404, "ResourceNotFound")

        source = (
            mailbox.changes.get(folder_id, [])
            if kind == "delta"
            else mailbox.messages.get(folder_id, [])
        )
        window = tuple(source[offset : offset + size])
        end = offset + size

        if end < len(source):
            token = secrets.token_urlsafe(8)
            self._links[token] = (mailbox_id, folder_id, end, kind)
            return MessagePage(
                messages=window,
                next_link=f"https://graph.microsoft.test/next/{token}",
            )

        if kind in {"delta", "delta_initial"}:
            # The delta link always resumes at the *end of the change log*, so a
            # later modification is delivered and an earlier one is not replayed.
            token = secrets.token_urlsafe(8)
            self._links[token] = (
                mailbox_id,
                folder_id,
                len(mailbox.changes.get(folder_id, [])),
                "delta",
            )
            return MessagePage(
                messages=window,
                delta_link=f"https://graph.microsoft.test/delta/{token}",
            )

        return MessagePage(messages=window)

    async def list_messages(
        self,
        *,
        access_token: str,
        mailbox_id: str,
        folder_id: str,
        received_after: datetime | None = None,
        page_size: int = 50,
    ) -> MessagePage:
        state = self.backend.resolve(access_token)
        self.backend._guard("list_messages")
        return self._page(
            state.microsoft_tenant_id,
            mailbox_id,
            folder_id,
            0,
            "list",
            min(page_size, self.default_page_size),
        )

    async def start_delta(
        self, *, access_token: str, mailbox_id: str, folder_id: str, page_size: int = 50
    ) -> MessagePage:
        state = self.backend.resolve(access_token)
        self.backend._guard("start_delta")
        return self._page(
            state.microsoft_tenant_id,
            mailbox_id,
            folder_id,
            0,
            "delta_initial",
            min(page_size, self.default_page_size),
        )

    async def follow_link(self, *, access_token: str, link: str) -> MessagePage:
        state = self.backend.resolve(access_token)
        self.backend._guard("follow_link")
        token = link.rsplit("/", 1)[-1]
        entry = self._links.get(token)
        if entry is None:
            # Graph answers 410 when a delta token became invalid.
            raise MockGraphError(410, "resyncRequired")
        mailbox_id, folder_id, offset, kind = entry
        return self._page(
            state.microsoft_tenant_id,
            mailbox_id,
            folder_id,
            offset,
            kind,
            self.default_page_size,
        )

    async def download_attachment(
        self,
        *,
        access_token: str,
        mailbox_id: str,
        message_id: str,
        attachment_id: str,
        max_bytes: int,
    ) -> bytes:
        self.backend.resolve(access_token)
        self.backend._guard("download_attachment")
        payload = self._attachment_bytes.get(attachment_id)
        if payload is None:
            raise MockGraphError(404, "ResourceNotFound")
        if len(payload) > max_bytes:
            raise MockGraphError(413, "PayloadTooLarge")
        return payload

    def set_attachment_bytes(self, attachment_id: str, payload: bytes) -> None:
        self._attachment_bytes[attachment_id] = payload

    async def list_attachments(
        self, *, access_token: str, mailbox_id: str, message_id: str
    ) -> tuple[GraphAttachment, ...]:
        state = self.backend.resolve(access_token)
        self.backend._guard("list_attachments")
        for mailbox in state.mailboxes.values():
            for messages in mailbox.messages.values():
                for message in messages:
                    if message.microsoft_message_id == message_id:
                        return message.attachments
        raise MockGraphError(404, "ResourceNotFound")

    # ---- guardrails --------------------------------------------------------
    def __getattr__(self, name: str) -> object:
        """Record and refuse anything that is not part of the read-only surface.

        If a future change ever calls ``send_mail``, ``move_message`` or similar
        on the mock, the test suite fails loudly instead of silently pretending
        the operation succeeded.  Dunder and private lookups are passed through
        so that normal Python machinery keeps working.
        """
        if name.startswith("_"):
            raise AttributeError(name)
        object.__getattribute__(self, "backend").write_attempts.append(name)
        raise AttributeError(
            f"{name!r} is not available: MailFlow is read-only against Microsoft 365"
        )


def build_message(
    *,
    subject: str,
    sender_address: str,
    received_at: datetime,
    body: str,
    body_content_type: str = "text",
    microsoft_message_id: str | None = None,
    to_recipients: tuple[str, ...] = (),
    cc_recipients: tuple[str, ...] = (),
    has_attachments: bool = False,
    attachments: tuple = (),
    folder_id: str = "inbox",
    is_read: bool = False,
    removed: bool = False,
    change_key: str | None = None,
) -> GraphMessage:
    """Convenience factory for fixtures."""
    message_id = microsoft_message_id or f"msg-{uuid.uuid4().hex[:12]}"
    return GraphMessage(
        microsoft_message_id=message_id,
        internet_message_id=f"<{message_id}@mock.invalid>",
        conversation_id=f"conv-{message_id}",
        parent_folder_id=folder_id,
        subject=subject,
        sender_name=sender_address.split("@")[0],
        sender_address=sender_address,
        to_recipients=to_recipients,
        cc_recipients=cc_recipients,
        received_at=received_at,
        sent_at=received_at,
        importance="normal",
        has_attachments=has_attachments,
        body_content_type=body_content_type,
        body=body,
        body_preview=body[:200],
        is_read=is_read,
        web_link=f"https://outlook.office.test/mail/{message_id}",
        change_key=change_key or f"ck-{message_id}",
        last_modified_at=received_at,
        attachments=attachments,
        removed=removed,
    )
