"""Microsoft 365 connection and read-only mail import

Extends the Sprint 1 placeholder into the tables the real OAuth flow and the
read-only import need.

Row level security follows the same model as ``0001``: every tenant-owned table
gets the standard isolation policy, and the runtime role receives DML only.
``microsoft_oauth_states`` and ``microsoft_stored_credentials`` are deliberately
*not* tenant-scoped at the database level:

* an OAuth callback arrives without a session, so the state row is what
  establishes the tenant binding - it is read by its 256-bit digest and validated
  in application code;
* stored credentials are reached only through a connection that was already
  resolved inside the tenant boundary, and the ciphertext binds the connection id
  as additional authenticated data, so a row cannot be used against another
  connection even if it were read.

Revision ID: 0002
Revises: 0001
Create Date: 2026-08-06
"""

from __future__ import annotations

import os
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "mailflow_demo_app"

NEW_TENANT_TABLES: tuple[str, ...] = (
    "mail_folders",
    "imported_messages",
    "message_attachments",
    "sync_cursors",
    "sync_runs",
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


def _tenant_fk() -> sa.Column:
    return sa.Column(
        "tenant_id",
        postgresql.UUID(as_uuid=True),
        sa.ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
    )


def _timestamps() -> tuple[sa.Column, sa.Column]:
    return (
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
    )


def _enum(name: str, *values: str) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=False, length=64, create_constraint=True)


