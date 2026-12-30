"""Document analysis, invoice extraction, assignment and archiving

Adds the tables the reviewed invoice workflow needs, and extends
``message_attachments`` with the workflow state that belongs on the attachment
itself rather than in a parallel table.

Row level security follows ``0001`` and ``0002`` exactly: every new tenant-owned
table gets the standard isolation policy and the runtime role receives DML only.
A test (`test_every_tenant_table_is_protected_or_explicitly_exempt`) fails if a
table is added here without one.

The downgrade is complete and lossless for the *schema*: it drops what this
revision created. It does of course discard the analysis data those tables hold,
which is the unavoidable meaning of dropping a table.

Revision ID: 0003
Revises: 0002
Create Date: 2026-08-06
"""

from __future__ import annotations

import os
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "mailflow_demo_app"

NEW_TENANT_TABLES: tuple[str, ...] = (
    "document_analyses",
    "invoice_extractions",
    "invoice_field_values",
    "assignment_proposals",
    "archive_records",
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


DOCUMENT_TYPES = (
    "invoice", "credit_note", "quote", "order", "delivery_note", "reminder", "other", "unknown",
)
REVIEW_STATUSES = ("proposed", "confirmed", "corrected", "rejected")
PROCESSING_STATUSES = (
    "discovered", "stored", "analysed", "needs_review", "ready_to_archive", "archived",
    "unsupported", "failed",
)


def upgrade() -> None:
    # ------------------------------------------- message_attachments extension --
    op.add_column(
        "message_attachments",
        sa.Column(
            "processing_status",
            _enum("attachment_processing_status", *PROCESSING_STATUSES),
            nullable=False,
            server_default="discovered",
        ),
    )
    op.add_column(
        "message_attachments",
        sa.Column("detected_content_type", sa.String(255), nullable=True),
    )
    op.add_column(
        "message_attachments",
        sa.Column("type_verified", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column(
        "message_attachments",
        sa.Column("type_mismatch", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column(
        "message_attachments",
        sa.Column("fetch_attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )
    op.add_column(
        "message_attachments",
        sa.Column("last_processed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "message_attachments",
        sa.Column("processing_error_code", sa.String(64), nullable=True),
    )
    op.add_column(
        "message_attachments",
        sa.Column("processing_error_message", sa.String(500), nullable=True),
    )
    op.add_column(
        "message_attachments",
        sa.Column(
            "duplicate_of_attachment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("message_attachments.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_message_attachments_tenant_processing",
        "message_attachments",
        ["tenant_id", "processing_status"],
    )
    op.create_index(
        "ix_message_attachments_tenant_checksum",
        "message_attachments",
        ["tenant_id", "checksum_sha256"],
    )

    # ------------------------------------------------------- document_analyses --
    op.create_table(
        "document_analyses",
        _uuid_pk(),
        _tenant_fk(),
        sa.Column(
            "attachment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("message_attachments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "message_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("imported_messages.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("is_current", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("document_type", _enum("document_type", *DOCUMENT_TYPES), nullable=False),
        sa.Column("confidence", sa.Numeric(4, 3), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "classification_method",
            _enum("document_classification_method", "structured_xml", "text_heuristics",
                  "format_only", "manual"),
            nullable=False,
        ),
        sa.Column("classification_signals", sa.JSON(), nullable=False,
                  server_default=sa.text("'[]'::json")),
        sa.Column(
            "extraction_status",
            _enum("document_extraction_status", "not_attempted", "succeeded", "partial",
                  "ocr_unavailable", "unsupported", "failed"),
            nullable=False,
        ),
        sa.Column("extracted_text", sa.Text(), nullable=True),
        sa.Column("extracted_text_chars", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("extraction_method", sa.String(32), nullable=True),
        sa.Column("pipeline_version", sa.String(32), nullable=False),
        sa.Column("review_status", _enum("document_review_status", *REVIEW_STATUSES),
                  nullable=False),
        sa.Column("requires_manual_review", sa.Boolean(), nullable=False,
                  server_default=sa.text("true")),
        sa.Column("warnings", sa.JSON(), nullable=False, server_default=sa.text("'[]'::json")),
        sa.Column("analysed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("error_message", sa.String(500), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("tenant_id", "attachment_id", "version",
                            name="uq_document_analyses_tenant_attachment_version"),
    )
    op.create_index("ix_document_analyses_tenant_id", "document_analyses", ["tenant_id"])
    op.create_index("ix_document_analyses_tenant_attachment", "document_analyses",
                    ["tenant_id", "attachment_id"])
    op.create_index("ix_document_analyses_tenant_current", "document_analyses",
                    ["tenant_id", "is_current"])
    op.create_index("ix_document_analyses_tenant_review", "document_analyses",
                    ["tenant_id", "review_status"])

    # ------------------------------------------------------ invoice_extractions --
    op.create_table(
        "invoice_extractions",
        _uuid_pk(),
        _tenant_fk(),
        sa.Column(
            "analysis_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("document_analyses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("invoice_number", sa.String(120), nullable=True),
        sa.Column("invoice_date", sa.Date(), nullable=True),
        sa.Column("service_date", sa.Date(), nullable=True),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("issuer_name", sa.String(300), nullable=True),
        sa.Column("issuer_address", sa.String(600), nullable=True),
        sa.Column("issuer_vat_id", sa.String(32), nullable=True),
        sa.Column("recipient_name", sa.String(300), nullable=True),
        sa.Column("recipient_address", sa.String(600), nullable=True),
        sa.Column("recipient_vat_id", sa.String(32), nullable=True),
        sa.Column("iban", sa.String(34), nullable=True),
        sa.Column("currency", sa.String(3), nullable=True),
        # Money is NUMERIC, never a float. See the model docstring.
        sa.Column("net_amount", sa.Numeric(18, 2), nullable=True),
        sa.Column("tax_amount", sa.Numeric(18, 2), nullable=True),
        sa.Column("gross_amount", sa.Numeric(18, 2), nullable=True),
        sa.Column("order_number", sa.String(120), nullable=True),
        sa.Column("project_reference", sa.String(120), nullable=True),
        sa.Column("customer_number", sa.String(64), nullable=True),
        sa.Column("payment_reference", sa.String(200), nullable=True),
        sa.Column("notes", sa.String(2000), nullable=True),
        sa.Column("validation_issues", sa.JSON(), nullable=False,
                  server_default=sa.text("'[]'::json")),
        *_timestamps(),
        sa.UniqueConstraint("tenant_id", "analysis_id", name="uq_invoice_extractions_analysis"),
    )
    op.create_index("ix_invoice_extractions_tenant_id", "invoice_extractions", ["tenant_id"])
    op.create_index("ix_invoice_extractions_tenant_number", "invoice_extractions",
                    ["tenant_id", "invoice_number"])

    # ----------------------------------------------------- invoice_field_values --
    op.create_table(
        "invoice_field_values",
        _uuid_pk(),
        _tenant_fk(),
        sa.Column(
            "extraction_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("invoice_extractions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("field_key", sa.String(64), nullable=False),
        sa.Column("raw_value", sa.String(600), nullable=True),
        sa.Column("normalized_value", sa.String(600), nullable=True),
        sa.Column("confidence", sa.Numeric(4, 3), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "source",
            _enum("invoice_field_source", "structured_xml", "document_text", "filename",
                  "mail_subject", "mail_body", "manual"),
            nullable=False,
        ),
        sa.Column("evidence", sa.String(400), nullable=True),
        sa.Column("manual_value", sa.String(600), nullable=True),
        sa.Column(
            "corrected_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("corrected_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("tenant_id", "extraction_id", "field_key",
                            name="uq_invoice_field_values_extraction_field"),
    )
    op.create_index("ix_invoice_field_values_tenant_id", "invoice_field_values", ["tenant_id"])
    op.create_index("ix_invoice_field_values_tenant_extraction", "invoice_field_values",
                    ["tenant_id", "extraction_id"])

    # ----------------------------------------------------- assignment_proposals --
    op.create_table(
        "assignment_proposals",
        _uuid_pk(),
        _tenant_fk(),
        sa.Column(
            "analysis_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("document_analyses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "proposed_customer_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("customers.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "proposed_project_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("projects.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("customer_confidence", sa.Numeric(4, 3), nullable=False,
                  server_default=sa.text("0")),
        sa.Column("project_confidence", sa.Numeric(4, 3), nullable=False,
                  server_default=sa.text("0")),
        sa.Column("signals", sa.JSON(), nullable=False, server_default=sa.text("'[]'::json")),
        sa.Column("reasons", sa.JSON(), nullable=False, server_default=sa.text("'[]'::json")),
        sa.Column("conflicts", sa.JSON(), nullable=False, server_default=sa.text("'[]'::json")),
        sa.Column("review_status", _enum("assignment_review_status", *REVIEW_STATUSES),
                  nullable=False),
        sa.Column(
            "confirmed_customer_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("customers.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "confirmed_project_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("projects.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "decided_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decision_note", sa.String(1000), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("tenant_id", "analysis_id", name="uq_assignment_proposals_analysis"),
    )
    op.create_index("ix_assignment_proposals_tenant_id", "assignment_proposals", ["tenant_id"])
    op.create_index("ix_assignment_proposals_tenant_review", "assignment_proposals",
                    ["tenant_id", "review_status"])

    # ---------------------------------------------------------- archive_records --
    op.create_table(
        "archive_records",
        _uuid_pk(),
        _tenant_fk(),
        sa.Column(
            "analysis_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("document_analyses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "attachment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("message_attachments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "customer_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("customers.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "project_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("projects.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("status", _enum("archive_status", "previewed", "archived", "failed"),
                  nullable=False),
        sa.Column("proposed_object_key", sa.String(1000), nullable=False),
        sa.Column("stored_object_key", sa.String(1000), nullable=True),
        sa.Column("storage_backend", sa.String(32), nullable=False, server_default="local"),
        sa.Column("content_hash_sha256", sa.String(64), nullable=False),
        # The constraint that makes a repeated archive release harmless.
        sa.Column("idempotency_key", sa.String(160), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "released_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("error_message", sa.String(500), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        *_timestamps(),
        sa.UniqueConstraint("tenant_id", "idempotency_key",
                            name="uq_archive_records_tenant_idempotency"),
    )
    op.create_index("ix_archive_records_tenant_id", "archive_records", ["tenant_id"])
    op.create_index("ix_archive_records_tenant_status", "archive_records",
                    ["tenant_id", "status"])
    op.create_index("ix_archive_records_tenant_analysis", "archive_records",
                    ["tenant_id", "analysis_id"])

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

    op.drop_table("archive_records")
    op.drop_table("assignment_proposals")
    op.drop_table("invoice_field_values")
    op.drop_table("invoice_extractions")
    op.drop_table("document_analyses")

    op.drop_index("ix_message_attachments_tenant_checksum", table_name="message_attachments")
    op.drop_index("ix_message_attachments_tenant_processing", table_name="message_attachments")
    for column in (
        "duplicate_of_attachment_id",
        "processing_error_message",
        "processing_error_code",
        "last_processed_at",
        "fetch_attempts",
        "type_mismatch",
        "type_verified",
        "detected_content_type",
        "processing_status",
    ):
        op.drop_column("message_attachments", column)
