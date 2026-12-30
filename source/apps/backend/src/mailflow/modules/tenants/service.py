"""Tenant and tenant-settings service."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from mailflow.core.errors import NotFoundError, ValidationFailedError
from mailflow.core.pagination import PageParams
from mailflow.db.repository import TenantScopedRepository
from mailflow.db.tenant_context import TenantContext
from mailflow.modules.audit.actions import TENANT_SETTING_CHANGED, TENANT_UPDATED
from mailflow.modules.audit.service import AuditWriter
from mailflow.modules.tenants.models import Tenant, TenantSetting
from mailflow.modules.tenants.schemas import (
    TenantSettingUpsert,
    TenantUpdate,
    validate_setting_key,
)


class TenantSettingRepository(TenantScopedRepository[TenantSetting]):
    model = TenantSetting


class TenantService:
    def __init__(self, session: AsyncSession, context: TenantContext) -> None:
        self.session = session
        self.context = context
        self.settings_repo = TenantSettingRepository(session, context)
        self.audit = AuditWriter(session)

    async def get_current_tenant(self) -> Tenant:
        tenant = await self.session.get(Tenant, self.context.tenant_id)
        if tenant is None:  # pragma: no cover - context guarantees existence
            raise NotFoundError()
        return tenant

    async def update_current_tenant(self, payload: TenantUpdate) -> Tenant:
        tenant = await self.get_current_tenant()
        changes = payload.model_dump(exclude_unset=True)
        for field, value in changes.items():
            setattr(tenant, field, value)
        await self.session.flush()
        await self.audit.record(
            action=TENANT_UPDATED,
            tenant_id=tenant.id,
            actor_user_id=self.context.user_id,
            resource_type="tenant",
            resource_id=tenant.id,
            metadata={"changed_fields": sorted(changes)},
        )
        return tenant

    # ---- settings ----------------------------------------------------------
    async def list_settings(self, params: PageParams) -> tuple[list[TenantSetting], int]:
        return await self.settings_repo.list_page(params, order_by=TenantSetting.key)

    async def get_setting(self, key: str) -> TenantSetting:
        normalized = self._normalise_key(key)
        setting = await self.settings_repo.find_one(TenantSetting.key == normalized)
        if setting is None:
            raise NotFoundError()
        return setting

    async def upsert_setting(self, key: str, payload: TenantSettingUpsert) -> TenantSetting:
        normalized = self._normalise_key(key)
        setting = await self.settings_repo.find_one(TenantSetting.key == normalized)
        created = setting is None
        if setting is None:
            setting = TenantSetting(key=normalized, value=payload.value)
            self.settings_repo.add(setting)
        setting.value = payload.value
        if payload.description is not None:
            setting.description = payload.description
        await self.session.flush()
        await self.audit.record(
            action=TENANT_SETTING_CHANGED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="tenant_setting",
            resource_id=setting.id,
            # The key is recorded, the value is not: settings may carry business
            # configuration that does not belong in a long-lived audit table.
            metadata={"key": normalized, "created": created},
        )
        return setting

    async def delete_setting(self, key: str) -> None:
        setting = await self.get_setting(key)
        await self.session.delete(setting)
        await self.session.flush()
        await self.audit.record(
            action=TENANT_SETTING_CHANGED,
            tenant_id=self.context.tenant_id,
            actor_user_id=self.context.user_id,
            resource_type="tenant_setting",
            resource_id=setting.id,
            metadata={"key": setting.key, "deleted": True},
        )

    @staticmethod
    def _normalise_key(key: str) -> str:
        try:
            return validate_setting_key(key)
        except ValueError as exc:
            raise ValidationFailedError(
                details=[{"location": "path.key", "message": str(exc)}]
            ) from exc
