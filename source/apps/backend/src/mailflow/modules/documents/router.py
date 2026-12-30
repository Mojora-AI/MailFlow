"""Document workflow endpoints.

Read-only towards Microsoft 365 throughout. The only two Graph operations these
routes can reach are listing an attachment's metadata and downloading its bytes -
both read operations on a message that was already imported into this tenant.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.api.deps import PageDep, SessionDep, SettingsDep, require
from mailflow.core.config import Settings
from mailflow.core.errors import ConflictError, IntegrationNotConfiguredError, NotFoundError
from mailflow.core.pagination import Page
from mailflow.core.permissions import Permission
from mailflow.db.tenant_context import TenantContext
from mailflow.modules.audit import actions
from mailflow.modules.automation import approval, review
from mailflow.modules.automation.models import AutomationDecision, DecisionState
from mailflow.modules.automation.service import DecisionService
from mailflow.modules.documents.models import (
    AssignmentProposal,
    DocumentAnalysis,
    DocumentType,
    InvoiceExtraction,
    InvoiceFieldValue,
    ReviewStatus,
)
from mailflow.modules.documents.schemas import (
    AnalysisResponse,
    ApproveDocumentRequest,
    ApproveDocumentResponse,
    ArchivePreviewResponse,
    ArchiveRecordResponse,
    ArchiveReleaseRequest,
    AssignmentDecisionRequest,
    AssignmentResponse,
    AttachmentSummary,
    BatchApprovalPreviewRequest,
    BatchApprovalRequest,
    BatchApprovalResponse,
    CorrectInvoiceRequest,
    DecisionDetail,
    DocumentDetail,
    InvoiceFieldResponse,
    InvoiceResponse,
    ProcessAttachmentRequest,
    RecheckRequest,
    ReviewQueueItem,
)
from mailflow.modules.documents.service import (
    TEXT_EXCERPT_CHARS,
    DocumentPipeline,
    DocumentService,
)
from mailflow.modules.integrations.microsoft.service import MicrosoftIntegrationService
from mailflow.modules.mail.attachments import content_disposition
from mailflow.modules.mail.models import (
    AttachmentProcessingStatus,
    AttachmentStorageStatus,
    Mailbox,
    MessageAttachment,
)

router = APIRouter(tags=["documents"])


# --------------------------------------------------------------------------- #
# Serialisation helpers
# --------------------------------------------------------------------------- #
def _attachment_summary(
    attachment: MessageAttachment, analysis: DocumentAnalysis | None = None
) -> AttachmentSummary:
    summary = AttachmentSummary.model_validate(attachment)
    summary.downloadable = (
        attachment.storage_status is AttachmentStorageStatus.quarantined
        and attachment.quarantine_object_reference is not None
    )
    summary.analysis_id = analysis.id if analysis else None
    return summary


def _analysis_response(analysis: DocumentAnalysis) -> AnalysisResponse:
    response = AnalysisResponse.model_validate(analysis)
    # An excerpt, never the whole text: the API is not a document delivery
    # channel, and the bytes are available through the download route.
    response.text_excerpt = (
        analysis.extracted_text[:TEXT_EXCERPT_CHARS] if analysis.extracted_text else None
    )
    return response


def _effective(value: InvoiceFieldValue) -> str | None:
    """The value the workflow uses: a manual correction wins.

    An empty ``manual_value`` is a deliberate clearing, not "no correction", so
    it must beat the recognised value and surface as absent.
    """
    if value.manual_value is None:
        return value.normalized_value
    return value.manual_value or None


def _invoice_response(
    extraction: InvoiceExtraction, values: list[InvoiceFieldValue]
) -> InvoiceResponse:
    response = InvoiceResponse.model_validate(extraction)
    response.fields = [
        InvoiceFieldResponse(
            field_key=value.field_key,
            raw_value=value.raw_value,
            normalized_value=value.normalized_value,
            manual_value=value.manual_value,
            effective_value=_effective(value),
            confidence=float(value.confidence or 0),
            source=value.source,
            evidence=value.evidence,
            corrected_at=value.corrected_at,
        )
        for value in values
    ]
    return response


def _assignment_response(
    proposal: AssignmentProposal,
    customer_names: dict[uuid.UUID, str],
    project_names: dict[uuid.UUID, str],
) -> AssignmentResponse:
    def name_of(lookup: dict[uuid.UUID, str], key: uuid.UUID | None) -> str | None:
        return lookup.get(key) if key is not None else None

    response = AssignmentResponse.model_validate(proposal)
    response.proposed_customer_name = name_of(customer_names, proposal.proposed_customer_id)
    response.proposed_project_name = name_of(project_names, proposal.proposed_project_id)
    response.confirmed_customer_name = name_of(customer_names, proposal.confirmed_customer_id)
    response.confirmed_project_name = name_of(project_names, proposal.confirmed_project_id)
    return response


async def _detail(service: DocumentService, analysis: DocumentAnalysis) -> DocumentDetail:
    attachment = await service.get_attachment(analysis.attachment_id)
    message = await service.messages.get_or_404(analysis.message_id)
    mailbox = await service.session.get(Mailbox, message.mailbox_id)

    extraction = await service.invoice_for(analysis.id)
    invoice = None
    if extraction is not None:
        invoice = _invoice_response(extraction, await service.field_values(extraction.id))

    proposal = await service.proposal_for(analysis.id)
    assignment = None
    if proposal is not None:
        customer_names = await service.customer_names(
            [proposal.proposed_customer_id, proposal.confirmed_customer_id]
        )
        project_names = await service.project_names(
            [proposal.proposed_project_id, proposal.confirmed_project_id]
        )
        assignment = _assignment_response(proposal, customer_names, project_names)

    archive = await service.archive_for(analysis.id)
    return DocumentDetail(
        analysis=_analysis_response(analysis),
        attachment=_attachment_summary(attachment, analysis),
        invoice=invoice,
        assignment=assignment,
        archive=ArchiveRecordResponse.model_validate(archive) if archive else None,
        message_subject=message.subject,
        message_sender=message.sender_address,
        message_received_at=message.received_at,
        mailbox_address=mailbox.address if mailbox else None,
        decision=_decision_detail(await _decision_of(service, analysis.id)),
    )


async def _decision_of(
    service: DocumentService, analysis_id: uuid.UUID
) -> AutomationDecision | None:
    """The automation decision for one analysis, fenced to this tenant."""
    result = await service.session.execute(
        select(AutomationDecision).where(
            AutomationDecision.tenant_id == service.context.tenant_id,
            AutomationDecision.analysis_id == analysis_id,
        )
    )
    return result.scalar_one_or_none()


def _decision_detail(decision: AutomationDecision | None) -> DecisionDetail | None:
    """The verdict as the review page shows it.

    ``stale`` is deliberately not computed here: answering it means rebuilding
    the whole snapshot, which is what the re-check endpoint is for. What this
    reports is whether the row itself says it is holding the document back.
    """
    if decision is None:
        return None
    return DecisionDetail(
        state=decision.state.value,
        evaluated_mode=decision.evaluated_mode.value,
        blocking_reasons=list(decision.blocking_reasons or []),
        warnings=list(decision.warnings or []),
        reasons=list(decision.reasons or []),
        # Gate rows carry a name, a verdict and a German detail - no document
        # content, so they are safe to hand to the browser.
        gates=list(decision.gate_snapshot or []),
        applied_rule_id=decision.applied_rule_id,
        applied_rule_version=decision.applied_rule_version,
        lock_version=decision.lock_version or 1,
        stale=False,
        locked=decision.locked,
        lock_reason=decision.lock_reason,
        evaluated_at=decision.evaluated_at,
    )


async def _pipeline(
    session: AsyncSession, context: TenantContext, settings: Settings
) -> DocumentPipeline:
    """Build the pipeline with the tenant's live Microsoft adapters."""
    integration = MicrosoftIntegrationService(session, context, settings)
    if not integration.configured:
        raise IntegrationNotConfiguredError()
    connection = await integration.require_connection()
    if not connection.is_usable:
        raise ConflictError(
            "Die Microsoft-365-Verbindung ist nicht nutzbar. Bitte neu verbinden.",
            code="connection_unusable",
        )

    async def access_token() -> str:
        return await integration.access_token(connection)

    return DocumentPipeline(
        session,
        context,
        settings,
        graph=integration.adapters.graph,
        messages=integration.adapters.messages,
        access_token_provider=access_token,
    )


