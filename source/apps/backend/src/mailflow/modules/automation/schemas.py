"""Automation contracts.

Only what Part 2 needs to be operated and verified. Rule management and the new
review surfaces belong to Part 3 and are deliberately absent.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from mailflow.modules.automation.models import AutomationMode, JobStatus, JobType


class AutomationSettingsResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    mode: AutomationMode
    #: Present only while the tenant is in automatic mode. Its absence is what
    #: the gate checks, so it is surfaced rather than hidden behind the mode.
    automatic_mode_confirmed_at: datetime | None
    sync_enabled: bool
    sync_interval_minutes: int
    auto_process_attachments: bool
    auto_archive_enabled: bool
    require_project: bool
    min_confidence: float
    rule_suggestions_enabled: bool
    rule_suggestion_threshold: int
    #: The floor the product enforces regardless of what is configured above.
    effective_min_confidence: float = 0.0
    minimum_sync_interval_minutes: int = 5
    updated_at: datetime


class AutomationSettingsUpdate(BaseModel):
    """A partial update. Every field is optional; absent means unchanged."""

    model_config = ConfigDict(extra="forbid")

    mode: AutomationMode | None = None
    #: Required when switching *to* automatic. A separate field on purpose - the
    #: opt-in must be an act, not a consequence of picking a value.
    confirm_automatic: bool = False
    sync_enabled: bool | None = None
    sync_interval_minutes: int | None = Field(default=None, ge=1, le=1440)
    auto_process_attachments: bool | None = None
    auto_archive_enabled: bool | None = None
    require_project: bool | None = None
    min_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    rule_suggestions_enabled: bool | None = None
    rule_suggestion_threshold: int | None = Field(default=None, ge=2, le=20)


class MailboxSyncSummary(BaseModel):
    mailbox_id: uuid.UUID
    address: str
    processing_enabled: bool
    last_sync_started_at: datetime | None
    last_successful_sync_at: datetime | None
    last_error_code: str | None
    running: bool
    #: When the scheduler will next consider this mailbox.
    next_due_at: datetime | None


class AutomationStatusResponse(BaseModel):
    mode: AutomationMode
    sync_enabled: bool
    sync_interval_minutes: int
    worker_enabled: bool
    worker_running: bool
    worker: dict[str, Any]
    mailboxes: list[MailboxSyncSummary]
    job_counts: dict[str, int]
    pending_discovery: int


class JobResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    job_type: JobType
    status: JobStatus
    target_type: str
    target_id: uuid.UUID | None
    attempts: int
    max_attempts: int
    next_attempt_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    duration_ms: int | None
    result: dict[str, Any]
    error_code: str | None
    error_message: str | None
    correlation_id: str | None
    created_at: datetime
    updated_at: datetime


class StartSyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Absent means every enabled mailbox of the tenant.
    mailbox_id: uuid.UUID | None = None


class StartBackfillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: A backfill only ever schedules analysis; it never archives retroactively.
    #: The flag exists so a caller states that understanding explicitly.
    confirmed: bool = False

    @field_validator("confirmed")
    @classmethod
    def _must_confirm(cls, value: bool) -> bool:
        if not value:
            raise ValueError("the backfill must be confirmed explicitly")
        return value


class CommandResponse(BaseModel):
    """The result of a command that enqueues work."""

    accepted: bool
    scheduled: int
    #: Ids of the jobs this call created or reactivated.
    job_ids: list[uuid.UUID] = Field(default_factory=list)
    message: str
