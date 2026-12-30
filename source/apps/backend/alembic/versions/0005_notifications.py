"""Operational notifications

One table.  Global search deliberately adds none: it runs ``ILIKE`` over columns
that already exist, so there is no index to build and nothing to keep in sync.

Row level security follows 0001-0004 exactly: the tenant isolation policy plus
DML-only for the runtime role.  Notifications are additionally scoped to one
recipient in the service layer - the policy protects the tenant boundary, the
repository protects the user boundary inside it.

Revision ID: 0005
Revises: 0004
Create Date: 2026-08-07
"""

from __future__ import annotations

import os
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "mailflow_demo_app"

NEW_TENANT_TABLES: tuple[str, ...] = ("notifications",)

_TENANT_PREDICATE = (
    "tenant_id = nullif(current_setting('app.current_tenant_id', true), '')::uuid"
)

NOTIFICATION_TYPES = (
    "import_completed",
    "import_failed",
    "document_needs_review",
    "document_ready_to_archive",
    "document_archived",
    "document_archive_failed",
    "connection_established",
    "connection_lost",
    "reauthorization_required",
    "automation_job_failed",
)

SEVERITIES = ("info", "success", "warning", "error", "critical")


def _enum(name: str, *values: str) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=False, length=64, create_constraint=True)


def upgrade() -> None:
    op.create_table(
        "notifications",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # Not nullable: a notification nobody is addressed by is a notification
        # nobody is responsible for reading.
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "notification_type", _enum("notification_type", *NOTIFICATION_TYPES), nullable=False
        ),
        sa.Column(
            "severity",
            _enum("notification_severity", *SEVERITIES),
            nullable=False,
            server_default="info",
        ),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("message", sa.String(1000), nullable=False),
        sa.Column("entity_type", sa.String(64), nullable=True),
        sa.Column("entity_id", sa.String(128), nullable=True),
        # An in-application path, never an absolute URL: the value is handed to
        # the router, and accepting a URL would make this table an open redirect.
        sa.Column("action_path", sa.String(500), nullable=True),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dedupe_key", sa.String(200), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
        ),
        # What stops a retrying worker from writing the same message twice.
        sa.UniqueConstraint(
            "tenant_id", "user_id", "dedupe_key", name="uq_notifications_recipient_dedupe"
        ),
    )
    op.create_index("ix_notifications_tenant_id", "notifications", ["tenant_id"])
    # The unread badge polls this shape on a timer; it must be an index hit.
    op.create_index(
        "ix_notifications_tenant_user_unread",
        "notifications",
        ["tenant_id", "user_id", "read_at", "created_at"],
    )
    op.create_index(
        "ix_notifications_tenant_user_created",
        "notifications",
        ["tenant_id", "user_id", "created_at"],
    )

    _install_row_level_security()
    _grant_runtime_role()


def _install_row_level_security() -> None:
    for table in NEW_TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY tenant_isolation ON {table}
                USING ({_TENANT_PREDICATE})
                WITH CHECK ({_TENANT_PREDICATE})
            """
        )


def _grant_runtime_role() -> None:
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
                EXECUTE format(
                    'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO %I',
                    '{APP_ROLE}'
                );
                EXECUTE format('REVOKE ALL ON TABLE alembic_version FROM %I', '{APP_ROLE}');
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    for table in NEW_TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    op.drop_index("ix_notifications_tenant_user_created", table_name="notifications")
    op.drop_index("ix_notifications_tenant_user_unread", table_name="notifications")
    op.drop_index("ix_notifications_tenant_id", table_name="notifications")
    op.drop_table("notifications")