# --------------------------------------------------------------------------- #
# Attachments of a message
# --------------------------------------------------------------------------- #
@router.get("/messages/{message_id}/document-attachments",
            response_model=list[AttachmentSummary])
async def list_message_attachments(
    message_id: uuid.UUID,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.attachment_read))],
) -> list[AttachmentSummary]:
    """Attachment metadata plus the workflow state of each."""
    service = DocumentService(session, context, settings)
    attachments = await service.list_attachments(message_id)
    analyses = await service.analyses_for_attachments([a.id for a in attachments])
    return [_attachment_summary(a, analyses.get(a.id)) for a in attachments]


@router.post("/messages/{message_id}/document-attachments/discover",
             response_model=list[AttachmentSummary])
async def discover_attachments(
    message_id: uuid.UUID,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.document_process))],
) -> list[AttachmentSummary]:
    """Load attachment metadata for an already imported message.

    Graph's message list does not expand attachments, so a message imported
    before this endpoint existed has none recorded. Idempotent: running it twice
    updates the same rows.
    """
    pipeline = await _pipeline(session, context, settings)
    attachments = await pipeline.discover(message_id)
    analyses = await pipeline.documents.analyses_for_attachments([a.id for a in attachments])
    return [_attachment_summary(a, analyses.get(a.id)) for a in attachments]


