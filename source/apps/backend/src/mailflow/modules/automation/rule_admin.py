"""Managing rules, and turning proposals into rules.

This is the write side of the same rule architecture the matcher reads. It adds
no second model and no second evaluation path: :mod:`.rules` still decides what
a rule does, this module only decides what a rule *is* and who may change it.

Two properties drive the whole design.

**A rule starts inert.** Everything created here is a ``draft``. Drafts are
rejected inside :func:`rules.evaluate_rule`, so a draft cannot affect a single
document no matter how it was produced. The only way out of ``draft`` is
:meth:`RuleAdminService.activate`, which requires a person, a permission and an
explicit confirmation. There is deliberately no code path by which a worker, a
confidence score or a repetition count can activate anything.

**An active rule is not edited, it is superseded.** Changing a live rule in
place would rewrite the meaning of every decision that already recorded its
version number. So an edit to an active rule bumps ``version`` and writes an
immutable :class:`AutomationRuleVersion` row; the historical applications keep
pointing at the version that was actually in force when they happened.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.core.errors import ConflictError, ValidationFailedError
from mailflow.core.pagination import PageParams
from mailflow.db.tenant_context import TenantContext
from mailflow.modules.audit import actions
from mailflow.modules.audit.service import AuditWriter
from mailflow.modules.automation import rules as rule_engine
from mailflow.modules.automation.models import (
    AutomationRule,
    AutomationRuleApplication,
    AutomationRuleSuggestion,
    AutomationRuleVersion,
    RuleAction,
    RuleOrigin,
    RuleStatus,
    SuggestionStatus,
)
from mailflow.modules.automation.service import (
    ApplicationRepository,
    RuleRepository,
    RuleVersionRepository,
    SuggestionRepository,
)
from mailflow.modules.customers.models import Customer
from mailflow.modules.projects.models import Project

#: The condition columns, in one place. Used for the version snapshot, for the
#: emptiness check and for the diff written to the audit trail, so those three
#: can never drift apart.
CONDITION_FIELDS: tuple[str, ...] = (
    "match_sender_address",
    "match_sender_domain",
    "match_issuer_vat_id",
    "match_iban",
    "match_subject_contains",
    "match_issuer_name_contains",
    "match_customer_number",
    "match_project_reference",
)

EFFECT_FIELDS: tuple[str, ...] = (
    "action",
    "target_customer_id",
    "target_project_id",
    "priority",
)

#: Editable through the API. ``status``, ``version``, ``origin`` and the
#: provenance columns are deliberately absent: they are consequences of an
#: action, never something a request may set directly.
EDITABLE_FIELDS: tuple[str, ...] = (
    *CONDITION_FIELDS,
    *EFFECT_FIELDS,
    "name",
    "description",
    "reason",
    "match_document_types",
)


def definition_of(rule: AutomationRule) -> dict[str, Any]:
    """The immutable record of what a rule said at one version.

    Plain JSON rather than a reference to the row, because the row will change
    and this must not.
    """
    payload: dict[str, Any] = {
        field: getattr(rule, field) for field in CONDITION_FIELDS
    }
    payload["match_document_types"] = list(rule.match_document_types or [])
    payload["action"] = rule.action.value
    payload["priority"] = rule.priority
    payload["target_customer_id"] = (
        str(rule.target_customer_id) if rule.target_customer_id else None
    )
    payload["target_project_id"] = (
        str(rule.target_project_id) if rule.target_project_id else None
    )
    payload["name"] = rule.name
    return payload


def has_condition(rule: AutomationRule) -> bool:
    """Whether the rule constrains anything at all.

    A rule with no condition matches every document. :func:`rules.evaluate_rule`
    already refuses to fire on one, but refusing to *store* one is better: a
    catch-all rule sitting in the list looks like it works.
    """
    if any(getattr(rule, field, None) for field in CONDITION_FIELDS):
        return True
    return bool(rule.match_document_types)


class RuleAdminService:
    def __init__(self, session: AsyncSession, context: TenantContext) -> None:
        self.session = session
        self.context = context
        self.rules = RuleRepository(session, context)
        self.versions = RuleVersionRepository(session, context)
        self.applications = ApplicationRepository(session, context)
        self.suggestions = SuggestionRepository(session, context)
        self.audit = AuditWriter(session)

    # ---- reading -----------------------------------------------------------
    async def list_rules(
        self,
        params: PageParams,
        *,
        status: RuleStatus | None = None,
        origin: RuleOrigin | None = None,
    ) -> tuple[list[AutomationRule], int]:
        conditions = []
        if status is not None:
            conditions.append(AutomationRule.status == status)
        if origin is not None:
            conditions.append(AutomationRule.origin == origin)
        return await self.rules.list_page(
            params,
            *conditions,
            # The order the matcher would consider them in, so the list reads
            # like the thing it describes.
            order_by=AutomationRule.priority.asc(),
        )

    async def get_rule(self, rule_id: uuid.UUID) -> AutomationRule:
        """The rule, or a 404 - including for a rule that belongs elsewhere.

        The repository is tenant scoped, so a foreign id is indistinguishable
        from one that does not exist. That is the intended answer: a 403 would
        confirm the rule is real.
        """
        return await self.rules.get_or_404(rule_id)

    async def list_versions(self, rule_id: uuid.UUID) -> list[AutomationRuleVersion]:
        await self.get_rule(rule_id)
        result = await self.session.execute(
            self.versions.base_select()
            .where(AutomationRuleVersion.rule_id == rule_id)
            .order_by(AutomationRuleVersion.version.desc())
        )
        return list(result.scalars().all())

    async def list_applications(
        self, rule_id: uuid.UUID, params: PageParams
    ) -> tuple[list[AutomationRuleApplication], int]:
        await self.get_rule(rule_id)
        return await self.applications.list_page(
            params,
            AutomationRuleApplication.rule_id == rule_id,
            order_by=AutomationRuleApplication.created_at.desc(),
        )

    async def active_rules(self) -> list[AutomationRule]:
        result = await self.session.execute(
            self.rules.base_select().where(AutomationRule.status == RuleStatus.active)
        )
        return list(result.scalars().all())

    # ---- validation --------------------------------------------------------
    async def _validate_targets(self, rule: AutomationRule) -> None:
        """A rule may only point at this tenant's customers and projects.

        Checked on write rather than on match: a rule that names a foreign id is
        a leak whether or not it ever fires, and the reviewer reading the rule
        list would see a name that is not theirs.
        """
        if rule.target_customer_id is not None:
            found = await self.session.execute(
                select(Customer.id).where(
                    Customer.tenant_id == self.context.tenant_id,
                    Customer.id == rule.target_customer_id,
                )
            )
            if found.scalar_one_or_none() is None:
                raise ValidationFailedError(
                    "Der ausgewählte Kunde existiert nicht.",
                    code="rule_customer_unknown",
                    details=[{"location": "target_customer_id", "message": "unknown"}],
                )
        if rule.target_project_id is not None:
            found = await self.session.execute(
                select(Project.customer_id).where(
                    Project.tenant_id == self.context.tenant_id,
                    Project.id == rule.target_project_id,
                )
            )
            owner = found.scalar_one_or_none()
            if owner is None:
                raise ValidationFailedError(
                    "Das ausgewählte Projekt existiert nicht.",
                    code="rule_project_unknown",
                    details=[{"location": "target_project_id", "message": "unknown"}],
                )
            if rule.target_customer_id is not None and owner != rule.target_customer_id:
                raise ValidationFailedError(
                    "Das Projekt gehört nicht zum ausgewählten Kunden.",
                    code="rule_project_customer_mismatch",
                    details=[{"location": "target_project_id", "message": "mismatch"}],
                )

    def _validate_shape(self, rule: AutomationRule) -> None:
        if not rule.name.strip():
            raise ValidationFailedError(
                "Die Regel braucht einen Namen.",
                code="rule_name_required",
                details=[{"location": "name", "message": "required"}],
            )
        if not has_condition(rule):
            raise ValidationFailedError(
                "Eine Regel ohne Bedingung würde auf jedes Dokument zutreffen.",
                code="rule_without_condition",
                details=[{"location": "conditions", "message": "required"}],
            )
        assigns = rule.action in {RuleAction.assign, RuleAction.allow_auto_archive}
        if assigns and rule.target_customer_id is None:
            raise ValidationFailedError(
                "Eine zuordnende Regel braucht einen Kunden.",
                code="rule_target_required",
                details=[{"location": "target_customer_id", "message": "required"}],
            )

    async def conflicts_for(self, rule: AutomationRule) -> list[str]:
        """Active rules this one would collide with, by name."""
        return rule_engine.conflicting_rules(await self.active_rules(), rule)

    # ---- writing -----------------------------------------------------------
    def _apply(self, rule: AutomationRule, changes: dict[str, Any]) -> dict[str, Any]:
        """Set the editable fields and report what actually changed."""
        diff: dict[str, Any] = {}
        for field in EDITABLE_FIELDS:
            if field not in changes:
                continue
            value = changes[field]
            before = getattr(rule, field)
            if before == value:
                continue
            setattr(rule, field, value)
            diff[field] = {"from": _plain(before), "to": _plain(value)}
        return diff

    async def _snapshot_version(
        self, rule: AutomationRule, *, note: str | None
    ) -> AutomationRuleVersion:
        """Record what the rule says at its current version number.

        Idempotent per version: activating a draft does not invent a version 2,
        it seals the version the draft already had. One row per version is also
        what the unique constraint enforces, so this is the shape the schema
        expects rather than a convenience.
        """
        version = await self.versions.find_one(
            AutomationRuleVersion.rule_id == rule.id,
            AutomationRuleVersion.version == rule.version,
        )
        if version is None:
            version = AutomationRuleVersion(rule_id=rule.id, version=rule.version)
            self.versions.add(version)
        version.definition = definition_of(rule)
        version.changed_by_user_id = self.context.user_id
        version.change_note = note
        await self.session.flush()
        await self.audit.record(
            action=actions.RULE_VERSION_CREATED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="automation_rule",
            resource_id=rule.id,
            metadata={"version": rule.version, "note": note or ""},
        )
        return version

    async def create_draft(
        self,
        changes: dict[str, Any],
        *,
        origin: RuleOrigin = RuleOrigin.manual,
        from_suggestion_id: uuid.UUID | None = None,
    ) -> AutomationRule:
        """Write a new rule. It is inert until someone activates it."""
        rule = AutomationRule(
            name="",
            status=RuleStatus.draft,
            version=1,
            origin=origin,
            created_by_user_id=self.context.user_id,
            created_from_suggestion_id=from_suggestion_id,
        )
        self._apply(rule, changes)
        self._validate_shape(rule)
        await self._validate_targets(rule)
        self.rules.add(rule)
        await self.session.flush()
        await self._snapshot_version(rule, note="Entwurf angelegt")

        await self.audit.record(
            action=actions.RULE_CREATED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="automation_rule",
            resource_id=rule.id,
            metadata={
                "name": rule.name,
                "status": rule.status.value,
                "origin": rule.origin.value,
                "from_suggestion": str(from_suggestion_id) if from_suggestion_id else "",
            },
        )
        return rule

    async def update(
        self, rule_id: uuid.UUID, changes: dict[str, Any], *, note: str | None = None
    ) -> AutomationRule:
        """Edit a rule.

        A draft is edited in place - it has never been in force, so there is no
        history to protect. An active or paused rule gets a new version instead,
        because decisions already recorded the number of the version that was
        live when they were made.
        """
        rule = await self.get_rule(rule_id)
        diff = self._apply(rule, changes)
        if not diff:
            return rule

        self._validate_shape(rule)
        await self._validate_targets(rule)

        versioned = rule.status is not RuleStatus.draft
        if versioned:
            rule.version = rule.version + 1
        await self.session.flush()
        if versioned:
            await self._snapshot_version(rule, note=note)
        else:
            # Keep the draft's single version row in step with the draft.
            existing = await self.versions.find_one(
                AutomationRuleVersion.rule_id == rule.id,
                AutomationRuleVersion.version == rule.version,
            )
            if existing is not None:
                existing.definition = definition_of(rule)
                existing.changed_by_user_id = self.context.user_id
                await self.session.flush()

        await self.audit.record(
            action=actions.RULE_UPDATED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="automation_rule",
            resource_id=rule.id,
            metadata={
                "version": rule.version,
                "new_version_created": versioned,
                "changed_fields": ", ".join(sorted(diff)),
            },
        )
        return rule

    async def activate(
        self, rule_id: uuid.UUID, *, confirmed: bool, note: str | None = None
    ) -> AutomationRule:
        """Put a rule into force. The only path from inert to effective."""
        rule = await self.get_rule(rule_id)
        if rule.status is RuleStatus.active:
            return rule
        if not confirmed:
            # Not a formality. Activation is the moment a rule starts changing
            # what happens to a customer's documents, so it must be an act.
            raise ValidationFailedError(
                "Die Aktivierung muss ausdrücklich bestätigt werden.",
                code="rule_activation_requires_confirmation",
                details=[{"location": "confirmed", "message": "required"}],
            )

        self._validate_shape(rule)
        await self._validate_targets(rule)
        conflicts = await self.conflicts_for(rule)
        if conflicts:
            raise ConflictError(
                "Eine gleichlautende aktive Regel schlägt eine andere Zuordnung vor: "
                + ", ".join(conflicts),
                code="rule_conflicts_with_active_rule",
            )

        rule.status = RuleStatus.active
        rule.activated_by_user_id = self.context.user_id
        rule.activated_at = datetime.now(UTC)
        rule.disabled_reason = None
        rule.paused_reason = None
        await self.session.flush()
        await self._snapshot_version(rule, note=note or "Aktiviert")

        if rule.created_from_suggestion_id is not None:
            suggestion = await self.suggestions.find_one(
                AutomationRuleSuggestion.id == rule.created_from_suggestion_id
            )
            if suggestion is not None:
                suggestion.status = SuggestionStatus.activated
                await self.session.flush()

        await self.audit.record(
            action=actions.RULE_ACTIVATED,
            tenant_id=self.context.tenant_id,
            # No `actor_type` override anywhere in this method: an activation
            # without a user must be impossible, and the audit writer turns a
            # userless entry into a system entry, which would hide exactly that.
            actor_user_id=self.context.user_id,
            resource_type="automation_rule",
            resource_id=rule.id,
            metadata={
                "name": rule.name,
                "version": rule.version,
                "origin": rule.origin.value,
            },
        )
        return rule

    async def deactivate(
        self, rule_id: uuid.UUID, *, reason: str | None = None
    ) -> AutomationRule:
        rule = await self.get_rule(rule_id)
        if rule.status is RuleStatus.disabled:
            return rule
        rule.status = RuleStatus.disabled
        rule.disabled_reason = reason
        await self.session.flush()
        await self.audit.record(
            action=actions.RULE_DISABLED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="automation_rule",
            resource_id=rule.id,
            metadata={"name": rule.name, "reason": (reason or "")[:200]},
        )
        return rule


def _plain(value: Any) -> Any:
    """Make a field value safe to put in an audit entry."""
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, list):
        return ", ".join(str(item) for item in value)
    if hasattr(value, "value"):
        return value.value
    return value
