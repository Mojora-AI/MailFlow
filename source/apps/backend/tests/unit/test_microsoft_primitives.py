"""Unit tests for the Microsoft integration primitives.

No database, no network, no clock dependency.
"""

from __future__ import annotations

import base64
import hashlib

import pytest

from mailflow.core.crypto import (
    CredentialCipher,
    CryptoError,
    generate_key,
)
from mailflow.core.redaction import redact
from mailflow.modules.integrations.microsoft.errors import (
    FailureKind,
    GraphApiError,
    classify,
    parse_retry_after,
)
from mailflow.modules.integrations.microsoft.oauth import (
    hash_state,
    make_code_challenge,
    validate_scopes,
)
from mailflow.modules.integrations.microsoft.ports import TokenSet
from mailflow.modules.integrations.microsoft.service import FORBIDDEN_SCOPES, REQUIRED_SCOPES


class TestCredentialCipher:
    @pytest.fixture()
    def cipher(self) -> CredentialCipher:
        return CredentialCipher(generate_key())

    def test_round_trip(self, cipher: CredentialCipher) -> None:
        envelope = cipher.encrypt("a-refresh-token", context="connection:1")
        assert cipher.decrypt(envelope.payload, context="connection:1") == "a-refresh-token"

    def test_ciphertext_does_not_contain_the_plaintext(self, cipher: CredentialCipher) -> None:
        envelope = cipher.encrypt("super-secret-refresh-token", context="c")
        assert "super-secret-refresh-token" not in envelope.payload
        assert "secret" not in repr(envelope)
        assert "secret" not in str(envelope)

    def test_a_wrong_context_cannot_decrypt(self, cipher: CredentialCipher) -> None:
        """A ciphertext moved to another connection's row must not open."""
        envelope = cipher.encrypt("token", context="connection:1")
        with pytest.raises(CryptoError):
            cipher.decrypt(envelope.payload, context="connection:2")

    def test_a_wrong_key_cannot_decrypt(self, cipher: CredentialCipher) -> None:
        envelope = cipher.encrypt("token", context="c")
        other = CredentialCipher(generate_key())
        with pytest.raises(CryptoError):
            other.decrypt(envelope.payload, context="c")

    def test_tampering_is_detected(self, cipher: CredentialCipher) -> None:
        envelope = cipher.encrypt("token", context="c")
        version, nonce, ciphertext = envelope.payload.split(".", 2)
        flipped = ciphertext[:-4] + ("AAAA" if not ciphertext.endswith("AAAA") else "BBBB")
        with pytest.raises(CryptoError):
            cipher.decrypt(f"{version}.{nonce}.{flipped}", context="c")

    def test_each_encryption_uses_a_fresh_nonce(self, cipher: CredentialCipher) -> None:
        first = cipher.encrypt("token", context="c").payload
        second = cipher.encrypt("token", context="c").payload
        assert first != second

    def test_envelope_carries_a_key_version(self, cipher: CredentialCipher) -> None:
        envelope = cipher.encrypt("token", context="c")
        assert envelope.payload.startswith("v1.")
        assert CredentialCipher.envelope_version(envelope.payload) == 1

    def test_a_short_key_is_refused(self) -> None:
        short = base64.urlsafe_b64encode(b"too-short").decode()
        with pytest.raises(CryptoError, match="32 bytes"):
            CredentialCipher(short)

    def test_malformed_envelope_is_refused(self, cipher: CredentialCipher) -> None:
        with pytest.raises(CryptoError):
            cipher.decrypt("not-an-envelope", context="c")

    def test_an_empty_context_is_refused(self, cipher: CredentialCipher) -> None:
        with pytest.raises(CryptoError, match="context"):
            cipher.encrypt("token", context="")


class TestPkceAndState:
    def test_challenge_is_base64url_sha256_without_padding(self) -> None:
        verifier = "a" * 64
        challenge = make_code_challenge(verifier)
        expected = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .decode()
            .rstrip("=")
        )
        assert challenge == expected
        assert "=" not in challenge

    def test_challenge_is_not_the_verifier(self) -> None:
        verifier = "the-secret-verifier-value-1234567890"
        assert verifier not in make_code_challenge(verifier)

    def test_state_hash_is_stable_and_hides_the_state(self) -> None:
        state = "some-random-state-value"
        digest = hash_state(state)
        assert digest == hash_state(state)
        assert len(digest) == 64
        assert state not in digest