# --------------------------------------------------------------------------- #
# Processing
# --------------------------------------------------------------------------- #
@router.post("/document-attachments/{attachment_id}/process", response_model=DocumentDetail)
async def process_attachment(
    attachment_id: uuid.UUID,
    payload: ProcessAttachmentRequest,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.document_process))],
) -> DocumentDetail:
    """Fetch, verify, extract, classify and propose - in one synchronous step.

    Synchronous on purpose: there is no scheduler in this product, so processing
    happens because a person asked and waited. The state machine on the
    attachment is what a later background runner would drive; nothing here
    assumes an in-memory job.
    """
    pipeline = await _pipeline(session, context, settings)
    analysis = await pipeline.process(attachment_id, force=payload.force)
    return await _detail(pipeline.documents, analysis)


@router.get("/document-attachments/{attachment_id}/content", response_class=Response,
            responses={200: {"content": {"application/octet-stream": {}}}})
async def download_document(
    attachment_id: uuid.UUID,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.attachment_download))],
) -> Response:
    """Serve the stored original.

    Always a download, never an inline render: a fixed octet-stream type,
    ``Content-Disposition: attachment``, ``nosniff`` and a sandboxing CSP. The
    declared content type from Graph is deliberately *not* echoed back - it is
    the sender's claim, and honouring it is how a browser gets talked into
    rendering something it should not.
    """
    from mailflow.modules.mail.attachments import AttachmentRejectedError, QuarantineStore

    service = DocumentService(session, context, settings)
    attachment = await service.get_attachment(attachment_id)
    if (
        attachment.storage_status is not AttachmentStorageStatus.quarantined
        or not attachment.quarantine_object_reference
    ):
        raise ConflictError(
            "Für diesen Anhang ist kein Inhalt gespeichert.",
            code="attachment_not_stored",
        )
    try:
        payload = QuarantineStore(settings).read(attachment.quarantine_object_reference)
    except AttachmentRejectedError as error:
        raise NotFoundError() from error

    from mailflow.modules.audit.actions import ATTACHMENT_DOWNLOADED_BY_USER

    await service.audit.record(
        action=ATTACHMENT_DOWNLOADED_BY_USER,
        tenant_id=context.tenant_id,
        actor_user_id=context.user_id,
        resource_type="attachment",
        resource_id=attachment.id,
        metadata={"size": attachment.size, "checksum_sha256": attachment.checksum_sha256},
    )
    return Response(
        content=payload,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": content_disposition(attachment.safe_name),
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cache-Control": "no-store",
        },
    )


