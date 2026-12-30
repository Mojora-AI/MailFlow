"""Request and response shapes for rules and rule suggestions.

Note what a request cannot say. There is no ``status`` on the write models, so a
rule cannot be created active or flipped to active by a field: activation is its
own endpoint with its own confirmation. There is no ``version`` either - a
version is something the server decides happened, not something a client asserts.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from mailflow.modules.automation.models import (
    RuleAction,
    RuleOrigin,
    RuleStatus,
    SuggestionStatus,
)
from mailflow.modules.documents.models import DocumentType


class RuleConditions(BaseModel):
    match_sender_address: str | None = Field(default=None, max_length=320)
    match_sender_domain: str | None = Field(default=None, max_length=255)
    match_issuer_vat_id: str | None = Field(default=None, max_length=32)
    match_iban: str | None = Field(default=None, max_length=34)
    match_subject_contains: str | None = Field(default=None, max_length=200)
    match_issuer_name_contains: str | None = Field(default=None, max_length=200)
    match_customer_number: str | None = Field(default=None, max_length=64)
    match_project_reference: str | None = Field(default=None, max_length=120)
    match_document_types: list[DocumentType] = Field(default_factory=list)


class RuleWrite(RuleConditions):
    """Everything a person may set. Deliberately excludes status and version."""

    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=1000)
    reason: str | None = Field(default=None, max_length=1000)
    action: RuleAction = RuleAction.propose_only
    #: Lower runs first. An administrator's explicit ordering outranks the
    #: specificity MailFlow works out for itself.
    priority: int = Field(default=100, ge=0, le=1000)
    target_customer_id: uuid.UUID | None = None
    target_project_id: uuid.UUID | None = None


class RulePatch(BaseModel):
    """A partial edit. Only the fields present are touched."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=1000)
    reason: str | None = Field(default=None, max_length=1000)
    action: RuleAction | None = None
    priority: int | None = Field(default=None, ge=0, le=1000)
    target_customer_id: uuid.UUID | None = None
    target_project_id: uuid.UUID | None = None
    match_sender_address: str | None = Field(default=None, max_length=320)
    match_sender_domain: str | None = Field(default=None, max_length=255)
    match_issuer_vat_id: str | None = Field(default=None, max_length=32)
    match_iban: str | None = Field(default=None, max_length=34)
    match_subject_contains: str | None = Field(default=None, max_length=200)
    match_issuer_name_contains: str | None = Field(default=None, max_length=200)
    match_customer_number: str | None = Field(default=None, max_length=64)
    match_project_reference: str | None = Field(default=None, max_length=120)
    match_document_types: list[DocumentType] | None = None
    change_note: str | None = Field(default=None, max_length=500)


class ActivateRuleRequest(BaseModel):
    #: Must be true. Activation is the moment a rule starts changing what
    #: happens to documents, so it is never a side effect of another call.
    confirmed: bool = False
    note: str | None = Field(default=None, max_length=500)


class DeactivateRuleRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class RuleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    name: str
    description: str | None
    status: RuleStatus
    origin: RuleOrigin
    priority: int
    version: int
    action: RuleAction

    match_sender_address: str | None
    match_sender_domain: str | None
    match_issuer_vat_id: str | None
    match_iban: str | None
    match_subject_contains: str | None
    match_issuer_name_contains: str | None
    match_customer_number: str | None
    match_project_reference: str | None
    match_document_types: list[str]

    target_customer_id: uuid.UUID | None
    target_project_id: uuid.UUID | None

    reason: str | None
    created_by_user_id: uuid.UUID | None
    activated_by_user_id: uuid.UUID | None
    activated_at: datetime | None
    disabled_reason: str | None
    paused_reason: str | None
    created_from_suggestion_id: uuid.UUID | None
    applied_count: int
    corrected_count: int
    last_applied_at: datetime | None
    created_at: datetime
    updated_at: datetime

    #: How narrowly the rule is drawn, as used to break ties. Shown so the
    #: ordering is explainable rather than mysterious.
    specificity: int = 0
    #: Names of active rules this one would collide with.
    conflicts: list[str] = Field(default_factory=list)


class RuleVersionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    rule_id: uuid.UUID
    version: int
    definition: dict
    changed_by_user_id: uuid.UUID | None
    change_note: str | None
    created_at: datetime


class RuleApplicationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    rule_id: uuid.UUID
    rule_version: int
    analysis_id: uuid.UUID
    action: RuleAction
    corrected: bool
    corrected_at: datetime | None
    created_at: datetime


class SuggestionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    status: SuggestionStatus
    match_sender_address: str | None
    match_sender_domain: str | None
    match_issuer_vat_id: str | None
    target_customer_id: uuid.UUID | None
    target_project_id: uuid.UUID | None
    observation_count: int
    counter_example_count: int
    #: Ids of the analyses behind it, so a reviewer can check the evidence.
    #: Ids only - never the documents themselves.
    evidence_analysis_ids: list[str]
    scope_document_types: list[str]
    reason: str | None
    conflict_notes: list[str]
    rejected_reason: str | None
    drafted_rule_id: uuid.UUID | None
    decided_by_user_id: uuid.UUID | None
    decided_at: datetime | None
    created_at: datetime


class RejectSuggestionRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class AdoptSuggestionRequest(BaseModel):
    name: str | None = Field(default=None, max_length=200)


class RefreshSuggestionsResponse(BaseModel):
    created: int
    message: str
