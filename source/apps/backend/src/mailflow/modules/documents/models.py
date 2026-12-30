"""Document analyses, invoice fields, assignment proposals and archive records.

Money is stored as ``NUMERIC(18, 2)`` and handled as :class:`decimal.Decimal`
everywhere. A float would make 0.1 + 0.2 a rounding discussion, and an invoice
total is not a place for one.

Every table here is tenant scoped through :class:`TenantScopedMixin`, which also
means the initial migration must give it a row level security policy - a test
enforces exactly that.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from mailflow.db.base import Base, TenantScopedMixin, TimestampMixin, UUIDPrimaryKeyMixin
from mailflow.db.types import enum_type


# --------------------------------------------------------------------------- #
# Vocabulary
# --------------------------------------------------------------------------- #
class DocumentType(StrEnum):
    """The document kinds this phase distinguishes.

    ``credit_note`` is deliberately separate from ``invoice``: a credit note
    reverses money rather than demanding it, and treating the two alike is the
    kind of error that only shows up in the accounts.
    """

    invoice = "invoice"
    credit_note = "credit_note"
    quote = "quote"
    order = "order"
    delivery_note = "delivery_note"
    reminder = "reminder"
    other = "other"
    #: Not "we found nothing" but "a person has to look".
    unknown = "unknown"


class ClassificationMethod(StrEnum):
    #: A machine-readable invoice (CII / UBL) said what it is.
    structured_xml = "structured_xml"
    #: Weighted textual evidence from extracted text.
    text_heuristics = "text_heuristics"
    #: Nothing readable; the type comes from the format alone.
    format_only = "format_only"
    #: A person set it.
    manual = "manual"


class ExtractionStatus(StrEnum):
    not_attempted = "not_attempted"
    succeeded = "succeeded"
    partial = "partial"
    #: The file has no embedded text layer and no OCR component is available.
    ocr_unavailable = "ocr_unavailable"
    #: Encrypted, corrupt, or a format this phase does not open.
    unsupported = "unsupported"
    failed = "failed"


class ReviewStatus(StrEnum):
    """The human decision state. The distinction the whole phase turns on."""

    #: The machine has an opinion. Nothing follows from it yet.
    proposed = "proposed"
    #: A person accepted the proposal unchanged.
    confirmed = "confirmed"
    #: A person changed it and accepted their own version.
    corrected = "corrected"
    #: A person said this is wrong and stopped the workflow.
    rejected = "rejected"


class ArchiveStatus(StrEnum):
    #: A target was computed and shown, nothing was written.
    previewed = "previewed"
    #: Bytes are in the archive store.
    archived = "archived"
    failed = "failed"


# --------------------------------------------------------------------------- #
# Analysis
# --------------------------------------------------------------------------- #
class DocumentAnalysis(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """One analysis run over one attachment.

    Re-processing creates a **new version** rather than overwriting: the earlier
    result is what a reviewer saw when they decided, and destroying it would make
    the audit trail a story about the present instead of a record of the past.
    """

    __tablename__ = "document_analyses"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "attachment_id", "version",
            name="uq_document_analyses_tenant_attachment_version",
        ),
        Index("ix_document_analyses_tenant_attachment", "tenant_id", "attachment_id"),
        Index("ix_document_analyses_tenant_current", "tenant_id", "is_current"),
        Index("ix_document_analyses_tenant_review", "tenant_id", "review_status"),
    )

    attachment_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("message_attachments.id", ondelete="CASCADE"),
        nullable=False,
    )
    #: Denormalised for the review queue, which lists by message without
    #: needing a join back through the attachment.
    message_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("imported_messages.id", ondelete="CASCADE"),
        nullable=False,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    #: Exactly one analysis per attachment carries this. Enforced in the service,
    #: which clears the flag on the previous row inside the same transaction.
    is_current: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )

    document_type: Mapped[DocumentType] = mapped_column(
        enum_type(DocumentType, "document_type"), nullable=False, default=DocumentType.unknown
    )
    #: 0.0 - 1.0. Calibrated by the rules in ``classification.py``; a single
    #: keyword can never reach the high band on its own.
    confidence: Mapped[float] = mapped_column(Numeric(4, 3), nullable=False, default=0)
    classification_method: Mapped[ClassificationMethod] = mapped_column(
        enum_type(ClassificationMethod, "document_classification_method"),
        nullable=False,
        default=ClassificationMethod.format_only,
    )
    #: The evidence behind the verdict: ``[{"signal": ..., "weight": ...,
    #: "detail": ...}]``. Shown to the reviewer verbatim.
    classification_signals: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )

    extraction_status: Mapped[ExtractionStatus] = mapped_column(
        enum_type(ExtractionStatus, "document_extraction_status"),
        nullable=False,
        default=ExtractionStatus.not_attempted,
    )
    #: The text the analysis worked on. Bounded, and never returned wholesale by
    #: the API - only a short excerpt is exposed.
    extracted_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    extracted_text_chars: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    #: ``pdf_text``, ``xml_cii``, ``xml_ubl``, ``plain_text`` or ``none``.
    extraction_method: Mapped[str | None] = mapped_column(String(32), nullable=True)
    pipeline_version: Mapped[str] = mapped_column(String(32), nullable=False)

    #: ``proposed`` until a person decides. Never set by the pipeline itself.
    review_status: Mapped[ReviewStatus] = mapped_column(
        enum_type(ReviewStatus, "document_review_status"),
        nullable=False,
        default=ReviewStatus.proposed,
    )
    #: True when the pipeline is not confident enough to even offer a
    #: preselection, or when a validation contradiction was found.
    requires_manual_review: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    #: Non-blocking observations for the reviewer, e.g. a net/tax/gross mismatch.
    warnings: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)

    analysed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)


# --------------------------------------------------------------------------- #
# Invoice data
# --------------------------------------------------------------------------- #
class InvoiceExtraction(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """The *effective* invoice values for one analysis.

    "Effective" means: a manual correction wins over the recognised value. The
    recognised value is not lost - it stays in :class:`InvoiceFieldValue` with its
    confidence and its evidence, so the correction remains visible as a
    correction.
    """

    __tablename__ = "invoice_extractions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "analysis_id", name="uq_invoice_extractions_analysis"),
        Index("ix_invoice_extractions_tenant_number", "tenant_id", "invoice_number"),
    )

    analysis_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("document_analyses.id", ondelete="CASCADE"),
        nullable=False,
    )

    invoice_number: Mapped[str | None] = mapped_column(String(120), nullable=True)
    invoice_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    service_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    issuer_name: Mapped[str | None] = mapped_column(String(300), nullable=True)
    issuer_address: Mapped[str | None] = mapped_column(String(600), nullable=True)
    issuer_vat_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    recipient_name: Mapped[str | None] = mapped_column(String(300), nullable=True)
    recipient_address: Mapped[str | None] = mapped_column(String(600), nullable=True)
    recipient_vat_id: Mapped[str | None] = mapped_column(String(32), nullable=True)

    iban: Mapped[str | None] = mapped_column(String(34), nullable=True)
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    #: Decimal, not float. See the module docstring.
    net_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    tax_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    gross_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)

    order_number: Mapped[str | None] = mapped_column(String(120), nullable=True)
    project_reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    customer_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payment_reference: Mapped[str | None] = mapped_column(String(200), nullable=True)
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)

    #: Machine-checkable contradictions, e.g. ``amount_mismatch``. Presence here
    #: forces manual review; it never silently corrects a value.
    validation_issues: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )


class FieldSource(StrEnum):
    structured_xml = "structured_xml"
    document_text = "document_text"
    filename = "filename"
    mail_subject = "mail_subject"
    mail_body = "mail_body"
    manual = "manual"


class InvoiceFieldValue(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Provenance for one invoice field.

    Keeping raw and normalised apart matters: ``1.234,56`` and ``1234.56`` are
    the same amount but not the same evidence, and a reviewer checking against
    the PDF wants to see what was actually on the page.
    """

    __tablename__ = "invoice_field_values"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "extraction_id", "field_key",
            name="uq_invoice_field_values_extraction_field",
        ),
        Index("ix_invoice_field_values_tenant_extraction", "tenant_id", "extraction_id"),
    )

    extraction_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("invoice_extractions.id", ondelete="CASCADE"),
        nullable=False,
    )
    field_key: Mapped[str] = mapped_column(String(64), nullable=False)
    #: Exactly as it appeared in the document.
    raw_value: Mapped[str | None] = mapped_column(String(600), nullable=True)
    #: Canonical form: ISO dates, dotted decimals, whitespace-folded IBANs.
    normalized_value: Mapped[str | None] = mapped_column(String(600), nullable=True)
    confidence: Mapped[float] = mapped_column(Numeric(4, 3), nullable=False, default=0)
    source: Mapped[FieldSource] = mapped_column(
        enum_type(FieldSource, "invoice_field_source"),
        nullable=False,
        default=FieldSource.document_text,
    )
    #: A short quotation of the surrounding text, so the reviewer can find it in
    #: the document. Bounded, and it is business content - never audited.
    evidence: Mapped[str | None] = mapped_column(String(400), nullable=True)

    #: What a person typed. Wins over ``normalized_value`` when present.
    manual_value: Mapped[str | None] = mapped_column(String(600), nullable=True)
    corrected_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    corrected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# --------------------------------------------------------------------------- #
