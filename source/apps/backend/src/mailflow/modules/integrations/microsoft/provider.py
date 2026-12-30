"""Adapter selection.

``MAILFLOW_MICROSOFT_MODE`` decides which implementation of the ports is used:

``disabled``
    No adapters at all. Every connection endpoint answers
    ``integration_not_configured``. This is the default, and it is the reason the
    application starts and runs perfectly well without any Microsoft credentials.

``mock``
    The in-memory adapter from :mod:`.mock`. Used by the test-suite and for
    demonstrating the flow without touching a real directory.

``live``
    The real Graph adapters, which additionally require a client id and secret.

The mock backend is process-global on purpose: a test (or a demo) seeds it once
and every request in that process sees the same simulated organisation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from mailflow.core.config import Settings
from mailflow.core.logging import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class MicrosoftAdapters:
    """The three ports the connection flow and the sync engine need."""

    auth: Any
    graph: Any
    messages: Any


_mock_backend: Any | None = None
_mock_adapters: MicrosoftAdapters | None = None


def set_mock_adapters(adapters: MicrosoftAdapters | None, backend: Any | None = None) -> None:
    """Install a prepared mock (test hook)."""
    global _mock_adapters, _mock_backend
    _mock_adapters = adapters
    _mock_backend = backend


def get_mock_backend() -> Any | None:
    return _mock_backend


def build_adapters(settings: Settings) -> MicrosoftAdapters | None:
    """Return the adapters for the configured mode, or ``None`` when disabled."""
    if settings.microsoft_mode == "disabled":
        return None

    if settings.microsoft_mode == "mock":
        if _mock_adapters is not None:
            return _mock_adapters
        # A mock that nobody seeded is an empty but consistent organisation.
        from mailflow.modules.integrations.microsoft.mock import (
            MockMicrosoftAuthProvider,
            MockMicrosoftBackend,
            MockMicrosoftGraphClient,
        )

        # Genuine in-memory adapter populated with explicitly fictitious records.
        from dataclasses import replace
        from datetime import UTC, datetime, timedelta
        from mailflow.modules.integrations.microsoft.mock import MockMailboxState, MockTenantState, build_message
        from mailflow.modules.integrations.microsoft.ports import GraphMailbox, GraphFolder, GraphAttachment, MicrosoftIdentity

        backend = MockMicrosoftBackend()
        tenant_id = "00000000-0000-4000-8000-000000000000"
        address = "demo@example.invalid"
        identity = MicrosoftIdentity("demo-account", address, "Fictional Demo Account", address, tenant_id)
        mailbox = MockMailboxState(
            mailbox=GraphMailbox("demo-mailbox", address, "Fiktives Demo-Postfach"),
            folders=[GraphFolder("inbox", "Inbox", "inbox")],
        )
        now = datetime.now(UTC)
        payload = b"FICTITIOUS DEMO - no real invoice. Example project, document reference DEMO-001. Total 120.00 EUR."
        attachment = GraphAttachment("demo-attachment", "Demo-Dokument.txt", "text/plain", len(payload))
        for msg in [
            build_message(subject="Fiktiver Beleg DEMO-001", sender_address="supplier@example.invalid", received_at=now-timedelta(hours=1), body="Fiktive Demo-Unterlage. Keine echte Rechnung.", microsoft_message_id="demo-001", to_recipients=(address,), has_attachments=True, attachments=(attachment,)),
            build_message(subject="Fiktive Projektnotiz", sender_address="colleague@example.invalid", received_at=now, body="Beispielnotiz fuer eine lokale Simulation.", microsoft_message_id="demo-002", to_recipients=(address,)),
        ]:
            mailbox.apply_change(replace(msg, web_link=None))
        state = MockTenantState(tenant_id, identity)
        state.mailboxes[mailbox.mailbox.microsoft_mailbox_id] = mailbox
        backend.add_tenant(state)
        graph = MockMicrosoftGraphClient(backend)
        graph.set_attachment_bytes("demo-attachment", payload)
        adapters = MicrosoftAdapters(
            auth=MockMicrosoftAuthProvider(
                backend, microsoft_tenant_id="00000000-0000-4000-8000-000000000000"
            ),
            graph=graph,
            messages=graph,
        )
        set_mock_adapters(adapters, backend)
        return adapters

    raise ValueError("Live Microsoft Graph is disabled in the source demo")
