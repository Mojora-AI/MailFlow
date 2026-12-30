"""Initial multi-tenant foundation

Creates the tenant, identity, business and audit tables and installs PostgreSQL
row level security on every tenant-owned table.

Row level security model (see docs/security/tenant-isolation.md):

* policies are installed with ``ENABLE ROW LEVEL SECURITY`` and **not** ``FORCE``.
  The table owner (``mailflow``, used exclusively by Alembic and the seed script)
  is therefore exempt by PostgreSQL's own rules, while the runtime role
  (``mailflow_demo_app``) is subject to them without any escape hatch;
* the predicate compares ``tenant_id`` against the transaction-local setting
  ``app.current_tenant_id``.  With the setting unset the predicate is ``NULL``
  and no row matches - a missing tenant binding fails closed;
* ``audit_events`` is append-only: ``INSERT`` is unrestricted (sign-in events are
  written before a tenant is selected), while ``SELECT``, ``UPDATE`` and
  ``DELETE`` are tenant bound.

Revision ID: 0001
Revises:
Create Date: 2026-08-06
"""

from __future__ import annotations

import os
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "mailflow_demo_app"

#: Tables that carry ``tenant_id`` and receive the standard isolation policy.
TENANT_TABLES: tuple[str, ...] = (
    "tenant_settings",
    "customers",
    "projects",
    "microsoft_connections",
    "mailboxes",
    "processing_rules",
)

#: Auth-plane tables: readable before a tenant context exists, guarded in code.
AUTH_PLANE_TABLES: tuple[str, ...] = (
    "tenants",
    "users",
    "tenant_memberships",
    "refresh_sessions",
)

_TENANT_PREDICATE = (
    "tenant_id = nullif(current_setting('app.current_tenant_id', true), '')::uuid"
)


def _uuid_pk() -> sa.Column:
    return sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    )


def _timestamps() -> tuple[sa.Column, sa.Column]:
    return (
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )


def _enum(name: str, *values: str) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=False, length=64, create_constraint=True)


