"""New source-edition guard tests. No network or database connection."""
import pytest
from pydantic import ValidationError
from mailflow.core.config import Settings
from mailflow.modules.integrations.microsoft.provider import build_adapters, get_mock_backend


@pytest.mark.parametrize("overrides", [
    {"microsoft_mode": "live"},
    {"env": "production"},
    {"ocr_mode": "local_ai_core"},
    {"ocr_endpoint": "https://example.invalid/ocr"},
    {"microsoft_client_id": "dummy-real-provider-input"},
    {"microsoft_client_secret": "dummy-real-provider-input"},
    {"automation_worker_enabled": True},
    {"backend_host": "0.0.0.0"},
    {"backend_port": 8130},
    {"database_url": "postgresql+asyncpg://mailflow_demo_app:x@remote.invalid:15440/mailflow_demo"},
    {"database_owner_url": "postgresql+asyncpg://mailflow_demo_owner:x@127.0.0.1:5440/mailflow_demo"},
    {"database_url": "postgresql+asyncpg://mailflow_demo_app:x@127.0.0.1:15440/live_data"},
    {"microsoft_redirect_uri": "https://example.invalid/callback"},
    {"microsoft_graph_base_url": "https://graph.microsoft.com/v1.0"},
    {"credential_store_backend": "external"},
])
def test_unsafe_config_is_rejected(overrides):
    with pytest.raises(ValidationError):
        Settings(**overrides)


def test_only_fictional_messages_in_demo():
    adapters = build_adapters(Settings())
    assert adapters is not None
    backend = get_mock_backend()
    assert backend is not None
    assert len(backend.tenants) == 1
    tenant = next(iter(backend.tenants.values()))
    assert tenant.identity.mail.endswith(".invalid")
    messages = [m for box in tenant.mailboxes.values() for group in box.messages.values() for m in group]
    assert len(messages) == 2
    assert all(m.sender_address.endswith(".invalid") and m.web_link is None for m in messages)


def test_mock_consent_and_mailbox_discovery_are_in_memory():
    import asyncio
    from datetime import UTC, datetime
    from urllib.parse import urlparse, parse_qs

    async def run():
        adapters = build_adapters(Settings())
        assert adapters is not None
        request = adapters.auth.build_authorization_request(
            redirect_uri="http://127.0.0.1:18130/api/v1/integrations/microsoft/callback",
            scopes=("openid", "profile", "offline_access", "User.Read", "Mail.Read"),
            state="synthetic-test-state", nonce="synthetic-test-nonce", code_challenge="synthetic-challenge",
        )
        parsed = parse_qs(urlparse(request.authorization_url).query)
        assert parsed["state"] == ["synthetic-test-state"]
        code = adapters.auth.issue_code(nonce=parsed["nonce"][0])
        token_set = await adapters.auth.exchange_code(code=code, code_verifier="synthetic-verifier", redirect_uri="http://127.0.0.1:18130/api/v1/integrations/microsoft/callback")
        mailbox = await adapters.graph.list_mailboxes(access_token=token_set.access_token)
        assert len(mailbox) == 1 and mailbox[0].address == "demo@example.invalid"
        assert token_set.id_token_claims["nonce"] == "synthetic-test-nonce"
    asyncio.run(run())
