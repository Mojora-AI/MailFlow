"""Automation settings, jobs, rules and decisions

Row level security follows 0001-0003 exactly: every new tenant-owned table gets
the standard isolation policy and the runtime role receives DML only.

Two properties of this migration matter more than the tables:

* **No existing tenant is switched into automatic archiving.** The backfill
  creates a settings row in ``assisted`` mode with ``auto_archive_enabled``
  false and no confirmation timestamp. The gate in ``decisions.py`` requires
  that timestamp, so automatic filing remains impossible until a person
  confirms it in the application.
* **Nothing existing is rewritten.** No analysis is reclassified, no confirmed
  decision is touched and no archived document is moved.

Revision ID: 0004
Revises: 0003
Create Date: 2026-08-07
"""

from __future__ import annotations

import os
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "mailflow_demo_app"

NEW_TENANT_TABLES: tuple[str, ...] = (
    "tenant_automation_settings",
    "processing_jobs",
    "automation_rules",
    "automation_rule_versions",
    "automation_rule_suggestions",
    "automation_rule_applications",
    "automation_decisions",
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


def _user_fk(name: str) -> sa.Column:
    return sa.Column(
        name,
        postgresql.UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )


def _enum(name: str, *values: str) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=False, length=64, create_constraint=True)


MODES = ("safe", "assisted", "automatic")
JOB_TYPES = (
    "mailbox_sync", "attachment_discovery", "document_processing", "auto_archive", "backfill",
)
JOB_STATUSES = ("pending", "leased", "succeeded", "failed", "dead", "cancelled")
DECISION_STATES = (
    "pending_processing", "processing", "ready_for_review", "ready_for_quick_approval",
    "auto_archivable", "archiving", "archived", "blocked", "failed", "unsupported",
)
RULE_ACTIONS = ("propose_only", "assign", "always_review", "allow_auto_archive")
RULE_STATUSES = ("active", "disabled", "paused_for_review")
SUGGESTION_STATUSES = ("open", "accepted", "rejected")


