"""Canonical audit action names.

Kept in one module so the vocabulary stays stable across sprints and so the
frontend filter can be generated from a single list.
"""

from __future__ import annotations

from typing import Final

# --- authentication -------------------------------------------------------
AUTH_LOGIN_SUCCEEDED: Final = "auth.login.succeeded"
AUTH_LOGIN_FAILED: Final = "auth.login.failed"
AUTH_LOGIN_RATE_LIMITED: Final = "auth.login.rate_limited"
AUTH_LOGOUT: Final = "auth.logout"
AUTH_TOKEN_REFRESHED: Final = "auth.token.refreshed"  # noqa: S105 - an event name
AUTH_TOKEN_REUSE_DETECTED: Final = "auth.token.reuse_detected"  # noqa: S105 - an event name
AUTH_TENANT_SWITCHED: Final = "auth.tenant.switched"
AUTH_TENANT_SWITCH_DENIED: Final = "auth.tenant.switch_denied"

# --- tenant administration ------------------------------------------------
MEMBERSHIP_CREATED: Final = "membership.created"
MEMBERSHIP_ROLE_CHANGED: Final = "membership.role_changed"
MEMBERSHIP_STATUS_CHANGED: Final = "membership.status_changed"
MEMBERSHIP_DELETED: Final = "membership.deleted"
USER_CREATED: Final = "user.created"
TENANT_SETTING_CHANGED: Final = "tenant.setting.changed"
TENANT_UPDATED: Final = "tenant.updated"

# --- business objects -----------------------------------------------------
CUSTOMER_CREATED: Final = "customer.created"
CUSTOMER_UPDATED: Final = "customer.updated"
CUSTOMER_DELETED: Final = "customer.deleted"
PROJECT_CREATED: Final = "project.created"
PROJECT_UPDATED: Final = "project.updated"
PROJECT_DELETED: Final = "project.deleted"

# --- microsoft 365 integration -------------------------------------------
MS_CONNECTION_PLACEHOLDER_CREATED: Final = "integration.microsoft.placeholder_created"
MS_CONNECTION_PLACEHOLDER_UPDATED: Final = "integration.microsoft.placeholder_updated"
MS_CONNECTION_STARTED: Final = "integration.microsoft.connection_started"
MS_CONSENT_SUCCEEDED: Final = "integration.microsoft.consent_succeeded"
MS_CONSENT_ABORTED: Final = "integration.microsoft.consent_aborted"
MS_CONNECTION_VALIDATED: Final = "integration.microsoft.connection_validated"
MS_CONNECTION_FAILED: Final = "integration.microsoft.connection_failed"
MS_REAUTHORIZATION_REQUIRED: Final = "integration.microsoft.reauthorization_required"
MS_CONNECTION_REVOKED: Final = "integration.microsoft.connection_revoked"

# --- mailboxes and synchronisation ---------------------------------------
MAILBOX_CREATED: Final = "mailbox.created"
MAILBOX_ENABLED: Final = "mailbox.enabled"
MAILBOX_DISABLED: Final = "mailbox.disabled"
MAILBOX_UPDATED: Final = "mailbox.updated"
SYNC_INITIAL_STARTED: Final = "sync.initial.started"
SYNC_MANUAL_TRIGGERED: Final = "sync.manual.triggered"
SYNC_COMPLETED: Final = "sync.completed"
SYNC_FAILED: Final = "sync.failed"
ATTACHMENT_DOWNLOADED_BY_USER: Final = "attachment.downloaded_by_user"

# --- document processing (Phase 3) ---------------------------------------
# The full chain is auditable, because "who decided this" is the question the
# archive has to answer years later.
ATTACHMENT_DISCOVERED: Final = "attachment.discovered"
ATTACHMENT_FETCH_STARTED: Final = "attachment.fetch.started"
ATTACHMENT_FETCH_SUCCEEDED: Final = "attachment.fetch.succeeded"
ATTACHMENT_FETCH_FAILED: Final = "attachment.fetch.failed"
ATTACHMENT_TYPE_VERIFIED: Final = "attachment.type_verified"
ATTACHMENT_DUPLICATE_DETECTED: Final = "attachment.duplicate_detected"
DOCUMENT_ANALYSIS_STARTED: Final = "document.analysis.started"
DOCUMENT_CLASSIFIED: Final = "document.classified"
DOCUMENT_ANALYSIS_FAILED: Final = "document.analysis.failed"
INVOICE_FIELDS_EXTRACTED: Final = "document.invoice.extracted"
INVOICE_FIELD_CORRECTED: Final = "document.invoice.field_corrected"
ASSIGNMENT_PROPOSED: Final = "document.assignment.proposed"
ASSIGNMENT_CONFIRMED: Final = "document.assignment.confirmed"
ASSIGNMENT_CORRECTED: Final = "document.assignment.corrected"
ASSIGNMENT_REJECTED: Final = "document.assignment.rejected"
DOCUMENT_REPROCESS_REQUESTED: Final = "document.reprocess.requested"
ARCHIVE_PREVIEW_CREATED: Final = "document.archive.preview_created"
ARCHIVE_RELEASED: Final = "document.archive.released"
ARCHIVE_SUCCEEDED: Final = "document.archive.succeeded"
ARCHIVE_FAILED: Final = "document.archive.failed"
#: The destination no longer matches the one the caller approved - because the
#: customer, the project or the invoice date moved underneath them.
ARCHIVE_TARGET_CHANGED: Final = "document.archive.target_changed"