# Assignment
# --------------------------------------------------------------------------- #
class AssignmentProposal(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """A suggested customer and project, with the reasoning that produced it."""

    __tablename__ = "assignment_proposals"
    __table_args__ = (
        UniqueConstraint("tenant_id", "analysis_id", name="uq_assignment_proposals_analysis"),
        Index("ix_assignment_proposals_tenant_review", "tenant_id", "review_status"),
    )

    analysis_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("document_analyses.id", ondelete="CASCADE"),
        nullable=False,
    )

    proposed_customer_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("customers.id", ondelete="SET NULL"), nullable=True
    )
    proposed_project_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )
    customer_confidence: Mapped[float] = mapped_column(Numeric(4, 3), nullable=False, default=0)
    project_confidence: Mapped[float] = mapped_column(Numeric(4, 3), nullable=False, default=0)

    #: ``[{"signal": "vat_id", "value": ..., "weight": ..., "target": ...}]``
    signals: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    #: Short German sentences the UI shows as-is.
    reasons: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    #: Competing candidates that scored equally. A non-empty list forces an
    #: explicit choice: there is no tie-breaking by row order here.
    conflicts: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)

    review_status: Mapped[ReviewStatus] = mapped_column(
        enum_type(ReviewStatus, "assignment_review_status"),
        nullable=False,
        default=ReviewStatus.proposed,
    )
    confirmed_customer_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("customers.id", ondelete="SET NULL"), nullable=True
    )
    confirmed_project_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )
    decided_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Why a reviewer rejected or corrected. Free text, business data.
    decision_note: Mapped[str | None] = mapped_column(String(1000), nullable=True)


