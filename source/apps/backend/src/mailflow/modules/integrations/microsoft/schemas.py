"""Microsoft integration contracts.

Nothing in this module has a field that could carry a token, a client secret, a
credential reference or a delta link. That is a deliberate property of the
contract, not an omission - and a security test asserts it.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from mailflow.modules.integrations.microsoft.models import ConnectionStatus, ConnectionType


class RequiredScope(BaseModel):
    """A permission MailFlow requests, with the reason it is needed."""

    scope: str
    purpose: str
    write_access: bool = False


class MicrosoftStatusResponse(BaseModel):
    """Deliberately verbose so the UI never has to guess or invent a state."""

    model_config = ConfigDict(from_attributes=True)

    #: Does this installation have a usable Microsoft configuration at all?
    configured: bool
    #: disabled | mock | live
    mode: str
    integration_activated: bool
    status: ConnectionStatus
    connection_id: uuid.UUID | None = None
    connection_type: ConnectionType | None = None
    microsoft_tenant_id: str | None = None
    microsoft_tenant_name: str | None = None
    #: UPN of the account that granted consent - shown so an administrator can
    #: verify *who* authorised the connection.
    microsoft_account: str | None = None
    granted_scopes: list[str] = []
    connected_at: datetime | None = None
    connected_by_user_id: uuid.UUID | None = None
    last_validated_at: datetime | None = None
    expires_at: datetime | None = None
    revoked_at: datetime | None = None
    #: Stable code for the UI; never a raw exception message.
    error_code: str | None = None
    #: What the current user could do next: connect, reconnect, validate, disconnect.
    available_actions: list[str] = []
    required_scopes: list[RequiredScope] = []
    #: Always true in this product. Rendered prominently in the UI.
    read_only: bool = True
    message: str


class StartConnectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Optional UPN pre-filled on the Microsoft sign-in page. Convenience only.
    login_hint: str | None = Field(default=None, max_length=320)


class StartConnectionResponse(BaseModel):
    """The URL the browser must be sent to.

    Returned in the body rather than as a redirect so the SPA can show what is
    about to happen, and so the URL never lands in a browser history entry that
    the API produced.
    """

    authorization_url: str
    connection_id: uuid.UUID
    requested_scopes: list[str]
    expires_in_seconds: int


class MicrosoftMailboxCandidate(BaseModel):
    """A mailbox the connection can reach, before it is configured in MailFlow."""

    microsoft_mailbox_id: str
    address: str
    display_name: str | None = None
    mailbox_type: str = "user"
    #: True when this address is already registered as a MailFlow mailbox.
    already_configured: bool = False