# --------------------------------------------------------------------------- #
# Review
# --------------------------------------------------------------------------- #
@router.get("/documents", response_model=Page[ReviewQueueItem])
async def list_documents(
    session: SessionDep,
    settings: SettingsDep,
    params: PageDep,
    context: Annotated[TenantContext, Depends(require(Permission.document_read))],
    processing_status: Annotated[AttachmentProcessingStatus | None, Query()] = None,
    review_status: Annotated[ReviewStatus | None, Query()] = None,
    document_type: Annotated[DocumentType | None, Query()] = None,
    needs_review: Annotated[bool | None, Query()] = None,
    decision_state: Annotated[DecisionState | None, Query()] = None,
    blocked: Annotated[bool | None, Query()] = None,
    customer_id: Annotated[uuid.UUID | None, Query()] = None,
    project_id: Annotated[uuid.UUID | None, Query()] = None,
    rule_id: Annotated[uuid.UUID | None, Query()] = None,
    received_from: Annotated[datetime | None, Query()] = None,
    received_to: Annotated[datetime | None, Query()] = None,
) -> Page[ReviewQueueItem]:
    """The review queue. Every number comes from a row; nothing is estimated.

    A foreign customer, project or rule id is not rejected - it simply matches
    nothing, because the query is already fenced to this tenant. Answering 404
    here would confirm that somebody else's id is real.
    """
    service = DocumentService(session, context, settings)
    rows, total = await service.list_queue(
        params,
        processing_status=processing_status,
        review_status=review_status,
        document_type=document_type,
        needs_review=needs_review,
        decision_state=decision_state.value if decision_state else None,
        blocked=blocked,
        customer_id=customer_id,
        project_id=project_id,
        rule_id=rule_id,
        received_from=received_from,
        received_to=received_to,
    )

    customer_ids = [row[4].proposed_customer_id if row[4] else None for row in rows]
    customer_ids += [row[4].confirmed_customer_id if row[4] else None for row in rows]
    project_ids = [row[4].proposed_project_id if row[4] else None for row in rows]
    project_ids += [row[4].confirmed_project_id if row[4] else None for row in rows]
    customer_names = await service.customer_names(customer_ids)
    project_names = await service.project_names(project_ids)

    items: list[ReviewQueueItem] = []
    for analysis, attachment, message, extraction, proposal, archive, decision in rows:
        customer_id = (
            (proposal.confirmed_customer_id or proposal.proposed_customer_id)
            if proposal
            else None
        )
        project_id = (
            (proposal.confirmed_project_id or proposal.proposed_project_id) if proposal else None
        )
        items.append(
            ReviewQueueItem(
                analysis_id=analysis.id,
                attachment_id=attachment.id,
                message_id=message.id,
                attachment_name=attachment.name,
                message_subject=message.subject,
                message_sender=message.sender_address,
                received_at=message.received_at,
                document_type=analysis.document_type,
                confidence=float(analysis.confidence),
                processing_status=attachment.processing_status,
                review_status=analysis.review_status,
                requires_manual_review=analysis.requires_manual_review,
                invoice_number=extraction.invoice_number if extraction else None,
                gross_amount=extraction.gross_amount if extraction else None,
                currency=extraction.currency if extraction else None,
                proposed_customer_name=customer_names.get(customer_id) if customer_id else None,
                proposed_project_name=project_names.get(project_id) if project_id else None,
                archive_status=archive.status if archive else None,
                warning_count=len(analysis.warnings or []),
                **review.queue_summary(decision),
            )
        )
    return Page.build(items, total, params)


@router.get("/documents/{analysis_id}", response_model=DocumentDetail)
async def get_document(
    analysis_id: uuid.UUID,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.document_read))],
) -> DocumentDetail:
    service = DocumentService(session, context, settings)
    analysis = await service.get_analysis(analysis_id)
    await service.audit.record(
        action=actions.REVIEW_OPENED,
        tenant_id=context.tenant_id,
        actor_user_id=context.user_id,
        resource_type="document_analysis",
        resource_id=analysis.id,
    )
    return await _detail(service, analysis)


@router.patch("/documents/{analysis_id}/invoice", response_model=DocumentDetail)
async def correct_invoice(
    analysis_id: uuid.UUID,
    payload: CorrectInvoiceRequest,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.document_review))],
) -> DocumentDetail:
    """Correct recognised fields. The original recognition is kept alongside.

    The version is checked before anything is written and raised afterwards, so
    a second reviewer holding the same page is told to reload instead of
    silently undoing this correction.
    """
    service = DocumentService(session, context, settings)
    decision = await _decision_of(service, analysis_id)
    await review.guard(
        session, decision, payload.expected_lock_version, action="correct_invoice"
    )
    await service.correct_invoice(
        analysis_id, [(c.field_key, c.value) for c in payload.corrections]
    )
    review.bump(decision)
    await session.flush()
    return await _detail(service, await service.get_analysis(analysis_id))


