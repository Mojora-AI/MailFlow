"""Microsoft 365 connection service.

Owns the whole lifecycle of one tenant's connection: start consent, handle the
callback, validate, refresh, revoke - and hand a valid access token to the sync
engine.

Every method here is tenant scoped by construction (the repository requires a
context), and the tenant is never read from a callback: it comes back from the
server-side OAuth state row.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import NoReturn, TypeVar

from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.core.config import Settings
from mailflow.core.errors import (
    AuthorizationError,
    ConflictError,
    IntegrationError,
    IntegrationNotConfiguredError,
    NotFoundError,
)
from mailflow.core.logging import get_logger
from mailflow.core.permissions import Permission
from mailflow.db.repository import TenantScopedRepository
from mailflow.db.tenant_context import TenantContext
from mailflow.modules.audit.actions import (
    MS_CONNECTION_FAILED,
    MS_CONNECTION_REVOKED,
    MS_CONNECTION_STARTED,
    MS_CONNECTION_VALIDATED,
    MS_CONSENT_ABORTED,
    MS_CONSENT_SUCCEEDED,
    MS_REAUTHORIZATION_REQUIRED,
)
from mailflow.modules.audit.models import ActorType, AuditOutcome
from mailflow.modules.audit.service import AuditWriter
from mailflow.modules.integrations.microsoft.credentials import (
    CredentialStore,
    CredentialStoreError,
    token_needs_refresh,
)
from mailflow.modules.integrations.microsoft.errors import FailureKind, GraphApiError
from mailflow.modules.integrations.microsoft.id_token import IdTokenError, check_connection_claims
from mailflow.modules.integrations.microsoft.models import (
    ConnectionStatus,
    ConnectionType,
    MicrosoftConnection,
)
from mailflow.modules.integrations.microsoft.oauth import (
    OAuthStateError,
    OAuthStateStore,
    validate_scopes,
)
from mailflow.modules.integrations.microsoft.ports import GraphMailbox, TokenSet
from mailflow.modules.integrations.microsoft.provider import MicrosoftAdapters, build_adapters
from mailflow.modules.integrations.microsoft.schemas import (
    MicrosoftStatusResponse,
    RequiredScope,
)
from mailflow.modules.notifications.models import NotificationSeverity, NotificationType
from mailflow.modules.notifications.service import NotificationWriter

logger = get_logger(__name__)

T = TypeVar("T")

#: The exact permission set requested, with the reason for each. Exposed through
#: the API so a customer can verify the least-privilege claim rather than trust it.
PLANNED_SCOPES: tuple[RequiredScope, ...] = (
    RequiredScope(scope="openid", purpose="Sign in the consenting administrator."),
    RequiredScope(scope="profile", purpose="Read the display name of the consenting account."),
    RequiredScope(
        scope="offline_access",
        purpose="Obtain a refresh token so the import can continue without re-prompting.",
    ),
    RequiredScope(
        scope="User.Read",
        purpose="Identify the connected account and its Microsoft organisation.",
    ),
    RequiredScope(
        scope="Mail.Read",
        purpose="Read mail metadata and content of the selected mailbox. Read only.",
    ),
)

#: Scopes MailFlow must never request or accept. A grant containing one of these
#: is refused rather than used - see docs/security/threat-model.md, T9.
FORBIDDEN_SCOPES: frozenset[str] = frozenset(
    {
        "Mail.ReadWrite",
        "Mail.Send",
        "Mail.ReadWrite.Shared",
        "Mail.Send.Shared",
        "Files.ReadWrite",
        "Files.ReadWrite.All",
        "Sites.ReadWrite.All",
        "Sites.Manage.All",
        "Sites.FullControl.All",
        "Directory.ReadWrite.All",
        "MailboxSettings.ReadWrite",
        "User.ReadWrite.All",
        "Group.ReadWrite.All",
    }
)

#: Scopes whose presence is required for the import to work at all.
REQUIRED_SCOPES: tuple[str, ...] = ("User.Read", "Mail.Read")

_NOT_CONFIGURED = (
    "Microsoft 365 is not configured on this installation. "
    "No connection exists and no Microsoft data is being accessed."
)


class MicrosoftConnectionRepository(TenantScopedRepository[MicrosoftConnection]):
    model = MicrosoftConnection


class MicrosoftIntegrationService:
    def __init__(
        self,
        session: AsyncSession,
        context: TenantContext,
        settings: Settings,
        adapters: MicrosoftAdapters | None = None,
    ) -> None:
        self.session = session
        self.context = context
        self.settings = settings
        self.repo = MicrosoftConnectionRepository(session, context)
        self.credentials = CredentialStore(session, settings)
        self.states = OAuthStateStore(session, settings)
        self.audit = AuditWriter(session)
        self._adapters = adapters if adapters is not None else build_adapters(settings)

    # ---- helpers -----------------------------------------------------------
    @property
    def adapters(self) -> MicrosoftAdapters:
        if self._adapters is None:
            raise IntegrationNotConfiguredError()
        return self._adapters

    @property
    def configured(self) -> bool:
        return self._adapters is not None

    async def get_connection(self) -> MicrosoftConnection | None:
        return await self.repo.find_one()

    async def require_connection(self) -> MicrosoftConnection:
        connection = await self.get_connection()
        if connection is None:
            raise NotFoundError("No Microsoft 365 connection exists for this tenant.")
        return connection

    # ---- status ------------------------------------------------------------
    async def get_status(self) -> MicrosoftStatusResponse:
        connection = await self.get_connection()
        configured = self.configured

        status = connection.status if connection else ConnectionStatus.not_connected
        if not configured:
            # Nothing can legitimately be "connected" without an app registration.
            status = ConnectionStatus.not_connected

        actions: list[str] = []
        if configured:
            if connection is None or connection.status in {
                ConnectionStatus.not_connected,
                ConnectionStatus.revoked,
                ConnectionStatus.error,
            }:
                actions = ["connect"]
            elif connection.status is ConnectionStatus.reauthorization_required:
                actions = ["reconnect", "disconnect"]
            elif connection.status is ConnectionStatus.pending_consent:
                actions = ["connect", "disconnect"]
            else:
                actions = ["validate", "disconnect"]

        message = _NOT_CONFIGURED if not configured else _describe(status)

        return MicrosoftStatusResponse(
            configured=configured,
            mode=self.settings.microsoft_mode,
            integration_activated=configured,
            status=status,
            connection_id=connection.id if connection else None,
            connection_type=connection.connection_type if connection else None,
            microsoft_tenant_id=connection.microsoft_tenant_id if connection else None,
            microsoft_tenant_name=connection.microsoft_tenant_name if connection else None,
            microsoft_account=connection.microsoft_account_identifier if connection else None,
            granted_scopes=list(connection.granted_scopes) if connection else [],
            connected_at=connection.connected_at if connection else None,
            connected_by_user_id=connection.connected_by_user_id if connection else None,
            last_validated_at=connection.last_validated_at if connection else None,
            expires_at=connection.expires_at if connection else None,
            revoked_at=connection.revoked_at if connection else None,
            error_code=connection.error_code if connection else None,
            available_actions=actions,
            required_scopes=list(PLANNED_SCOPES),
            read_only=True,
            message=message,
        )

    # ---- connect -----------------------------------------------------------
    async def start_connection(self, *, login_hint: str | None = None) -> tuple[str, uuid.UUID]:
        """Begin the consent round trip and return the authorization URL."""
        adapters = self.adapters
        connection = await self.get_connection()
        if connection is None:
            connection = MicrosoftConnection(
                connection_type=ConnectionType.delegated,
                status=ConnectionStatus.pending_consent,
            )
            self.repo.add(connection)
            await self.session.flush()
        else:
            connection.status = ConnectionStatus.pending_consent
            connection.error_code = None

        if self.context.user_id is None:
            # The state row binds the consent to the person who started it, and
            # the callback is validated against that binding. A background
            # context has no user, so it must not be able to begin an OAuth
            # flow at all.
            raise AuthorizationError(
                "Eine Microsoft-Verbindung kann nur von einer angemeldeten Person "
                "hergestellt werden."
            )

        issued = await self.states.issue(
            tenant_id=self.context.tenant_id,
            user_id=self.context.user_id,
            connection_id=connection.id,
            redirect_uri=self.settings.microsoft_redirect_uri,
            scopes=self.settings.microsoft_scopes,
        )
        request = adapters.auth.build_authorization_request(
            redirect_uri=self.settings.microsoft_redirect_uri,
            scopes=self.settings.microsoft_scopes,
            login_hint=login_hint,
            state=issued.state,
            nonce=issued.nonce,
            code_challenge=issued.code_challenge,
        )

        await self.audit.record(
            action=MS_CONNECTION_STARTED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="microsoft_connection",
            resource_id=connection.id,
            # Requested scopes are recorded; the state and the challenge are not.
            metadata={"requested_scopes": list(self.settings.microsoft_scopes)},
        )
        return request.authorization_url, connection.id

    # ---- validate / refresh ------------------------------------------------
    async def with_token(
        self, connection: MicrosoftConnection, operation: Callable[[str], Awaitable[T]]
    ) -> T:
        """Run a Graph call, refreshing the token once if it turns out to be dead.

        Expiry is normally handled proactively, but a token can also be revoked
        server-side between two calls. One forced refresh and one retry covers
        that without turning a genuine authorization failure into a loop.
        """
        token = await self.access_token(connection)
        try:
            return await operation(token)
        except GraphApiError as error:
            if error.as_failure().kind is not FailureKind.authentication:
                raise
            token = await self.access_token(connection, force_refresh=True)
            return await operation(token)

    async def validate_connection(self) -> MicrosoftConnection:
        """Check the stored credential against Microsoft and record the outcome.

        Deliberately does **not** raise on a Graph failure. "Validate" answers
        *what state is this connection in*, and a failed check is a valid answer -
        the connection row is updated to ``reauthorization_required`` or
        ``degraded`` and the caller reads it from the status response. Raising here
        would roll the request back and throw away exactly the state the
        administrator needs to see.
        """
        connection = await self.require_connection()
        if connection.encrypted_credential_reference is None:
            raise ConflictError("The connection has no stored credential. Reconnect it.")

        try:
            identity = await self.with_token(
                connection,
                lambda token: self.adapters.graph.get_identity(access_token=token),
            )
        except GraphApiError as error:
            await self._apply_failure(connection, error)
            return connection
        except IntegrationError:
            # Raised by access_token when the credential is unreadable or the
            # refresh was refused; the state has already been recorded.
            return connection

        connection.microsoft_account_identifier = (
            identity.user_principal_name or identity.mail or connection.microsoft_account_identifier
        )
        connection.status = ConnectionStatus.connected
        connection.last_validated_at = datetime.now(UTC)
        connection.error_code = None
        await self.session.flush()

        await self.audit.record(
            action=MS_CONNECTION_VALIDATED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="microsoft_connection",
            resource_id=connection.id,
        )
        # Dedupe on the connection, not on the validation: a healthy connection
        # is validated on a schedule, and each pass must not announce itself.
        await NotificationWriter(self.session).emit(
            tenant_id=self.context.tenant_id,
            notification_type=NotificationType.connection_established,
            severity=NotificationSeverity.success,
            title="Microsoft 365 verbunden",
            message=f"{connection.microsoft_account_identifier or 'Das Konto'} ist verbunden.",
            required_permission=Permission.integration_read,
            entity_type="microsoft_connection",
            entity_id=connection.id,
            action_path="/integrations",
            dedupe_key=f"ms_connected:{connection.id}",
        )
        return connection

    async def access_token(
        self, connection: MicrosoftConnection, *, force_refresh: bool = False
    ) -> str:
        """Return a usable access token, refreshing it when it is about to expire.

        The refresh writes the rotated refresh token in the caller's transaction,
        so the stored credential can never be one Microsoft has already
        invalidated.
        """
        if connection.encrypted_credential_reference is None:
            raise IntegrationError(
                "The Microsoft connection has no stored credential.",
                code="credential_missing",
            )
        try:
            token_set = await self.credentials.load(
                connection_id=connection.id,
                reference=connection.encrypted_credential_reference,
            )
        except CredentialStoreError as exc:
            connection.status = ConnectionStatus.reauthorization_required
            connection.error_code = "credential_unreadable"
            await self.session.flush()
            raise IntegrationError(
                "The stored Microsoft credential could not be read. Reconnect the integration.",
                code="credential_unreadable",
            ) from exc

        if not force_refresh and not token_needs_refresh(token_set):
            return token_set.access_token

        if not token_set.refresh_token:
            await self._require_reauthorization(connection, "refresh_token_missing")
            raise IntegrationError(
                "The Microsoft connection must be authorised again.",
                code="reauthorization_required",
            )

        try:
            refreshed = await self.adapters.auth.refresh(
                refresh_token=token_set.refresh_token,
                scopes=self.settings.microsoft_scopes,
            )
        except GraphApiError as error:
            await self._apply_failure(connection, error)
            raise IntegrationError(error.safe_message, code=error.code) from error

        await self.credentials.store(
            connection_id=connection.id,
            token_set=refreshed,
            reference=connection.encrypted_credential_reference,
        )
        connection.expires_at = refreshed.expires_at
        if connection.status is not ConnectionStatus.connected:
            connection.status = ConnectionStatus.connected
            connection.error_code = None
        await self.session.flush()
        return refreshed.access_token

    # ---- revoke ------------------------------------------------------------
    async def revoke_connection(self) -> MicrosoftConnection:
        connection = await self.require_connection()
        removed = await self.credentials.delete(connection_id=connection.id)

        connection.encrypted_credential_reference = None
        connection.status = ConnectionStatus.revoked
        connection.revoked_at = datetime.now(UTC)
        connection.granted_scopes = []
        connection.expires_at = None
        connection.error_code = None
        await self.session.flush()

        await self.audit.record(
            action=MS_CONNECTION_REVOKED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="microsoft_connection",
            resource_id=connection.id,
            metadata={"credentials_removed": removed},
        )
        logger.info(
            "microsoft connection revoked",
            extra={"connection_id": str(connection.id), "processed_count": removed},
        )
        return connection

    # ---- mailbox discovery -------------------------------------------------
    async def list_available_mailboxes(self) -> tuple[GraphMailbox, ...]:
        connection = await self.require_connection()
        if not connection.is_usable:
            raise ConflictError("The Microsoft 365 connection is not usable. Reconnect it.")
        try:
            return await self.with_token(
                connection,
                lambda token: self.adapters.graph.list_mailboxes(access_token=token),
            )
        except GraphApiError as error:
            await self._apply_failure(connection, error)
            raise IntegrationError(error.safe_message, code=error.code) from error

    # ---- callback ----------------------------------------------------------
    async def complete_callback(
        self, *, state: str, code: str | None, error: str | None, error_description: str | None
    ) -> MicrosoftConnection:
        """Finish the consent round trip.

        The tenant and the user are read back from the state row. Nothing that
        arrives in the callback is used to decide *whose* connection this is.
        """
        try:
            resolved = await self.states.consume(state)
        except OAuthStateError as state_error:
            await self.audit.record(
                action=MS_CONSENT_ABORTED,
                actor_type=ActorType.system,
                resource_type="microsoft_connection",
                outcome=AuditOutcome.denied,
                metadata={"error_code": state_error.code},
            )
            raise ConflictError(state_error.message, code=state_error.code) from state_error

        record = resolved.record
        connection = await self._load_connection_for_state(record.tenant_id, record.connection_id)

        if error or not code:
            connection.status = ConnectionStatus.not_connected
            connection.error_code = (error or "consent_aborted")[:64]
            await self.session.flush()
            await self.audit.record(
                action=MS_CONSENT_ABORTED,
                tenant_id=record.tenant_id,
                actor_user_id=record.user_id,
                resource_type="microsoft_connection",
                resource_id=connection.id,
                outcome=AuditOutcome.failure,
                # The description may echo user data; only the classified code is kept.
                metadata={"error_code": connection.error_code},
            )
            raise ConflictError(
                "The Microsoft consent was not completed.", code="consent_aborted"
            )

        try:
            token_set: TokenSet = await self.adapters.auth.exchange_code(
                code=code,
                code_verifier=resolved.code_verifier,
                redirect_uri=record.redirect_uri,
            )
        except GraphApiError as graph_error:
            await self._apply_failure(connection, graph_error)
            await self.audit.record(
                action=MS_CONNECTION_FAILED,
                tenant_id=record.tenant_id,
                actor_user_id=record.user_id,
                resource_type="microsoft_connection",
                resource_id=connection.id,
                outcome=AuditOutcome.failure,
                metadata={"error_code": graph_error.code},
            )
            raise IntegrationError(graph_error.safe_message, code=graph_error.code) from graph_error
        except IdTokenError as token_error:
            await self._refuse_identity(connection, record.tenant_id, record.user_id, token_error)

        # The directory is taken from verified claims only, and only once they
        # have been matched against this state's nonce and the accepted tenants.
        # A connection that is already bound to a directory stays bound to it
        # until it is explicitly disconnected (`revoked_at`, cleared again by the
        # next successful consent; starting a new round trip does not clear it).
        pinned = connection.microsoft_tenant_id if connection.revoked_at is None else None
        try:
            microsoft_tenant_id = check_connection_claims(
                token_set.id_token_claims,
                expected_nonce=record.nonce,
                tenant_hint=self.settings.microsoft_tenant_hint,
                pinned_tenant_id=pinned,
            )
        except IdTokenError as token_error:
            await self._refuse_identity(connection, record.tenant_id, record.user_id, token_error)

        verdict = validate_scopes(token_set.granted_scopes, REQUIRED_SCOPES, FORBIDDEN_SCOPES)
        if not verdict.acceptable:
            # Refuse rather than store: too few scopes means it would not work,
            # too many means we would be holding write access to a mailbox.
            connection.status = ConnectionStatus.error
            connection.error_code = "unacceptable_scopes"
            await self.session.flush()
            await self.audit.record(
                action=MS_CONNECTION_FAILED,
                tenant_id=record.tenant_id,
                actor_user_id=record.user_id,
                resource_type="microsoft_connection",
                resource_id=connection.id,
                outcome=AuditOutcome.denied,
                metadata={
                    "error_code": "unacceptable_scopes",
                    "missing_scopes": list(verdict.missing),
                    "forbidden_scopes": list(verdict.forbidden),
                },
            )
            detail = (
                f"missing: {', '.join(verdict.missing)}" if verdict.missing
                else f"unexpected write permission: {', '.join(verdict.forbidden)}"
            )
            raise ConflictError(
                f"The granted Microsoft permissions are not acceptable ({detail}).",
                code="unacceptable_scopes",
            )

        reference = await self.credentials.store(
            connection_id=connection.id,
            token_set=token_set,
            reference=connection.encrypted_credential_reference,
        )

        connection.encrypted_credential_reference = reference
        connection.status = ConnectionStatus.connected
        connection.granted_scopes = list(verdict.granted)
        connection.connected_by_user_id = record.user_id
        connection.connected_at = datetime.now(UTC)
        connection.last_validated_at = connection.connected_at
        connection.expires_at = token_set.expires_at
        connection.revoked_at = None
        connection.error_code = None
        connection.microsoft_tenant_id = microsoft_tenant_id
        await self.session.flush()

        await self.audit.record(
            action=MS_CONSENT_SUCCEEDED,
            tenant_id=record.tenant_id,
            actor_user_id=record.user_id,
            resource_type="microsoft_connection",
            resource_id=connection.id,
            metadata={
                "granted_scopes": list(verdict.granted),
                "microsoft_tenant_id": connection.microsoft_tenant_id,
            },
        )
        return connection

    async def _refuse_identity(
        self,
        connection: MicrosoftConnection,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        error: IdTokenError,
    ) -> NoReturn:
        """Refuse a consent whose ``id_token`` cannot be trusted.

        Nothing from the token response is stored - no credential, no tenant.
        The audit keeps the classified code only, never a claim.
        """
        connection.status = ConnectionStatus.error
        connection.error_code = error.code[:64]
        await self.session.flush()
        await self.audit.record(
            action=MS_CONNECTION_FAILED,
            tenant_id=tenant_id,
            actor_user_id=user_id,
            resource_type="microsoft_connection",
            resource_id=connection.id,
            outcome=AuditOutcome.denied,
            metadata={"error_code": error.code},
        )
        logger.warning(
            "microsoft consent refused: id_token not acceptable",
            extra={"connection_id": str(connection.id), "error_code": error.code},
        )
        raise ConflictError(error.message, code=error.code) from error

    async def _load_connection_for_state(
        self, tenant_id: uuid.UUID, connection_id: uuid.UUID | None
    ) -> MicrosoftConnection:
        if tenant_id != self.context.tenant_id:
            # The caller must build the service with the tenant from the state row.
            raise ConflictError(
                "The authorization state does not belong to this tenant.",
                code="state_tenant_mismatch",
            )
        if connection_id is not None:
            connection = await self.repo.get(connection_id)
            if connection is not None:
                return connection
        connection = await self.get_connection()
        if connection is None:
            connection = MicrosoftConnection(
                connection_type=ConnectionType.delegated,
                status=ConnectionStatus.pending_consent,
            )
            self.repo.add(connection)
            await self.session.flush()
        return connection

    # ---- failure handling --------------------------------------------------
    async def _apply_failure(
        self, connection: MicrosoftConnection, error: GraphApiError
    ) -> None:
        failure = error.as_failure()
        if failure.kind is FailureKind.authorization:
            await self._require_reauthorization(connection, failure.code)
        elif failure.kind is FailureKind.transient or failure.kind is FailureKind.authentication:
            connection.status = ConnectionStatus.degraded
            connection.error_code = failure.code
        else:
            connection.status = ConnectionStatus.error
            connection.error_code = failure.code
        await self.session.flush()

    async def _require_reauthorization(
        self, connection: MicrosoftConnection, code: str
    ) -> None:
        connection.status = ConnectionStatus.reauthorization_required
        connection.error_code = code
        await self.session.flush()
        await self.audit.record(
            action=MS_REAUTHORIZATION_REQUIRED,
            tenant_id=self.context.tenant_id,
            actor_type=ActorType.integration,
            resource_type="microsoft_connection",
            resource_id=connection.id,
            outcome=AuditOutcome.failure,
            metadata={"error_code": code},
        )


def _describe(status: ConnectionStatus) -> str:
    return {
        ConnectionStatus.not_connected: (
            "Microsoft 365 is configured but not connected. A tenant administrator can start "
            "the connection. MailFlow will request read-only permissions."
        ),
        ConnectionStatus.pending_consent: (
            "The Microsoft consent has been started but not completed yet."
        ),
        ConnectionStatus.connected: "Microsoft 365 is connected with read-only permissions.",
        ConnectionStatus.degraded: (
            "Microsoft 365 is connected but the last call failed. It will be retried."
        ),
        ConnectionStatus.reauthorization_required: (
            "Microsoft 365 must be authorised again. The stored authorisation is no longer valid."
        ),
        ConnectionStatus.revoked: "The Microsoft 365 connection was disconnected.",
        ConnectionStatus.error: "The Microsoft 365 connection reported an error.",
    }[status]
