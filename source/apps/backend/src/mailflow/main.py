"""Application factory."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from mailflow.api.middleware import CorrelationMiddleware, SecurityHeadersMiddleware
from mailflow.api.router import build_api_router
from mailflow.bootstrap import load_env
from mailflow.core.config import Settings, get_settings
from mailflow.core.correlation import CORRELATION_HEADER
from mailflow.core.errors import register_exception_handlers
from mailflow.core.logging import configure_logging, get_logger
from mailflow.db.session import dispose_engine, init_engine
from mailflow.modules.automation.worker import AutomationWorker

logger = get_logger(__name__)

DESCRIPTION = """
Multi-tenant backend for Microsoft 365 mail processing.

**Current phase:** secure foundation. Authentication, tenant isolation, roles,
audit trail and the Microsoft 365 *placeholder* surface are implemented.
Mail retrieval, classification, archiving and automatic replies are not.
""".strip()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    init_engine(settings)

    # The background worker lives in this process, off unless configured on.
    # See `modules/automation/worker.py` for why that is the chosen shape; the
    # short version is that jobs are database rows, so several processes and a
    # restart are already handled and no broker is needed.
    worker: AutomationWorker | None = None
    if settings.automation_worker_enabled:
        worker = AutomationWorker(settings)
        await worker.start()
    app.state.automation_worker = worker

    logger.info(
        "application started",
        extra={
            "environment": settings.env,
            "api_prefix": settings.api_prefix,
            "microsoft_mode": settings.microsoft_mode,
            "automation_worker": settings.automation_worker_enabled,
        },
    )
    try:
        yield
    finally:
        if worker is not None:
            # Let the in-flight job finish rather than cancelling mid-write.
            await worker.stop()
        await dispose_engine()
        logger.info("application stopped")


def create_app(settings: Settings | None = None) -> FastAPI:
    if settings is None:
        load_env()
        settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)

    app = FastAPI(
        title=settings.app_name,
        description=DESCRIPTION,
        version="0.2.0",
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url=None,
        openapi_url="/openapi.json",
        swagger_ui_parameters={"persistAuthorization": False},
    )
    app.state.settings = settings

    # Order matters: security headers wrap everything, correlation runs inside so
    # the id is available to handlers and to the error envelope.
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(CorrelationMiddleware)
    app.add_middleware(
        CORSMiddleware,
        # Explicit origin list - never "*", because the refresh cookie is sent
        # with credentials.
        allow_origins=list(settings.cors_allow_origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", CORRELATION_HEADER],
        expose_headers=[CORRELATION_HEADER],
        max_age=600,
    )

    register_exception_handlers(app)
    app.include_router(build_api_router(), prefix=settings.api_prefix)
    return app


app = create_app()
