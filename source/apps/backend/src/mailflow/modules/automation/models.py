"""Automation settings, jobs, rules and recorded decisions.

Every table here is tenant scoped and therefore needs a row level security
policy in the migration - the registry test enforces that.

Two modelling choices are load bearing:

* **Rules are versioned, decisions reference a version.** A decision that says
  "archived because rule R matched" is worthless if R has since been edited. The
  applied version is immutable and referenced by id, so the trail keeps meaning.
* **A job is a row, not a memory structure.** The worker leases rows. That is
  what lets a restart resume, lets two processes coexist, and makes "what is the
  automation doing" a query rather than a guess.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from mailflow.db.base import Base, TenantScopedMixin, TimestampMixin, UUIDPrimaryKeyMixin
from mailflow.db.types import enum_type


# --------------------------------------------------------------------------- #
# Vocabulary
# --------------------------------------------------------------------------- #
class AutomationMode(StrEnum):
    """How much the tenant lets MailFlow do on its own."""

    #: Fetch and analyse automatically; every business decision stays manual.
    safe = "safe"
    #: The default. Everything is prepared, and a clear case needs one release.
    assisted = "assisted"
    #: A fully gated case is archived without a person. Explicit opt-in only.
    automatic = "automatic"


class JobType(StrEnum):
    mailbox_sync = "mailbox_sync"
    attachment_discovery = "attachment_discovery"
    document_processing = "document_processing"
    auto_archive = "auto_archive"
    backfill = "backfill"


class JobStatus(StrEnum):
    pending = "pending"
    #: Claimed by a worker; `leased_until` says for how long.
    leased = "leased"
    succeeded = "succeeded"
    #: Failed, will be retried after `next_attempt_at`.
    failed = "failed"
    #: Out of attempts. Visible, and restartable by a person.
    dead = "dead"
    cancelled = "cancelled"


class DecisionState(StrEnum):
    """Where a document stands in the automated decision process."""

    pending_processing = "pending_processing"
    processing = "processing"
    #: A person has to look: something is missing, unclear or contradictory.
    ready_for_review = "ready_for_review"
    #: Everything checks out; one release finishes it.
    ready_for_quick_approval = "ready_for_quick_approval"
    #: Every gate passed and the tenant is in automatic mode.
    auto_archivable = "auto_archivable"
    archiving = "archiving"
    archived = "archived"
    #: Deliberately held back, by a person or by a rule.
    blocked = "blocked"
    failed = "failed"
    unsupported = "unsupported"


class RuleAction(StrEnum):
    propose_only = "propose_only"
    assign = "assign"
    always_review = "always_review"
    #: Permits automatic archiving - *in addition to*, never instead of, the
    #: global gates.
    allow_auto_archive = "allow_auto_archive"


class RuleStatus(StrEnum):
    #: Written but inert. Everything born from a suggestion starts here, and
    #: only an explicit activation by a person moves it to ``active``.
    draft = "draft"
    active = "active"
    disabled = "disabled"
    #: Paused by the system after repeated corrections. Not edited - a person
    #: decides what the rule should say.
    paused_for_review = "paused_for_review"


class RuleOrigin(StrEnum):
    """Where the rule came from.

    Recorded because "a person wrote this" and "MailFlow proposed this and a
    person accepted it" are different claims, and the second one is the only
    kind an automated proposal may ever produce.
    """

    manual = "manual"
    suggestion = "suggestion"


class SuggestionStatus(StrEnum):
    """The life of a proposal, which always ends at a human decision."""

    #: Proposed by MailFlow, untouched.
    open = "open"
    #: Someone has looked at it and neither rejected nor adopted it yet.
    reviewed = "reviewed"
    #: Rejected. Remembered forever, so the same proposal cannot come back.
    rejected = "rejected"
    #: Turned into a rule *draft*. Still not in effect.
    drafted = "drafted"
    #: The draft it produced was explicitly activated.
    activated = "activated"
    #: The evidence no longer holds, e.g. a rule now covers the same case.
    superseded = "superseded"


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #
class TenantAutomationSettings(
    UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base
):
    """One row per tenant. Created on demand with safe defaults."""

    __tablename__ = "tenant_automation_settings"
    __table_args__ = (
        UniqueConstraint("tenant_id", name="uq_tenant_automation_settings_tenant"),
    )

    mode: Mapped[AutomationMode] = mapped_column(
        enum_type(AutomationMode, "automation_mode"),
        nullable=False,
        default=AutomationMode.assisted,
        server_default=AutomationMode.assisted.value,
    )
    #: Set only when a person switches to `automatic`, and cleared when they
    #: leave it. Its presence is what the gate checks - a default value can
    #: never stand in for a decision.
    automatic_mode_confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    automatic_mode_confirmed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    sync_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    sync_interval_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=15, server_default="15"
    )
    auto_process_attachments: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    #: Only consulted in `automatic` mode; a tenant can be in automatic mode and
    #: still have archiving switched off while they watch the queue.
    auto_archive_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    require_project: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    #: The tenant's own floor. Clamped upward against
    #: ``automation_absolute_min_confidence``; an administrator cannot go below.
    min_confidence: Mapped[float] = mapped_column(
        Numeric(4, 3), nullable=False, default=0.8, server_default="0.8"
    )
    rule_suggestions_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    rule_suggestion_threshold: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3, server_default="3"
    )

    last_settings_change_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


# --------------------------------------------------------------------------- #
# Jobs
# --------------------------------------------------------------------------- #
class ProcessingJob(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """One unit of background work.

    ``idempotency_key`` is what keeps a queue from growing without bound: the
    same work for the same target is one row, whether it was enqueued by the
    scheduler, by an import or by a backfill.
    """

    __tablename__ = "processing_jobs"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "idempotency_key", name="uq_processing_jobs_tenant_idempotency"
        ),
        Index("ix_processing_jobs_claim", "status", "next_attempt_at"),
        Index("ix_processing_jobs_tenant_status", "tenant_id", "status"),
        Index("ix_processing_jobs_tenant_type", "tenant_id", "job_type"),
    )

    job_type: Mapped[JobType] = mapped_column(
        enum_type(JobType, "processing_job_type"), nullable=False
    )
    status: Mapped[JobStatus] = mapped_column(
        enum_type(JobStatus, "processing_job_status"),
        nullable=False,
        default=JobStatus.pending,
    )
    #: ``mailbox``, ``message``, ``attachment``, ``document_analysis`` or
    #: ``tenant`` - whichever the job acts on.
    target_type: Mapped[str] = mapped_column(String(32), nullable=False)
    target_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)

    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    #: Earliest time this job may be claimed. Backoff is expressed here rather
    #: than by sleeping, so a restart cannot lose it.
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    #: Identifies the worker holding the lease, for diagnosis only.
    lease_owner: Mapped[str | None] = mapped_column(String(120), nullable=True)
    leased_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: Free-form counters (messages seen, attachments found, …). Numbers only.
    result: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: Set when a person asked for this, absent when the scheduler did.
    requested_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


# --------------------------------------------------------------------------- #
# Rules
# --------------------------------------------------------------------------- #
class AutomationRule(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """A tenant's own, visible, editable automation rule.

    Conditions are **columns, not a pattern language**. That is deliberate: a
    free-form matcher would need a regular expression, and a regular expression
    supplied through the API is a denial-of-service waiting to happen. Every
    condition here is an equality or a plain substring, which is enough for the
    cases that actually recur and cannot be made to backtrack.
    """

    __tablename__ = "automation_rules"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_automation_rules_tenant_name"),
        Index("ix_automation_rules_tenant_status", "tenant_id", "status"),
        Index("ix_automation_rules_tenant_priority", "tenant_id", "priority"),
    )

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    status: Mapped[RuleStatus] = mapped_column(
        enum_type(RuleStatus, "automation_rule_status"),
        nullable=False,
        default=RuleStatus.disabled,
        server_default=RuleStatus.disabled.value,
    )
    #: Lower runs first.
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    #: Incremented on every change to a matching condition or action. Decisions
    #: reference this number together with the id.
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    # ---- conditions (all optional; all must match when present) ----------- #
    match_sender_address: Mapped[str | None] = mapped_column(String(320), nullable=True)
    match_sender_domain: Mapped[str | None] = mapped_column(String(255), nullable=True)
    match_issuer_vat_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    match_iban: Mapped[str | None] = mapped_column(String(34), nullable=True)
    #: Plain, case-insensitive substring. Never a pattern.
    match_subject_contains: Mapped[str | None] = mapped_column(String(200), nullable=True)
    match_issuer_name_contains: Mapped[str | None] = mapped_column(String(200), nullable=True)
    match_customer_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    match_project_reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    #: Empty list means "any supported document type".
    match_document_types: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list
    )

    # ---- action ------------------------------------------------------------ #
    action: Mapped[RuleAction] = mapped_column(
        enum_type(RuleAction, "automation_rule_action"),
        nullable=False,
        default=RuleAction.propose_only,
    )
    target_customer_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("customers.id", ondelete="CASCADE"), nullable=True
    )
    target_project_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), nullable=True
    )

    # ---- provenance and health --------------------------------------------- #
    origin: Mapped[RuleOrigin] = mapped_column(
        enum_type(RuleOrigin, "automation_rule_origin"),
        nullable=False,
        default=RuleOrigin.manual,
        server_default=RuleOrigin.manual.value,
    )
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    #: Who turned it on, and when. Separate from the author on purpose: writing a
    #: rule and putting it into production are two different acts, and only the
    #: second one changes what happens to a customer's documents.
    activated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    activated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: Why a person switched it off. Distinct from ``paused_reason``, which is
    #: what the system says when it pauses a rule by itself.
    disabled_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    #: Why this rule exists, in the author's words.
    reason: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    #: Set when the rule grew out of an accepted suggestion.
    created_from_suggestion_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), nullable=True
    )
    applied_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    #: How often a person overrode what this rule decided. The honest measure of
    #: whether it is any good.
    corrected_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_applied_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    paused_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)


class AutomationRuleVersion(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """An immutable snapshot of a rule as it stood when it was applied.

    Without this, "archived because rule R said so" degrades into a claim about
    the rule's *current* text. The snapshot is what makes the audit trail a
    record rather than a description of the present.
    """

    __tablename__ = "automation_rule_versions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "rule_id", "version", name="uq_automation_rule_versions_rule_version"
        ),
        Index("ix_automation_rule_versions_tenant_rule", "tenant_id", "rule_id"),
    )

    rule_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("automation_rules.id", ondelete="CASCADE"),
        nullable=False,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    #: The full rule definition at that moment.
    definition: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    changed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    change_note: Mapped[str | None] = mapped_column(String(500), nullable=True)


class AutomationRuleSuggestion(
    UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base
):
    """A rule MailFlow noticed but did not create.

    A suggestion never activates itself, and a rejected one does not come back:
    ``status`` is the memory that stops the same proposal nagging on every
    document.
    """

    __tablename__ = "automation_rule_suggestions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "signature", name="uq_automation_rule_suggestions_signature"
        ),
        Index("ix_automation_rule_suggestions_tenant_status", "tenant_id", "status"),
    )

    #: Stable hash of the conditions, so the same suggestion is one row.
    signature: Mapped[str] = mapped_column(String(80), nullable=False)
    status: Mapped[SuggestionStatus] = mapped_column(
        enum_type(SuggestionStatus, "automation_rule_suggestion_status"),
        nullable=False,
        default=SuggestionStatus.open,
    )
    match_sender_address: Mapped[str | None] = mapped_column(String(320), nullable=True)
    match_sender_domain: Mapped[str | None] = mapped_column(String(255), nullable=True)
    match_issuer_vat_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    target_customer_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("customers.id", ondelete="CASCADE"), nullable=True
    )
    target_project_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), nullable=True
    )
    #: How many consistent confirmations produced this.
    observation_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    #: Confirmed assignments that went the *other* way. A proposal with any of
    #: these is not a pattern, it is a coincidence, and it must not be offered.
    counter_example_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    #: Ids of the analyses that support it, for the reviewer to check.
    evidence_analysis_ids: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list
    )
    #: The document types the evidence was drawn from - the scope the reviewer is
    #: agreeing to when they adopt it.
    scope_document_types: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list
    )
    #: Why MailFlow thinks this is a pattern, in German, derived from the counts.
    #: Never the sole source of a condition - the conditions come from the
    #: recorded facts, this only explains them.
    reason: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    #: Names of active rules that would collide with this proposal.
    conflict_notes: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    #: Why a person said no. Kept so the refusal can be explained later.
    rejected_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    #: The draft this proposal produced, once someone adopted it.
    drafted_rule_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("automation_rules.id", ondelete="SET NULL"),
        nullable=True,
    )
    decided_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AutomationRuleApplication(
    UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base
):
    """One recorded use of a rule on one document.

    Kept as its own row rather than a counter so that a correction can be tied
    back to the exact application it corrected - which is what makes the
    ``corrected_count`` on the rule an honest number instead of an estimate.
    """

    __tablename__ = "automation_rule_applications"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "rule_id", "analysis_id",
            name="uq_automation_rule_applications_rule_analysis",
        ),
        Index("ix_automation_rule_applications_tenant_rule", "tenant_id", "rule_id"),
    )

    rule_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("automation_rules.id", ondelete="CASCADE"),
        nullable=False,
    )
    rule_version: Mapped[int] = mapped_column(Integer, nullable=False)
    analysis_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("document_analyses.id", ondelete="CASCADE"),
        nullable=False,
    )
    action: Mapped[RuleAction] = mapped_column(
        enum_type(RuleAction, "automation_rule_application_action"), nullable=False
    )
    #: Set when a person changed what the rule decided.
    corrected: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    corrected_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


# --------------------------------------------------------------------------- #
# Decisions
# --------------------------------------------------------------------------- #
class AutomationDecision(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """The evaluated automation state of one document analysis.

    ``gate_snapshot`` records *which* gates were checked and how they came out,
    and ``snapshot_fingerprint`` is a hash of the inputs that mattered. Before a
    document is archived automatically the gates are evaluated again and the
    fingerprint compared: if a rule, a customer or the document itself changed in
    between, the stale decision is discarded rather than acted on.
    """

    __tablename__ = "automation_decisions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "analysis_id", name="uq_automation_decisions_analysis"),
        Index("ix_automation_decisions_tenant_state", "tenant_id", "state"),
    )

    analysis_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("document_analyses.id", ondelete="CASCADE"),
        nullable=False,
    )
    state: Mapped[DecisionState] = mapped_column(
        enum_type(DecisionState, "automation_decision_state"),
        nullable=False,
        default=DecisionState.pending_processing,
    )
    #: The mode the tenant was in when this was evaluated.
    evaluated_mode: Mapped[AutomationMode] = mapped_column(
        enum_type(AutomationMode, "automation_decision_mode"),
        nullable=False,
        default=AutomationMode.assisted,
    )
    #: ``[{"gate": ..., "passed": bool, "detail": ...}]`` - every gate, not only
    #: the failing ones, so a reviewer can see what was actually checked.
    gate_snapshot: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    blocking_reasons: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    warnings: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    snapshot_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, default="")

    applied_rule_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("automation_rules.id", ondelete="SET NULL"),
        nullable=True,
    )
    applied_rule_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: Short German sentences explaining the decision, shown verbatim.
    reasons: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)

    evaluated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: A person deliberately held this document back.
    locked: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    locked_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    lock_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)

    #: Bumped on every change a person or the worker makes to this document's
    #: decision. A client sends back the number it rendered; if it no longer
    #: matches, the browser is looking at a stale page and its write is refused
    #: rather than silently applied on top of someone else's.
    #:
    #: Deliberately not `snapshot_fingerprint`: that answers "did the *inputs*
    #: change", which is a different question from "did someone else edit this
    #: while I had it open".
    lock_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )


# --------------------------------------------------------------------------- #
# Releases
# --------------------------------------------------------------------------- #
class ApprovalReceipt(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """What one release request did, keyed by the client's idempotency key.

    Archiving is already idempotent one level down - ``ArchiveRecord`` is keyed
    on the content, so the same bytes cannot be filed twice whatever the caller
    does. This table answers the other half of the question: a client that
    retries because the connection dropped must get the *same answer* back,
    including for the documents that were blocked, instead of a second run whose
    result merely happens to be equivalent.

    ``request_fingerprint`` is what stops a key from being recycled. Returning a
    stored answer for a different request would be worse than doing the work
    twice, so a key that comes back with different content is refused.
    """

    __tablename__ = "approval_receipts"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "idempotency_key", name="uq_approval_receipts_tenant_key"
        ),
        Index("ix_approval_receipts_tenant_created", "tenant_id", "created_at"),
    )

    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    #: ``single`` or ``batch``. The same key may not mean both.
    scope: Mapped[str] = mapped_column(String(16), nullable=False)
    #: Hash of the documents and versions the caller asked about.
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    #: The answer that was given, replayed verbatim on a repeat.
    response_json: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
