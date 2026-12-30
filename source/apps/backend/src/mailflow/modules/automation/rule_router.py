"""Rule and suggestion endpoints.

Every write here needs ``rule:manage``; reading needs ``rule:read``. A foreign
id answers 404 rather than 403 throughout, because the repositories are tenant
scoped and a 403 would confirm the row exists.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from mailflow.api.deps import PageDep, SessionDep, SettingsDep, require
from mailflow.core.pagination import Page
from mailflow.core.permissions import Permission
from mailflow.db.tenant_context import TenantContext
from mailflow.modules.audit import actions
from mailflow.modules.audit.service import AuditWriter
from mailflow.modules.automation import rules as rule_engine
from mailflow.modules.automation.models import (
    AutomationRule,
    RuleOrigin,
    RuleStatus,
    SuggestionStatus,
)
from mailflow.modules.automation.rule_admin import RuleAdminService
from mailflow.modules.automation.rule_schemas import (
    ActivateRuleRequest,
    AdoptSuggestionRequest,
    DeactivateRuleRequest,
    RefreshSuggestionsResponse,
    RejectSuggestionRequest,
    RuleApplicationResponse,
    RulePatch,
    RuleResponse,
    RuleVersionResponse,
    RuleWrite,
    SuggestionResponse,
)
from mailflow.modules.automation.service import AutomationSettingsService
from mailflow.modules.automation.suggestions import SuggestionService

router = APIRouter(tags=["automation-rules"])


async def _render(
    rule: AutomationRule, service: RuleAdminService, *, with_conflicts: bool = True
) -> RuleResponse:
    response = RuleResponse.model_validate(rule)
    response.specificity = rule_engine.specificity(rule)
    if with_conflicts:
        response.conflicts = await service.conflicts_for(rule)
    return response


def _changes(payload: RuleWrite | RulePatch) -> dict:
    """Only the fields the caller actually sent.

    ``exclude_unset`` matters: without it a PATCH that omits a condition would
    clear it, which is how a narrow rule silently becomes a broad one.
    """
    data = payload.model_dump(exclude_unset=True)
    data.pop("change_note", None)
    if "match_document_types" in data and data["match_document_types"] is not None:
        data["match_document_types"] = [
            value.value if hasattr(value, "value") else str(value)
            for value in data["match_document_types"]
        ]
    return data


# --------------------------------------------------------------------------- #
# Rules
# --------------------------------------------------------------------------- #
@router.get("/rules", response_model=Page[RuleResponse])
async def list_rules(
    session: SessionDep,
    params: PageDep,
    context: Annotated[TenantContext, Depends(require(Permission.rule_read))],
    status: Annotated[RuleStatus | None, Query()] = None,
    origin: Annotated[RuleOrigin | None, Query()] = None,
) -> Page[RuleResponse]:
    service = RuleAdminService(session, context)
    items, total = await service.list_rules(params, status=status, origin=origin)
    # Conflicts are resolved once for the page rather than per row: it is the
    # same active-rule set for all of them.
    active = await service.active_rules()
    rendered = []
    for rule in items:
        response = RuleResponse.model_validate(rule)
        response.specificity = rule_engine.specificity(rule)
        response.conflicts = rule_engine.conflicting_rules(active, rule)
        rendered.append(response)
    return Page.build(rendered, total, params)


@router.post("/rules", response_model=RuleResponse, status_code=201)
async def create_rule(
    payload: RuleWrite,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.rule_manage))],
) -> RuleResponse:
    """Create a rule. It is a draft and affects nothing until activated."""
    service = RuleAdminService(session, context)
    rule = await service.create_draft(_changes(payload))
    return await _render(rule, service)


@router.get("/rules/{rule_id}", response_model=RuleResponse)
async def get_rule(
    rule_id: uuid.UUID,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.rule_read))],
) -> RuleResponse:
    service = RuleAdminService(session, context)
    return await _render(await service.get_rule(rule_id), service)


@router.patch("/rules/{rule_id}", response_model=RuleResponse)
async def update_rule(
    rule_id: uuid.UUID,
    payload: RulePatch,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.rule_manage))],
) -> RuleResponse:
    """Edit a rule.

    A draft changes in place. An active rule gets a new version instead, so the
    decisions that recorded the old version still mean what they said.
    """
    service = RuleAdminService(session, context)
    rule = await service.update(rule_id, _changes(payload), note=payload.change_note)
    return await _render(rule, service)


@router.post("/rules/{rule_id}/activate", response_model=RuleResponse)
async def activate_rule(
    rule_id: uuid.UUID,
    payload: ActivateRuleRequest,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.rule_manage))],
) -> RuleResponse:
    service = RuleAdminService(session, context)
    rule = await service.activate(rule_id, confirmed=payload.confirmed, note=payload.note)
    return await _render(rule, service)


@router.post("/rules/{rule_id}/deactivate", response_model=RuleResponse)
async def deactivate_rule(
    rule_id: uuid.UUID,
    payload: DeactivateRuleRequest,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.rule_manage))],
) -> RuleResponse:
    service = RuleAdminService(session, context)
    rule = await service.deactivate(rule_id, reason=payload.reason)
    return await _render(rule, service)


@router.get("/rules/{rule_id}/versions", response_model=list[RuleVersionResponse])
async def list_rule_versions(
    rule_id: uuid.UUID,
    session: SessionDep,
    context: Annotated[TenantContext, Depends(require(Permission.rule_read))],
) -> list[RuleVersionResponse]:
    service = RuleAdminService(session, context)
    return [
        RuleVersionResponse.model_validate(version)
        for version in await service.list_versions(rule_id)
    ]


@router.get("/rules/{rule_id}/applications", response_model=Page[RuleApplicationResponse])
async def list_rule_applications(
    rule_id: uuid.UUID,
    session: SessionDep,
    params: PageDep,
    context: Annotated[TenantContext, Depends(require(Permission.rule_read))],
) -> Page[RuleApplicationResponse]:
    service = RuleAdminService(session, context)
    items, total = await service.list_applications(rule_id, params)
    return Page.build(
        [RuleApplicationResponse.model_validate(row) for row in items], total, params
    )


# --------------------------------------------------------------------------- #
# Suggestions
# --------------------------------------------------------------------------- #
async def _suggestion_service(
    session: SessionDep, context: TenantContext, settings: SettingsDep
) -> SuggestionService:
    automation = AutomationSettingsService(session, context, settings)
    row = await automation.get_or_create()
    return SuggestionService(session, context, threshold=row.rule_suggestion_threshold)


@router.get("/rule-suggestions", response_model=Page[SuggestionResponse])
async def list_suggestions(
    session: SessionDep,
    settings: SettingsDep,
    params: PageDep,
    context: Annotated[TenantContext, Depends(require(Permission.rule_read))],
    status: Annotated[SuggestionStatus | None, Query()] = None,
) -> Page[SuggestionResponse]:
    service = await _suggestion_service(session, context, settings)
    items, total = await service.list_suggestions(params, status=status)
    return Page.build(
        [SuggestionResponse.model_validate(row) for row in items], total, params
    )


@router.post("/rule-suggestions/refresh", response_model=RefreshSuggestionsResponse)
async def refresh_suggestions(
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.rule_manage))],
) -> RefreshSuggestionsResponse:
    """Recompute proposals from confirmed assignments.

    Creates proposals and nothing else. Every one of them still needs a person
    to adopt it and a second, explicit act to activate the resulting draft.
    """
    service = await _suggestion_service(session, context, settings)
    created = await service.refresh()
    return RefreshSuggestionsResponse(
        created=len(created),
        message=(
            f"{len(created)} neue Regelvorschläge erzeugt."
            if created
            else "Keine neuen Regelvorschläge."
        ),
    )


@router.get("/rule-suggestions/{suggestion_id}", response_model=SuggestionResponse)
async def get_suggestion(
    suggestion_id: uuid.UUID,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.rule_read))],
) -> SuggestionResponse:
    service = await _suggestion_service(session, context, settings)
    row = await service.get(suggestion_id)
    await AuditWriter(session).record(
        action=actions.REVIEW_OPENED,
        tenant_id=context.tenant_id,
        actor_user_id=context.user_id,
        resource_type="automation_rule_suggestion",
        resource_id=row.id,
    )
    return SuggestionResponse.model_validate(row)


@router.post("/rule-suggestions/{suggestion_id}/reject", response_model=SuggestionResponse)
async def reject_suggestion(
    suggestion_id: uuid.UUID,
    payload: RejectSuggestionRequest,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.rule_manage))],
) -> SuggestionResponse:
    """Refuse a proposal. Remembered, so it is not offered again."""
    service = await _suggestion_service(session, context, settings)
    row = await service.reject(suggestion_id, reason=payload.reason)
    return SuggestionResponse.model_validate(row)


@router.post("/rule-suggestions/{suggestion_id}/adopt", response_model=SuggestionResponse)
async def adopt_suggestion(
    suggestion_id: uuid.UUID,
    payload: AdoptSuggestionRequest,
    session: SessionDep,
    settings: SettingsDep,
    context: Annotated[TenantContext, Depends(require(Permission.rule_manage))],
) -> SuggestionResponse:
    """Turn a proposal into a rule draft.

    The draft is inert. Activating it is a separate call.
    """
    service = await _suggestion_service(session, context, settings)
    row = await service.adopt(suggestion_id, name=payload.name)
    return SuggestionResponse.model_validate(row)