# --------------------------------------------------------------------------- #
# Archive
# --------------------------------------------------------------------------- #
class ArchiveRecord(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """The archived copy of one analysed document.

    ``idempotency_key`` is the load-bearing column: it is derived from tenant,
    attachment and content hash, so pressing "archive" twice - or retrying after a
    failure - can only ever produce one archived row.
    """

    __tablename__ = "archive_records"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "idempotency_key", name="uq_archive_records_tenant_idempotency"
        ),
        Index("ix_archive_records_tenant_status", "tenant_id", "status"),
        Index("ix_archive_records_tenant_analysis", "tenant_id", "analysis_id"),
    )

    analysis_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("document_analyses.id", ondelete="CASCADE"),
        nullable=False,
    )
    attachment_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("message_attachments.id", ondelete="CASCADE"),
        nullable=False,
    )
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("customers.id", ondelete="SET NULL"), nullable=True
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )

    status: Mapped[ArchiveStatus] = mapped_column(
        enum_type(ArchiveStatus, "archive_status"),
        nullable=False,
        default=ArchiveStatus.previewed,
    )
    #: What the preview promised.
    proposed_object_key: Mapped[str] = mapped_column(String(1000), nullable=False)
    #: What was actually written. Differs from the proposal when a collision was
    #: resolved, and the difference is deliberately visible.
    stored_object_key: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    storage_backend: Mapped[str] = mapped_column(String(32), nullable=False, default="local")
    content_hash_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)

    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    released_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
