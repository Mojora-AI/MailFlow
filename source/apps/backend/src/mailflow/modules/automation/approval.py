"""Releasing a reviewed document - one at a time, or a bounded batch.

This is the last human act in the workflow, so it is written to be paranoid
about three things and relaxed about nothing.

**Everything is re-checked immediately before the write.** Not "the decision
said it was fine when the page was rendered" - the gates are evaluated again
here, against the state that is in the database at this moment. A rule edited, a
customer deactivated or a colleague's correction in the seconds between opening
the page and pressing the button stops the release. The recorded verdict is
evidence of a past evaluation; it is never the authority for a write.

**Every document is its own transaction.** A batch of twelve is twelve
independent releases that happen to share a correlation id. That is not a
convenience: archiving writes a file, and a single transaction spanning twelve
file writes would, on the twelfth failing, roll back eleven database records
whose files are already on disk. Documents that qualified are filed and
recorded; a document that failed leaves the other eleven alone.

**Repeating a release is not a second release.** Three independent layers say
so: the archive record is keyed on the content hash and constrained unique per
tenant, the object store refuses to overwrite, and the caller's idempotency key
replays the exact answer it was given. The first is what makes it safe, the
third is what makes it *look* safe to the client that lost its connection.

Nothing here touches Microsoft 365. The only thing it writes is a copy of bytes
that were already downloaded, into the local archive root.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.core.config import Settings
from mailflow.core.correlation import current_correlation_id
from mailflow.core.errors import ConflictError, NotFoundError, ValidationFailedError
from mailflow.db.repository import TenantScopedRepository
from mailflow.db.session import session_scope
from mailflow.db.tenant_context import TenantContext, bind_tenant
from mailflow.modules.audit import actions
from mailflow.modules.audit.models import AuditOutcome
from mailflow.modules.audit.service import AuditWriter
from mailflow.modules.automation import decisions as gates
from mailflow.modules.automation import review
from mailflow.modules.automation.models import (
    ApprovalReceipt,
    AutomationDecision,
    AutomationMode,
    DecisionState,
)
from mailflow.modules.automation.service import DecisionService
from mailflow.modules.documents import archiving
from mailflow.modules.documents.models import ArchiveStatus, DocumentAnalysis
from mailflow.modules.documents.service import DocumentService
from mailflow.modules.documents.storage import StorageError

#: How many documents one batch command may name. Bounded because the whole
#: point of this endpoint is that a person chose *these* documents - a limit
#: that a reviewer can plausibly have looked at is the limit that keeps the
#: choice meaningful, and it also bounds the work one request can start.
MAX_BATCH_SIZE = 50

#: The two states in which a document is finished as far as the machine is
#: concerned. Everything else needs a person to change something first.
APPROVABLE_STATES = frozenset(
    {DecisionState.ready_for_quick_approval, DecisionState.auto_archivable}
)

#: Per-document outcomes. Stable strings - a client switches on them.
STATUS_ARCHIVED = "archived"
STATUS_ALREADY_ARCHIVED = "already_archived"
STATUS_BLOCKED = "blocked"
STATUS_FAILED = "failed"
STATUS_STALE = "stale"
STATUS_NOT_FOUND = "not_found"
STATUS_ELIGIBLE = "eligible"


class ReceiptRepository(TenantScopedRepository[ApprovalReceipt]):
    model = ApprovalReceipt


def normalise_idempotency_key(raw: str | None) -> str:
    """Accept a client key only in a shape that cannot be abused.

    Bounded and restricted to characters that are safe in a key column and in a
    log line. A key is not a secret, but it is caller-controlled input that ends
    up in an index, so it is validated like any other.
    """
    candidate = (raw or "").strip()
    if not (8 <= len(candidate) <= 200) or not all(
        character.isalnum() or character in "-_:." for character in candidate
    ):
        raise ValidationFailedError(
            "Der Idempotency-Key fehlt oder hat ein unzulässiges Format.",
            code="idempotency_key_invalid",
            details=[{"location": "Idempotency-Key", "message": "8-200 [A-Za-z0-9-_:.]"}],
        )
    return candidate


def request_fingerprint(
    scope: str, items: list[tuple[uuid.UUID, int | None]]
) -> str:
    """A hash of what the caller asked for, so a key cannot be recycled."""
    material = scope + "|" + ";".join(
        f"{analysis_id}:{version if version is not None else '-'}"
        for analysis_id, version in sorted(items, key=lambda entry: str(entry[0]))
    )
    return hashlib.sha256(material.encode()).hexdigest()


# --------------------------------------------------------------------------- #
# What a release would do
# --------------------------------------------------------------------------- #
@dataclass(slots=True)
class DocumentOutcome:
    """The result for one document, in the preview and in the execution.

    Deliberately the same shape for both. A preview that reported something
    other than what the execution reports would be a preview nobody could rely
    on, and the only honest way to guarantee that is to compute it with the same
    code.
    """

    analysis_id: uuid.UUID
    status: str
    code: str | None = None
    blocking_reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    #: Where the document would go, or did go. A relative archive key - never a
    #: filesystem path, and never the archive root. Internal: it carries the
    #: storage namespace, so it is used for the write and for `validate_key`,
    #: and it is deliberately absent from `as_dict` and therefore from every
    #: answer and every stored receipt.
    object_key: str | None = None
    stored_object_key: str | None = None
    archive_record_id: uuid.UUID | None = None
    decision_state: str | None = None
    lock_version: int | None = None
    applied_rule_id: uuid.UUID | None = None
    applied_rule_version: int | None = None

    @property
    def eligible(self) -> bool:
        return self.status == STATUS_ELIGIBLE

    def as_dict(self) -> dict[str, Any]:
        return {
            "analysis_id": str(self.analysis_id),
            "status": self.status,
            "code": self.code,
            "blocking_reasons": list(self.blocking_reasons),
            "warnings": list(self.warnings),
            "archive_record_id": (
                str(self.archive_record_id) if self.archive_record_id else None
            ),
            "decision_state": self.decision_state,
            "lock_version": self.lock_version,
            "applied_rule_id": (
                str(self.applied_rule_id) if self.applied_rule_id else None
            ),
            "applied_rule_version": self.applied_rule_version,
        }


class ApprovalService:
    """Assessment and release, bound to one session and one tenant."""

    def __init__(
        self, session: AsyncSession, context: TenantContext, settings: Settings
    ) -> None:
        self.session = session
        self.context = context
        self.settings = settings
        self.documents = DocumentService(session, context, settings)
        self.decisions = DecisionService(session, context, settings)
        self.receipts = ReceiptRepository(session, context)
        self.audit = AuditWriter(session)

    # ---- assessment --------------------------------------------------------
    async def assess(self, analysis: DocumentAnalysis) -> DocumentOutcome:
        """Would this document be released right now, and if not, why not.

        Writes nothing. The verdict is rebuilt from the stored state rather than
        read off the decision row, because the decision row records a past
        evaluation and this question is about the present.
        """
        snapshot, match, _conflict = await self.decisions.build_snapshot(analysis)
        verdict = gates.evaluate(snapshot)
        stored = await self.decisions.decisions.find_one(
            AutomationDecision.analysis_id == analysis.id
        )

        outcome = DocumentOutcome(
            analysis_id=analysis.id,
            status=STATUS_ELIGIBLE,
            decision_state=verdict.state.value,
            lock_version=(stored.lock_version or 1) if stored else None,
            applied_rule_id=match.rule_id if match else None,
            applied_rule_version=match.rule_version if match else None,
            warnings=list(verdict.warnings),
        )

        if snapshot.already_archived or verdict.state is DecisionState.archived:
            outcome.status = STATUS_ALREADY_ARCHIVED
            outcome.code = "already_archived"
            archive = await self.documents.archive_for(analysis.id)
            if archive is not None:
                outcome.archive_record_id = archive.id
                outcome.stored_object_key = archive.stored_object_key
                outcome.object_key = archive.proposed_object_key
            return outcome

        # The destination is computed under the assignment the release *would*
        # confirm, so the key shown in a preview is the key the execution uses.
        target, preview = await self.documents.build_preview(
            analysis.id,
            assume_customer_id=snapshot.customer_id,
            assume_project_id=snapshot.project_id,
            record_audit=False,
        )
        outcome.object_key = target.object_key
        outcome.warnings.extend(
            reason for reason in preview["warnings"] if reason not in outcome.warnings
        )

        blocking: list[str] = list(verdict.blocking_reasons)
        for reason in preview["blocking_reasons"]:
            if reason not in blocking:
                blocking.append(str(reason))

        # An independent barrier, checked before anything is attempted: the
        # destination must lie inside the archive root. Normalisation already
        # makes an escape impossible; this is the second lock on the same door.
        try:
            self.documents.object_store().validate_key(target.object_key)
        except StorageError as error:
            blocking.append("Das Archivziel liegt außerhalb des Archivs.")
            outcome.code = error.code

        if blocking:
            outcome.status = STATUS_BLOCKED
            outcome.blocking_reasons = blocking
            outcome.code = outcome.code or "approval_blocked"
            return outcome

        if verdict.state not in APPROVABLE_STATES:
            outcome.status = STATUS_BLOCKED
            outcome.code = (
                "tenant_mode_requires_manual_release"
                if snapshot.mode is AutomationMode.safe
                else "not_approvable"
            )
            outcome.blocking_reasons = [
                reason
                for reason in verdict.reasons
                if reason != "Alle fachlichen Prüfungen sind bestanden."
            ] or ["Das Dokument steht nicht zur Freigabe bereit."]
            return outcome

        return outcome

    # ---- release -----------------------------------------------------------
    async def release(
        self,
        analysis_id: uuid.UUID,
        *,
        expected_lock_version: int | None,
        batch: bool = False,
    ) -> DocumentOutcome:
        """Confirm and archive one document, or say why it was not archived.

        The order is the order it has to be in: the caller's view is checked
        before anything is read for a decision, the decision is rebuilt before
        anything is confirmed, and the destination is resolved before anything
        is written.
        """
        analysis = await self.documents.get_analysis(analysis_id)
        stored = await self.decisions.decisions.find_one(
            AutomationDecision.analysis_id == analysis.id
        )

        if stored is not None and stored.state in review.TERMINAL_STATES:
            # Already filed. Answering "you are looking at an old version" here
            # would be technically true and practically wrong: nothing is going
            # to be written either way, and a client retrying a release it never
            # saw succeed needs the outcome, not a puzzle. A *correction* still
            # gets the refusal - that is what `review.guard` is for.
            return await self._already_archived(analysis.id, stored)

        try:
            await review.guard(
                self.session, stored, expected_lock_version, action="approve"
            )
        except ConflictError as error:
            await self._audit_lock_conflict(analysis.id, error.code, batch=batch)
            raise

        await self.audit.record(
            action=actions.APPROVAL_STARTED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="document_analysis",
            resource_id=analysis.id,
            metadata={
                "batch": batch,
                "expected_lock_version": expected_lock_version or 0,
            },
        )

        # Rebuild and persist the verdict. This is the re-evaluation the whole
        # endpoint exists for; it also bumps the version, so any other page open
        # on this document is invalidated by the release itself.
        decision = await self.decisions.evaluate(analysis)
        outcome = await self.assess(analysis)
        outcome.lock_version = decision.lock_version

        if outcome.status == STATUS_ALREADY_ARCHIVED:
            await self._audit_item(outcome, batch=batch, blocked=False)
            return outcome
        if outcome.status != STATUS_ELIGIBLE:
            await self._audit_item(outcome, batch=batch, blocked=True)
            return outcome

        # Confirming is part of the release: the reviewer saw the customer, the
        # project and the destination on one page and released *that*. A value a
        # person already confirmed or corrected is left exactly as it is - the
        # helper only acts on a proposal nobody has decided yet.
        snapshot, _match, _conflict = await self.decisions.build_snapshot(analysis)
        await self.decisions.confirm_assignment(analysis, snapshot)

        target, _preview = await self.documents.build_preview(
            analysis.id, record_audit=False
        )
        record = await self.documents.release_archive(
            analysis.id, expected_target_token=archiving.target_token(target.object_key)
        )

        outcome.archive_record_id = record.id
        outcome.object_key = record.proposed_object_key
        outcome.stored_object_key = record.stored_object_key
        if record.status is ArchiveStatus.archived:
            outcome.status = STATUS_ARCHIVED
            decision.state = DecisionState.archived
        else:
            outcome.status = STATUS_FAILED
            outcome.code = record.error_code
            outcome.blocking_reasons = [record.error_message or "Archivierung fehlgeschlagen."]
            decision.state = DecisionState.failed
        outcome.decision_state = decision.state.value
        await self.session.flush()

        await self._audit_item(outcome, batch=batch, blocked=False)
        return outcome

    async def _already_archived(
        self, analysis_id: uuid.UUID, stored: AutomationDecision
    ) -> DocumentOutcome:
        archive = await self.documents.archive_for(analysis_id)
        return DocumentOutcome(
            analysis_id=analysis_id,
            status=STATUS_ALREADY_ARCHIVED,
            code="already_archived",
            decision_state=stored.state.value,
            lock_version=stored.lock_version or 1,
            applied_rule_id=stored.applied_rule_id,
            applied_rule_version=stored.applied_rule_version,
            archive_record_id=archive.id if archive else None,
            object_key=archive.proposed_object_key if archive else None,
            stored_object_key=archive.stored_object_key if archive else None,
        )

    # ---- audit -------------------------------------------------------------
    async def _audit_item(
        self, outcome: DocumentOutcome, *, batch: bool, blocked: bool
    ) -> None:
        if batch:
            action = (
                actions.BATCH_APPROVAL_ITEM_BLOCKED
                if blocked
                else actions.BATCH_APPROVAL_ITEM_COMPLETED
            )
        else:
            action = actions.APPROVAL_BLOCKED if blocked else actions.APPROVAL_COMPLETED
        await self.audit.record(
            action=action,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="document_analysis",
            resource_id=outcome.analysis_id,
            outcome=(
                AuditOutcome.denied
                if blocked
                else (
                    AuditOutcome.failure
                    if outcome.status == STATUS_FAILED
                    else AuditOutcome.success
                )
            ),
            # Counts, codes and ids. The blocking reasons are German sentences
            # about gates, never about content, but the count is what an
            # operator reads and the detail lives on the decision row.
            metadata={
                "status": outcome.status,
                "code": outcome.code or "",
                "blocking_count": len(outcome.blocking_reasons),
                "warning_count": len(outcome.warnings),
                "archive_record_id": (
                    str(outcome.archive_record_id) if outcome.archive_record_id else ""
                ),
                "rule_id": str(outcome.applied_rule_id or ""),
                "rule_version": outcome.applied_rule_version or 0,
                "lock_version": outcome.lock_version or 0,
            },
        )

    async def _audit_lock_conflict(
        self, analysis_id: uuid.UUID, code: str, *, batch: bool
    ) -> None:
        """Record the refusal in a transaction of its own.

        The refusal travels as an exception, and the exception rolls this
        request's transaction back - which would take the entry describing it
        along. The same containment the fetch-failure path uses.
        """
        async with session_scope() as isolated:
            await bind_tenant(isolated, self.context.tenant_id)
            await AuditWriter(isolated).record(
                action=actions.DECISION_LOCK_CONFLICT,
                tenant_id=self.context.tenant_id,
                actor_user_id=self.context.user_id,
                resource_type="document_analysis",
                resource_id=analysis_id,
                outcome=AuditOutcome.denied,
                metadata={"code": code, "batch": batch, "action": "approve"},
            )

    # ---- receipts ----------------------------------------------------------
    async def replay(
        self, key: str, *, scope: str, fingerprint: str
    ) -> dict[str, Any] | None:
        """The answer this key already produced, if it produced one.

        A key that comes back with a different request is refused rather than
        answered: handing out a stored result for something the caller did not
        ask would be a worse failure than doing the work twice.
        """
        receipt = await self.receipts.find_one(ApprovalReceipt.idempotency_key == key)
        if receipt is None:
            return None
        if receipt.scope != scope or receipt.request_fingerprint != fingerprint:
            raise ConflictError(
                "Dieser Idempotency-Key wurde bereits für eine andere Anfrage verwendet.",
                code="idempotency_key_reused",
                details=[{"location": "Idempotency-Key", "message": "different request"}],
            )
        return dict(receipt.response_json or {})

    async def remember(
        self, key: str, *, scope: str, fingerprint: str, response: dict[str, Any]
    ) -> None:
        """Record the answer, tolerating a concurrent identical request.

        Inside a savepoint: losing the race for the key must not roll back the
        archive record and the audit entries written moments earlier in this
        same transaction.
        """
        try:
            async with self.session.begin_nested():
                self.receipts.add(
                    ApprovalReceipt(
                        idempotency_key=key,
                        scope=scope,
                        request_fingerprint=fingerprint,
                        response_json=response,
                        correlation_id=current_correlation_id(),
                        created_by_user_id=self.context.user_id,
                    )
                )
                await self.session.flush()
        except IntegrityError:
            # Another request with the same key won. Its answer stands; ours
            # describes the same work, because the work itself is idempotent.
            pass


# --------------------------------------------------------------------------- #
# Orchestration - one transaction per document
# --------------------------------------------------------------------------- #
async def approve_document(
    context: TenantContext,
    settings: Settings,
    *,
    analysis_id: uuid.UUID,
    expected_lock_version: int | None,
    idempotency_key: str,
) -> dict[str, Any]:
    """Release one document. Safe to call twice with the same key."""
    fingerprint = request_fingerprint("single", [(analysis_id, expected_lock_version)])

    async with session_scope() as session:
        await bind_tenant(session, context.tenant_id)
        service = ApprovalService(session, context, settings)
        replayed = await service.replay(
            idempotency_key, scope="single", fingerprint=fingerprint
        )
    if replayed is not None:
        return replayed

    async with session_scope() as session:
        await bind_tenant(session, context.tenant_id)
        service = ApprovalService(session, context, settings)
        outcome = await service.release(
            analysis_id, expected_lock_version=expected_lock_version, batch=False
        )
        response = outcome.as_dict()
        response["correlation_id"] = current_correlation_id()
        if outcome.status in {STATUS_ARCHIVED, STATUS_ALREADY_ARCHIVED, STATUS_FAILED}:
            # Only a run that actually did something is worth replaying. A
            # refusal has no side effect, so re-running it is free and always
            # answers with the current state rather than a stale "no".
            await service.remember(
                idempotency_key,
                scope="single",
                fingerprint=fingerprint,
                response=response,
            )

    if outcome.status == STATUS_BLOCKED:
        raise ConflictError(
            "Dieses Dokument erfüllt die Voraussetzungen für eine Freigabe nicht.",
            code=outcome.code or "approval_blocked",
            details=[
                {"location": "decision", "message": reason}
                for reason in outcome.blocking_reasons
            ],
        )
    return response


async def preview_batch(
    session: AsyncSession,
    context: TenantContext,
    settings: Settings,
    *,
    analysis_ids: list[uuid.UUID],
) -> dict[str, Any]:
    """What a batch release would do. Writes an audit entry and nothing else.

    An id that belongs to another tenant and an id that never existed produce
    the same answer, for the same reason a foreign document answers 404
    everywhere else: the reply must not be a membership test.
    """
    service = ApprovalService(session, context, settings)
    results: list[DocumentOutcome] = []
    for analysis_id in analysis_ids:
        try:
            analysis = await service.documents.get_analysis(analysis_id)
        except NotFoundError:
            results.append(
                DocumentOutcome(
                    analysis_id=analysis_id,
                    status=STATUS_NOT_FOUND,
                    code="not_found",
                    blocking_reasons=["Das Dokument ist nicht verfügbar."],
                )
            )
            continue
        results.append(await service.assess(analysis))

    summary = _summarise(analysis_ids, results)
    await service.audit.record(
        action=actions.BATCH_APPROVAL_PREVIEWED,
        tenant_id=context.tenant_id,
        actor_user_id=context.user_id,
        resource_type="document_analysis",
        resource_id=None,
        metadata={
            "selected": summary["selected"],
            "found": summary["found"],
            "eligible": summary["eligible"],
            "blocked": summary["blocked"],
        },
    )
    return {**summary, "items": [outcome.as_dict() for outcome in results]}


async def approve_batch(
    context: TenantContext,
    settings: Settings,
    *,
    items: list[tuple[uuid.UUID, int | None]],
    idempotency_key: str,
) -> dict[str, Any]:
    """Release a named set of documents, each on its own merits.

    Every document is checked again from scratch - the preview is a courtesy to
    the person, not an input to this. One document being refused, stale or
    unwritable changes nothing for the others.
    """
    fingerprint = request_fingerprint("batch", items)

    async with session_scope() as session:
        await bind_tenant(session, context.tenant_id)
        service = ApprovalService(session, context, settings)
        replayed = await service.replay(
            idempotency_key, scope="batch", fingerprint=fingerprint
        )
    if replayed is not None:
        return replayed

    async with session_scope() as session:
        await bind_tenant(session, context.tenant_id)
        await AuditWriter(session).record(
            action=actions.BATCH_APPROVAL_STARTED,
            tenant_id=context.tenant_id,
            actor_user_id=context.user_id,
            resource_type="document_analysis",
            resource_id=None,
            metadata={"selected": len(items), "idempotency_key": idempotency_key},
        )

    results: list[DocumentOutcome] = []
    for analysis_id, expected_lock_version in items:
        results.append(
            await _release_one(
                context,
                settings,
                analysis_id=analysis_id,
                expected_lock_version=expected_lock_version,
            )
        )

    summary = _summarise([analysis_id for analysis_id, _ in items], results)
    response = {
        **summary,
        "items": [outcome.as_dict() for outcome in results],
        "correlation_id": current_correlation_id(),
    }

    async with session_scope() as session:
        await bind_tenant(session, context.tenant_id)
        service = ApprovalService(session, context, settings)
        await service.audit.record(
            action=actions.BATCH_APPROVAL_COMPLETED,
            tenant_id=context.tenant_id,
            actor_user_id=context.user_id,
            resource_type="document_analysis",
            resource_id=None,
            metadata={
                "selected": summary["selected"],
                "archived": summary["archived"],
                "blocked": summary["blocked"],
                "failed": summary["failed"],
                "already_archived": summary["already_archived"],
            },
        )
        await service.remember(
            idempotency_key, scope="batch", fingerprint=fingerprint, response=response
        )
    return response


async def _release_one(
    context: TenantContext,
    settings: Settings,
    *,
    analysis_id: uuid.UUID,
    expected_lock_version: int | None,
) -> DocumentOutcome:
    """One document, one transaction, never raising into the batch."""
    try:
        async with session_scope() as session:
            await bind_tenant(session, context.tenant_id)
            service = ApprovalService(session, context, settings)
            return await service.release(
                analysis_id,
                expected_lock_version=expected_lock_version,
                batch=True,
            )
    except NotFoundError:
        return DocumentOutcome(
            analysis_id=analysis_id,
            status=STATUS_NOT_FOUND,
            code="not_found",
            blocking_reasons=["Das Dokument ist nicht verfügbar."],
        )
    except ConflictError as error:
        # A stale view or an archived document. Reported for this row and only
        # this row - the rest of the batch is unaffected.
        return DocumentOutcome(
            analysis_id=analysis_id,
            status=(
                STATUS_ALREADY_ARCHIVED
                if error.code == "document_archived"
                else STATUS_STALE
            ),
            code=error.code,
            blocking_reasons=[error.message],
        )


def _summarise(
    selected: list[uuid.UUID], results: list[DocumentOutcome]
) -> dict[str, int]:
    counted = {outcome.status: 0 for outcome in results}
    for outcome in results:
        counted[outcome.status] += 1
    return {
        "selected": len(selected),
        "found": sum(1 for r in results if r.status != STATUS_NOT_FOUND),
        "eligible": counted.get(STATUS_ELIGIBLE, 0),
        "blocked": counted.get(STATUS_BLOCKED, 0) + counted.get(STATUS_STALE, 0),
        "archived": counted.get(STATUS_ARCHIVED, 0),
        "already_archived": counted.get(STATUS_ALREADY_ARCHIVED, 0),
        "failed": counted.get(STATUS_FAILED, 0),
        "not_found": counted.get(STATUS_NOT_FOUND, 0),
    }