# --- automation (Phase 4) -------------------------------------------------
# Automatic decisions are recorded with `ActorType.system`, never against a
# user. "The system decided this" and "a person decided this" must never be
# indistinguishable in the trail.
AUTOMATION_MODE_CHANGED: Final = "automation.mode.changed"
AUTOMATION_SETTINGS_CHANGED: Final = "automation.settings.changed"
AUTOMATION_SYNC_SCHEDULED: Final = "automation.sync.scheduled"
AUTOMATION_JOB_ENQUEUED: Final = "automation.job.enqueued"
ATTACHMENT_EXCLUDED: Final = "attachment.excluded"
ATTACHMENT_SCHEDULED: Final = "attachment.scheduled"
AUTOMATION_DOCUMENT_PROCESSING_STARTED: Final = "automation.document.processing_started"
AUTOMATION_DOCUMENT_PROCESSING_COMPLETED: Final = "automation.document.processing_completed"
AUTOMATION_SYNC_STARTED: Final = "automation.sync.started"
AUTOMATION_SYNC_COMPLETED: Final = "automation.sync.completed"
AUTOMATION_SYNC_FAILED: Final = "automation.sync.failed"
AUTOMATION_JOB_FAILED: Final = "automation.job.failed"
AUTOMATION_JOB_DEAD: Final = "automation.job.dead_lettered"
AUTOMATION_JOB_RETRIED: Final = "automation.job.retried"
AUTOMATION_BACKFILL_STARTED: Final = "automation.backfill.started"
AUTOMATION_BACKFILL_COMPLETED: Final = "automation.backfill.completed"
AUTOMATION_DECISION_EVALUATED: Final = "automation.decision.evaluated"
AUTOMATION_DECISION_BLOCKED: Final = "automation.decision.blocked"
AUTOMATION_AUTO_ASSIGNED: Final = "automation.assignment.decided"
AUTOMATION_AUTO_ARCHIVE_STARTED: Final = "automation.archive.started"
AUTOMATION_AUTO_ARCHIVE_COMPLETED: Final = "automation.archive.completed"
AUTOMATION_AUTO_ARCHIVE_BLOCKED: Final = "automation.archive.blocked"
AUTOMATION_QUICK_APPROVED: Final = "automation.quick_approval"
AUTOMATION_BATCH_APPROVED: Final = "automation.batch_approval"
AUTOMATION_DOCUMENT_LOCKED: Final = "automation.document.locked"
AUTOMATION_DOCUMENT_UNLOCKED: Final = "automation.document.unlocked"

RULE_SUGGESTED: Final = "rule.suggested"
RULE_SUGGESTION_REJECTED: Final = "rule.suggestion.rejected"
RULE_CREATED: Final = "rule.created"
RULE_UPDATED: Final = "rule.updated"
RULE_ENABLED: Final = "rule.enabled"
RULE_DISABLED: Final = "rule.disabled"
RULE_DELETED: Final = "rule.deleted"
RULE_APPLIED: Final = "rule.applied"
RULE_APPLICATION_CORRECTED: Final = "rule.application.corrected"
RULE_AUTO_PAUSED: Final = "rule.auto_paused"

# --- phase 4 part 3: the review workplace and controlled rule learning ------
REVIEW_OPENED: Final = "review.opened"
#: A person asked for the verdict to be rebuilt from the current state.
DECISION_RECHECKED: Final = "automation.decision.rechecked"
#: A rule became active. Kept separate from ``RULE_ENABLED`` on purpose: this is
#: the moment a rule starts changing what happens to documents, and it is the
#: one event that may never carry a system actor.
RULE_ACTIVATED: Final = "rule.activated"
RULE_VERSION_CREATED: Final = "rule.version.created"
RULE_CONFLICT_DETECTED: Final = "rule.conflict.detected"
RULE_SUGGESTION_DRAFTED: Final = "rule.suggestion.drafted"
AUTOMATION_RULE_CONFLICT: Final = RULE_CONFLICT_DETECTED

# --- phase 4 part 3 stage 2: the release path -------------------------------
# One document and a batch produce different events on purpose. "This document
# was released" and "this document was released as part of a batch of twelve"
# are different facts, and a trail that flattened them could not tell an
# operator whether a person looked at each one.
#: A single full release was accepted and started. Always carries the user.
APPROVAL_STARTED: Final = "automation.approval.started"
#: A single full release finished - successfully or with a storage failure.
APPROVAL_COMPLETED: Final = AUTOMATION_QUICK_APPROVED
#: A single full release was refused by the gates. Never a state change.
APPROVAL_BLOCKED: Final = "automation.approval.blocked"
#: Somebody asked what a batch *would* do. Writes nothing else.
BATCH_APPROVAL_PREVIEWED: Final = "automation.batch_approval.previewed"
BATCH_APPROVAL_STARTED: Final = "automation.batch_approval.started"
BATCH_APPROVAL_ITEM_COMPLETED: Final = "automation.batch_approval.item_completed"
BATCH_APPROVAL_ITEM_BLOCKED: Final = "automation.batch_approval.item_blocked"
BATCH_APPROVAL_COMPLETED: Final = AUTOMATION_BATCH_APPROVED
#: A write was refused because the caller was looking at an older version.
#: Recorded as a denial, so a client that keeps colliding is visible.
DECISION_LOCK_CONFLICT: Final = "automation.decision.lock_conflict"

#: Every action name, once. Several constants deliberately alias the same event
#: (a batch completion is a batch approval), so the vocabulary is de-duplicated
#: here - the filter this feeds must not offer the same value twice.
ALL_ACTIONS: Final[tuple[str, ...]] = tuple(
    dict.fromkeys(
        value
        for name, value in sorted(globals().items())
        if name.isupper() and name != "ALL_ACTIONS" and isinstance(value, str)
    )
)
