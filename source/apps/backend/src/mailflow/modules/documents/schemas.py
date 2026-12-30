"""Document workflow contracts.

No response in this module ever carries a Microsoft token, a delta link or the
full extracted document text. What a reviewer needs is the fields, the evidence
behind them and a short excerpt - not a copy of the document in JSON.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from mailflow.modules.documents.models import (
    ArchiveStatus,
    ClassificationMethod,
    DocumentType,
    ExtractionStatus,
    FieldSource,
    ReviewStatus,
)
from mailflow.modules.mail.models import AttachmentProcessingStatus, AttachmentStorageStatus

#: Fields a reviewer may correct. Anything outside this set is rejected, so a
#: client cannot invent a column name.
CORRECTABLE_FIELDS = frozenset(
    {
        "invoice_number",
        "invoice_date",
        "service_date",
        "due_date",
        "issuer_name",
        "issuer_address",
        "issuer_vat_id",
        "recipient_name",
        "recipient_address",
        "recipient_vat_id",
        "iban",
        "currency",
        "net_amount",
        "tax_amount",
        "gross_amount",
        "order_number",
        "project_reference",
        "customer_number",
        "payment_reference",
        "notes",
    }
)


class AttachmentSummary(BaseModel):
    """An attachment as the message view and the queue show it."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    message_id: uuid.UUID
    name: str
    safe_name: str
    content_type: str | None
    detected_content_type: str | None
    size: int
    is_inline: bool
    attachment_type: str
    storage_status: AttachmentStorageStatus
    processing_status: AttachmentProcessingStatus
    checksum_sha256: str | None
    type_verified: bool
    type_mismatch: bool
    duplicate_of_attachment_id: uuid.UUID | None
    fetch_attempts: int
    downloaded_at: datetime | None
    last_processed_at: datetime | None
    storage_error_code: str | None
    processing_error_code: str | None
    processing_error_message: str | None
    downloadable: bool = False
    analysis_id: uuid.UUID | None = None


class ClassificationSignal(BaseModel):
    signal: str
    weight: float
    detail: str


class InvoiceFieldResponse(BaseModel):
    """One field with its provenance.

    ``effective_value`` is what the workflow uses: the manual correction when a
    person made one, the recognised value otherwise. Both are present so the UI
    can show that a value *was* corrected.
    """

    field_key: str
    raw_value: str | None
    normalized_value: str | None
    manual_value: str | None
    effective_value: str | None
    confidence: float
    source: FieldSource
    evidence: str | None
    corrected_at: datetime | None


class ValidationIssue(BaseModel):
    code: str
    field: str | None = None
    message: str


class InvoiceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    invoice_number: str | None
    invoice_date: date | None
    service_date: date | None
    due_date: date | None
    issuer_name: str | None
    issuer_address: str | None
    issuer_vat_id: str | None
    recipient_name: str | None
    recipient_address: str | None
    recipient_vat_id: str | None
    iban: str | None
    currency: str | None
    net_amount: Decimal | None
    tax_amount: Decimal | None
    gross_amount: Decimal | None
    order_number: str | None
    project_reference: str | None
    customer_number: str | None
    payment_reference: str | None
    notes: str | None
    validation_issues: list[ValidationIssue]
    #: Filled by the router from the child rows; the ORM object has no such
    #: attribute, so it must not be required during validation.
    fields: list[InvoiceFieldResponse] = Field(default_factory=list)


class AssignmentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    proposed_customer_id: uuid.UUID | None
    proposed_customer_name: str | None = None
    proposed_project_id: uuid.UUID | None
    proposed_project_name: str | None = None
    customer_confidence: float
    project_confidence: float
    signals: list[dict]
    reasons: list[str]
    conflicts: list[dict]
    review_status: ReviewStatus
    confirmed_customer_id: uuid.UUID | None
    confirmed_customer_name: str | None = None
    confirmed_project_id: uuid.UUID | None
    confirmed_project_name: str | None = None
    decided_at: datetime | None
    decision_note: str | None


class ArchivePreviewResponse(BaseModel):
    """Where the document would be filed, in business terms and nothing else.

    Deliberately carries no object key, no path segments, no storage namespace
    and no content hash. Those exist - the archive is partitioned by tenant and
    the destination is a key - but they answer a question the interface does not
    ask, and the namespace begins with the tenant's id. What a person needs in
    order to approve a filing is the customer, the project, the category and the
    period; that is what this is.
    """

    customer_name: str | None
    project_name: str | None
    #: The archive category, e.g. "Rechnungen". A business word, not a segment.
    category: str
    #: The year the document is filed under; ``None`` when no date is known.
    period: str | None
    #: An opaque handle for this destination, so the two-step release can refuse
    #: a target that moved between preview and write. Not a key and not
    #: reversible into one.
    target_token: str
    storage_backend: str
    document_type: DocumentType
    invoice_number: str | None
    invoice_date: date | None
    gross_amount: Decimal | None
    currency: str | None
    #: True when something already lies at the destination. Archiving then
    #: derives a free name rather than overwriting - never silently.
    collision_expected: bool
    #: Another attachment in this tenant already holds these exact bytes.
    duplicate_detected: bool
    already_archived: bool
    #: Everything that must be resolved before the release button unlocks.
    blocking_reasons: list[str]
    warnings: list[str]
    releasable: bool


class ArchiveRecordResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    analysis_id: uuid.UUID
    attachment_id: uuid.UUID
    customer_id: uuid.UUID | None
    project_id: uuid.UUID | None
    status: ArchiveStatus
    # No object keys and no content hash: both carry the storage namespace or
    # the bytes' identity, and neither tells a reviewer anything they can act
    # on. The record says that it is filed, under whom, and when.
    storage_backend: str
    archived_at: datetime | None
    error_code: str | None
    error_message: str | None
    attempts: int


class AnalysisResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    attachment_id: uuid.UUID
    message_id: uuid.UUID
    version: int
    is_current: bool
    document_type: DocumentType
    confidence: float
    classification_method: ClassificationMethod
    classification_signals: list[ClassificationSignal]
    extraction_status: ExtractionStatus
    extraction_method: str | None
    extracted_text_chars: int
    #: A bounded excerpt. The full text stays server side.
    text_excerpt: str | None = None
    pipeline_version: str
    review_status: ReviewStatus
    requires_manual_review: bool
    warnings: list[dict]
    analysed_at: datetime | None
    error_code: str | None
    error_message: str | None


class DecisionDetail(BaseModel):
    """What the automation concluded, and why.

    Gate details are here rather than in the queue row because this is where a
    person decides. `stale` says the recorded verdict no longer matches the
    document's inputs - the answer is a re-check, not a release.
    """

    state: str
    evaluated_mode: str
    blocking_reasons: list[str]
    warnings: list[str]
    reasons: list[str]
    gates: list[dict]
    applied_rule_id: uuid.UUID | None
    applied_rule_version: int | None
    lock_version: int
    stale: bool
    locked: bool
    lock_reason: str | None
    evaluated_at: datetime | None


class DocumentDetail(BaseModel):
    """Everything the review workspace needs in one round trip."""

    analysis: AnalysisResponse
    attachment: AttachmentSummary
    invoice: InvoiceResponse | None
    assignment: AssignmentResponse | None
    archive: ArchiveRecordResponse | None
    message_subject: str | None
    message_sender: str | None
    message_received_at: datetime | None
    mailbox_address: str | None
    #: Absent for a document the automation never evaluated.
    decision: DecisionDetail | None = None


class ReviewQueueItem(BaseModel):
    analysis_id: uuid.UUID
    attachment_id: uuid.UUID
    message_id: uuid.UUID
    attachment_name: str
    message_subject: str | None
    message_sender: str | None
    received_at: datetime | None
    document_type: DocumentType
    confidence: float
    processing_status: AttachmentProcessingStatus
    review_status: ReviewStatus
    requires_manual_review: bool
    invoice_number: str | None
    gross_amount: Decimal | None
    currency: str | None
    proposed_customer_name: str | None
    proposed_project_name: str | None
    archive_status: ArchiveStatus | None
    warning_count: int

    # ---- automation decision (phase 4 part 3) ------------------------------
    #: Where the automation stands. ``None`` for a document that was never
    #: evaluated - which is a real state, not a missing value.
    decision_state: str | None = None
    #: How many gates are holding it back. The reasons themselves are on the
    #: detail page: a queue row is read a hundred at a time.
    blocking_reason_count: int = 0
    applied_rule_id: uuid.UUID | None = None
    applied_rule_version: int | None = None
    #: The number a correction has to send back. A row that renders it is a row
    #: that can be acted on without a second request first.
    lock_version: int | None = None


class RecheckRequest(BaseModel):
    """Ask for the verdict to be rebuilt. Carries only the version token."""

    model_config = ConfigDict(extra="forbid")

    expected_lock_version: int | None = Field(default=None, ge=1)


class ProcessAttachmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Run again even though a current analysis exists. Produces a new version;
    #: it never overwrites the previous one.
    force: bool = False


class FieldCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field_key: str = Field(min_length=1, max_length=64)
    #: ``None`` clears a wrongly recognised value. That is a legitimate
    #: correction: "this document has no order number" is information.
    value: str | None = Field(default=None, max_length=600)

    @field_validator("field_key")
    @classmethod
    def _known_field(cls, value: str) -> str:
        if value not in CORRECTABLE_FIELDS:
            raise ValueError(f"unknown field: {value}")
        return value


class CorrectInvoiceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    corrections: list[FieldCorrection] = Field(min_length=1, max_length=30)
    #: The `lock_version` the caller last rendered. Omitted means "I have no
    #: version to quote" - accepted, because a document can be corrected before
    #: it was ever evaluated. A number that disagrees is refused: the page the
    #: person wrote on no longer describes the document.
    expected_lock_version: int | None = Field(default=None, ge=1)