def upgrade() -> None:
    # ---------------------------------------------------------------- tenants
    op.create_table(
        "tenants",
        _uuid_pk(),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("slug", sa.String(64), nullable=False),
        sa.Column(
            "status",
            _enum("tenant_status", "active", "suspended", "archived"),
            nullable=False,
            server_default="active",
        ),
        sa.Column("default_locale", sa.String(16), nullable=False, server_default="de-DE"),
        sa.Column(
            "default_timezone", sa.String(64), nullable=False, server_default="Europe/Berlin"
        ),
        *_timestamps(),
        sa.UniqueConstraint("slug", name="uq_tenants_slug"),
    )

    # ------------------------------------------------------------------ users
    op.create_table(
        "users",
        _uuid_pk(),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("display_name", sa.String(200), nullable=False),
        # Nullable: federated identities never have a local password.
        sa.Column("password_hash", sa.String(255), nullable=True),
        sa.Column(
            "status",
            _enum("user_status", "active", "invited", "disabled"),
            nullable=False,
            server_default="active",
        ),
        sa.Column(
            "is_platform_admin", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("external_idp", sa.String(64), nullable=True),
        sa.Column("external_subject", sa.String(255), nullable=True),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("email", name="uq_users_email"),
        sa.UniqueConstraint(
            "external_idp", "external_subject", name="uq_users_external_idp_external_subject"
        ),
    )

    # ----------------------------------------------------- tenant memberships
    op.create_table(
        "tenant_memberships",
        _uuid_pk(),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "role",
            _enum(
                "membership_role",
                "platform_admin",
                "tenant_admin",
                "reviewer",
                "member",
                "auditor",
            ),
            nullable=False,
            server_default="member",
        ),
        sa.Column(
            "status",
            _enum("membership_status", "active", "invited", "disabled"),
            nullable=False,
            server_default="active",
        ),
        *_timestamps(),
        sa.UniqueConstraint(
            "tenant_id", "user_id", name="uq_tenant_memberships_tenant_id_user_id"
        ),
    )
    op.create_index("ix_tenant_memberships_tenant_id", "tenant_memberships", ["tenant_id"])
    op.create_index("ix_tenant_memberships_user_id", "tenant_memberships", ["user_id"])
    op.create_index(
        "ix_tenant_memberships_user_id_status", "tenant_memberships", ["user_id", "status"]
    )

    # -------------------------------------------------------- refresh sessions
    op.create_table(
        "refresh_sessions",
        _uuid_pk(),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("family_id", postgresql.UUID(as_uuid=True), nullable=False),
        # SHA-256 hex digest - the token itself is never stored.
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column(
            "active_tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_reason", sa.String(64), nullable=True),
        sa.Column("replaced_by_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("source_ip_prefix", postgresql.INET(), nullable=True),
        sa.Column("user_agent_family", sa.String(64), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("token_hash", name="uq_refresh_sessions_token_hash"),
    )
    op.create_index(
        "ix_refresh_sessions_user_id_revoked_at", "refresh_sessions", ["user_id", "revoked_at"]
    )
    op.create_index("ix_refresh_sessions_family_id", "refresh_sessions", ["family_id"])

    # -------------------------------------------------------- tenant settings
    op.create_table(
        "tenant_settings",
        _uuid_pk(),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("key", sa.String(128), nullable=False),
        sa.Column("value", sa.JSON(), nullable=False),
        sa.Column("description", sa.String(500), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("tenant_id", "key", name="uq_tenant_settings_tenant_id_key"),
    )
    op.create_index("ix_tenant_settings_tenant_id", "tenant_settings", ["tenant_id"])
    op.create_index("ix_tenant_settings_tenant_id_key", "tenant_settings", ["tenant_id", "key"])

    # -------------------------------------------------------------- customers
    op.create_table(
        "customers",
        _uuid_pk(),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("customer_number", sa.String(64), nullable=True),
        sa.Column(
            "known_email_domains",
            postgresql.ARRAY(sa.String(255)),
            nullable=False,
            server_default="{}",
        ),
        sa.Column(
            "status",
            _enum("customer_status", "active", "inactive", "archived"),
            nullable=False,
            server_default="active",
        ),
        sa.Column("notes", sa.String(2000), nullable=True),
        *_timestamps(),
        # Per-tenant uniqueness, never global.
        sa.UniqueConstraint(
            "tenant_id", "customer_number", name="uq_customers_tenant_id_customer_number"
        ),
    )
    op.create_index("ix_customers_tenant_id", "customers", ["tenant_id"])
    op.create_index("ix_customers_tenant_id_name", "customers", ["tenant_id", "name"])
    op.create_index("ix_customers_tenant_id_status", "customers", ["tenant_id", "status"])

    # --------------------------------------------------------------- projects
    op.create_table(
        "projects",
        _uuid_pk(),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "customer_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("customers.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("project_number", sa.String(64), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "status",
            _enum("project_status", "active", "on_hold", "completed", "archived"),
            nullable=False,
            server_default="active",
        ),
        sa.Column("archive_path_hint", sa.String(500), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint(
            "tenant_id", "project_number", name="uq_projects_tenant_id_project_number"
        ),
    )
    op.create_index("ix_projects_tenant_id", "projects", ["tenant_id"])
    op.create_index("ix_projects_tenant_id_customer_id", "projects", ["tenant_id", "customer_id"])
    op.create_index("ix_projects_tenant_id_status", "projects", ["tenant_id", "status"])

    # --------------------------------------------------- microsoft connections
    op.create_table(
        "microsoft_connections",
        _uuid_pk(),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "connection_type",
            _enum("microsoft_connection_type", "delegated", "application"),
            nullable=False,
            server_default="delegated",
        ),
        sa.Column("microsoft_tenant_id", sa.String(64), nullable=True),
        sa.Column(
            "status",
            _enum(
                "microsoft_connection_status",
                "not_connected",
                "pending_consent",
                "connected",
                "degraded",
                "reauthorization_required",
                "revoked",
                "error",
            ),
            nullable=False,
            server_default="not_connected",
        ),
        sa.Column(
            "scopes", postgresql.ARRAY(sa.String(128)), nullable=False, server_default="{}"
        ),
        # Opaque handle only - never a secret.
        sa.Column("encrypted_secret_reference", sa.String(128), nullable=True),
        sa.Column("connected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint(
            "tenant_id",
            "connection_type",
            "microsoft_tenant_id",
            name="uq_microsoft_connections_tenant_type_ms_tenant",
        ),
    )
    op.create_index("ix_microsoft_connections_tenant_id", "microsoft_connections", ["tenant_id"])
    op.create_index(
        "ix_microsoft_connections_tenant_id_status",
        "microsoft_connections",
        ["tenant_id", "status"],
    )

    # -------------------------------------------------------------- mailboxes
    op.create_table(
        "mailboxes",
        _uuid_pk(),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "microsoft_connection_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("microsoft_connections.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("address", sa.String(320), nullable=False),
        sa.Column("display_name", sa.String(200), nullable=True),
        sa.Column(
            "status",
            _enum("mailbox_status", "pending", "active", "disabled", "error"),
            nullable=False,
            server_default="pending",
        ),
        # Inert by default: nothing is processed until an admin opts in.
        sa.Column(
            "processing_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        *_timestamps(),
        sa.UniqueConstraint("tenant_id", "address", name="uq_mailboxes_tenant_id_address"),
    )
    op.create_index("ix_mailboxes_tenant_id", "mailboxes", ["tenant_id"])
    op.create_index("ix_mailboxes_tenant_id_status", "mailboxes", ["tenant_id", "status"])
    op.create_index(
        "ix_mailboxes_microsoft_connection_id", "mailboxes", ["microsoft_connection_id"]
    )

    # ------------------------------------------------------- processing rules
    op.create_table(
        "processing_rules",
        _uuid_pk(),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column(
            "rule_type",
            _enum(
                "processing_rule_type",
                "sender_domain",
                "subject_pattern",
                "attachment_type",
                "composite",
            ),
            nullable=False,
        ),
        sa.Column("conditions", sa.JSON(), nullable=False),
        sa.Column("actions", sa.JSON(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        *_timestamps(),
        sa.UniqueConstraint("tenant_id", "name", name="uq_processing_rules_tenant_id_name"),
    )
    op.create_index("ix_processing_rules_tenant_id", "processing_rules", ["tenant_id"])
    op.create_index(
        "ix_processing_rules_tenant_id_priority", "processing_rules", ["tenant_id", "priority"]
    )

    # ------------------------------------------------------------ audit trail
    op.create_table(
        "audit_events",
        _uuid_pk(),
        # Nullable: sign-in happens before a tenant is selected.
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "actor_type",
            _enum("audit_actor_type", "user", "system", "integration"),
            nullable=False,
            server_default="user",
        ),
        sa.Column(
            "actor_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("actor_label", sa.String(200), nullable=True),
        sa.Column("action", sa.String(100), nullable=False),
        sa.Column("resource_type", sa.String(64), nullable=True),
        sa.Column("resource_id", sa.String(128), nullable=True),
        sa.Column(
            "outcome",
            _enum("audit_outcome", "success", "failure", "denied"),
            nullable=False,
            server_default="success",
        ),
        sa.Column("correlation_id", sa.String(64), nullable=True),
        sa.Column("metadata", sa.JSON(), nullable=False),
        sa.Column("source_ip_prefix", postgresql.INET(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index("ix_audit_events_tenant_id", "audit_events", ["tenant_id"])
    op.create_index("ix_audit_events_created_at", "audit_events", ["created_at"])
    op.create_index(
        "ix_audit_events_tenant_id_created_at", "audit_events", ["tenant_id", "created_at"]
    )
    op.create_index("ix_audit_events_tenant_id_action", "audit_events", ["tenant_id", "action"])
    op.create_index(
        "ix_audit_events_resource", "audit_events", ["tenant_id", "resource_type", "resource_id"]
    )
    op.create_index("ix_audit_events_correlation_id", "audit_events", ["correlation_id"])

    _install_row_level_security()
    _grant_runtime_role()


def _install_row_level_security() -> None:
    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY tenant_isolation ON {table}
                USING ({_TENANT_PREDICATE})
                WITH CHECK ({_TENANT_PREDICATE})
            """
        )

    # Append-only audit: writing is always allowed (platform-plane sign-in events
    # have no tenant yet), reading and mutating are tenant bound.
    op.execute("ALTER TABLE audit_events ENABLE ROW LEVEL SECURITY")
    op.execute("CREATE POLICY audit_append ON audit_events FOR INSERT WITH CHECK (true)")
    op.execute(
        f"CREATE POLICY audit_read ON audit_events FOR SELECT USING ({_TENANT_PREDICATE})"
    )
    op.execute(
        f"CREATE POLICY audit_update ON audit_events FOR UPDATE USING ({_TENANT_PREDICATE})"
    )
    op.execute(
        f"CREATE POLICY audit_delete ON audit_events FOR DELETE USING ({_TENANT_PREDICATE})"
    )


def _grant_runtime_role() -> None:
    """Grant DML to the restricted runtime role, if it exists.

    The role itself is created by the database bootstrap (see
    ``deployment/docker/postgres/init``) because its password must come from the
    environment and must never live in a migration.
    """
    # APP_ROLE is a deployment constant and the identifier is additionally quoted
    # by PostgreSQL's own format(%I). No request data reaches this statement.
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
                EXECUTE format('GRANT USAGE ON SCHEMA public TO %I', '{APP_ROLE}');
                EXECUTE format(
                    'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO %I',
                    '{APP_ROLE}'
                );
                EXECUTE format(
                    'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO %I', '{APP_ROLE}'
                );
                -- The runtime role must never read migration bookkeeping.
                EXECUTE format('REVOKE ALL ON TABLE alembic_version FROM %I', '{APP_ROLE}');
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    for table in (*TENANT_TABLES, "audit_events"):
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    op.drop_table("audit_events")
    op.drop_table("processing_rules")
    op.drop_table("mailboxes")
    op.drop_table("microsoft_connections")
    op.drop_table("projects")
    op.drop_table("customers")
    op.drop_table("tenant_settings")
    op.drop_table("refresh_sessions")
    op.drop_table("tenant_memberships")
    op.drop_table("users")
    op.drop_table("tenants")
