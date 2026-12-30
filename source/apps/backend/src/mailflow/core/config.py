"""Central application configuration.

All configuration is read from environment variables (see ``.env.example`` in the
repository root).  Nothing in this module may contain a real credential: defaults
are development-only and are rejected when ``MAILFLOW_ENV=production``.
"""

from __future__ import annotations

import base64
import functools
from typing import Annotated, Literal

from pydantic import Field, PostgresDsn, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

#: Comma separated lists are far friendlier in a ``.env`` file than JSON, so the
#: default JSON decoding of complex types is switched off for those fields and
#: replaced by the ``_split_csv`` validator below.
CsvTuple = Annotated[tuple[str, ...], NoDecode]

Environment = Literal["development", "test"]

# Development-only fallbacks.  They are deliberately obvious so that a production
# deployment that forgets to configure real values fails loudly (see
# ``_reject_dev_defaults_in_production``).




class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MAILFLOW_",
        env_file=None,  # loading is done explicitly by the process entrypoint
        extra="ignore",
        frozen=True,
    )

    # ---- runtime -----------------------------------------------------------
    env: Environment = "development"
    app_name: str = "MailFlow Mock Demo"
    api_prefix: str = "/api/v1"
    backend_host: str = "127.0.0.1"
    backend_port: int = 18130
    log_level: str = "INFO"
    log_format: Literal["json", "text"] = "json"

    # ---- database ----------------------------------------------------------
    database_url: PostgresDsn
    # Owner connection, used by Alembic and by the seed script only.  The runtime
    # application never uses this because the owner role bypasses row level security.
    database_owner_url: PostgresDsn
    db_pool_size: int = 5
    db_max_overflow: int = 5
    db_echo: bool = False

    # ---- authentication ----------------------------------------------------
    jwt_secret: str = Field(min_length=32)
    jwt_algorithm: Literal["HS256", "HS384", "HS512"] = "HS256"
    jwt_issuer: str = "mojora-mailflow"
    access_token_ttl_seconds: int = 900  # 15 minutes
    refresh_token_ttl_seconds: int = 60 * 60 * 24 * 14  # 14 days
    refresh_cookie_name: str = "mailflow_refresh"
    refresh_cookie_secure: bool = False  # must be True behind TLS
    refresh_cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    refresh_cookie_domain: str | None = None

    login_rate_limit_attempts: int = 10
    login_rate_limit_window_seconds: int = 300

    # ---- cors --------------------------------------------------------------
    cors_allow_origins: CsvTuple = ("http://127.0.0.1:15280", "http://127.0.0.1:15280")

    # ---- secrets / crypto --------------------------------------------------
    # url-safe base64 encoded 32 byte key used by the local credential store.
    credential_encryption_key: str
    credential_store_backend: Literal["local_encrypted"] = "local_encrypted"

    # ---- microsoft 365 (Sprint 2) -----------------------------------------
    microsoft_mode: Literal["disabled", "mock"] = "mock"
    microsoft_client_id: str | None = None
    microsoft_client_secret: str | None = None
    microsoft_authority: str = "https://login.demo.invalid"
    microsoft_tenant_hint: str = "organizations"
    microsoft_redirect_uri: str = "http://127.0.0.1:18130/api/v1/integrations/microsoft/callback"
    microsoft_graph_base_url: str = "https://graph.demo.invalid/v1.0"
    microsoft_scopes: CsvTuple = (
        "openid",
        "profile",
        "offline_access",
        "User.Read",
        "Mail.Read",
    )
    microsoft_oauth_state_ttl_seconds: int = 600
    #: Where the browser is sent after the consent round trip. Taken from
    #: configuration, never from the callback - an open redirect here would let an
    #: attacker harvest the result of someone else''s consent.
    microsoft_post_connect_redirect: str = "http://127.0.0.1:15280/integrations"
    microsoft_http_timeout_seconds: float = 30.0

    # ---- mail import limits ------------------------------------------------
    mail_initial_import_days: int = 30
    mail_initial_import_max_messages: int = 200
    mail_page_size: int = 50
    mail_max_body_chars: int = 400_000
    mail_max_sync_pages: int = 100
    mail_sync_max_retries: int = 4
    mail_sync_backoff_base_seconds: float = 1.0
    mail_sync_backoff_max_seconds: float = 30.0

    # ---- attachments / quarantine -----------------------------------------
    attachment_download_enabled: bool = True
    attachment_max_bytes: int = 10 * 1024 * 1024
    attachment_quarantine_dir: str = "var/quarantine"
    attachment_blocked_extensions: CsvTuple = (
        ".exe", ".com", ".scr", ".bat", ".cmd", ".pif", ".msi", ".msp", ".cpl",
        ".jar", ".js", ".jse", ".vbs", ".vbe", ".wsf", ".wsh", ".ps1", ".psm1",
        ".lnk", ".hta", ".reg", ".dll", ".sys", ".chm",
    )

    # ---- document processing (Phase 3) ------------------------------------
    #: Content types the analysis pipeline is willing to look inside. Anything
    #: else is recorded as ``unsupported`` and routed to manual review - never
    #: silently ignored, and never opened "just to see".
    document_supported_extensions: CsvTuple = (".pdf", ".xml", ".png", ".jpg", ".jpeg", ".txt")
    document_max_text_chars: int = 400_000
    #: Bumped whenever classification or extraction changes in a way that makes
    #: an older result no longer comparable. Stored on every analysis row.
    document_pipeline_version: str = "2026.08-1"
    #: Below this, a proposal is offered but never preselected.
    document_min_confidence_for_preselect: float = 0.55
    #: At or above this a proposal is called "clear" - it still needs a human.
    document_high_confidence: float = 0.80

    # ---- optical character recognition -------------------------------------
    #: ``disabled`` is the honest default: no OCR component ships with MailFlow.
    #: Scanned documents then receive "manual review required" instead of an
    #: invented result. ``local_ai_core`` is reserved for a later adapter.
    ocr_mode: Literal["disabled"] = "disabled"
    ocr_endpoint: str | None = None
    ocr_timeout_seconds: float = 60.0

    # ---- document archive --------------------------------------------------
    #: Separate root from the quarantine on purpose: originals and archive copies
    #: must not be able to overwrite one another.
    archive_backend: Literal["local"] = "local"
    archive_dir: str = "var/archive"
    #: Archiving is a deliberate human act; a tenant that has no projects yet can
    #: switch this off rather than being blocked.
    archive_require_project: bool = True

    # ---- automation (Phase 4) ---------------------------------------------
    #: The in-process background worker. Off by default so a developer starts it
    #: knowingly; the dev scripts switch it on.
    automation_worker_enabled: bool = False
    #: How often the worker looks for due work. Not the sync interval - that is
    #: per tenant and lives in the database.
    automation_worker_poll_seconds: float = 20.0
    #: How long a leased job stays leased before another worker may take it. Must
    #: comfortably exceed the longest single job.
    automation_job_lease_seconds: int = 600
    automation_job_max_attempts: int = 5
    automation_job_backoff_base_seconds: float = 30.0
    automation_job_backoff_max_seconds: float = 3600.0
    #: How many jobs one worker tick claims. Bounded so one busy tenant cannot
    #: monopolise a tick.
    automation_job_batch_size: int = 10

    #: Floor for the per-tenant synchronisation interval. A tenant may configure
    #: a longer interval, never a shorter one - Graph throttling is real.
    automation_min_sync_interval_minutes: int = 5
    automation_default_sync_interval_minutes: int = 15

    #: The lowest classification confidence that may ever reach quick approval or
    #: automatic archiving, whatever a tenant configures. An administrator can
    #: raise their own threshold, never lower it past this.
    automation_absolute_min_confidence: float = 0.75
    #: Consistent confirmations before a rule is *suggested*. A suggestion never
    #: activates itself.
    automation_rule_suggestion_threshold: int = 3
    #: Wrong applications after which a rule is paused for review.
    automation_rule_pause_after_corrections: int = 3
    #: Upper bound on a batch approval, so one request cannot archive unbounded.
    automation_max_batch_size: int = 50

    @field_validator("cors_allow_origins", "microsoft_scopes", "attachment_blocked_extensions",
                     "document_supported_extensions", mode="before")
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            return tuple(part.strip() for part in value.split(",") if part.strip())
        return value

    @field_validator("credential_encryption_key")
    @classmethod
    def _validate_key(cls, value: str, info: ValidationInfo) -> str:
        try:
            raw = base64.urlsafe_b64decode(value.encode())
        except Exception as exc:  # pragma: no cover - defensive
            raise ValueError(
                f"{info.field_name} must be url-safe base64 encoded"
            ) from exc
        if len(raw) != 32:
            raise ValueError(f"{info.field_name} must decode to exactly 32 bytes")
        return value

    @model_validator(mode="after")
    def _demo_only(self) -> Settings:
        """Reject live providers, remote databases and production deployment."""
        if self.backend_host != "127.0.0.1" or self.backend_port != 18130:
            raise ValueError("The source demo must bind to its dedicated loopback address")
        if self.microsoft_client_id or self.microsoft_client_secret or self.ocr_endpoint:
            raise ValueError("Real provider credentials and external OCR are disabled")
        if self.microsoft_authority != "https://login.demo.invalid" or self.microsoft_graph_base_url != "https://graph.demo.invalid/v1.0":
            raise ValueError("Only the synthetic mock provider namespace is allowed")
        if self.microsoft_redirect_uri != "http://127.0.0.1:18130/api/v1/integrations/microsoft/callback" or self.microsoft_post_connect_redirect != "http://127.0.0.1:15280/integrations":
            raise ValueError("Only the local demo callback and redirect may be used")
        if set(self.cors_allow_origins) != {"http://127.0.0.1:15280"}:
            raise ValueError("Only the local demo UI origin may be used")
        for dsn, expected_user in ((self.database_url, "mailflow_demo_app"), (self.database_owner_url, "mailflow_demo_owner")):
            hosts = dsn.hosts()
            if len(hosts) != 1 or hosts[0].get("host") != "127.0.0.1" or hosts[0].get("port") != 15440 or hosts[0].get("username") != expected_user or dsn.path != "/mailflow_demo":
                raise ValueError("Only the dedicated isolated demo database and role may be used")
        if self.env == "development" and (self.attachment_quarantine_dir != "var/quarantine" or self.archive_dir != "var/archive"):
            raise ValueError("Demo storage must remain inside its own runtime folder")
        if self.automation_worker_enabled:
            raise ValueError("Unattended background automation is disabled in this edition")
        return self

    # ---- derived helpers ---------------------------------------------------
    @property
    def microsoft_configured(self) -> bool:
        """True when the Entra app registration is configured well enough to try."""
        if self.microsoft_mode == "disabled":
            return False
        if self.microsoft_mode == "mock":
            return True
        return bool(self.microsoft_client_id and self.microsoft_client_secret)

    @property
    def is_test(self) -> bool:
        return self.env == "test"


@functools.lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    """Only used by tests that manipulate the environment."""
    get_settings.cache_clear()