@router.post("/documents/{analysis_id}/assignment", response_model=DocumentDetail)
async def decide_assignment(
    analysis_id: uuid.UUID,
    payload: AssignmentDecisionRequest,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.document_review))],
) -> DocumentDetail:
    """Confirm, correct or reject the proposed customer and project."""
    service = DocumentService(session, context, settings)
    decision = await _decision_of(service, analysis_id)
    await review.guard(
        session, decision, payload.expected_lock_version, action="decide_assignment"
    )
    await service.decide_assignment(
        analysis_id,
        decision=payload.decision,
        customer_id=payload.customer_id,
        project_id=payload.project_id,
        document_type=payload.document_type,
        note=payload.note,
    )
    review.bump(decision)
    await session.flush()
    return await _detail(service, await service.get_analysis(analysis_id))


# --------------------------------------------------------------------------- #
# Archive
# --------------------------------------------------------------------------- #
@router.post("/documents/{analysis_id}/recheck", response_model=DocumentDetail)
async def recheck_document(
    analysis_id: uuid.UUID,
    payload: RecheckRequest,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.document_review))],
) -> DocumentDetail:
    """Rebuild the verdict from what is stored right now.

    This is what a reviewer presses after fixing whatever was blocking the
    document. It re-reads the document, re-runs the rules under the corrected
    ranking and re-runs every gate - it does not trust the recorded verdict, and
    it does not trust the browser either.

    What it deliberately cannot do: activate a rule, archive anything, or
    overwrite a value a person confirmed. `evaluate` reads the confirmed
    assignment and feeds it into the snapshot as `human_confirmed`, so a
    re-check on a corrected document reaches the same conclusion the corrector
    intended rather than reverting to what the matcher would have guessed.

    Idempotent in the sense that matters: running it twice on an unchanged
    document produces the same state, the same blocking reasons and the same
    fingerprint. The version counter does advance, because an open browser page
    is stale either way once someone else has pressed this.
    """
    service = DocumentService(session, context, settings)
    analysis = await service.get_analysis(analysis_id)

    before = await _decision_of(service, analysis_id)
    await review.guard(session, before, payload.expected_lock_version, action="recheck")
    previous_state = before.state.value if before else None
    previous_fingerprint = before.snapshot_fingerprint if before else ""

    decision = await DecisionService(session, context, settings).evaluate(analysis)
    await session.flush()

    await service.audit.record(
        action=actions.DECISION_RECHECKED,
        tenant_id=context.tenant_id,
        # A person asked for this one, unlike the worker's own evaluations.
        actor_user_id=context.user_id,
        resource_type="document_analysis",
        resource_id=analysis.id,
        metadata={
            "previous_state": previous_state or "",
            "new_state": decision.state.value,
            "changed": decision.snapshot_fingerprint != previous_fingerprint,
            "blocking_count": len(decision.blocking_reasons or []),
        },
    )
    return await _detail(service, await service.get_analysis(analysis_id))


@router.get("/documents/{analysis_id}/archive-preview", response_model=ArchivePreviewResponse)
async def archive_preview(
    analysis_id: uuid.UUID,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.document_read))],
) -> ArchivePreviewResponse:
    """Where the document *would* go. Nothing is written by this call.

    Computed under the assignment the release would confirm, not under the one
    that happens to be confirmed already. The one-step release confirms and
    archives in the same act, so asking "what is confirmed so far" answers
    ``None`` for every document nobody has decided yet - and the preview would
    then promise a filing under no customer while the release files it under
    one. Same question, same answer: this is the question `assess` asks.
    """
    service = DocumentService(session, context, settings)
    analysis = await service.get_analysis(analysis_id)
    snapshot, _match, _conflict = await DecisionService(
        session, context, settings
    ).build_snapshot(analysis)
    _target, preview = await service.build_preview(
        analysis_id,
        assume_customer_id=snapshot.customer_id,
        assume_project_id=snapshot.project_id,
        # The destination, yes. The verdict, no: this endpoint describes where
        # the document would go, and whether it may go is the decision's answer.
        assume_confirmed=False,
    )
    return ArchivePreviewResponse(**preview)