class TestScopeValidation:
    def test_the_expected_grant_is_accepted(self) -> None:
        granted = ("openid", "profile", "offline_access", "User.Read", "Mail.Read")
        verdict = validate_scopes(granted, REQUIRED_SCOPES, FORBIDDEN_SCOPES)
        assert verdict.acceptable
        assert not verdict.missing
        assert not verdict.forbidden

    def test_fully_qualified_scopes_are_understood(self) -> None:
        """Graph returns `https://graph.microsoft.com/Mail.Read`."""
        granted = (
            "openid",
            "https://graph.microsoft.com/User.Read",
            "https://graph.microsoft.com/Mail.Read",
        )
        assert validate_scopes(granted, REQUIRED_SCOPES, FORBIDDEN_SCOPES).acceptable

    def test_a_missing_required_scope_is_refused(self) -> None:
        verdict = validate_scopes(("openid", "User.Read"), REQUIRED_SCOPES, FORBIDDEN_SCOPES)
        assert not verdict.acceptable
        assert verdict.missing == ("Mail.Read",)

    def test_an_unexpected_write_scope_is_refused(self) -> None:
        """Receiving *more* than we asked for is a refusal, not a bonus."""
        granted = ("User.Read", "Mail.Read", "Mail.Send")
        verdict = validate_scopes(granted, REQUIRED_SCOPES, FORBIDDEN_SCOPES)
        assert not verdict.acceptable
        assert verdict.forbidden == ("Mail.Send",)

    @pytest.mark.parametrize(
        "scope",
        ["Mail.ReadWrite", "Mail.Send", "Files.ReadWrite.All", "Sites.ReadWrite.All",
         "Directory.ReadWrite.All", "MailboxSettings.ReadWrite"],
    )
    def test_every_write_scope_is_on_the_deny_list(self, scope: str) -> None:
        assert scope in FORBIDDEN_SCOPES

    def test_openid_scopes_are_not_demanded_back(self) -> None:
        """Directories normalise these; their absence must not fail a connection."""
        verdict = validate_scopes(("User.Read", "Mail.Read"), REQUIRED_SCOPES, FORBIDDEN_SCOPES)
        assert verdict.acceptable


class TestErrorClassification:
    @pytest.mark.parametrize(
        ("status", "code", "kind"),
        [
            (429, "TooManyRequests", FailureKind.transient),
            (503, "ServiceUnavailable", FailureKind.transient),
            (500, "InternalServerError", FailureKind.transient),
            (0, "network_error", FailureKind.transient),
            (401, "InvalidAuthenticationToken", FailureKind.authentication),
            (403, "ErrorAccessDenied", FailureKind.authorization),
            (400, "invalid_grant", FailureKind.authorization),
            (400, "consent_required", FailureKind.authorization),
            (404, "ResourceNotFound", FailureKind.not_found),
            (410, "resyncRequired", FailureKind.resync_required),
            (400, "BadRequest", FailureKind.permanent),
        ],
    )
    def test_status_maps_to_kind(self, status: int, code: str, kind: FailureKind) -> None:
        assert classify(status, code).kind is kind

    def test_only_transient_failures_are_retryable(self) -> None:
        assert classify(429).retryable
        assert classify(503).retryable
        assert not classify(403).retryable
        assert not classify(404).retryable
        assert not classify(400, "invalid_grant").retryable

    def test_the_error_never_renders_a_body(self) -> None:
        error = GraphApiError(403, "ErrorAccessDenied")
        assert str(error) == "graph 403 ErrorAccessDenied"
        assert "mail" not in error.safe_message.lower() or "mailbox" in error.safe_message.lower()
        assert redact(str(error)) == str(error)

    def test_safe_messages_are_human_readable_and_generic(self) -> None:
        for status in (401, 403, 404, 410, 429, 500):
            message = classify(status).message
            assert message and message[0].isupper()


class TestRetryAfter:
    def test_delta_seconds_are_honoured(self) -> None:
        assert parse_retry_after("30") == 30
        assert parse_retry_after(" 5 ") == 5

    def test_absent_or_unparsable_values_fall_back_to_backoff(self) -> None:
        assert parse_retry_after(None) is None
        assert parse_retry_after("") is None
        # An HTTP-date form is deliberately not honoured.
        assert parse_retry_after("Wed, 21 Oct 2026 07:28:00 GMT") is None
        assert parse_retry_after("-5") is None

    def test_the_value_is_capped(self) -> None:
        assert parse_retry_after("100000", maximum=300) == 300


class TestTokenSetSecrecy:
    def test_repr_never_shows_the_tokens(self) -> None:
        from datetime import UTC, datetime

        token_set = TokenSet(
            access_token="access-secret-value",
            refresh_token="refresh-secret-value",
            expires_at=datetime.now(UTC),
            granted_scopes=("Mail.Read",),
        )
        for rendered in (repr(token_set), str(token_set), f"{token_set}"):
            assert "access-secret-value" not in rendered
            assert "refresh-secret-value" not in rendered
            assert "[redacted]" in rendered
