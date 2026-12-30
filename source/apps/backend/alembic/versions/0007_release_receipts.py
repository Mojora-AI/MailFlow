"""Idempotency receipts for the release path

One new table and nothing else. Strictly additive:

* No existing row is read, rewritten or reinterpreted. Confirmed assignments,
  archived documents, rule applications and audit entries are untouched.
* No rule is activated, no tenant's mode changes and ``auto_archive_enabled``
  is not set anywhere.
* The table starts empty, which is exactly what "no release has been retried
  yet" means - so an installation that upgrades mid-flight loses nothing.

Row level security follows 0001-0004 unchanged: the standard tenant policy plus
DML for the runtime role.

Revision ID: 0007
Revises: 0006
Create Date: 2026-08-08
"""

from __future__ import annotations

import os
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "mailflow_demo_app"

NEW_TENANT_TABLES: tuple[str, ...] = ("approval_receipts",)

_TENANT_PREDICATE = (
    "tenant_id = nullif(current_setting('app.current_tenant_id', true), '')::uuid"
)


def upgrade() -> None:
    op.create_table(
        "approval_receipts",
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
        sa.Column("idempotency_key", sa.String(200), nullable=False),
        sa.Column("scope", sa.String(16), nullable=False),
        sa.Column("request_fingerprint", sa.String(64), nullable=False),
        sa.Column(
            "response_json", sa.JSON(), nullable=False, server_default=sa.text("'{}'::json")
        ),
        sa.Column("correlation_id", sa.String(64), nullable=True),
        sa.Column(
            "created_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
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
        sa.UniqueConstraint(
            "tenant_id", "idempotency_key", name="uq_approval_receipts_tenant_key"
        ),
        sa.CheckConstraint(
            "scope IN ('single', 'batch')", name="ck_approval_receipts_scope"
        ),
    )
    op.create_index("ix_approval_receipts_tenant_id", "approval_receipts", ["tenant_id"])
    op.create_index(
        "ix_approval_receipts_tenant_created",
        "approval_receipts",
        ["tenant_id", "created_at"],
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
    op.drop_table("approval_receipts")
