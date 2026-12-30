"""Review workplace and controlled rule learning

Purely additive. Every column arrives with a default that preserves the
behaviour of the rows already in the database:

* No rule is activated. ``draft`` is added to the status vocabulary, but no
  existing row changes status, and the matcher already refuses anything that is
  not ``active``.
* No tenant's automation mode is touched, and ``auto_archive_enabled`` stays
  exactly as it is.
* Existing decisions keep their gate snapshots and fingerprints. ``lock_version``
  starts at 1 for every row, which is what a browser that has never seen the new
  field would send anyway.
* Archived and confirmed documents are not read, let alone rewritten.

The enums in this schema are ``VARCHAR`` plus a ``CHECK`` constraint rather than
native PostgreSQL enum types (see 0004), so widening one means replacing its
constraint. The constraint names are looked up rather than spelled out: the
generated name is truncated and hashed once it passes 63 characters, and
hardcoding a hash is the kind of thing that works until it silently does not.

Revision ID: 0006
Revises: 0005
Create Date: 2026-08-07
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


RULE_STATUS_BEFORE = ("active", "disabled", "paused_for_review")
RULE_STATUS_AFTER = ("draft", *RULE_STATUS_BEFORE)

SUGGESTION_STATUS_BEFORE = ("open", "accepted", "rejected")
SUGGESTION_STATUS_AFTER = (
    "open",
    "reviewed",
    "rejected",
    "drafted",
    "activated",
    "superseded",
)

RULE_ORIGIN = ("manual", "suggestion")


def _replace_check(table: str, column: str, new_name: str, values: Sequence[str]) -> None:
    """Swap the value list a column is checked against.

    The existing constraint is found by inspecting ``pg_constraint`` for the one
    that governs this column, so a truncated or hashed generated name does not
    matter.
    """
    connection = op.get_bind()
    existing = connection.execute(
        sa.text(
            """
            SELECT con.conname
            FROM pg_constraint con
            JOIN pg_class rel ON rel.oid = con.conrelid
            JOIN pg_attribute att
              ON att.attrelid = rel.oid AND att.attnum = ANY (con.conkey)
            WHERE con.contype = 'c'
              AND rel.relname = :table
              AND att.attname = :column
            """
        ),
        {"table": table, "column": column},
    ).scalars().all()
    for name in existing:
        op.execute(f'ALTER TABLE {table} DROP CONSTRAINT "{name}"')

    rendered = ", ".join(f"'{value}'" for value in values)
    op.execute(
        f'ALTER TABLE {table} ADD CONSTRAINT "{new_name}" '
        f"CHECK ({column}::text = ANY (ARRAY[{rendered}]::text[]))"
    )


def upgrade() -> None:
    # ---- rules: a draft state, and who switched the rule on ----------------
    _replace_check(
        "automation_rules", "status", "ck_automation_rules_status", RULE_STATUS_AFTER
    )
    op.add_column(
        "automation_rules",
        sa.Column(
            "origin",
            sa.String(length=64),
            nullable=False,
            server_default="manual",
        ),
    )
    op.execute(
        'ALTER TABLE automation_rules ADD CONSTRAINT "ck_automation_rules_origin" '
        "CHECK (origin::text = ANY (ARRAY["
        + ", ".join(f"'{value}'" for value in RULE_ORIGIN)
        + "]::text[]))"
    )
    op.add_column(
        "automation_rules",
        sa.Column("activated_by_user_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "fk_automation_rules_activated_by",
        "automation_rules",
        "users",
        ["activated_by_user_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column(
        "automation_rules",
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "automation_rules",
        sa.Column("disabled_reason", sa.String(length=500), nullable=True),
    )

    # Rules that already exist were created and switched on in one step, before
    # the two acts were separable. Recording the creation time as the activation
    # time is the only honest answer available; inventing an activating user is
    # not, so that column stays NULL.
    op.execute(
        "UPDATE automation_rules SET activated_at = created_at WHERE status = 'active'"
    )

    # ---- suggestions: evidence against, scope, and the draft they produced --
    _replace_check(
        "automation_rule_suggestions",
        "status",
        "ck_automation_rule_suggestions_status",
        SUGGESTION_STATUS_AFTER,
    )
    op.execute(
        "UPDATE automation_rule_suggestions SET status = 'drafted' WHERE status = 'accepted'"
    )
    op.add_column(
        "automation_rule_suggestions",
        sa.Column(
            "counter_example_count", sa.Integer(), nullable=False, server_default="0"
        ),
    )
    op.add_column(
        "automation_rule_suggestions",
        sa.Column(
            "scope_document_types",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'[]'::json"),
        ),
    )
    op.add_column(
        "automation_rule_suggestions",
        sa.Column("reason", sa.String(length=1000), nullable=True),
    )
    op.add_column(
        "automation_rule_suggestions",
        sa.Column(
            "conflict_notes",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'[]'::json"),
        ),
    )
    op.add_column(
        "automation_rule_suggestions",
        sa.Column("rejected_reason", sa.String(length=500), nullable=True),
    )
    op.add_column(
        "automation_rule_suggestions",
        sa.Column("drafted_rule_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "fk_automation_rule_suggestions_drafted_rule",
        "automation_rule_suggestions",
        "automation_rules",
        ["drafted_rule_id"],
        ["id"],
        ondelete="SET NULL",
    )

    # ---- decisions: the token a reviewer's open page writes back -----------
    op.add_column(
        "automation_decisions",
        sa.Column("lock_version", sa.Integer(), nullable=False, server_default="1"),
    )


def downgrade() -> None:
    op.drop_column("automation_decisions", "lock_version")

    op.drop_constraint(
        "fk_automation_rule_suggestions_drafted_rule",
        "automation_rule_suggestions",
        type_="foreignkey",
    )
    for column in (
        "drafted_rule_id",
        "rejected_reason",
        "conflict_notes",
        "reason",
        "scope_document_types",
        "counter_example_count",
    ):
        op.drop_column("automation_rule_suggestions", column)
    # Anything the widened vocabulary allowed has to fit the old one again.
    op.execute(
        "UPDATE automation_rule_suggestions SET status = 'accepted' "
        "WHERE status IN ('drafted', 'activated')"
    )
    op.execute(
        "UPDATE automation_rule_suggestions SET status = 'open' "
        "WHERE status IN ('reviewed', 'superseded')"
    )
    _replace_check(
        "automation_rule_suggestions",
        "status",
        "ck_automation_rule_suggestions_status",
        SUGGESTION_STATUS_BEFORE,
    )

    op.drop_constraint(
        "fk_automation_rules_activated_by", "automation_rules", type_="foreignkey"
    )
    for column in ("disabled_reason", "activated_at", "activated_by_user_id", "origin"):
        op.drop_column("automation_rules", column)
    # A draft has never been in effect, so disabling it loses nothing.
    op.execute("UPDATE automation_rules SET status = 'disabled' WHERE status = 'draft'")
    _replace_check(
        "automation_rules", "status", "ck_automation_rules_status", RULE_STATUS_BEFORE
    )