def upgrade() -> None:
    # ------------------------------------------------ microsoft_connections ----
    op.alter_column("microsoft_connections", "scopes", new_column_name="granted_scopes")
    op.alter_column(
        "microsoft_connections",
        "encrypted_secret_reference",
        new_column_name="encrypted_credential_reference",
    )
    op.add_column(
        "microsoft_connections",
        sa.Column("microsoft_tenant_name", sa.String(200), nullable=True),
    )
    op.add_column(
        "microsoft_connections",
        sa.Column("microsoft_account_identifier", sa.String(320), nullable=True),
    )
    op.add_column(
        "microsoft_connections",
        sa.Column(
            "connected_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "microsoft_connections",
        sa.Column("last_validated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "microsoft_connections",
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "microsoft_connections", sa.Column("error_code", sa.String(64), nullable=True)
    )

    # --------------------------------------------------- microsoft_oauth_states ----
    op.create_table(
        "microsoft_oauth_states",
        _uuid_pk(),
        sa.Column("state_hash", sa.String(64), nullable=False),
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
            "connection_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("microsoft_connections.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("code_verifier_encrypted", sa.Text(), nullable=False),
        sa.Column("nonce", sa.String(64), nullable=False),
        sa.Column("redirect_uri", sa.String(500), nullable=False),
        sa.Column("requested_scopes", postgresql.ARRAY(sa.String(128)), nullable=False,
                  server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("correlation_id", sa.String(64), nullable=True),
        sa.UniqueConstraint("state_hash", name="uq_microsoft_oauth_states_state_hash"),
    )
    op.create_index(
        "ix_microsoft_oauth_states_expires_at", "microsoft_oauth_states", ["expires_at"]
    )
    op.create_index(
        "ix_microsoft_oauth_states_tenant_id", "microsoft_oauth_states", ["tenant_id"]
    )

    # ---------------------------------------------- microsoft_stored_credentials ----
    op.create_table(
        "microsoft_stored_credentials",
        _uuid_pk(),
        sa.Column("reference", sa.String(128), nullable=False),
        sa.Column(
            "connection_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("microsoft_connections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("key_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("ciphertext", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("reference", name="uq_microsoft_stored_credentials_reference"),
    )
    op.create_index(
        "ix_microsoft_stored_credentials_connection_id",
        "microsoft_stored_credentials",
        ["connection_id"],
    )

    # ------------------------------------------------------------- mailboxes ----
    op.add_column("mailboxes", sa.Column("microsoft_mailbox_id", sa.String(255), nullable=True))
    op.add_column(
        "mailboxes",
        sa.Column(
            "mailbox_type",
            _enum("mailbox_type", "user", "shared", "unknown"),
            nullable=False,
            server_default="user",
        ),
    )
    for column in (
        "initial_sync_completed_at",
        "last_sync_started_at",
        "last_sync_completed_at",
        "last_successful_sync_at",
    ):
        op.add_column("mailboxes", sa.Column(column, sa.DateTime(timezone=True), nullable=True))
    op.add_column("mailboxes", sa.Column("last_error_code", sa.String(64), nullable=True))

    # ----------------------------------------------------------- mail_folders ----
    op.create_table(
        "mail_folders",
        _uuid_pk(),
        _tenant_fk(),
        sa.Column(
            "mailbox_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("mailboxes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("microsoft_folder_id", sa.String(255), nullable=False),
        sa.Column("display_name", sa.String(255), nullable=False),
        sa.Column(
            "folder_type",
            _enum("mail_folder_type", "inbox", "archive", "sent", "other"),
            nullable=False,
            server_default="other",
        ),
        sa.Column("included_in_sync", sa.Boolean(), nullable=False,
                  server_default=sa.text("false")),
        *_timestamps(),
        sa.UniqueConstraint(
            "tenant_id", "mailbox_id", "microsoft_folder_id",
            name="uq_mail_folders_tenant_mailbox_folder",
        ),
    )
    op.create_index("ix_mail_folders_tenant_id", "mail_folders", ["tenant_id"])
    op.create_index(
        "ix_mail_folders_tenant_id_mailbox_id", "mail_folders", ["tenant_id", "mailbox_id"]
    )

    # ------------------------------------------------------ imported_messages ----
    op.create_table(
        "imported_messages",
        _uuid_pk(),
        _tenant_fk(),
        sa.Column(
            "mailbox_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("mailboxes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "folder_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("mail_folders.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("microsoft_message_id", sa.String(512), nullable=False),
        sa.Column("internet_message_id", sa.String(512), nullable=True),
        sa.Column("conversation_id", sa.String(512), nullable=True),
        sa.Column("parent_folder_id", sa.String(255), nullable=True),
        sa.Column("subject", sa.String(1000), nullable=True),
        sa.Column("sender_name", sa.String(320), nullable=True),
        sa.Column("sender_address", sa.String(320), nullable=True),
        sa.Column("to_recipients", postgresql.ARRAY(sa.String(320)), nullable=False,
                  server_default="{}"),
        sa.Column("cc_recipients", postgresql.ARRAY(sa.String(320)), nullable=False,
                  server_default="{}"),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("importance", sa.String(32), nullable=True),
        sa.Column("has_attachments", sa.Boolean(), nullable=False,
                  server_default=sa.text("false")),
        sa.Column("body_content_type", sa.String(16), nullable=True),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("body_text", sa.Text(), nullable=True),
        sa.Column("body_preview", sa.String(500), nullable=True),
        sa.Column("body_sanitized", sa.Boolean(), nullable=False,
                  server_default=sa.text("false")),
        sa.Column("body_truncated", sa.Boolean(), nullable=False,
                  server_default=sa.text("false")),
        sa.Column("blocked_remote_content", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_read", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("web_link", sa.String(1000), nullable=True),
        sa.Column("change_key", sa.String(255), nullable=True),
        sa.Column("source_last_modified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "import_status",
            _enum("message_import_status", "imported", "updated", "removed_at_source"),
            nullable=False,
            server_default="imported",
        ),
        sa.Column("removed_at_source_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("imported_at", sa.DateTime(timezone=True), nullable=False),
        *_timestamps(),
        # The idempotency key of the whole import pipeline.
        sa.UniqueConstraint(
            "tenant_id", "mailbox_id", "microsoft_message_id",
            name="uq_imported_messages_tenant_mailbox_message",
        ),
    )
    op.create_index("ix_imported_messages_tenant_id", "imported_messages", ["tenant_id"])
    op.create_index(
        "ix_imported_messages_tenant_received", "imported_messages", ["tenant_id", "received_at"]
    )
    op.create_index(
        "ix_imported_messages_tenant_mailbox_received",
        "imported_messages",
        ["tenant_id", "mailbox_id", "received_at"],
    )
    op.create_index(
        "ix_imported_messages_tenant_sender", "imported_messages",
        ["tenant_id", "sender_address"]
    )
    op.create_index(
        "ix_imported_messages_conversation", "imported_messages",
        ["tenant_id", "conversation_id"]
    )

    # ---------------------------------------------------- message_attachments ----
    op.create_table(
        "message_attachments",
        _uuid_pk(),
        _tenant_fk(),
        sa.Column(
            "message_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("imported_messages.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("microsoft_attachment_id", sa.String(512), nullable=False),
        sa.Column("name", sa.String(500), nullable=False),
        sa.Column("safe_name", sa.String(255), nullable=False),
        sa.Column("content_type", sa.String(255), nullable=True),
        sa.Column("size", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("is_inline", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("content_id", sa.String(255), nullable=True),
        sa.Column("attachment_type", sa.String(32), nullable=False, server_default="file"),
        sa.Column(
            "storage_status",
            _enum(
                "attachment_storage_status",
                "metadata_only", "quarantined", "blocked", "too_large", "failed",
            ),
            nullable=False,
            server_default="metadata_only",
        ),
        sa.Column("quarantine_object_reference", sa.String(500), nullable=True),
        sa.Column("checksum_sha256", sa.String(64), nullable=True),
        sa.Column("downloaded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("storage_error_code", sa.String(64), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint(
            "tenant_id", "message_id", "microsoft_attachment_id",
            name="uq_message_attachments_tenant_message_attachment",
        ),
    )
    op.create_index("ix_message_attachments_tenant_id", "message_attachments", ["tenant_id"])
    op.create_index(
        "ix_message_attachments_tenant_message", "message_attachments",
        ["tenant_id", "message_id"]
    )

    # ----------------------------------------------------------- sync_cursors ----
    op.create_table(
        "sync_cursors",
        _uuid_pk(),
        _tenant_fk(),
        sa.Column(
            "mailbox_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("mailboxes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "folder_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("mail_folders.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "cursor_type",
            _enum("sync_cursor_type", "delta"),
            nullable=False,
            server_default="delta",
        ),
        # Encrypted: a delta link is a bearer-like capability.
        sa.Column("delta_link_encrypted", sa.Text(), nullable=True),
        sa.Column("key_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("last_successful_sync_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint(
            "tenant_id", "mailbox_id", "folder_id", "cursor_type",
            name="uq_sync_cursors_tenant_mailbox_folder_type",
        ),
    )
    op.create_index("ix_sync_cursors_tenant_id", "sync_cursors", ["tenant_id"])

    # -------------------------------------------------------------- sync_runs ----
    op.create_table(
        "sync_runs",
        _uuid_pk(),
        _tenant_fk(),
        sa.Column(
            "mailbox_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("mailboxes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "trigger_type",
            _enum("sync_trigger_type", "initial", "manual", "scheduled"),
            nullable=False,
        ),
        sa.Column(
            "status",
            _enum("sync_status", "running", "succeeded", "partial", "failed"),
            nullable=False,
            server_default="running",
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("discovered_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("removed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("skipped_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("pages_fetched", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("throttled_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("correlation_id", sa.String(64), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("safe_error_summary", sa.String(500), nullable=True),
        *_timestamps(),
    )
    op.create_index("ix_sync_runs_tenant_id", "sync_runs", ["tenant_id"])
    op.create_index(
        "ix_sync_runs_tenant_mailbox_started", "sync_runs",
        ["tenant_id", "mailbox_id", "started_at"]
    )
    op.create_index("ix_sync_runs_tenant_status", "sync_runs", ["tenant_id", "status"])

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
    # APP_ROLE is a deployment constant and the identifier is additionally quoted
    # by PostgreSQL's own format(%I). No request data reaches this statement.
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

    op.drop_table("sync_runs")
    op.drop_table("sync_cursors")
    op.drop_table("message_attachments")
    op.drop_table("imported_messages")
    op.drop_table("mail_folders")

    op.drop_column("mailboxes", "last_error_code")
    for column in (
        "last_successful_sync_at",
        "last_sync_completed_at",
        "last_sync_started_at",
        "initial_sync_completed_at",
        "mailbox_type",
        "microsoft_mailbox_id",
    ):
        op.drop_column("mailboxes", column)

    op.drop_table("microsoft_stored_credentials")
    op.drop_table("microsoft_oauth_states")

    for column in (
        "error_code",
        "revoked_at",
        "last_validated_at",
        "connected_by_user_id",
        "microsoft_account_identifier",
        "microsoft_tenant_name",
    ):
        op.drop_column("microsoft_connections", column)
    op.alter_column(
        "microsoft_connections",
        "encrypted_credential_reference",
        new_column_name="encrypted_secret_reference",
    )
    op.alter_column("microsoft_connections", "granted_scopes", new_column_name="scopes")
