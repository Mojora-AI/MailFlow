"""Noticing that a person keeps making the same assignment.

MailFlow may observe a pattern and offer it. It may never act on one. Everything
in this module ends at a proposal a person has to accept, and the accepting is
:meth:`rule_admin.RuleAdminService.activate` - there is no path from here to an
active rule.

What is observed is deliberately narrow: assignments a reviewer *confirmed or
corrected*, grouped by the sender address, which is a fact already stored and
already visible to that reviewer. No free text is copied into the proposal, no
document content is read, and nothing is inferred from a model. A proposal is
arithmetic over rows the tenant already owns, which is what makes the resulting
rule deterministic and testable rather than merely plausible.

The counting is what keeps it honest:

* **Positive examples** are confirmed assignments from one sender to one
  customer.
* **Counter-examples** are confirmed assignments from that same sender to a
  *different* customer. One is enough to disqualify the pattern - a sender who
  bills two customers is not a rule, and offering one would teach the reviewer
  to click past proposals.
* **Rejection is permanent.** The signature of a refused proposal stays in the
  table, so the same idea cannot be re-proposed on the next document.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.core.errors import ConflictError, ValidationFailedError
from mailflow.core.pagination import PageParams
from mailflow.db.tenant_context import TenantContext
from mailflow.modules.audit import actions
from mailflow.modules.audit.models import ActorType
from mailflow.modules.audit.service import AuditWriter
from mailflow.modules.automation import rules as rule_engine
from mailflow.modules.automation.models import (
    AutomationRuleSuggestion,
    RuleAction,
    RuleOrigin,
    RuleStatus,
    SuggestionStatus,
)
from mailflow.modules.automation.rule_admin import RuleAdminService
from mailflow.modules.automation.service import SuggestionRepository
from mailflow.modules.documents.models import (
    AssignmentProposal,
    DocumentAnalysis,
    ReviewStatus,
)
from mailflow.modules.mail.models import ImportedMessage

#: Statuses a proposal can no longer be re-created from. ``rejected`` is the
#: important one: it is the memory of a refusal.
SETTLED = (
    SuggestionStatus.rejected,
    SuggestionStatus.drafted,
    SuggestionStatus.activated,
    SuggestionStatus.superseded,
)


@dataclass(slots=True)
class Observation:
    """The evidence behind one candidate, before it becomes a row."""

    sender_address: str
    customer_id: uuid.UUID
    project_id: uuid.UUID | None
    analysis_ids: list[uuid.UUID] = field(default_factory=list)
    document_types: set[str] = field(default_factory=set)
    counter_examples: int = 0

    @property
    def observation_count(self) -> int:
        return len(self.analysis_ids)


def group(rows: list[tuple[str, uuid.UUID, uuid.UUID | None, uuid.UUID, str]]) -> list[Observation]:
    """Turn confirmed assignments into candidates, counting both directions.

    ``rows`` are ``(sender_address, customer_id, project_id, analysis_id,
    document_type)``. Pure, so the counting rules can be tested without a
    database.

    A sender with more than one confirmed customer produces candidates that all
    carry counter-examples, and every one of them is therefore disqualified
    later. That is intended: the ambiguity is the finding, not the majority.
    """
    by_sender: dict[str, dict[tuple[uuid.UUID, uuid.UUID | None], Observation]] = (
        defaultdict(dict)
    )

    for sender, customer_id, project_id, analysis_id, document_type in rows:
        sender = (sender or "").strip().casefold()
        if not sender or customer_id is None:
            continue
        key = (customer_id, project_id)
        bucket = by_sender[sender]
        if key not in bucket:
            bucket[key] = Observation(
                sender_address=sender, customer_id=customer_id, project_id=project_id
            )
        bucket[key].analysis_ids.append(analysis_id)
        if document_type:
            bucket[key].document_types.add(document_type)

    observations: list[Observation] = []
    for bucket in by_sender.values():
        for observation in bucket.values():
            # Every confirmed assignment from this sender that went to another
            # customer is evidence against this candidate.
            observation.counter_examples = sum(
                other.observation_count
                for other in bucket.values()
                if other.customer_id != observation.customer_id
            )
            observations.append(observation)
    return observations


def german_reason(observation: Observation) -> str:
    """Why MailFlow thinks this is a pattern - counts, not an opinion."""
    types = ", ".join(sorted(observation.document_types)) or "verschiedene Typen"
    return (
        f"{observation.observation_count} bestätigte Zuordnungen von "
        f"{observation.sender_address} zu demselben Kunden, ohne Gegenbeispiel "
        f"({types})."
    )


class SuggestionService:
    def __init__(
        self,
        session: AsyncSession,
        context: TenantContext,
        *,
        threshold: int,
    ) -> None:
        self.session = session
        self.context = context
        #: How many confirmed assignments make a pattern. Configurable per
        #: tenant, floored at 2 - a single example is an anecdote.
        self.threshold = max(2, threshold)
        self.repo = SuggestionRepository(session, context)
        self.rules = RuleAdminService(session, context)
        self.audit = AuditWriter(session)

    # ---- reading -----------------------------------------------------------
    async def list_suggestions(
        self, params: PageParams, *, status: SuggestionStatus | None = None
    ) -> tuple[list[AutomationRuleSuggestion], int]:
        conditions = []
        if status is not None:
            conditions.append(AutomationRuleSuggestion.status == status)
        return await self.repo.list_page(
            params,
            *conditions,
            order_by=AutomationRuleSuggestion.observation_count.desc(),
        )

    async def get(self, suggestion_id: uuid.UUID) -> AutomationRuleSuggestion:
        return await self.repo.get_or_404(suggestion_id)

    # ---- generating --------------------------------------------------------
    async def _confirmed_assignments(
        self,
    ) -> list[tuple[str, uuid.UUID, uuid.UUID | None, uuid.UUID, str]]:
        """Every assignment a person actually decided, with its sender.

        Only ``confirmed`` and ``corrected`` count. A ``proposed`` row is what
        MailFlow guessed, and building a rule out of its own guesses is exactly
        the self-reinforcing loop this design refuses to have.
        """
        statement = (
            select(
                ImportedMessage.sender_address,
                AssignmentProposal.confirmed_customer_id,
                AssignmentProposal.confirmed_project_id,
                AssignmentProposal.analysis_id,
                DocumentAnalysis.document_type,
            )
            .join(DocumentAnalysis, DocumentAnalysis.id == AssignmentProposal.analysis_id)
            .join(ImportedMessage, ImportedMessage.id == DocumentAnalysis.message_id)
            .where(
                AssignmentProposal.tenant_id == self.context.tenant_id,
                AssignmentProposal.review_status.in_(
                    [ReviewStatus.confirmed, ReviewStatus.corrected]
                ),
                AssignmentProposal.confirmed_customer_id.is_not(None),
            )
        )
        result = await self.session.execute(statement)
        return [
            (
                row[0] or "",
                row[1],
                row[2],
                row[3],
                row[4].value if hasattr(row[4], "value") else str(row[4]),
            )
            for row in result.all()
        ]

    async def refresh(self) -> list[AutomationRuleSuggestion]:
        """Recompute proposals for this tenant. Creates nothing that acts.

        Returns only the rows that are newly proposed, so a caller can report
        "3 new suggestions" without counting the ones already on screen.
        """
        observations = group(await self._confirmed_assignments())
        active = await self.rules.active_rules()
        created: list[AutomationRuleSuggestion] = []

        for observation in observations:
            if observation.counter_examples > 0:
                continue
            if observation.observation_count < self.threshold:
                continue

            signature = rule_engine.suggestion_signature(
                sender_address=observation.sender_address,
                customer_id=observation.customer_id,
                project_id=observation.project_id,
            )
            existing = await self.repo.find_one(
                AutomationRuleSuggestion.signature == signature
            )
            if existing is not None:
                if existing.status in SETTLED:
                    # Refused, adopted or overtaken. Leave it exactly as it is:
                    # re-opening it here is how a rejected proposal would come
                    # back on the next document.
                    continue
                existing.observation_count = observation.observation_count
                existing.evidence_analysis_ids = [
                    str(value) for value in observation.analysis_ids
                ]
                existing.scope_document_types = sorted(observation.document_types)
                existing.reason = german_reason(observation)
                await self.session.flush()
                continue

            # A rule that already covers this sender makes the proposal noise.
            covered = any(
                (rule.match_sender_address or "").strip().casefold()
                == observation.sender_address
                for rule in active
            )
            if covered:
                continue

            row = AutomationRuleSuggestion(
                signature=signature,
                status=SuggestionStatus.open,
                match_sender_address=observation.sender_address,
                match_sender_domain=None,
                match_issuer_vat_id=None,
                target_customer_id=observation.customer_id,
                target_project_id=observation.project_id,
                observation_count=observation.observation_count,
                counter_example_count=0,
                evidence_analysis_ids=[str(value) for value in observation.analysis_ids],
                scope_document_types=sorted(observation.document_types),
                reason=german_reason(observation),
                conflict_notes=[],
            )
            self.repo.add(row)
            await self.session.flush()
            created.append(row)

            await self.audit.record(
                action=actions.RULE_SUGGESTED,
                tenant_id=self.context.tenant_id,
                # Noticing a pattern is the system's doing, and the trail has to
                # say so - nobody proposed this.
                actor_type=ActorType.system,
                actor_label="automation",
                resource_type="automation_rule_suggestion",
                resource_id=row.id,
                metadata={
                    "observations": row.observation_count,
                    "counter_examples": 0,
                },
            )
        return created

    # ---- deciding ----------------------------------------------------------
    async def reject(
        self, suggestion_id: uuid.UUID, *, reason: str | None = None
    ) -> AutomationRuleSuggestion:
        """Refuse a proposal, permanently."""
        row = await self.get(suggestion_id)
        if row.status in (SuggestionStatus.drafted, SuggestionStatus.activated):
            raise ConflictError(
                "Aus diesem Vorschlag ist bereits eine Regel entstanden.",
                code="suggestion_already_adopted",
            )
        row.status = SuggestionStatus.rejected
        row.rejected_reason = reason
        row.decided_by_user_id = self.context.user_id
        row.decided_at = datetime.now(UTC)
        await self.session.flush()
        await self.audit.record(
            action=actions.RULE_SUGGESTION_REJECTED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="automation_rule_suggestion",
            resource_id=row.id,
            metadata={"reason": (reason or "")[:200]},
        )
        return row

    async def adopt(
        self, suggestion_id: uuid.UUID, *, name: str | None = None
    ) -> AutomationRuleSuggestion:
        """Turn a proposal into a rule **draft**.

        Note what this does not do: it does not activate anything. The draft is
        inert until a person confirms activation, which is a separate call with
        a separate permission check.
        """
        row = await self.get(suggestion_id)
        if row.status is SuggestionStatus.rejected:
            raise ConflictError(
                "Ein abgelehnter Vorschlag kann nicht übernommen werden.",
                code="suggestion_rejected",
            )
        if row.drafted_rule_id is not None:
            raise ConflictError(
                "Aus diesem Vorschlag wurde bereits ein Entwurf erzeugt.",
                code="suggestion_already_adopted",
            )
        if row.target_customer_id is None:
            raise ValidationFailedError(
                "Der Vorschlag enthält keinen Kunden.",
                code="suggestion_incomplete",
                details=[{"location": "target_customer_id", "message": "missing"}],
            )

        draft = await self.rules.create_draft(
            {
                "name": name or f"Zuordnung {row.match_sender_address}",
                "match_sender_address": row.match_sender_address,
                "match_document_types": list(row.scope_document_types or []),
                "action": RuleAction.assign,
                "target_customer_id": row.target_customer_id,
                "target_project_id": row.target_project_id,
                "reason": row.reason,
                "priority": 100,
            },
            origin=RuleOrigin.suggestion,
            from_suggestion_id=row.id,
        )
        # The invariant of this whole module: adopting proposes, it never enacts.
        if draft.status is not RuleStatus.draft:  # pragma: no cover - defensive
            raise ConflictError(
                "Ein übernommener Vorschlag muss ein Entwurf bleiben.",
                code="suggestion_draft_expected",
            )

        row.status = SuggestionStatus.drafted
        row.drafted_rule_id = draft.id
        row.decided_by_user_id = self.context.user_id
        row.decided_at = datetime.now(UTC)
        row.conflict_notes = await self.rules.conflicts_for(draft)
        await self.session.flush()

        await self.audit.record(
            action=actions.RULE_SUGGESTION_DRAFTED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="automation_rule_suggestion",
            resource_id=row.id,
            metadata={"rule_id": str(draft.id), "rule_status": draft.status.value},
        )
        return row
