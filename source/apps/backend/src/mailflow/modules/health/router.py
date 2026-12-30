"""Liveness and readiness.

``/health`` answers without touching any dependency - it says "the process is
running".  ``/readiness`` verifies the database round trip and reports whether
optional subsystems are configured, so a deployment probe can distinguish "still
starting" from "broken".  Neither endpoint requires authentication and neither
discloses version details of dependencies.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Response, status
from pydantic import BaseModel
from sqlalchemy import text

from mailflow.api.deps import SessionDep, SettingsDep
from mailflow.core.logging import get_logger

router = APIRouter(tags=["health"])
logger = get_logger(__name__)


class HealthResponse(BaseModel):
    status: Literal["ok"]
    app: str
    environment: str


class ComponentStatus(BaseModel):
    name: str
    status: Literal["ok", "degraded", "unavailable", "not_configured"]
    detail: str | None = None


class ReadinessResponse(BaseModel):
    status: Literal["ready", "not_ready"]
    components: list[ComponentStatus]


@router.get("/health", response_model=HealthResponse)
async def health(settings: SettingsDep) -> HealthResponse:
    return HealthResponse(status="ok", app=settings.app_name, environment=settings.env)


@router.get("/readiness", response_model=ReadinessResponse)
async def readiness(
    session: SessionDep, settings: SettingsDep, response: Response
) -> ReadinessResponse:
    components: list[ComponentStatus] = []

    try:
        await session.execute(text("SELECT 1"))
        components.append(ComponentStatus(name="database", status="ok"))
        ready = True
    except Exception as exc:  # the detail must not leak the DSN
        logger.error("readiness: database unavailable", exc_info=exc)
        components.append(
            ComponentStatus(
                name="database", status="unavailable", detail="database connection failed"
            )
        )
        ready = False

    components.append(
        ComponentStatus(
            name="microsoft_graph",
            status="ok" if settings.microsoft_configured else "not_configured",
            detail=f"mode={settings.microsoft_mode}",
        )
    )

    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadinessResponse(status="ready" if ready else "not_ready", components=components)
