"""Automation services: settings, decisions, rules and releases.

The decision logic itself lives in :mod:`.decisions` and :mod:`.rules` as pure
functions. This module is the part that talks to the database: it assembles the
snapshot those functions consume, persists what they concluded, and turns a
conclusion into an action.

Keeping the split means the interesting behaviour is testable without a database
and the database code has no business logic hidden in it.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.core.config import Settings
from mailflow.core.errors import ConflictError, ValidationFailedError
from mailflow.core.logging import get_logger
from mailflow.db.repository import TenantScopedRepository
from mailflow.db.tenant_context import TenantContext
from mailflow.modules.audit import actions
from mailflow.modules.audit.models import ActorType, AuditOutcome
from mailflow.modules.audit.service import AuditWriter
from mailflow.modules.automation import decisions as gates
from mailflow.modules.automation import rules as rule_engine
from mailflow.modules.automation.models import (
    AutomationDecision,
    AutomationMode,
    AutomationRule,
    AutomationRuleApplication,
    AutomationRuleSuggestion,
    AutomationRuleVersion,
    DecisionState,
    RuleAction,
    RuleStatus,
    TenantAutomationSettings,
)
from mailflow.modules.customers.models import Customer
from mailflow.modules.documents import archiving
from mailflow.modules.documents.models import (
    ArchiveRecord,
    ArchiveStatus,
    DocumentAnalysis,
    ExtractionStatus,
    InvoiceExtraction,
    ReviewStatus,
)
from mailflow.modules.documents.service import DocumentService
from mailflow.modules.mail.models import (
    AttachmentStorageStatus,
    ImportedMessage,
)
from mailflow.modules.projects.models import Project

logger = get_logger(__name__)


class SettingsRepository(TenantScopedRepository[TenantAutomationSettings]):
    model = TenantAutomationSettings


class RuleRepository(TenantScopedRepository[AutomationRule]):
    model = AutomationRule


class RuleVersionRepository(TenantScopedRepository[AutomationRuleVersion]):
    model = AutomationRuleVersion


class SuggestionRepository(TenantScopedRepository[AutomationRuleSuggestion]):
    model = AutomationRuleSuggestion


class ApplicationRepository(TenantScopedRepository[AutomationRuleApplication]):
    model = AutomationRuleApplication


class DecisionRepository(TenantScopedRepository[AutomationDecision]):
    model = AutomationDecision


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #
class AutomationSettingsService:
    def __init__(
        self, session: AsyncSession, context: TenantContext, settings: Settings
    ) -> None:
        self.session = session
        self.context = context
        self.settings = settings
        self.repo = SettingsRepository(session, context)
        self.audit = AuditWriter(session)

    async def get_or_create(self) -> TenantAutomationSettings:
        """The tenant's settings, created with safe defaults on first use.

        Note what the defaults are: assisted mode, automatic archiving off, no
        confirmation timestamp. A tenant can therefore never arrive in automatic
        mode by omission - only by someone choosing it.
        """
        existing = await self.repo.find_one()
        if existing is not None:
            return existing
        # Two first requests of a tenant (the dashboard and the automation page
        # load in parallel) both find nothing. The unique constraint decides the
        # race inside the database: the loser inserts nothing and reads the
        # winner's row, instead of failing its request with a 500.
        now = datetime.now(UTC)
        await self.session.execute(
            pg_insert(TenantAutomationSettings)
            .values(
                id=uuid.uuid4(),
                tenant_id=self.repo.tenant_id,
                mode=AutomationMode.assisted,
                sync_interval_minutes=self.settings.automation_default_sync_interval_minutes,
                rule_suggestion_threshold=self.settings.automation_rule_suggestion_threshold,
                created_at=now,
                updated_at=now,
            )
            .on_conflict_do_nothing(index_elements=[TenantAutomationSettings.tenant_id])
        )
        created = await self.repo.find_one()
        if created is None:  # pragma: no cover - the insert or the winner's row exists
            raise ConflictError("The automation settings could not be created.")
        return created

    def effective_min_confidence(self, row: TenantAutomationSettings) -> float:
        """The tenant's threshold, floored by the product's own.

        An administrator may be stricter than MailFlow. They may not be laxer:
        that is the difference between a configurable threshold and a defeatable
        safety gate.
        """
        return max(float(row.min_confidence), self.settings.automation_absolute_min_confidence)

    def effective_sync_interval(self, row: TenantAutomationSettings) -> int:
        return max(row.sync_interval_minutes, self.settings.automation_min_sync_interval_minutes)

    async def update(
        self,
        *,
        mode: AutomationMode | None = None,
        confirm_automatic: bool = False,
        changes: dict[str, Any],
    ) -> TenantAutomationSettings:
        row = await self.get_or_create()
        previous_mode = row.mode

        if mode is not None and mode is not previous_mode:
            if mode is AutomationMode.automatic and not confirm_automatic:
                # The confirmation is a separate field, not a side effect of
                # selecting the mode: switching a tenant into automatic filing
                # has to be an act, not a click that could be a mis-click.
                raise ValidationFailedError(
                    "Der automatische Modus muss ausdrücklich bestätigt werden.",
                    code="automatic_mode_requires_confirmation",
                    details=[{"location": "confirm_automatic", "message": "required"}],
                )
            row.mode = mode
            if mode is AutomationMode.automatic:
                row.automatic_mode_confirmed_at = datetime.now(UTC)
                row.automatic_mode_confirmed_by_user_id = self.context.user_id
            else:
                # Leaving automatic mode clears the confirmation, so returning to
                # it later requires confirming again.
                row.automatic_mode_confirmed_at = None
                row.automatic_mode_confirmed_by_user_id = None
                row.auto_archive_enabled = False

        for field, value in changes.items():
            if value is None or not hasattr(row, field):
                continue
            setattr(row, field, value)

        if row.mode is not AutomationMode.automatic and row.auto_archive_enabled:
            # Defence in depth: the flag is meaningless outside automatic mode,
            # and leaving it set would be a trap for the next reader.
            row.auto_archive_enabled = False

        row.sync_interval_minutes = self.effective_sync_interval(row)
        row.last_settings_change_by_user_id = self.context.user_id
        await self.session.flush()

        if mode is not None and mode is not previous_mode:
            await self.audit.record(
                action=actions.AUTOMATION_MODE_CHANGED,
                tenant_id=self.context.tenant_id,
                actor_user_id=self.context.user_id,
                resource_type="automation_settings",
                resource_id=row.id,
                metadata={
                    "previous_mode": previous_mode.value,
                    "new_mode": row.mode.value,
                    "auto_archive_enabled": row.auto_archive_enabled,
                },
            )
        if changes:
            await self.audit.record(
                action=actions.AUTOMATION_SETTINGS_CHANGED,
                tenant_id=self.context.tenant_id,
                actor_user_id=self.context.user_id,
                resource_type="automation_settings",
                resource_id=row.id,
                metadata={"changed_fields": sorted(changes)},
            )
        return row


# --------------------------------------------------------------------------- #
# Decisions
# --------------------------------------------------------------------------- #
class DecisionService:
    """Evaluates and records what the automation concluded about a document."""

    def __init__(
        self, session: AsyncSession, context: TenantContext, settings: Settings
    ) -> None:
        self.session = session
        self.context = context
        self.settings = settings
        self.documents = DocumentService(session, context, settings)
        self.decisions = DecisionRepository(session, context)
        self.rules = RuleRepository(session, context)
        self.applications = ApplicationRepository(session, context)
        self.suggestions = SuggestionRepository(session, context)
        self.settings_service = AutomationSettingsService(session, context, settings)
        self.audit = AuditWriter(session)

    async def _facts(
        self,
        analysis: DocumentAnalysis,
        message: ImportedMessage,
        extraction: InvoiceExtraction | None,
    ) -> rule_engine.DocumentFacts:
        sender = (message.sender_address or "").strip().lower()
        return rule_engine.DocumentFacts(
            sender_address=sender or None,
            sender_domain=sender.rsplit("@", 1)[1] if "@" in sender else None,
            subject=message.subject,
            document_type=analysis.document_type.value,
            issuer_name=extraction.issuer_name if extraction else None,
            issuer_vat_id=extraction.issuer_vat_id if extraction else None,
            iban=extraction.iban if extraction else None,
            customer_number=extraction.customer_number if extraction else None,
            project_reference=extraction.project_reference if extraction else None,
        )

    async def _active_rules(self) -> list[AutomationRule]:
        result = await self.session.execute(
            self.rules.base_select().where(AutomationRule.status == RuleStatus.active)
        )
        return list(result.scalars().all())

    async def _hash_already_archived(
        self, content_hash: str | None, analysis_id: uuid.UUID
    ) -> bool:
        if not content_hash:
            return False
        result = await self.session.execute(
            select(func.count())
            .select_from(ArchiveRecord)
            .where(
                ArchiveRecord.tenant_id == self.context.tenant_id,
                ArchiveRecord.content_hash_sha256 == content_hash,
                ArchiveRecord.status == ArchiveStatus.archived,
                ArchiveRecord.analysis_id != analysis_id,
            )
        )
        return int(result.scalar_one()) > 0

    async def build_snapshot(
        self, analysis: DocumentAnalysis
    ) -> tuple[
        gates.DecisionSnapshot,
        rule_engine.RuleMatch | None,
        rule_engine.RuleConflict | None,
    ]:
        """Assemble everything the gates need, and apply the rules.

        The rule is resolved *here* rather than inside the gate function so that
        the gate function stays pure and the applied rule can be recorded next
        to the verdict it contributed to.

        Returns the match *or* the conflict, never both: when equally ranked
        rules disagree, no rule is applied at all.
        """
        attachment = await self.documents.get_attachment(analysis.attachment_id)
        message = await self.documents.messages.get_or_404(analysis.message_id)
        extraction = await self.documents.invoice_for(analysis.id)
        proposal = await self.documents.proposal_for(analysis.id)
        archive = await self.documents.archive_for(analysis.id)
        automation = await self.settings_service.get_or_create()
        existing_decision = await self.decisions.find_one(
            AutomationDecision.analysis_id == analysis.id
        )

        facts = await self._facts(analysis, message, extraction)
        outcome = rule_engine.resolve(await self._active_rules(), facts)
        match = outcome if isinstance(outcome, rule_engine.RuleMatch) else None
        conflict = outcome if isinstance(outcome, rule_engine.RuleConflict) else None

        customer_id = proposal.confirmed_customer_id if proposal else None
        project_id = proposal.confirmed_project_id if proposal else None
        if customer_id is None and proposal is not None:
            customer_id = proposal.proposed_customer_id
            project_id = proposal.proposed_project_id
        # A rule that assigns overrides the statistical proposal - that is the
        # point of writing one - but only for a customer or project that still
        # exists inside this tenant.
        assigns = match is not None and match.action in {
            RuleAction.assign, RuleAction.allow_auto_archive
        }
        if (
            assigns
            and match is not None
            and match.customer_id
            and await self._customer_exists(match.customer_id)
        ):
            customer_id = match.customer_id
            # The rule's project only survives if it still belongs to the rule's
            # customer; otherwise the reviewer picks one.
            project_id = (
                match.project_id
                if match.project_id
                and await self._project_matches(match.project_id, match.customer_id)
                else None
            )

        issues = tuple(
            str(issue.get("code", ""))
            for issue in (extraction.validation_issues if extraction else [])
            if issue.get("code")
        )

        snapshot = gates.DecisionSnapshot(
            mode=automation.mode,
            automatic_confirmed=automation.automatic_mode_confirmed_at is not None,
            auto_archive_enabled=automation.auto_archive_enabled,
            require_project=automation.require_project,
            min_confidence=self.settings_service.effective_min_confidence(automation),
            document_type=analysis.document_type.value,
            confidence=float(analysis.confidence),
            requires_manual_review=analysis.requires_manual_review,
            extraction_ok=analysis.extraction_status
            in {ExtractionStatus.succeeded, ExtractionStatus.partial},
            analysis_error_code=analysis.error_code,
            attachment_stored=attachment.storage_status is AttachmentStorageStatus.quarantined,
            content_hash=attachment.checksum_sha256,
            type_mismatch=attachment.type_mismatch,
            duplicate_of=attachment.duplicate_of_attachment_id,
            already_archived=archive is not None and archive.status is ArchiveStatus.archived,
            hash_already_archived=await self._hash_already_archived(
                attachment.checksum_sha256, analysis.id
            ),
            invoice_number=extraction.invoice_number if extraction else None,
            invoice_date=extraction.invoice_date if extraction else None,
            due_date=extraction.due_date if extraction else None,
            currency=extraction.currency if extraction else None,
            net_amount=extraction.net_amount if extraction else None,
            tax_amount=extraction.tax_amount if extraction else None,
            gross_amount=extraction.gross_amount if extraction else None,
            validation_issue_codes=issues,
            issuer_identified=bool(extraction and extraction.issuer_name)
            or (match is not None),
            customer_id=customer_id,
            project_id=project_id,
            customer_confidence=float(proposal.customer_confidence) if proposal else 0.0,
            project_confidence=float(proposal.project_confidence) if proposal else 0.0,
            assignment_conflicts=len(proposal.conflicts) if proposal else 0,
            human_confirmed=proposal is not None
            and proposal.review_status in {ReviewStatus.confirmed, ReviewStatus.corrected},
            human_rejected=proposal is not None
            and proposal.review_status is ReviewStatus.rejected,
            rule_action=match.action if match else None,
            rule_id=match.rule_id if match else None,
            rule_version=match.rule_version if match else None,
            rule_conflict=tuple(conflict.rule_names) if conflict else (),
            locked=existing_decision.locked if existing_decision else False,
            today=date.today(),
        )
        return snapshot, match, conflict

    async def _customer_exists(self, customer_id: uuid.UUID) -> bool:
        result = await self.session.execute(
            select(func.count()).select_from(Customer).where(
                Customer.tenant_id == self.context.tenant_id, Customer.id == customer_id
            )
        )
        return int(result.scalar_one()) > 0

    async def _project_matches(
        self, project_id: uuid.UUID, customer_id: uuid.UUID
    ) -> bool:
        result = await self.session.execute(
            select(Project.customer_id).where(
                Project.tenant_id == self.context.tenant_id, Project.id == project_id
            )
        )
        owner = result.scalar_one_or_none()
        return owner == customer_id

    async def evaluate(self, analysis: DocumentAnalysis) -> AutomationDecision:
        """Evaluate and persist the automation decision for one analysis."""
        snapshot, match, conflict = await self.build_snapshot(analysis)
        verdict = gates.evaluate(snapshot)

        row = await self.decisions.find_one(AutomationDecision.analysis_id == analysis.id)
        if row is None:
            row = AutomationDecision(analysis_id=analysis.id)
            self.decisions.add(row)

        row.state = verdict.state
        row.evaluated_mode = snapshot.mode
        row.gate_snapshot = verdict.gate_dicts
        row.blocking_reasons = verdict.blocking_reasons
        row.warnings = verdict.warnings
        row.snapshot_fingerprint = verdict.fingerprint
        row.applied_rule_id = match.rule_id if match else None
        row.applied_rule_version = match.rule_version if match else None
        lead = [match.reason] if match else ([conflict.reason] if conflict else [])
        row.reasons = lead + verdict.reasons
        row.evaluated_at = datetime.now(UTC)
        # Someone re-evaluating a document is a change to what the reviewer's
        # open page describes, so it invalidates that page's write token.
        #
        # ``or 0`` because the column default is applied by the database at
        # INSERT: on a row that has not been flushed yet the attribute is still
        # None, and a first evaluation would raise instead of counting.
        row.lock_version = (row.lock_version or 0) + 1
        await self.session.flush()

        if match is not None:
            await self._record_application(match, analysis)

        if conflict is not None:
            await self.audit.record(
                action=actions.AUTOMATION_RULE_CONFLICT,
                tenant_id=self.context.tenant_id,
                actor_type=ActorType.system,
                actor_label="automation",
                resource_type="document_analysis",
                resource_id=analysis.id,
                # Names, not conditions: a condition can carry a customer's
                # address, and the trail is read by more people than the queue.
                metadata={"rules": ", ".join(conflict.rule_names)[:200]},
            )

        await self.audit.record(
            action=actions.AUTOMATION_DECISION_EVALUATED,
            tenant_id=self.context.tenant_id,
            # A scheduled evaluation is the system's doing. Attributing it to
            # whichever user happens to be in context would make the trail lie.
            actor_type=ActorType.system,
            actor_label="automation",
            resource_type="document_analysis",
            resource_id=analysis.id,
            metadata={
                "state": row.state.value,
                "mode": snapshot.mode.value,
                "rule_id": str(match.rule_id) if match else "",
                "rule_version": match.rule_version if match else 0,
                "blocking_count": len(row.blocking_reasons),
            },
        )
        return row

    async def _record_application(
        self, match: rule_engine.RuleMatch, analysis: DocumentAnalysis
    ) -> None:
        existing = await self.applications.find_one(
            AutomationRuleApplication.rule_id == match.rule_id,
            AutomationRuleApplication.analysis_id == analysis.id,
        )
        if existing is not None:
            return
        self.applications.add(
            AutomationRuleApplication(
                rule_id=match.rule_id,
                rule_version=match.rule_version,
                analysis_id=analysis.id,
                action=match.action,
            )
        )
        rule = await self.rules.get(match.rule_id)
        if rule is not None:
            rule.applied_count += 1
            rule.last_applied_at = datetime.now(UTC)
        await self.session.flush()
        await self.audit.record(
            action=actions.RULE_APPLIED,
            tenant_id=self.context.tenant_id,
            actor_type=ActorType.system,
            actor_label="automation",
            resource_type="automation_rule",
            resource_id=match.rule_id,
            metadata={
                "analysis_id": str(analysis.id),
                "rule_version": match.rule_version,
                "action": match.action.value,
            },
        )

    # ---- releases ----------------------------------------------------------
    async def quick_approve(
        self, analysis_id: uuid.UUID, *, expected_fingerprint: str | None = None
    ) -> dict[str, Any]:
        """Confirm the prepared decision and archive, in one act.

        This is the assisted mode's whole point: the reviewer has already seen
        the customer, the project, the amounts and the destination on one page,
        so asking them to click through three more confirmations adds ceremony,
        not safety. What *is* checked is that nothing moved since that page was
        rendered - which is what ``expected_fingerprint`` is for.
        """
        analysis = await self.documents.get_analysis(analysis_id)
        decision = await self.evaluate(analysis)

        if decision.state is DecisionState.archived:
            return {"status": "already_archived", "analysis_id": str(analysis_id)}
        if decision.state not in {
            DecisionState.ready_for_quick_approval,
            DecisionState.auto_archivable,
        }:
            raise ConflictError(
                "Dieses Dokument erfüllt die Voraussetzungen für eine schnelle "
                "Freigabe nicht.",
                code="not_quick_approvable",
                details=[
                    {"location": "decision", "message": reason}
                    for reason in decision.blocking_reasons
                ],
            )
        if expected_fingerprint and expected_fingerprint != decision.snapshot_fingerprint:
            raise ConflictError(
                "Die Entscheidungsgrundlage hat sich geändert. Bitte erneut prüfen.",
                code="decision_stale",
            )

        snapshot, _, _ = await self.build_snapshot(analysis)
        await self.confirm_assignment(analysis, snapshot)
        record = await self._archive(analysis)

        await self.audit.record(
            action=actions.AUTOMATION_QUICK_APPROVED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="document_analysis",
            resource_id=analysis.id,
            metadata={"archive_record_id": str(record.id), "status": record.status.value},
        )
        return {
            "status": record.status.value,
            "analysis_id": str(analysis_id),
            "archive_record_id": str(record.id),
            # The job result is served by `GET /automation/jobs`, so it is a
            # browser-facing value: a token, never the storage key.
            "target_token": (
                archiving.target_token(record.stored_object_key)
                if record.stored_object_key
                else None
            ),
            "error_code": record.error_code,
            "error_message": record.error_message,
        }

    async def confirm_assignment(
        self, analysis: DocumentAnalysis, snapshot: gates.DecisionSnapshot
    ) -> None:
        """Write the assignment the release is about to act on.

        Only ever acts on a proposal nobody has decided yet. A value a person
        confirmed or corrected is left exactly as it stands - that is the whole
        reason this checks ``review_status`` instead of simply writing.
        """
        proposal = await self.documents.proposal_for(analysis.id)
        if proposal is None:
            raise ConflictError(
                "Für dieses Dokument liegt kein Zuordnungsvorschlag vor.",
                code="no_assignment",
            )
        if proposal.review_status is ReviewStatus.proposed:
            await self.documents.decide_assignment(
                analysis.id,
                decision=(
                    ReviewStatus.corrected
                    if snapshot.customer_id != proposal.proposed_customer_id
                    else ReviewStatus.confirmed
                ),
                customer_id=snapshot.customer_id,
                project_id=snapshot.project_id,
                document_type=None,
                note=None,
            )

    async def _archive(self, analysis: DocumentAnalysis) -> ArchiveRecord:
        target, _preview = await self.documents.build_preview(analysis.id)
        return await self.documents.release_archive(
            analysis.id, expected_target_token=archiving.target_token(target.object_key)
        )

    async def auto_archive(self, analysis_id: uuid.UUID) -> dict[str, Any]:
        """Archive without a person. Only reachable from the worker.

        The gates are evaluated a second time here, immediately before the
        write, and the fingerprint compared with what was recorded. A rule edited
        or a customer deactivated between the two moments therefore stops the
        archive rather than being ignored.
        """
        analysis = await self.documents.get_analysis(analysis_id)
        stored = await self.decisions.find_one(
            AutomationDecision.analysis_id == analysis.id
        )
        if stored is None:
            stored = await self.evaluate(analysis)

        snapshot, _, _ = await self.build_snapshot(analysis)
        fresh = gates.evaluate(snapshot)

        if fresh.state is DecisionState.archived:
            return {"status": "already_archived", "analysis_id": str(analysis_id)}

        if not gates.may_auto_archive(
            gates.Decision(state=stored.state, fingerprint=stored.snapshot_fingerprint),
            snapshot,
        ):
            stored.state = fresh.state
            stored.gate_snapshot = fresh.gate_dicts
            stored.blocking_reasons = fresh.blocking_reasons
            stored.snapshot_fingerprint = fresh.fingerprint
            stored.evaluated_at = datetime.now(UTC)
            await self.session.flush()
            await self.audit.record(
                action=actions.AUTOMATION_AUTO_ARCHIVE_BLOCKED,
                tenant_id=self.context.tenant_id,
                actor_type=ActorType.system,
                actor_label="automation",
                outcome=AuditOutcome.denied,
                resource_type="document_analysis",
                resource_id=analysis.id,
                metadata={
                    "state": fresh.state.value,
                    "reason_count": len(fresh.blocking_reasons),
                    "stale": fresh.fingerprint != stored.snapshot_fingerprint,
                },
            )
            return {"status": "blocked", "analysis_id": str(analysis_id),
                    "reasons": fresh.blocking_reasons}

        await self.audit.record(
            action=actions.AUTOMATION_AUTO_ARCHIVE_STARTED,
            tenant_id=self.context.tenant_id,
            actor_type=ActorType.system,
            actor_label="automation",
            resource_type="document_analysis",
            resource_id=analysis.id,
            metadata={"rule_id": str(stored.applied_rule_id or ""),
                      "rule_version": stored.applied_rule_version or 0},
        )

        await self.confirm_assignment(analysis, snapshot)
        record = await self._archive(analysis)

        stored.state = (
            DecisionState.archived
            if record.status is ArchiveStatus.archived
            else DecisionState.failed
        )
        await self.session.flush()
        await self.audit.record(
            action=actions.AUTOMATION_AUTO_ARCHIVE_COMPLETED,
            tenant_id=self.context.tenant_id,
            actor_type=ActorType.system,
            actor_label="automation",
            outcome=(
                AuditOutcome.success
                if record.status is ArchiveStatus.archived
                else AuditOutcome.failure
            ),
            resource_type="archive_record",
            resource_id=record.id,
            metadata={
                "analysis_id": str(analysis.id),
                "target_token": (
                    archiving.target_token(record.stored_object_key)
                    if record.stored_object_key
                    else ""
                ),
                "status": record.status.value,
            },
        )
        return {
            "status": record.status.value,
            "analysis_id": str(analysis_id),
            "target_token": (
                archiving.target_token(record.stored_object_key)
                if record.stored_object_key
                else None
            ),
        }