class AssignmentDecisionRequest(BaseModel):
    """The human decision.

    ``decision`` is explicit rather than inferred from whether ids were sent:
    "confirm what you proposed" and "I choose these instead" are different
    statements, and the audit trail should record which one was made.
    """

    model_config = ConfigDict(extra="forbid")

    decision: ReviewStatus
    customer_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None
    document_type: DocumentType | None = None
    note: str | None = Field(default=None, max_length=1000)
    #: The `lock_version` the caller last rendered. Omitted means "I have no
    #: version to quote" - accepted, because a document can be corrected before
    #: it was ever evaluated. A number that disagrees is refused: the page the
    #: person wrote on no longer describes the document.
    expected_lock_version: int | None = Field(default=None, ge=1)

    @field_validator("decision")
    @classmethod
    def _decidable(cls, value: ReviewStatus) -> ReviewStatus:
        if value is ReviewStatus.proposed:
            raise ValueError("'proposed' is the machine's state, not a decision")
        return value


#: How many documents one batch command may name. The same number the service
#: enforces; a unit test pins the two together so the schema can never promise
#: more than the service accepts.
MAX_BATCH_APPROVAL = 50


class ApproveDocumentRequest(BaseModel):
    """Release one reviewed document in a single act.

    Carries no destination: the server resolves it, re-checks every gate and
    archives. Sending a target would mean trusting the browser with where a
    customer's document is filed.
    """

    model_config = ConfigDict(extra="forbid")

    #: The version the caller last rendered. Omitted is accepted for a document
    #: that was never evaluated; a number that disagrees is refused.
    expected_lock_version: int | None = Field(default=None, ge=1)
    #: Explicit consent, like the archive release. A client that forgets it gets
    #: a 422, which is the point.
    confirmed: bool

    @field_validator("confirmed")
    @classmethod
    def _must_confirm(cls, value: bool) -> bool:
        if not value:
            raise ValueError("the release must be confirmed explicitly")
        return value


class DocumentApprovalResult(BaseModel):
    """What happened - or would happen - to one document."""

    analysis_id: uuid.UUID
    #: ``eligible`` (preview only), ``archived``, ``already_archived``,
    #: ``blocked``, ``stale``, ``failed`` or ``not_found``.
    status: str
    #: A stable machine-readable reason, absent when nothing went wrong.
    code: str | None = None
    blocking_reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    #: No archive key travels with the answer. That a document is filed is the
    #: outcome; where inside the archive it landed is the server's business.
    archive_record_id: uuid.UUID | None = None
    decision_state: str | None = None
    lock_version: int | None = None
    applied_rule_id: uuid.UUID | None = None
    applied_rule_version: int | None = None


class ApproveDocumentResponse(DocumentApprovalResult):
    correlation_id: str | None = None


class BatchApprovalPreviewRequest(BaseModel):
    """A concrete, bounded list. There is deliberately no "everything open"."""

    model_config = ConfigDict(extra="forbid")

    analysis_ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_BATCH_APPROVAL)

    @field_validator("analysis_ids")
    @classmethod
    def _distinct(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        if len(set(value)) != len(value):
            raise ValueError("a document may only be named once")
        return value


class BatchApprovalItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    analysis_id: uuid.UUID
    #: Per document, because the versions differ per document. A batch that
    #: carried one version for all of them could not detect a single stale row.
    expected_lock_version: int | None = Field(default=None, ge=1)


class BatchApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[BatchApprovalItem] = Field(min_length=1, max_length=MAX_BATCH_APPROVAL)
    confirmed: bool

    @field_validator("items")
    @classmethod
    def _distinct(cls, value: list[BatchApprovalItem]) -> list[BatchApprovalItem]:
        ids = [item.analysis_id for item in value]
        if len(set(ids)) != len(ids):
            raise ValueError("a document may only be named once")
        return value

    @field_validator("confirmed")
    @classmethod
    def _must_confirm(cls, value: bool) -> bool:
        if not value:
            raise ValueError("the batch release must be confirmed explicitly")
        return value


class BatchApprovalResponse(BaseModel):
    """Counts first, then the per-document result. Both are real numbers."""

    selected: int
    found: int
    eligible: int
    blocked: int
    archived: int
    already_archived: int
    failed: int
    not_found: int
    items: list[DocumentApprovalResult]
    correlation_id: str | None = None


class ArchiveReleaseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Must be the token the preview returned. If the destination changed in
    #: the meantime, the release is refused rather than silently retargeted.
    #: A token rather than the key itself, so approving a destination does not
    #: require the caller to have been told the archive's internal layout.
    expected_target_token: str = Field(min_length=8, max_length=200)
    #: Explicit consent, sent by the confirmation dialog. A client that forgets
    #: it gets a 422, which is the point.
    confirmed: bool

    @field_validator("confirmed")
    @classmethod
    def _must_confirm(cls, value: bool) -> bool:
        if not value:
            raise ValueError("the archive release must be confirmed explicitly")
        return value
