"""The document workflow service.

One pipeline, driven by people:

    discover -> fetch -> verify type -> extract -> classify -> propose
             -> [human decision] -> preview -> [human release] -> archive

Everything up to the first human step is repeatable and produces proposals.
Nothing after it happens without an explicit request that names what the user
saw. The Microsoft side is read-only throughout: the only Graph calls used here
are ``list_attachments`` and ``download_attachment``.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import func, select
from sqlalchemy import not_ as sa_not
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import ColumnExpressionArgument

from mailflow.core.config import Settings
from mailflow.core.errors import ConflictError, NotFoundError, ValidationFailedError
from mailflow.core.logging import get_logger
from mailflow.core.pagination import PageParams
from mailflow.core.permissions import Permission
from mailflow.db.repository import TenantScopedRepository
from mailflow.db.session import session_scope
from mailflow.db.tenant_context import TenantContext, bind_tenant
from mailflow.modules.audit import actions
from mailflow.modules.audit import values as audit_values
from mailflow.modules.audit.models import AuditOutcome
from mailflow.modules.audit.service import AuditWriter
from mailflow.modules.automation.models import AutomationDecision
from mailflow.modules.customers.models import Customer, CustomerStatus
from mailflow.modules.documents import archiving, classification, invoice_fields, matching
from mailflow.modules.documents.extraction import extract
from mailflow.modules.documents.filetypes import detect, is_supported
from mailflow.modules.documents.models import (
    ArchiveRecord,
    ArchiveStatus,
    AssignmentProposal,
    ClassificationMethod,
    DocumentAnalysis,
    DocumentType,
    ExtractionStatus,
    FieldSource,
    InvoiceExtraction,
    InvoiceFieldValue,
    ReviewStatus,
)
from mailflow.modules.documents.storage import LocalObjectStore, ObjectStore, StorageError
from mailflow.modules.integrations.microsoft.errors import GraphApiError
from mailflow.modules.integrations.microsoft.ports import (
    MailMessageProvider,
    MicrosoftGraphClient,
)
from mailflow.modules.mail.attachments import (
    AttachmentRejectedError,
    QuarantineStore,
    extension_of,
    normalise_filename,
)
from mailflow.modules.mail.models import (
    AttachmentProcessingStatus,
    AttachmentStorageStatus,
    ImportedMessage,
    Mailbox,
    MessageAttachment,
)
from mailflow.modules.notifications.models import NotificationSeverity, NotificationType
from mailflow.modules.notifications.service import NotificationWriter
from mailflow.modules.projects.models import Project, ProjectStatus

logger = get_logger(__name__)

AccessTokenProvider = Callable[[], Awaitable[str]]

#: How much of the extracted text the API is willing to hand back. Enough for a
#: reviewer to recognise the document, far from a copy of it.
TEXT_EXCERPT_CHARS = 1200


class AnalysisRepository(TenantScopedRepository[DocumentAnalysis]):
    model = DocumentAnalysis


class InvoiceRepository(TenantScopedRepository[InvoiceExtraction]):
    model = InvoiceExtraction


class FieldValueRepository(TenantScopedRepository[InvoiceFieldValue]):
    model = InvoiceFieldValue


class ProposalRepository(TenantScopedRepository[AssignmentProposal]):
    model = AssignmentProposal


class ArchiveRepository(TenantScopedRepository[ArchiveRecord]):
    model = ArchiveRecord


class AttachmentRepository(TenantScopedRepository[MessageAttachment]):
    model = MessageAttachment


class MessageRepository(TenantScopedRepository[ImportedMessage]):
    model = ImportedMessage


def _decimal(value: str | None) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        return None


def _classify_fetch_failure(raw_code: str) -> tuple[str, str]:
    """Map an adapter error onto a stable MailFlow code and a German message.

    The Graph vocabulary (``PayloadTooLarge``, ``ErrorItemNotFound``, …) is the
    provider's, and letting it through would make it ours - the frontend would
    end up switching on Microsoft's spelling. This is the one place that
    translation happens.
    """
    lowered = raw_code.lower()
    if "toolarge" in lowered or "too_large" in lowered or "413" in lowered:
        return (
            "too_large",
            "Der Anhang überschreitet die zulässige Größe und wurde nicht gespeichert.",
        )
    if "notfound" in lowered or "404" in lowered:
        return (
            "attachment_gone",
            "Der Anhang ist in Microsoft 365 nicht mehr vorhanden.",
        )
    if "blocked" in lowered:
        return ("blocked_extension", "Dieser Dateityp wird nicht gespeichert.")
    return (
        "download_failed",
        "Der Anhang konnte nicht von Microsoft 365 geladen werden. "
        "Der Abruf kann erneut gestartet werden.",
    )


def _date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        parsed = invoice_fields.normalise_date(value)
        return parsed


class DocumentService:
    """Reads and decisions. Fetching from Graph lives in :class:`DocumentPipeline`."""

    def __init__(
        self, session: AsyncSession, context: TenantContext, settings: Settings
    ) -> None:
        self.session = session
        self.context = context
        self.settings = settings
        self.analyses = AnalysisRepository(session, context)
        self.invoices = InvoiceRepository(session, context)
        self.fields = FieldValueRepository(session, context)
        self.proposals = ProposalRepository(session, context)
        self.archives = ArchiveRepository(session, context)
        self.attachments = AttachmentRepository(session, context)
        self.messages = MessageRepository(session, context)
        self.audit = AuditWriter(session)
        self.notifications = NotificationWriter(session)

    # ---- lookups ----------------------------------------------------------
    async def get_attachment(self, attachment_id: uuid.UUID) -> MessageAttachment:
        return await self.attachments.get_or_404(attachment_id)

    async def get_analysis(self, analysis_id: uuid.UUID) -> DocumentAnalysis:
        return await self.analyses.get_or_404(analysis_id)

    async def current_analysis(self, attachment_id: uuid.UUID) -> DocumentAnalysis | None:
        return await self.analyses.find_one(
            DocumentAnalysis.attachment_id == attachment_id,
            DocumentAnalysis.is_current.is_(True),
        )

    async def list_attachments(self, message_id: uuid.UUID) -> list[MessageAttachment]:
        # Resolving the message first proves the tenant boundary before any
        # attachment row is touched.
        await self.messages.get_or_404(message_id)
        result = await self.session.execute(
            self.attachments.base_select()
            .where(MessageAttachment.message_id == message_id)
            .order_by(MessageAttachment.is_inline, MessageAttachment.safe_name)
        )
        return list(result.scalars().all())

    async def analyses_for_attachments(
        self, attachment_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, DocumentAnalysis]:
        if not attachment_ids:
            return {}
        result = await self.session.execute(
            self.analyses.base_select().where(
                DocumentAnalysis.attachment_id.in_(attachment_ids),
                DocumentAnalysis.is_current.is_(True),
            )
        )
        return {row.attachment_id: row for row in result.scalars().all()}

    async def invoice_for(self, analysis_id: uuid.UUID) -> InvoiceExtraction | None:
        return await self.invoices.find_one(InvoiceExtraction.analysis_id == analysis_id)

    async def field_values(self, extraction_id: uuid.UUID) -> list[InvoiceFieldValue]:
        result = await self.session.execute(
            self.fields.base_select()
            .where(InvoiceFieldValue.extraction_id == extraction_id)
            .order_by(InvoiceFieldValue.field_key)
        )
        return list(result.scalars().all())

    async def proposal_for(self, analysis_id: uuid.UUID) -> AssignmentProposal | None:
        return await self.proposals.find_one(AssignmentProposal.analysis_id == analysis_id)

    async def archive_for(self, analysis_id: uuid.UUID) -> ArchiveRecord | None:
        result = await self.session.execute(
            self.archives.base_select()
            .where(ArchiveRecord.analysis_id == analysis_id)
            .order_by(ArchiveRecord.created_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def customer_names(
        self, ids: list[uuid.UUID | None]
    ) -> dict[uuid.UUID, str]:
        wanted = [i for i in ids if i is not None]
        if not wanted:
            return {}
        result = await self.session.execute(
            select(Customer.id, Customer.name).where(
                Customer.tenant_id == self.context.tenant_id, Customer.id.in_(wanted)
            )
        )
        return {row[0]: row[1] for row in result.all()}

    async def project_names(self, ids: list[uuid.UUID | None]) -> dict[uuid.UUID, str]:
        wanted = [i for i in ids if i is not None]
        if not wanted:
            return {}
        result = await self.session.execute(
            select(Project.id, Project.name).where(
                Project.tenant_id == self.context.tenant_id, Project.id.in_(wanted)
            )
        )
        return {row[0]: row[1] for row in result.all()}

    async def list_queue(
        self,
        params: PageParams,
        *,
        processing_status: AttachmentProcessingStatus | None = None,
        review_status: ReviewStatus | None = None,
        document_type: DocumentType | None = None,
        needs_review: bool | None = None,
        decision_state: str | None = None,
        blocked: bool | None = None,
        customer_id: uuid.UUID | None = None,
        project_id: uuid.UUID | None = None,
        rule_id: uuid.UUID | None = None,
        received_from: datetime | None = None,
        received_to: datetime | None = None,
    ) -> tuple[list[Any], int]:
        """The review queue: current analyses joined to what the list needs.

        The automation decision is joined in rather than fetched per row, so a
        page of a hundred is one query and not a hundred and one. Every filter
        is a column predicate for the same reason - filtering in Python would
        make the page counts wrong as soon as a filter excluded anything.
        """
        conditions: list[ColumnExpressionArgument[bool]] = [DocumentAnalysis.is_current.is_(True)]
        if review_status is not None:
            conditions.append(DocumentAnalysis.review_status == review_status)
        if document_type is not None:
            conditions.append(DocumentAnalysis.document_type == document_type)
        if needs_review is not None:
            conditions.append(DocumentAnalysis.requires_manual_review.is_(needs_review))
        if processing_status is not None:
            conditions.append(MessageAttachment.processing_status == processing_status)
        if decision_state is not None:
            conditions.append(AutomationDecision.state == decision_state)
        if blocked is not None:
            # `json_array_length` rather than a Python-side check: "how many are
            # blocked" has to be answerable by the count query too.
            blocking = func.json_array_length(AutomationDecision.blocking_reasons) > 0
            conditions.append(blocking if blocked else sa_not(blocking))
        if customer_id is not None:
            # Confirmed first: a person's decision is what the row is about.
            conditions.append(
                func.coalesce(
                    AssignmentProposal.confirmed_customer_id,
                    AssignmentProposal.proposed_customer_id,
                )
                == customer_id
            )
        if project_id is not None:
            conditions.append(
                func.coalesce(
                    AssignmentProposal.confirmed_project_id,
                    AssignmentProposal.proposed_project_id,
                )
                == project_id
            )
        if rule_id is not None:
            conditions.append(AutomationDecision.applied_rule_id == rule_id)
        if received_from is not None:
            conditions.append(ImportedMessage.received_at >= received_from)
        if received_to is not None:
            conditions.append(ImportedMessage.received_at <= received_to)

        def joined(statement: Any) -> Any:
            """The same joins for the page and for its count.

            One helper because the two drifting apart is how a total stops
            matching the rows underneath it.
            """
            return (
                statement.join(
                    MessageAttachment, MessageAttachment.id == DocumentAnalysis.attachment_id
                )
                .join(ImportedMessage, ImportedMessage.id == DocumentAnalysis.message_id)
                .outerjoin(
                    InvoiceExtraction, InvoiceExtraction.analysis_id == DocumentAnalysis.id
                )
                .outerjoin(
                    AssignmentProposal, AssignmentProposal.analysis_id == DocumentAnalysis.id
                )
                .outerjoin(ArchiveRecord, ArchiveRecord.analysis_id == DocumentAnalysis.id)
                .outerjoin(
                    AutomationDecision, AutomationDecision.analysis_id == DocumentAnalysis.id
                )
                .where(DocumentAnalysis.tenant_id == self.context.tenant_id, *conditions)
            )

        base = joined(
            select(
                DocumentAnalysis,
                MessageAttachment,
                ImportedMessage,
                InvoiceExtraction,
                AssignmentProposal,
                ArchiveRecord,
                AutomationDecision,
            )
        )
        total = int(
            (
                await self.session.execute(
                    joined(select(func.count()).select_from(DocumentAnalysis))
                )
            ).scalar_one()
        )

        result = await self.session.execute(
            # `id` after the timestamp so the order is total: two mails can
            # arrive in the same second, and a page boundary that shuffles
            # between requests shows a row twice and hides another.
            base.order_by(
                ImportedMessage.received_at.desc().nullslast(),
                DocumentAnalysis.id.desc(),
            )
            .offset(params.offset)
            .limit(params.limit)
        )
        return list(result.all()), total

    # ---- invoice corrections ---------------------------------------------
    async def correct_invoice(
        self, analysis_id: uuid.UUID, corrections: list[tuple[str, str | None]]
    ) -> InvoiceExtraction:
        analysis = await self.analyses.get_or_404(analysis_id)
        extraction = await self.invoice_for(analysis.id)
        if extraction is None:
            raise ConflictError(
                "Für dieses Dokument liegen keine Rechnungsdaten vor.",
                code="no_invoice_data",
            )
        if analysis.review_status is ReviewStatus.rejected:
            raise ConflictError(
                "Das Dokument wurde abgelehnt und kann nicht mehr korrigiert werden.",
                code="document_rejected",
            )

        existing: dict[str, InvoiceFieldValue] = {
            value.field_key: value for value in await self.field_values(extraction.id)
        }
        now = datetime.now(UTC)
        changed: list[str] = []
        #: ``(field, value before this request, value after it)``. Captured while
        #: the old value is still in hand - afterwards it is gone from the row.
        transitions: list[tuple[str, str | None, str | None]] = []

        for key, value in corrections:
            record = existing.get(key)
            previous_effective = (
                None
                if record is None
                else (
                    record.manual_value
                    if record.manual_value is not None
                    else record.normalized_value
                )
            )
            # The *stored* outcome, not the request: sending ``None`` clears the
            # field, and the trail should say "emptied", not "still absent".
            transitions.append((key, previous_effective, value if value is not None else ""))
            if record is None:
                record = InvoiceFieldValue(
                    extraction_id=extraction.id,
                    field_key=key,
                    raw_value=None,
                    normalized_value=None,
                    confidence=0,
                    source=FieldSource.manual,
                )
                self.fields.add(record)
                existing[key] = record
            # The empty string is the "deliberately cleared" marker. `None` has
            # to keep meaning "never corrected", otherwise clearing a wrongly
            # recognised value would silently fall back to the wrong value.
            record.manual_value = value if value is not None else ""
            record.corrected_by_user_id = self.context.user_id
            record.corrected_at = now
            changed.append(key)

        await self.session.flush()
        self._apply_effective_values(extraction, list(existing.values()))

        # Re-validate against the corrected picture, so a correction that fixes a
        # contradiction visibly clears it.
        recognised = invoice_fields.RecognisedInvoice()
        for stored in existing.values():
            effective = (
                stored.manual_value if stored.manual_value is not None else stored.normalized_value
            )
            if not effective:
                # Either never recognised or deliberately cleared. Both mean the
                # validator must treat the field as absent.
                continue
            recognised.fields[stored.field_key] = invoice_fields.FieldCandidate(
                key=stored.field_key,
                raw_value=stored.raw_value or effective,
                normalized_value=effective,
                confidence=float(stored.confidence or 0),
                source=stored.source,
            )
        extraction.validation_issues = invoice_fields.validate(
            recognised, document_type=analysis.document_type.value
        )
        analysis.warnings = list(extraction.validation_issues)
        await self.session.flush()

        await self.audit.record(
            action=actions.INVOICE_FIELD_CORRECTED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="document_analysis",
            resource_id=analysis.id,
            # The field names, and a *description* of the old and the new value -
            # kind, presence, length and a digest. Never the values themselves:
            # those are business content and would put a copy of the invoice in
            # the audit trail. See `audit/values.py` for what the description can
            # and cannot answer.
            metadata={
                "fields": sorted(changed),
                "field_count": len(changed),
                **audit_values.describe_changes(transitions),
            },
        )
        return extraction

    @staticmethod
    def _apply_effective_values(
        extraction: InvoiceExtraction, values: list[InvoiceFieldValue]
    ) -> None:
        """Project field rows onto the typed columns, manual value winning."""
        for value in values:
            effective = (
                value.manual_value if value.manual_value is not None else value.normalized_value
            )
            key = value.field_key
            if key in {"net_amount", "tax_amount", "gross_amount"}:
                setattr(extraction, key, _decimal(effective))
            elif key in {"invoice_date", "service_date", "due_date"}:
                setattr(extraction, key, _date(effective))
            elif hasattr(extraction, key):
                setattr(extraction, key, (effective or None))

    # ---- assignment decision ---------------------------------------------
    async def decide_assignment(
        self,
        analysis_id: uuid.UUID,
        *,
        decision: ReviewStatus,
        customer_id: uuid.UUID | None,
        project_id: uuid.UUID | None,
        document_type: DocumentType | None,
        note: str | None,
    ) -> AssignmentProposal:
        analysis = await self.analyses.get_or_404(analysis_id)
        proposal = await self.proposal_for(analysis.id)
        if proposal is None:
            raise ConflictError(
                "Für dieses Dokument liegt kein Zuordnungsvorschlag vor.",
                code="no_assignment",
            )

        archived = await self.archive_for(analysis.id)
        if archived is not None and archived.status is ArchiveStatus.archived:
            raise ConflictError(
                "Das Dokument ist bereits archiviert und kann nicht mehr geändert werden.",
                code="already_archived",
            )

        if decision is ReviewStatus.rejected:
            proposal.review_status = ReviewStatus.rejected
            proposal.confirmed_customer_id = None
            proposal.confirmed_project_id = None
            analysis.review_status = ReviewStatus.rejected
            analysis.requires_manual_review = False
            attachment = await self.attachments.get_or_404(analysis.attachment_id)
            attachment.processing_status = AttachmentProcessingStatus.needs_review
        else:
            chosen_customer = customer_id or proposal.proposed_customer_id
            chosen_project = project_id or proposal.proposed_project_id

            # The reviewer moved the document to a different customer and said
            # nothing about the project. Carrying the old customer's project
            # across would be wrong, and failing the request would be unhelpful -
            # so the stale project is dropped and the reviewer picks a new one.
            moved_customer = (
                project_id is None
                and customer_id is not None
                and customer_id != proposal.proposed_customer_id
            )
            if (
                moved_customer
                and chosen_project is not None
                and customer_id is not None
                and not await self._project_belongs_to(chosen_project, customer_id)
            ):
                chosen_project = None

            await self._validate_selection(chosen_customer, chosen_project)

            corrected = (
                chosen_customer != proposal.proposed_customer_id
                or chosen_project != proposal.proposed_project_id
                or (document_type is not None and document_type is not analysis.document_type)
            )
            proposal.review_status = (
                ReviewStatus.corrected if corrected else ReviewStatus.confirmed
            )
            proposal.confirmed_customer_id = chosen_customer
            proposal.confirmed_project_id = chosen_project
            analysis.review_status = proposal.review_status
            analysis.requires_manual_review = False
            if document_type is not None and document_type is not analysis.document_type:
                # A person overruled the classifier. Recording the method as
                # `manual` keeps the provenance honest: this type is not what the
                # pipeline concluded.
                analysis.document_type = document_type
                analysis.classification_method = ClassificationMethod.manual
            attachment = await self.attachments.get_or_404(analysis.attachment_id)
            attachment.processing_status = AttachmentProcessingStatus.ready_to_archive

        proposal.decided_by_user_id = self.context.user_id
        proposal.decided_at = datetime.now(UTC)
        proposal.decision_note = note
        await self.session.flush()

        action = {
            ReviewStatus.confirmed: actions.ASSIGNMENT_CONFIRMED,
            ReviewStatus.corrected: actions.ASSIGNMENT_CORRECTED,
            ReviewStatus.rejected: actions.ASSIGNMENT_REJECTED,
        }[proposal.review_status]
        await self.audit.record(
            action=action,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="document_analysis",
            resource_id=analysis.id,
            metadata={
                "customer_id": str(proposal.confirmed_customer_id or ""),
                "project_id": str(proposal.confirmed_project_id or ""),
                "proposed_customer_id": str(proposal.proposed_customer_id or ""),
                "proposed_project_id": str(proposal.proposed_project_id or ""),
                "document_type": analysis.document_type.value,
            },
        )
        return proposal

    async def _project_belongs_to(
        self, project_id: uuid.UUID, customer_id: uuid.UUID
    ) -> bool:
        result = await self.session.execute(
            select(Project.customer_id).where(
                Project.tenant_id == self.context.tenant_id, Project.id == project_id
            )
        )
        owner = result.scalar_one_or_none()
        return owner == customer_id

    async def _validate_selection(
        self, customer_id: uuid.UUID | None, project_id: uuid.UUID | None
    ) -> None:
        """Every selected id must exist *inside this tenant*.

        The ids arrive from a client, so they are checked here rather than
        trusted - a foreign id must look exactly like a non-existent one.
        """
        customer: Customer | None = None
        if customer_id is not None:
            customer_rows = await self.session.execute(
                select(Customer).where(
                    Customer.tenant_id == self.context.tenant_id, Customer.id == customer_id
                )
            )
            customer = customer_rows.scalar_one_or_none()
            if customer is None:
                raise NotFoundError()

        if project_id is not None:
            project_rows = await self.session.execute(
                select(Project).where(
                    Project.tenant_id == self.context.tenant_id, Project.id == project_id
                )
            )
            project = project_rows.scalar_one_or_none()
            if project is None:
                raise NotFoundError()
            if (
                customer is not None
                and project.customer_id is not None
                and project.customer_id != customer.id
            ):
                raise ValidationFailedError(
                    "Das gewählte Projekt gehört zu einem anderen Kunden.",
                    code="project_customer_mismatch",
                    details=[{"location": "project_id", "message": "customer mismatch"}],
                )

    # ---- archive ----------------------------------------------------------
    def object_store(self) -> ObjectStore:
        return LocalObjectStore(self.settings.archive_dir)

    async def build_preview(
        self,
        analysis_id: uuid.UUID,
        *,
        assume_customer_id: uuid.UUID | None = None,
        assume_project_id: uuid.UUID | None = None,
        assume_confirmed: bool = True,
        record_audit: bool = True,
    ) -> tuple[archiving.ArchiveTarget, dict[str, Any]]:
        """Compute the destination and everything that blocks the release.

        ``assume_customer_id`` / ``assume_project_id`` exist for the one-step
        release, which confirms the assignment and archives in the same act: it
        has to know where the document *will* go once that confirmation is
        written, and asking "is it confirmed yet" would answer no by
        construction. Passing them therefore also drops the "not yet confirmed"
        blocker - and only that one. Every other check is unchanged, and the
        default call behaves exactly as before.

        ``assume_confirmed`` separates the two things an assumption does. The
        release needs both: compute the destination under this assignment *and*
        stop reporting "not confirmed yet" as a blocker, because it is about to
        confirm it. A read-only preview needs only the first - it should name
        the destination the release would use without also declaring a document
        releasable under a rule this endpoint does not apply.

        ``record_audit`` is switched off by callers that write a more precise
        event of their own; a preview computed three times inside one release
        must not read as three previews a person asked for.
        """
        analysis = await self.analyses.get_or_404(analysis_id)
        attachment = await self.attachments.get_or_404(analysis.attachment_id)
        extraction = await self.invoice_for(analysis.id)
        proposal = await self.proposal_for(analysis.id)
        existing_archive = await self.archive_for(analysis.id)

        assumed = assume_confirmed and (
            assume_customer_id is not None or assume_project_id is not None
        )
        customer_id = assume_customer_id or (
            proposal.confirmed_customer_id if proposal else None
        )
        project_id = assume_project_id or (
            proposal.confirmed_project_id if proposal else None
        )
        customer_names = await self.customer_names([customer_id])
        project_names = await self.project_names([project_id])

        reference_date = extraction.invoice_date if extraction else None
        if reference_date is None:
            message = await self.messages.get_or_404(analysis.message_id)
            reference_date = message.received_at.date() if message.received_at else None

        target = archiving.build_target(
            # Both from the session-derived tenant context. The id decides the
            # namespace; the slug only makes it readable.
            tenant_id=self.context.tenant_id,
            tenant_slug=self.context.tenant_slug,
            customer_name=customer_names.get(customer_id) if customer_id else None,
            project_name=project_names.get(project_id) if project_id else None,
            document_type=analysis.document_type,
            reference_date=reference_date,
            safe_name=attachment.safe_name,
            detected_kind=self._kind_of(attachment),
            invoice_number=extraction.invoice_number if extraction else None,
        )

        blocking: list[str] = []
        warnings: list[str] = []

        if attachment.storage_status is not AttachmentStorageStatus.quarantined:
            blocking.append("Der Anhang wurde noch nicht abgerufen.")
        if not attachment.checksum_sha256:
            blocking.append("Für den Anhang liegt keine Prüfsumme vor.")
        if (
            not assumed
            and (proposal is None or proposal.review_status is ReviewStatus.proposed)
        ):
            blocking.append("Die Zuordnung wurde noch nicht bestätigt.")
        if assumed and proposal is None:
            # Nothing to confirm in the first place - the release cannot invent
            # an assignment, so this stays blocking even under an assumption.
            blocking.append("Für dieses Dokument liegt kein Zuordnungsvorschlag vor.")
        if proposal is not None and proposal.review_status is ReviewStatus.rejected:
            blocking.append("Das Dokument wurde abgelehnt.")
        confirmed_customer_id = (
            customer_id if assumed else (proposal.confirmed_customer_id if proposal else None)
        )
        confirmed_project_id = (
            project_id if assumed else (proposal.confirmed_project_id if proposal else None)
        )
        if confirmed_customer_id is None:
            blocking.append("Es ist kein Kunde bestätigt.")
        if self.settings.archive_require_project and confirmed_project_id is None:
            blocking.append("Es ist kein Projekt bestätigt.")
        if analysis.document_type is DocumentType.unknown:
            blocking.append("Der Dokumenttyp ist nicht bestätigt.")

        if analysis.requires_manual_review:
            warnings.append("Das Dokument ist als prüfbedürftig markiert.")
        if attachment.type_mismatch:
            warnings.append("Der tatsächliche Dateityp weicht von der Angabe des Absenders ab.")
        if attachment.duplicate_of_attachment_id is not None:
            warnings.append("Ein identischer Anhang wurde bereits verarbeitet.")
        for issue in extraction.validation_issues if extraction else []:
            warnings.append(str(issue.get("message", "")))

        store = self.object_store()
        already_archived = (
            existing_archive is not None and existing_archive.status is ArchiveStatus.archived
        )

        safe_warnings = [w for w in warnings if w]
        # Everything a person needs to recognise the destination, and nothing
        # about where the bytes go. The key, the segments and the namespace stay
        # on `target`, which is what the internal callers below use.
        preview: dict[str, Any] = {
            "customer_name": customer_names.get(customer_id) if customer_id else None,
            "project_name": project_names.get(project_id) if project_id else None,
            "category": archiving.category_label(analysis.document_type),
            # The year, or nothing. `target.year` carries "ohne-datum" when no
            # date is known, and a path fallback is not a statement about a
            # document - the absence is.
            "period": target.year if reference_date else None,
            "target_token": archiving.target_token(target.object_key),
            "document_type": analysis.document_type,
            "invoice_number": extraction.invoice_number if extraction else None,
            "invoice_date": extraction.invoice_date if extraction else None,
            "gross_amount": extraction.gross_amount if extraction else None,
            "currency": extraction.currency if extraction else None,
            "collision_expected": store.exists(target.object_key),
            "duplicate_detected": attachment.duplicate_of_attachment_id is not None,
            "already_archived": already_archived,
            "blocking_reasons": blocking,
            "warnings": safe_warnings,
            "releasable": not blocking and not already_archived,
            "storage_backend": store.backend_name,
        }

        if record_audit:
            await self.audit.record(
                action=actions.ARCHIVE_PREVIEW_CREATED,
                tenant_id=self.context.tenant_id,
                actor_user_id=self.context.user_id,
                resource_type="document_analysis",
                resource_id=analysis.id,
                metadata={
                    # A token, not the key: the key's segments are the customer
                    # and project names, and the audit trail is rendered in the
                    # interface. Same value for the same destination, so it
                    # still correlates.
                    "target_token": archiving.target_token(target.object_key),
                    "blocking_count": len(blocking),
                    "warning_count": len(safe_warnings),
                },
            )
        return target, preview

    @staticmethod
    def _kind_of(attachment: MessageAttachment) -> str | None:
        if not attachment.type_verified or not attachment.detected_content_type:
            return None
        return {
            "application/pdf": "pdf",
            "application/xml": "xml",
            "image/png": "png",
            "image/jpeg": "jpeg",
            "text/plain": "text",
        }.get(attachment.detected_content_type)

    async def release_archive(
        self, analysis_id: uuid.UUID, *, expected_target_token: str
    ) -> ArchiveRecord:
        """Write the archive copy. Safe to call twice."""
        analysis = await self.analyses.get_or_404(analysis_id)
        attachment = await self.attachments.get_or_404(analysis.attachment_id)
        target, preview = await self.build_preview(analysis_id)

        content_hash = attachment.checksum_sha256 or ""
        key = archiving.idempotency_key(
            tenant_id=self.context.tenant_id,
            attachment_id=attachment.id,
            content_hash=content_hash,
        )

        existing = await self.archives.find_one(ArchiveRecord.idempotency_key == key)
        if existing is not None and existing.status is ArchiveStatus.archived:
            # The second press of the button. Not an error - the same answer.
            return existing

        if preview["blocking_reasons"]:
            raise ConflictError(
                "Die Voraussetzungen für die Archivierung sind nicht erfüllt.",
                code="archive_not_releasable",
                details=[
                    {"location": "preview", "message": str(reason)}
                    for reason in preview["blocking_reasons"]
                ],
            )
        if expected_target_token != archiving.target_token(target.object_key):
            # The situation changed between preview and release. Refusing is the
            # only honest option: the user approved a different destination.
            # In a transaction of its own: the refusal travels as an exception,
            # and the exception would roll back the entry describing it.
            async with session_scope() as isolated:
                await bind_tenant(isolated, self.context.tenant_id)
                await AuditWriter(isolated).record(
                    action=actions.ARCHIVE_TARGET_CHANGED,
                    tenant_id=self.context.tenant_id,
                    actor_user_id=self.context.user_id,
                    resource_type="document_analysis",
                    resource_id=analysis.id,
                    outcome=AuditOutcome.denied,
                    # Digests, not keys: a key's segments are derived from
                    # customer and project names, and a name is business data.
                    metadata={
                        "approved_target_token": expected_target_token,
                        "current_target_token": archiving.target_token(target.object_key),
                    },
                )
            raise ConflictError(
                "Das Archivziel hat sich geändert. Bitte die Vorschau erneut prüfen.",
                code="archive_target_changed",
                # No key in the detail either - the caller is being told the
                # destination moved, not where it moved to.
                details=[{"location": "expected_target_token", "message": "target changed"}],
            )

        proposal = await self.proposal_for(analysis.id)
        record = existing or ArchiveRecord(
            analysis_id=analysis.id,
            attachment_id=attachment.id,
            proposed_object_key=target.object_key,
            content_hash_sha256=content_hash,
            idempotency_key=key,
            storage_backend=self.object_store().backend_name,
        )
        record.customer_id = proposal.confirmed_customer_id if proposal else None
        record.project_id = proposal.confirmed_project_id if proposal else None
        record.proposed_object_key = target.object_key
        record.attempts = (record.attempts or 0) + 1
        if existing is None:
            self.archives.add(record)
        await self.session.flush()

        await self.audit.record(
            action=actions.ARCHIVE_RELEASED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="archive_record",
            resource_id=record.id,
            metadata={
                "target_token": archiving.target_token(target.object_key),
                "attempt": record.attempts,
            },
        )

        quarantine = QuarantineStore(self.settings)
        try:
            payload = quarantine.read(attachment.quarantine_object_reference or "")
        except AttachmentRejectedError as error:
            return await self._fail_archive(
                record, analysis.id, "original_missing",
                "Die Originaldatei ist nicht mehr verfügbar.", error,
            )

        # The original is read, never moved and never rewritten: the archive gets
        # a copy, and the quarantine copy stays exactly as it was imported.
        try:
            stored = self.object_store().put_without_collision(target.object_key, payload)
        except StorageError as error:
            return await self._fail_archive(
                record, analysis.id, error.code, error.message, error
            )

        # `put_without_collision` may have *adopted* an object rather than
        # written one, which is what makes a crashed release recoverable. The
        # second lock on that door is asked here, where the database is: the
        # adopted key must not already be another document's filed copy.
        #
        # It should be unreachable - adoption requires byte-identical content,
        # and identical content inside one tenant is refused as a duplicate long
        # before this point - and the query is tenant-scoped, so a foreign
        # record cannot even be seen. It exists because "should be unreachable"
        # is not a guarantee, and quietly attaching two documents to one file
        # would be a silent one.
        claimed = await self.archives.count(
            ArchiveRecord.stored_object_key == stored.key,
            ArchiveRecord.id != record.id,
        )
        if claimed:
            return await self._fail_archive(
                record,
                analysis.id,
                "archive_object_claimed",
                "Am vorgesehenen Archivort liegt bereits die Ablage eines anderen Dokuments.",
                StorageError("archive_object_claimed", "key already recorded"),
            )

        record.stored_object_key = stored.key
        record.status = ArchiveStatus.archived
        record.archived_at = datetime.now(UTC)
        record.released_by_user_id = self.context.user_id
        record.error_code = None
        record.error_message = None
        attachment.processing_status = AttachmentProcessingStatus.archived
        await self.session.flush()

        await self.audit.record(
            action=actions.ARCHIVE_SUCCEEDED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="archive_record",
            resource_id=record.id,
            metadata={
                "target_token": archiving.target_token(stored.key),
                "collision_resolved": stored.key != target.object_key,
                "size": stored.size,
                "content_hash_sha256": content_hash,
            },
        )
        await self.notifications.emit(
            tenant_id=self.context.tenant_id,
            notification_type=NotificationType.document_archived,
            severity=NotificationSeverity.success,
            title="Dokument archiviert",
            message=f"{attachment.name} wurde abgelegt.",
            required_permission=Permission.document_read,
            entity_type="archive_record",
            entity_id=record.id,
            action_path=f"/documents/{analysis_id}",
            dedupe_key=f"archive_ok:{record.id}",
        )
        return record

    async def _fail_archive(
        self,
        record: ArchiveRecord,
        analysis_id: uuid.UUID,
        code: str,
        message: str,
        error: Exception,
    ) -> ArchiveRecord:
        """A failed archive must never leave an ``archived`` status behind."""
        record.status = ArchiveStatus.failed
        record.stored_object_key = None
        record.error_code = code
        record.error_message = message
        await self.session.flush()
        logger.info("archiving failed", extra={"error_code": code})
        logger.debug("archive failure detail", exc_info=error)
        await self.audit.record(
            action=actions.ARCHIVE_FAILED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="archive_record",
            resource_id=record.id,
            outcome=AuditOutcome.failure,
            metadata={"error_code": code, "analysis_id": str(analysis_id)},
        )
        await self.notifications.emit(
            tenant_id=self.context.tenant_id,
            notification_type=NotificationType.document_archive_failed,
            severity=NotificationSeverity.error,
            title="Archivierung fehlgeschlagen",
            message=message,
            required_permission=Permission.document_read,
            entity_type="archive_record",
            entity_id=record.id,
            action_path=f"/documents/{analysis_id}",
            dedupe_key=f"archive_failed:{record.id}",
        )
        return record


class DocumentPipeline:
    """Discovery, fetching and analysis - the part that talks to Graph."""

    def __init__(
        self,
        session: AsyncSession,
        context: TenantContext,
        settings: Settings,
        *,
        graph: MicrosoftGraphClient,
        messages: MailMessageProvider,
        access_token_provider: AccessTokenProvider,
        quarantine: QuarantineStore | None = None,
    ) -> None:
        self.session = session
        self.context = context
        self.settings = settings
        self.graph = graph
        self.provider = messages
        self._access_token = access_token_provider
        self.quarantine = quarantine or QuarantineStore(settings)
        self.notifications = NotificationWriter(session)
        self.documents = DocumentService(session, context, settings)
        self.attachments = AttachmentRepository(session, context)
        self.message_repo = MessageRepository(session, context)
        self.audit = AuditWriter(session)

    # ---- discovery --------------------------------------------------------
    async def discover(self, message_id: uuid.UUID) -> list[MessageAttachment]:
        """Fetch attachment *metadata* for one imported message.

        The import stores what the message list returned, and Graph's message
        list does not expand attachments. This closes that gap on request rather
        than making every import pay for it.
        """
        message = await self.message_repo.get_or_404(message_id)
        mailbox = await self.session.get(Mailbox, message.mailbox_id)
        if mailbox is None or mailbox.tenant_id != self.context.tenant_id:
            raise NotFoundError()

        if not message.has_attachments:
            return await self.documents.list_attachments(message_id)

        token = await self._access_token()
        try:
            found = await self.graph.list_attachments(
                access_token=token,
                mailbox_id=mailbox.microsoft_mailbox_id or str(mailbox.id),
                message_id=message.microsoft_message_id,
            )
        except GraphApiError as error:
            raise ConflictError(
                "Die Anhangsliste konnte nicht von Microsoft 365 geladen werden.",
                code="graph_unavailable",
                details=[{"location": "graph", "message": error.code}],
            ) from error

        created = 0
        for item in found:
            existing = await self.attachments.find_one(
                MessageAttachment.message_id == message.id,
                MessageAttachment.microsoft_attachment_id == item.microsoft_attachment_id,
            )
            if existing is None:
                existing = MessageAttachment(
                    message_id=message.id,
                    microsoft_attachment_id=item.microsoft_attachment_id,
                    name=item.name[:500],
                    safe_name=normalise_filename(item.name),
                    processing_status=AttachmentProcessingStatus.discovered,
                )
                self.attachments.add(existing)
                created += 1
            existing.content_type = item.content_type
            existing.size = item.size
            existing.is_inline = item.is_inline
            existing.content_id = item.content_id
            existing.attachment_type = item.attachment_type
            existing.safe_name = normalise_filename(item.name)

        await self.session.flush()
        if created:
            await self.audit.record(
                action=actions.ATTACHMENT_DISCOVERED,
                tenant_id=self.context.tenant_id,
                actor_user_id=self.context.user_id,
                resource_type="message",
                resource_id=message.id,
                metadata={"discovered": created, "total": len(found)},
            )
        return await self.documents.list_attachments(message_id)

    # ---- fetch + analyse --------------------------------------------------
    async def process(
        self, attachment_id: uuid.UUID, *, force: bool = False
    ) -> DocumentAnalysis:
        attachment = await self.attachments.get_or_404(attachment_id)
        message = await self.message_repo.get_or_404(attachment.message_id)

        current = await self.documents.current_analysis(attachment.id)
        if current is not None and not force:
            # Re-processing without `force` reuses the existing result rather
            # than doing the work twice or creating a second version.
            return current

        if current is not None:
            await self.audit.record(
                action=actions.DOCUMENT_REPROCESS_REQUESTED,
                tenant_id=self.context.tenant_id,
                actor_user_id=self.context.user_id,
                resource_type="attachment",
                resource_id=attachment.id,
                metadata={"previous_version": current.version},
            )

        payload, failure = await self._ensure_bytes(attachment, message)
        if payload is None:
            code, note, raw_code = failure or (
                "attachment_fetch_failed",
                "Der Anhang konnte nicht abgerufen werden.",
                "unknown",
            )
            # Raising rolls this request back, so the failure state is written in
            # a transaction of its own. Crucially, `_ensure_bytes` did *not*
            # touch the attachment row on this path: two transactions writing the
            # same row would deadlock, and the request would simply hang.
            await self._persist_fetch_failure(attachment.id, code, note, raw_code)
            raise ConflictError(note, code=code)

        return await self._analyse(attachment, message, payload, previous=current)

    async def _ensure_bytes(
        self, attachment: MessageAttachment, message: ImportedMessage
    ) -> tuple[bytes | None, tuple[str, str, str] | None]:
        """Return the attachment bytes, fetching them if necessary.

        On failure it returns ``(None, (code, message, upstream_code))`` and
        leaves the attachment row **untouched**: the caller persists the failure
        separately, because this request is about to be rolled back.
        """
        if (
            attachment.storage_status is AttachmentStorageStatus.quarantined
            and attachment.quarantine_object_reference
        ):
            try:
                return self.quarantine.read(attachment.quarantine_object_reference), None
            except AttachmentRejectedError:
                # The stored object vanished; fall through and fetch again.
                logger.info("stored attachment missing, refetching",
                            extra={"error_code": "quarantine_missing"})

        try:
            self.quarantine.validate(name=attachment.safe_name, size=attachment.size)
        except AttachmentRejectedError as rejected:
            code, note = _classify_fetch_failure(rejected.code)
            return None, (code, note, rejected.code)

        mailbox = await self.session.get(Mailbox, message.mailbox_id)
        if mailbox is None or mailbox.tenant_id != self.context.tenant_id:
            raise NotFoundError()

        attempt = (attachment.fetch_attempts or 0) + 1
        await self.audit.record(
            action=actions.ATTACHMENT_FETCH_STARTED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="attachment",
            resource_id=attachment.id,
            metadata={"attempt": attempt},
        )

        stored = None
        try:
            token = await self._access_token()
            payload = await self.provider.download_attachment(
                access_token=token,
                mailbox_id=mailbox.microsoft_mailbox_id or str(mailbox.id),
                message_id=message.microsoft_message_id,
                attachment_id=attachment.microsoft_attachment_id,
                max_bytes=self.settings.attachment_max_bytes,
            )
            stored = self.quarantine.write(
                tenant_id=self.context.tenant_id,
                message_id=message.id,
                payload=payload,
                name=attachment.safe_name,
            )
        except (GraphApiError, AttachmentRejectedError, OSError) as error:
            if stored is not None:
                # A partial write must not be recorded as a complete one.
                self.quarantine.delete(stored.object_reference)
            raw_code = str(getattr(error, "code", "download_failed"))
            code, note = _classify_fetch_failure(raw_code)
            # Nothing is written to the attachment here on purpose - see the
            # docstring. The caller records the failure in its own transaction.
            return None, (code, note, raw_code)

        attachment.storage_status = AttachmentStorageStatus.quarantined
        attachment.quarantine_object_reference = stored.object_reference
        attachment.checksum_sha256 = stored.checksum_sha256
        attachment.size = stored.size
        attachment.downloaded_at = datetime.now(UTC)
        attachment.fetch_attempts = attempt
        attachment.storage_error_code = None
        attachment.processing_status = AttachmentProcessingStatus.stored
        attachment.processing_error_code = None
        attachment.processing_error_message = None
        await self._detect_duplicate(attachment)
        await self.session.flush()

        await self.audit.record(
            action=actions.ATTACHMENT_FETCH_SUCCEEDED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="attachment",
            resource_id=attachment.id,
            metadata={"size": stored.size, "checksum_sha256": stored.checksum_sha256},
        )
        return payload, None

    async def _persist_fetch_failure(
        self, attachment_id: uuid.UUID, code: str, message: str, raw_code: str
    ) -> None:
        """Record the failure in an isolated, committed transaction.

        The same containment pattern the auth module uses for refresh-token
        reuse: state that must survive the rejection of the request cannot live
        in the request's own transaction.
        """
        status = (
            AttachmentProcessingStatus.unsupported
            if code in {"too_large", "blocked_extension"}
            else AttachmentProcessingStatus.failed
        )
        async with session_scope() as isolated:
            await bind_tenant(isolated, self.context.tenant_id)
            row = await isolated.get(MessageAttachment, attachment_id)
            if row is None or row.tenant_id != self.context.tenant_id:
                return
            row.processing_status = status
            row.processing_error_code = code
            row.processing_error_message = message
            row.last_processed_at = datetime.now(UTC)
            # The increment inside the request transaction is rolled back with
            # it, so the count is kept here instead of being lost.
            row.fetch_attempts = (row.fetch_attempts or 0) + 1
            # The audit entry has to travel with the state for the same reason.
            await AuditWriter(isolated).record(
                action=actions.ATTACHMENT_FETCH_FAILED,
                tenant_id=self.context.tenant_id,
                actor_user_id=self.context.user_id,
                resource_type="attachment",
                resource_id=row.id,
                outcome=AuditOutcome.failure,
                metadata={
                    "error_code": code,
                    # The provider's own code is useful to an operator and is
                    # a code, not content - so it belongs in the trail.
                    "upstream_code": raw_code,
                    "attempt": row.fetch_attempts,
                },
            )

    async def _detect_duplicate(self, attachment: MessageAttachment) -> None:
        if not attachment.checksum_sha256 or attachment.duplicate_of_attachment_id is not None:
            return
        result = await self.session.execute(
            self.attachments.base_select()
            .where(
                MessageAttachment.checksum_sha256 == attachment.checksum_sha256,
                MessageAttachment.id != attachment.id,
            )
            .order_by(MessageAttachment.created_at)
            .limit(1)
        )
        original = result.scalar_one_or_none()
        if original is None:
            return
        # The duplicate is kept - it is evidence that the same file arrived twice
        # - but it is marked so the reviewer is not misled into archiving twice.
        attachment.duplicate_of_attachment_id = original.id
        await self.audit.record(
            action=actions.ATTACHMENT_DUPLICATE_DETECTED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="attachment",
            resource_id=attachment.id,
            metadata={"original_attachment_id": str(original.id)},
        )

    async def _analyse(
        self,
        attachment: MessageAttachment,
        message: ImportedMessage,
        payload: bytes,
        *,
        previous: DocumentAnalysis | None,
    ) -> DocumentAnalysis:
        await self.audit.record(
            action=actions.DOCUMENT_ANALYSIS_STARTED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="attachment",
            resource_id=attachment.id,
            metadata={"pipeline_version": self.settings.document_pipeline_version},
        )

        # Duplicate detection belongs here rather than only in the fetch path:
        # the bytes may equally have arrived during the import, and a duplicate
        # must be flagged whichever route brought it in.
        await self._detect_duplicate(attachment)

        detected = detect(
            payload,
            declared_content_type=attachment.content_type,
            extension=extension_of(attachment.safe_name),
        )
        attachment.detected_content_type = detected.content_type
        attachment.type_verified = True
        attachment.type_mismatch = detected.mismatch
        await self.audit.record(
            action=actions.ATTACHMENT_TYPE_VERIFIED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="attachment",
            resource_id=attachment.id,
            metadata={
                "detected_kind": detected.kind,
                "mismatch": detected.mismatch,
                "mismatch_reason": detected.mismatch_reason or "",
            },
        )

        version = (previous.version + 1) if previous else 1
        if previous is not None:
            previous.is_current = False

        analysis = DocumentAnalysis(
            attachment_id=attachment.id,
            message_id=message.id,
            version=version,
            is_current=True,
            pipeline_version=self.settings.document_pipeline_version,
            analysed_at=datetime.now(UTC),
        )
        self.documents.analyses.add(analysis)
        await self.session.flush()

        if not is_supported(detected.kind):
            analysis.extraction_status = ExtractionStatus.unsupported
            analysis.document_type = DocumentType.unknown
            analysis.classification_method = (
                classification.classify_format_only(
                    detected.kind, reason="Dateiformat wird in dieser Phase nicht ausgewertet"
                ).method
            )
            analysis.classification_signals = classification.classify_format_only(
                detected.kind, reason="Dateiformat wird in dieser Phase nicht ausgewertet"
            ).signal_dicts
            analysis.requires_manual_review = True
            analysis.error_code = "unsupported_format"
            analysis.error_message = (
                "Dieses Dateiformat wird nicht automatisch ausgewertet. Bitte manuell prüfen."
            )
            attachment.processing_status = AttachmentProcessingStatus.unsupported
            attachment.last_processed_at = datetime.now(UTC)
            await self.session.flush()
            await self._audit_classified(analysis)
            return analysis

        result = extract(payload, kind=detected.kind, limit=self.settings.document_max_text_chars)
        analysis.extraction_status = result.status
        analysis.extraction_method = result.method
        analysis.extracted_text = result.text or None
        analysis.extracted_text_chars = len(result.text or "")
        analysis.error_code = result.error_code
        analysis.error_message = result.error_message

        recognised = invoice_fields.recognise(
            result.text,
            filename=attachment.name,
            mail_subject=message.subject,
        )
        if result.structured is not None:
            invoice_fields.merge_structured(recognised, result.structured)
            verdict = classification.classify_structured(
                result.structured.document_type, result.structured.syntax
            )
        elif result.status in {
            ExtractionStatus.ocr_unavailable,
            ExtractionStatus.unsupported,
            ExtractionStatus.failed,
        }:
            verdict = classification.classify_format_only(
                detected.kind,
                reason=result.error_message or "Der Inhalt konnte nicht gelesen werden",
            )
        else:
            verdict = classification.classify_text(
                result.text,
                filename=attachment.name,
                mail_subject=message.subject,
                has_recognised_amount=recognised.value("gross_amount") is not None,
                has_recognised_number=recognised.value("invoice_number") is not None,
            )

        analysis.document_type = verdict.document_type
        analysis.confidence = verdict.confidence
        analysis.classification_method = verdict.method
        analysis.classification_signals = verdict.signal_dicts

        issues = invoice_fields.validate(
            recognised, document_type=verdict.document_type.value
        ) if verdict.document_type in {DocumentType.invoice, DocumentType.credit_note} else []
        analysis.warnings = list(issues)
        analysis.requires_manual_review = classification.requires_manual_review(
            verdict, has_issues=bool(issues)
        )
        await self.session.flush()
        await self._audit_classified(analysis)

        extraction = await self._persist_invoice(analysis, recognised, issues)
        await self._propose_assignment(analysis, message, attachment, extraction, recognised)

        attachment.processing_status = (
            AttachmentProcessingStatus.needs_review
            if analysis.requires_manual_review
            else AttachmentProcessingStatus.analysed
        )
        attachment.last_processed_at = datetime.now(UTC)
        attachment.processing_error_code = analysis.error_code
        attachment.processing_error_message = analysis.error_message
        await self.session.flush()

        # A document that stopped and is waiting for a person is the one event on
        # this path worth interrupting somebody for. An analysis that went
        # through cleanly is not news - it shows up in the queue either way.
        if analysis.requires_manual_review:
            await self.notifications.emit(
                tenant_id=self.context.tenant_id,
                notification_type=NotificationType.document_needs_review,
                severity=NotificationSeverity.warning,
                title="Dokument benötigt Prüfung",
                message=f"{attachment.name} konnte nicht sicher zugeordnet werden.",
                required_permission=Permission.document_review,
                entity_type="document_analysis",
                entity_id=analysis.id,
                action_path=f"/documents/{analysis.id}",
                dedupe_key=f"needs_review:{analysis.id}",
            )
        return analysis

    async def _audit_classified(self, analysis: DocumentAnalysis) -> None:
        await self.audit.record(
            action=actions.DOCUMENT_CLASSIFIED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="document_analysis",
            resource_id=analysis.id,
            metadata={
                "document_type": analysis.document_type.value,
                "confidence": float(analysis.confidence),
                "method": analysis.classification_method.value,
                "requires_manual_review": analysis.requires_manual_review,
                "extraction_status": analysis.extraction_status.value,
                "version": analysis.version,
            },
        )

    async def _persist_invoice(
        self,
        analysis: DocumentAnalysis,
        recognised: invoice_fields.RecognisedInvoice,
        issues: list[dict[str, str]],
    ) -> InvoiceExtraction | None:
        if analysis.document_type not in {
            DocumentType.invoice,
            DocumentType.credit_note,
            DocumentType.reminder,
        } and not recognised.fields:
            return None

        extraction = InvoiceExtraction(
            analysis_id=analysis.id,
            validation_issues=list(issues),
        )
        self.documents.invoices.add(extraction)
        await self.session.flush()

        values: list[InvoiceFieldValue] = []
        for candidate in recognised.fields.values():
            value = InvoiceFieldValue(
                extraction_id=extraction.id,
                field_key=candidate.key,
                raw_value=candidate.raw_value[:600] if candidate.raw_value else None,
                normalized_value=(
                    candidate.normalized_value[:600] if candidate.normalized_value else None
                ),
                confidence=candidate.confidence,
                source=candidate.source,
                evidence=candidate.evidence[:400] if candidate.evidence else None,
            )
            self.documents.fields.add(value)
            values.append(value)
        await self.session.flush()

        DocumentService._apply_effective_values(extraction, values)
        await self.session.flush()

        await self.audit.record(
            action=actions.INVOICE_FIELDS_EXTRACTED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="document_analysis",
            resource_id=analysis.id,
            # Names and counts, never values.
            metadata={
                "fields": sorted(recognised.fields),
                "field_count": len(values),
                "issue_count": len(issues),
            },
        )
        return extraction

    async def _propose_assignment(
        self,
        analysis: DocumentAnalysis,
        message: ImportedMessage,
        attachment: MessageAttachment,
        extraction: InvoiceExtraction | None,
        recognised: invoice_fields.RecognisedInvoice,
    ) -> AssignmentProposal:
        customers = list(
            (
                await self.session.execute(
                    select(Customer).where(
                        Customer.tenant_id == self.context.tenant_id,
                        Customer.status == CustomerStatus.active,
                    )
                )
            ).scalars()
        )
        projects = list(
            (
                await self.session.execute(
                    select(Project).where(
                        Project.tenant_id == self.context.tenant_id,
                        Project.status == ProjectStatus.active,
                    )
                )
            ).scalars()
        )

        previous_customers, previous_projects = await self._previous_decisions(
            message.sender_address
        )

        data = matching.MatchInput(
            issuer_name=extraction.issuer_name if extraction else None,
            issuer_vat_id=extraction.issuer_vat_id if extraction else None,
            recipient_name=extraction.recipient_name if extraction else None,
            recipient_vat_id=extraction.recipient_vat_id if extraction else None,
            customer_number=extraction.customer_number if extraction else None,
            project_reference=extraction.project_reference if extraction else None,
            order_number=extraction.order_number if extraction else None,
            sender_address=message.sender_address,
            recipient_addresses=tuple(message.to_recipients or ()),
            mail_subject=message.subject,
            filename=attachment.name,
            gross_amount=extraction.gross_amount if extraction else None,
        )
        outcome = matching.match(
            customers,
            projects,
            data,
            previous_customer_ids=previous_customers,
            previous_project_ids=previous_projects,
        )

        proposal = await self.documents.proposal_for(analysis.id)
        if proposal is None:
            proposal = AssignmentProposal(analysis_id=analysis.id)
            self.documents.proposals.add(proposal)

        proposal.proposed_customer_id = outcome.customer_id
        proposal.proposed_project_id = outcome.project_id
        proposal.customer_confidence = outcome.customer_confidence
        proposal.project_confidence = outcome.project_confidence
        proposal.signals = outcome.signal_dicts
        proposal.reasons = outcome.reasons
        proposal.conflicts = outcome.conflicts
        # A fresh analysis always resets the decision to "proposed": the previous
        # human decision was about a different result.
        proposal.review_status = ReviewStatus.proposed
        proposal.confirmed_customer_id = None
        proposal.confirmed_project_id = None
        proposal.decided_by_user_id = None
        proposal.decided_at = None
        await self.session.flush()

        if outcome.conflicts:
            analysis.requires_manual_review = True
            await self.session.flush()

        await self.audit.record(
            action=actions.ASSIGNMENT_PROPOSED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="document_analysis",
            resource_id=analysis.id,
            metadata={
                "customer_id": str(outcome.customer_id or ""),
                "project_id": str(outcome.project_id or ""),
                "customer_confidence": outcome.customer_confidence,
                "project_confidence": outcome.project_confidence,
                "conflict_count": len(outcome.conflicts),
            },
        )
        return proposal

    async def _previous_decisions(
        self, sender_address: str | None
    ) -> tuple[tuple[uuid.UUID, ...], tuple[uuid.UUID, ...]]:
        """Confirmed assignments for earlier mail from the same sender.

        A signal, never a rule: it feeds the score like any other and cannot
        decide on its own. Bounded to the most recent handful so one old
        decision does not dominate for ever.
        """
        if not sender_address:
            return (), ()
        result = await self.session.execute(
            select(
                AssignmentProposal.confirmed_customer_id,
                AssignmentProposal.confirmed_project_id,
            )
            .join(DocumentAnalysis, DocumentAnalysis.id == AssignmentProposal.analysis_id)
            .join(ImportedMessage, ImportedMessage.id == DocumentAnalysis.message_id)
            .where(
                AssignmentProposal.tenant_id == self.context.tenant_id,
                ImportedMessage.sender_address == sender_address,
                AssignmentProposal.review_status.in_(
                    [ReviewStatus.confirmed, ReviewStatus.corrected]
                ),
            )
            .order_by(AssignmentProposal.decided_at.desc().nullslast())
            .limit(5)
        )
        rows = result.all()
        customers = tuple({row[0] for row in rows if row[0] is not None})
        projects = tuple({row[1] for row in rows if row[1] is not None})
        return customers, projects
