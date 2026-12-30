"""Global search across the tenant's own data.

No search index and no new storage: this runs ``ILIKE`` over the columns people
actually search by, through the same tenant-scoped repositories every other read
uses.  At the volumes MailFlow holds that is the right trade - an index would be
a second copy of the data to keep correct, and correctness here is a tenant
isolation property.

Two rules shape the whole module:

* **Every branch is permission gated.** A caller without ``document:read`` does
  not get document hits, and the response says which types were skipped rather
  than pretending the tenant holds none.
* **Every query goes through** :class:`TenantScopedRepository`, so the tenant
  predicate is applied in code *and* by row level security in the database.
"""

from __future__ import annotations

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.core.permissions import Permission
from mailflow.db.repository import TenantScopedRepository
from mailflow.db.tenant_context import TenantContext
from mailflow.modules.customers.models import Customer
from mailflow.modules.documents.models import DocumentAnalysis
from mailflow.modules.mail.models import ImportedMessage, Mailbox, MessageAttachment
from mailflow.modules.projects.models import Project
from mailflow.modules.search.schemas import SearchHit, SearchHitType, SearchResponse

MIN_QUERY_LENGTH = 2
MAX_LIMIT = 50
#: Per type, so one very common word cannot fill the palette with mail.
PER_TYPE_LIMIT = 6


def escape_like(term: str) -> str:
    """Neutralise the wildcard characters in a user supplied term.

    Without this, a query of ``%`` matches everything and ``_`` matches any
    character - which is not a security hole (the tenant predicate still holds)
    but does make the feature behave unpredictably.
    """
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class _MessageRepo(TenantScopedRepository[ImportedMessage]):
    model = ImportedMessage


class _AttachmentRepo(TenantScopedRepository[MessageAttachment]):
    model = MessageAttachment


class _CustomerRepo(TenantScopedRepository[Customer]):
    model = Customer


class _ProjectRepo(TenantScopedRepository[Project]):
    model = Project


class _MailboxRepo(TenantScopedRepository[Mailbox]):
    model = Mailbox


class _AnalysisRepo(TenantScopedRepository[DocumentAnalysis]):
    model = DocumentAnalysis


class SearchService:
    def __init__(self, session: AsyncSession, context: TenantContext) -> None:
        self.session = session
        self.context = context

    async def search(self, query: str, limit: int) -> SearchResponse:
        term = query.strip()
        limit = max(1, min(limit, MAX_LIMIT))

        if len(term) < MIN_QUERY_LENGTH:
            return SearchResponse(query=term, total=0)

        pattern = f"%{escape_like(term)}%"
        hits: list[SearchHit] = []
        skipped: list[SearchHitType] = []

        for hit_type, permission, runner in (
            (SearchHitType.message, Permission.message_read, self._messages),
            (SearchHitType.document, Permission.document_read, self._documents),
            (SearchHitType.customer, Permission.customer_read, self._customers),
            (SearchHitType.project, Permission.project_read, self._projects),
            (SearchHitType.mailbox, Permission.mailbox_read, self._mailboxes),
        ):
            if not self.context.has(permission):
                skipped.append(hit_type)
                continue
            hits.extend(await runner(pattern))

        return SearchResponse(
            query=term,
            total=len(hits[:limit]),
            skipped_types=skipped,
            results=hits[:limit],
        )

    # ---- per type ---------------------------------------------------------
    async def _messages(self, pattern: str) -> list[SearchHit]:
        repo = _MessageRepo(self.session, self.context)
        statement = (
            repo.base_select()
            .where(
                or_(
                    ImportedMessage.subject.ilike(pattern, escape="\\"),
                    ImportedMessage.sender_name.ilike(pattern, escape="\\"),
                    ImportedMessage.sender_address.ilike(pattern, escape="\\"),
                )
            )
            .order_by(ImportedMessage.received_at.desc().nullslast())
            .limit(PER_TYPE_LIMIT)
        )
        result = await self.session.execute(statement)
        return [
            SearchHit(
                type=SearchHitType.message,
                id=str(message.id),
                title=message.subject or "(ohne Betreff)",
                subtitle=message.sender_name or message.sender_address or None,
                detail=message.sender_address if message.sender_name else None,
                path=f"/messages/{message.id}",
            )
            for message in result.scalars().all()
        ]

    async def _documents(self, pattern: str) -> list[SearchHit]:
        """Attachments that have been analysed, matched on their file name.

        Joined to the *current* analysis so the hit can link to the review page
        rather than to a version somebody already superseded.
        """
        repo = _AnalysisRepo(self.session, self.context)
        statement = (
            select(DocumentAnalysis, MessageAttachment)
            .join(MessageAttachment, MessageAttachment.id == DocumentAnalysis.attachment_id)
            .where(
                DocumentAnalysis.tenant_id == repo.tenant_id,
                DocumentAnalysis.is_current.is_(True),
                MessageAttachment.name.ilike(pattern, escape="\\"),
            )
            .order_by(DocumentAnalysis.created_at.desc())
            .limit(PER_TYPE_LIMIT)
        )
        result = await self.session.execute(statement)
        return [
            SearchHit(
                type=SearchHitType.document,
                id=str(analysis.id),
                title=attachment.name,
                subtitle=analysis.document_type.value,
                path=f"/documents/{analysis.id}",
            )
            for analysis, attachment in result.all()
        ]

    async def _customers(self, pattern: str) -> list[SearchHit]:
        repo = _CustomerRepo(self.session, self.context)
        statement = (
            repo.base_select()
            .where(
                or_(
                    Customer.name.ilike(pattern, escape="\\"),
                    Customer.customer_number.ilike(pattern, escape="\\"),
                )
            )
            .order_by(Customer.name)
            .limit(PER_TYPE_LIMIT)
        )
        result = await self.session.execute(statement)
        return [
            SearchHit(
                type=SearchHitType.customer,
                id=str(customer.id),
                title=customer.name,
                subtitle=customer.customer_number,
                # No per-customer route exists; the list page accepts a search
                # term, so the hit lands on the customer pre-filtered.
                path=f"/customers?search={customer.name}",
            )
            for customer in result.scalars().all()
        ]

    async def _projects(self, pattern: str) -> list[SearchHit]:
        repo = _ProjectRepo(self.session, self.context)
        statement = (
            repo.base_select()
            .where(
                or_(
                    Project.name.ilike(pattern, escape="\\"),
                    Project.project_number.ilike(pattern, escape="\\"),
                )
            )
            .order_by(Project.name)
            .limit(PER_TYPE_LIMIT)
        )
        result = await self.session.execute(statement)
        return [
            SearchHit(
                type=SearchHitType.project,
                id=str(project.id),
                title=project.name,
                subtitle=project.project_number,
                path=f"/projects?search={project.name}",
            )
            for project in result.scalars().all()
        ]

    async def _mailboxes(self, pattern: str) -> list[SearchHit]:
        repo = _MailboxRepo(self.session, self.context)
        statement = (
            repo.base_select()
            .where(
                or_(
                    Mailbox.address.ilike(pattern, escape="\\"),
                    Mailbox.display_name.ilike(pattern, escape="\\"),
                )
            )
            .order_by(Mailbox.address)
            .limit(PER_TYPE_LIMIT)
        )
        result = await self.session.execute(statement)
        return [
            SearchHit(
                type=SearchHitType.mailbox,
                id=str(mailbox.id),
                title=mailbox.address,
                subtitle=mailbox.display_name,
                path="/mailboxes",
            )
            for mailbox in result.scalars().all()
        ]