@router.post("/documents/{analysis_id}/archive", response_model=ArchiveRecordResponse)
async def release_archive(
    analysis_id: uuid.UUID,
    payload: ArchiveReleaseRequest,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.document_archive))],
) -> ArchiveRecordResponse:
    """Archive the document.

    Requires the key from the preview and an explicit confirmation, and is safe
    to call twice.

    A *storage* failure returns 200 with ``status: "failed"`` rather than an
    error status. That is deliberate: raising here would roll the request
    transaction back, and the rollback would take the failure record and its
    audit entries with it - leaving a failure that the specification requires to
    be persisted, visible and retryable with no trace at all. The response says
    plainly that it failed, carries the code and the message, and the record is
    on disk for the retry. Refusals that happen *before* anything is attempted
    (not releasable, changed target, wrong tenant) still raise, because there is
    nothing to persist in those cases.
    """
    service = DocumentService(session, context, settings)
    record = await service.release_archive(
        analysis_id, expected_target_token=payload.expected_target_token
    )
    return ArchiveRecordResponse.model_validate(record)


# --------------------------------------------------------------------------- #
# Release - one document, and a named batch
# --------------------------------------------------------------------------- #
IdempotencyKey = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        description=(
            "Required. Repeating a release with the same key returns the same "
            "answer instead of doing the work again."
        ),
    ),
]


@router.post("/documents/{analysis_id}/approve", response_model=ApproveDocumentResponse)
async def approve_document(
    analysis_id: uuid.UUID,
    payload: ApproveDocumentRequest,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.document_archive))],
    idempotency_key: IdempotencyKey = None,
) -> ApproveDocumentResponse:
    """Confirm and archive one reviewed document, in one act.

    Everything is decided server side. The request names a document, the version
    the reviewer was looking at, and their consent - nothing else. The
    destination, the customer, the project and every gate are re-derived here,
    immediately before the write, from the state that is in the database now.

    Refusals raise: a document that does not qualify has had nothing done to it,
    and there is nothing to report but the reason. A *storage* failure returns
    200 with ``status: "failed"``, for the same reason the archive release does -
    raising would roll back the failure record the retry needs.

    No Microsoft 365 call of any kind happens on this path.
    """
    key = approval.normalise_idempotency_key(idempotency_key)
    # The document is resolved through the tenant-scoped repository first, so a
    # foreign id answers 404 before any work - and looks exactly like an id that
    # never existed.
    await DocumentService(session, context, settings).get_analysis(analysis_id)
    result = await approval.approve_document(
        context,
        settings,
        analysis_id=analysis_id,
        expected_lock_version=payload.expected_lock_version,
        idempotency_key=key,
    )
    return ApproveDocumentResponse.model_validate(result)


@router.post("/documents/batch-approval/preview", response_model=BatchApprovalResponse)
async def preview_batch_approval(
    payload: BatchApprovalPreviewRequest,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.document_archive))],
) -> BatchApprovalResponse:
    """What a batch release would do. Writes no document state.

    Takes a concrete, bounded list of ids on purpose. There is no "release
    everything that is open": a command whose scope the person cannot see is a
    command they cannot be said to have given.

    An id from another tenant is reported as ``not_found``, identically to an id
    that never existed anywhere.
    """
    result = await approval.preview_batch(
        session, context, settings, analysis_ids=payload.analysis_ids
    )
    return BatchApprovalResponse.model_validate(result)


@router.post("/documents/batch-approval", response_model=BatchApprovalResponse)
async def execute_batch_approval(
    payload: BatchApprovalRequest,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.document_archive))],
    idempotency_key: IdempotencyKey = None,
) -> BatchApprovalResponse:
    """Release a named set of documents, each checked again from scratch.

    The preview is a courtesy to the person, never an input here: every document
    is re-evaluated, its version re-checked and its gates re-run. Partial
    results are the normal case - one document being stale or blocked has no
    effect on the others, because each one is released in a transaction of its
    own.
    """
    del session  # every document runs in its own transaction, see approval.py
    key = approval.normalise_idempotency_key(idempotency_key)
    result = await approval.approve_batch(
        context,
        settings,
        items=[(item.analysis_id, item.expected_lock_version) for item in payload.items],
        idempotency_key=key,
    )
    return BatchApprovalResponse.model_validate(result)


@router.get("/documents/{analysis_id}/history", response_model=list[AnalysisResponse])
async def analysis_history(
    analysis_id: uuid.UUID,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.document_read))],
) -> list[AnalysisResponse]:
    """Every analysis version for the same attachment, newest first."""
    service = DocumentService(session, context, settings)
    analysis = await service.get_analysis(analysis_id)
    result = await session.execute(
        service.analyses.base_select()
        .where(DocumentAnalysis.attachment_id == analysis.attachment_id)
        .order_by(DocumentAnalysis.version.desc())
    )
    return [_analysis_response(row) for row in result.scalars().all()]
