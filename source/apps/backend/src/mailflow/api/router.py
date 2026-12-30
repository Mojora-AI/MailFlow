"""Versioned API composition."""

from __future__ import annotations

from fastapi import APIRouter

from mailflow.modules.audit.router import router as audit_router
from mailflow.modules.auth.router import router as auth_router
from mailflow.modules.automation.router import router as automation_router
from mailflow.modules.automation.rule_router import router as automation_rule_router
from mailflow.modules.customers.router import router as customers_router
from mailflow.modules.dashboard.router import router as dashboard_router
from mailflow.modules.documents.router import router as documents_router
from mailflow.modules.health.router import router as health_router
from mailflow.modules.integrations.microsoft.router import router as microsoft_router
from mailflow.modules.mail.router import router as mail_router
from mailflow.modules.memberships.router import router as memberships_router
from mailflow.modules.notifications.router import router as notifications_router
from mailflow.modules.projects.router import router as projects_router
from mailflow.modules.search.router import router as search_router
from mailflow.modules.tenants.router import router as tenants_router


def build_api_router() -> APIRouter:
    api = APIRouter()
    api.include_router(health_router)
    api.include_router(auth_router)
    api.include_router(tenants_router)
    api.include_router(memberships_router)
    api.include_router(customers_router)
    api.include_router(projects_router)
    api.include_router(audit_router)
    api.include_router(dashboard_router)
    api.include_router(microsoft_router)
    api.include_router(mail_router)
    api.include_router(documents_router)
    api.include_router(automation_router)
    api.include_router(automation_rule_router)
    api.include_router(notifications_router)
    api.include_router(search_router)
    return api