def upgrade() -> None:
    # ------------------------------------------ tenant_automation_settings --
    op.create_table(
        "tenant_automation_settings",
        _uuid_pk(),
        _tenant_fk(),
        sa.Column("mode", _enum("automation_mode", *MODES), nullable=False,
                  server_default="assisted"),
        sa.Column("automatic_mode_confirmed_at", sa.DateTime(timezone=True), nullable=True),
        _user_fk("automatic_mode_confirmed_by_user_id"),
        sa.Column("sync_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("sync_interval_minutes", sa.Integer(), nullable=False,
                  server_default=sa.text("15")),
        sa.Column("auto_process_attachments", sa.Boolean(), nullable=False,
                  server_default=sa.text("true")),
        # Never true by default. The gate additionally requires the confirmation
        # timestamp above, so a stray update here still cannot start archiving.
        sa.Column("auto_archive_enabled", sa.Boolean(), nullable=False,
                  server_default=sa.text("false")),
        sa.Column("require_project", sa.Boolean(), nullable=False,
                  server_default=sa.text("true")),
        sa.Column("min_confidence", sa.Numeric(4, 3), nullable=False,
                  server_default=sa.text("0.8")),
        sa.Column("rule_suggestions_enabled", sa.Boolean(), nullable=False,
                  server_default=sa.text("true")),
        sa.Column("rule_suggestion_threshold", sa.Integer(), nullable=False,
                  server_default=sa.text("3")),
        _user_fk("last_settings_change_by_user_id"),
        *_timestamps(),
        sa.UniqueConstraint("tenant_id", name="uq_tenant_automation_settings_tenant"),
        sa.CheckConstraint(
            "sync_interval_minutes >= 5", name="ck_tenant_automation_settings_min_interval"
        ),
        sa.CheckConstraint(
            "min_confidence >= 0 AND min_confidence <= 1",
            name="ck_tenant_automation_settings_confidence",
        ),
        # A database-level restatement of the product rule: automatic archiving
        # requires being in automatic mode *and* an explicit confirmation.
        sa.CheckConstraint(
            "NOT auto_archive_enabled OR "
            "(mode = 'automatic' AND automatic_mode_confirmed_at IS NOT NULL)",
            name="ck_tenant_automation_settings_auto_archive_optin",
        ),
    )
    op.create_index("ix_tenant_automation_settings_tenant_id",
                    "tenant_automation_settings", ["tenant_id"])

    # ------------------------------------------------------- processing_jobs --
    op.create_table(
        "processing_jobs",
        _uuid_pk(),
        _tenant_fk(),
        sa.Column("job_type", _enum("processing_job_type", *JOB_TYPES), nullable=False),
        sa.Column("status", _enum("processing_job_status", *JOB_STATUSES), nullable=False,
                  server_default="pending"),
        sa.Column("target_type", sa.String(32), nullable=False),
        sa.Column("target_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("idempotency_key", sa.String(200), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False, server_default=sa.text("'{}'::json")),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default=sa.text("5")),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("lease_owner", sa.String(120), nullable=True),
        sa.Column("leased_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("result", sa.JSON(), nullable=False, server_default=sa.text("'{}'::json")),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("error_message", sa.String(500), nullable=True),
        sa.Column("correlation_id", sa.String(64), nullable=True),
        _user_fk("requested_by_user_id"),
        *_timestamps(),
        sa.UniqueConstraint("tenant_id", "idempotency_key",
                            name="uq_processing_jobs_tenant_idempotency"),
    )
    op.create_index("ix_processing_jobs_tenant_id", "processing_jobs", ["tenant_id"])
    op.create_index("ix_processing_jobs_claim", "processing_jobs",
                    ["status", "next_attempt_at"])
    op.create_index("ix_processing_jobs_tenant_status", "processing_jobs",
                    ["tenant_id", "status"])
    op.create_index("ix_processing_jobs_tenant_type", "processing_jobs",
                    ["tenant_id", "job_type"])

    # ------------------------------------------------------ automation_rules --
    op.create_table(
        "automation_rules",
        _uuid_pk(),
        _tenant_fk(),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.String(1000), nullable=True),
        # Disabled on creation: a rule is reviewed before it acts.
        sa.Column("status", _enum("automation_rule_status", *RULE_STATUSES), nullable=False,
                  server_default="disabled"),
        sa.Column("priority", sa.Integer(), nullable=False, server_default=sa.text("100")),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("match_sender_address", sa.String(320), nullable=True),
        sa.Column("match_sender_domain", sa.String(255), nullable=True),
        sa.Column("match_issuer_vat_id", sa.String(32), nullable=True),
        sa.Column("match_iban", sa.String(34), nullable=True),
        sa.Column("match_subject_contains", sa.String(200), nullable=True),
        sa.Column("match_issuer_name_contains", sa.String(200), nullable=True),
        sa.Column("match_customer_number", sa.String(64), nullable=True),
        sa.Column("match_project_reference", sa.String(120), nullable=True),
        sa.Column("match_document_types", sa.JSON(), nullable=False,
                  server_default=sa.text("'[]'::json")),
        sa.Column("action", _enum("automation_rule_action", *RULE_ACTIONS), nullable=False,
                  server_default="propose_only"),
        # CASCADE, not SET NULL: a rule that points at a deleted customer would
        # be a rule with an unknowable target.
        sa.Column("target_customer_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("customers.id", ondelete="CASCADE"), nullable=True),
        sa.Column("target_project_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=True),
        _user_fk("created_by_user_id"),
        sa.Column("reason", sa.String(1000), nullable=True),
        sa.Column("created_from_suggestion_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("applied_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("corrected_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("last_applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("paused_reason", sa.String(500), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("tenant_id", "name", name="uq_automation_rules_tenant_name"),
    )
    op.create_index("ix_automation_rules_tenant_id", "automation_rules", ["tenant_id"])
    op.create_index("ix_automation_rules_tenant_status", "automation_rules",
                    ["tenant_id", "status"])
    op.create_index("ix_automation_rules_tenant_priority", "automation_rules",
                    ["tenant_id", "priority"])

    # ---------------------------------------------- automation_rule_versions --
    op.create_table(
        "automation_rule_versions",
        _uuid_pk(),
        _tenant_fk(),
        sa.Column("rule_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("automation_rules.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("definition", sa.JSON(), nullable=False, server_default=sa.text("'{}'::json")),
        _user_fk("changed_by_user_id"),
        sa.Column("change_note", sa.String(500), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("tenant_id", "rule_id", "version",
                            name="uq_automation_rule_versions_rule_version"),
    )
    op.create_index("ix_automation_rule_versions_tenant_id",
                    "automation_rule_versions", ["tenant_id"])
    op.create_index("ix_automation_rule_versions_tenant_rule",
                    "automation_rule_versions", ["tenant_id", "rule_id"])

    # ------------------------------------------- automation_rule_suggestions --
    op.create_table(
        "automation_rule_suggestions",
        _uuid_pk(),
        _tenant_fk(),
        sa.Column("signature", sa.String(80), nullable=False),
        sa.Column("status", _enum("automation_rule_suggestion_status", *SUGGESTION_STATUSES),
                  nullable=False, server_default="open"),
        sa.Column("match_sender_address", sa.String(320), nullable=True),
        sa.Column("match_sender_domain", sa.String(255), nullable=True),
        sa.Column("match_issuer_vat_id", sa.String(32), nullable=True),
        sa.Column("target_customer_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("customers.id", ondelete="CASCADE"), nullable=True),
        sa.Column("target_project_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=True),
        sa.Column("observation_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("evidence_analysis_ids", sa.JSON(), nullable=False,
                  server_default=sa.text("'[]'::json")),
        _user_fk("decided_by_user_id"),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("tenant_id", "signature",
                            name="uq_automation_rule_suggestions_signature"),
    )
    op.create_index("ix_automation_rule_suggestions_tenant_id",
                    "automation_rule_suggestions", ["tenant_id"])
    op.create_index("ix_automation_rule_suggestions_tenant_status",
                    "automation_rule_suggestions", ["tenant_id", "status"])

    # ------------------------------------------ automation_rule_applications --
    op.create_table(
        "automation_rule_applications",
        _uuid_pk(),
        _tenant_fk(),
        sa.Column("rule_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("automation_rules.id", ondelete="CASCADE"), nullable=False),
        sa.Column("rule_version", sa.Integer(), nullable=False),
        sa.Column("analysis_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("document_analyses.id", ondelete="CASCADE"), nullable=False),
        sa.Column("action", _enum("automation_rule_application_action", *RULE_ACTIONS),
                  nullable=False),
        sa.Column("corrected", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("corrected_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("tenant_id", "rule_id", "analysis_id",
                            name="uq_automation_rule_applications_rule_analysis"),
    )
    op.create_index("ix_automation_rule_applications_tenant_id",
                    "automation_rule_applications", ["tenant_id"])
    op.create_index("ix_automation_rule_applications_tenant_rule",
                    "automation_rule_applications", ["tenant_id", "rule_id"])

    # ------------------------------------------------- automation_decisions --
    op.create_table(
        "automation_decisions",
        _uuid_pk(),
        _tenant_fk(),
        sa.Column("analysis_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("document_analyses.id", ondelete="CASCADE"), nullable=False),
        sa.Column("state", _enum("automation_decision_state", *DECISION_STATES),
                  nullable=False, server_default="pending_processing"),
        sa.Column("evaluated_mode", _enum("automation_decision_mode", *MODES), nullable=False,
                  server_default="assisted"),
        sa.Column("gate_snapshot", sa.JSON(), nullable=False,
                  server_default=sa.text("'[]'::json")),
        sa.Column("blocking_reasons", sa.JSON(), nullable=False,
                  server_default=sa.text("'[]'::json")),
        sa.Column("warnings", sa.JSON(), nullable=False, server_default=sa.text("'[]'::json")),
        sa.Column("snapshot_fingerprint", sa.String(64), nullable=False, server_default=""),
        sa.Column("applied_rule_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("automation_rules.id", ondelete="SET NULL"), nullable=True),
        sa.Column("applied_rule_version", sa.Integer(), nullable=True),
        sa.Column("reasons", sa.JSON(), nullable=False, server_default=sa.text("'[]'::json")),
        sa.Column("evaluated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("locked", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        _user_fk("locked_by_user_id"),
        sa.Column("lock_reason", sa.String(500), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("tenant_id", "analysis_id",
                            name="uq_automation_decisions_analysis"),
    )
    op.create_index("ix_automation_decisions_tenant_id", "automation_decisions", ["tenant_id"])
    op.create_index("ix_automation_decisions_tenant_state", "automation_decisions",
                    ["tenant_id", "state"])

    _install_row_level_security()
    _grant_runtime_role()
    _backfill_settings()


def _backfill_settings() -> None:
    """Give every existing tenant safe settings.

    ``assisted`` with archiving off and no confirmation timestamp - which the
    check constraint above and the runtime gate both require before anything can
    be filed automatically. Idempotent: re-running inserts nothing.
    """
    op.execute(
        """
        INSERT INTO tenant_automation_settings (
            id, tenant_id, mode, sync_enabled, sync_interval_minutes,
            auto_process_attachments, auto_archive_enabled, require_project,
            min_confidence, rule_suggestions_enabled, rule_suggestion_threshold,
            created_at, updated_at
        )
        SELECT gen_random_uuid(), t.id, 'assisted', true, 15, true, false, true,
               0.8, true, 3, now(), now()
          FROM tenants t
         WHERE NOT EXISTS (
                   SELECT 1 FROM tenant_automation_settings s WHERE s.tenant_id = t.id
               )
        """
    )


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

    op.drop_table("automation_decisions")
    op.drop_table("automation_rule_applications")
    op.drop_table("automation_rule_suggestions")
    op.drop_table("automation_rule_versions")
    op.drop_table("automation_rules")
    op.drop_table("processing_jobs")
    op.drop_table("tenant_automation_settings")
