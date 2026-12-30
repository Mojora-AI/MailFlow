"""Development seed data.

Creates two fully separate tenants so that tenant isolation can be exercised by
hand and by the automated suite.  The script is idempotent - running it twice
does not duplicate anything.

Safety rails:

* it refuses to run when ``MAILFLOW_ENV=production``;
* the password comes from ``MAILFLOW_SEED_PASSWORD``; there is no password
  literal in this file;
* it connects with the **owner** role, which is the only role allowed to write
  across tenants (PostgreSQL exempts a table owner from row level security).
"""

from __future__ import annotations

import asyncio
import os
import sys
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from mailflow.bootstrap import load_env
from mailflow.core.config import get_settings
from mailflow.core.permissions import Role
from mailflow.core.security import hash_password
from mailflow.modules.auth.models import MembershipStatus, TenantMembership, User, UserStatus
from mailflow.modules.customers.models import Customer
from mailflow.modules.projects.models import Project
from mailflow.modules.tenants.models import Tenant, TenantSetting, TenantStatus

DEFAULT_PASSWORD_ENV = "MAILFLOW_SEED_PASSWORD"


@dataclass(frozen=True)
class SeedUser:
    email: str
    display_name: str
    role: Role
    is_platform_admin: bool = False


@dataclass(frozen=True)
class SeedCustomer:
    name: str
    customer_number: str
    domains: tuple[str, ...]


@dataclass(frozen=True)
class SeedProject:
    name: str
    number: str
    customer_number: str
    description: str


@dataclass(frozen=True)
class SeedTenant:
    slug: str
    name: str
    users: tuple[SeedUser, ...]
    customers: tuple[SeedCustomer, ...]
    projects: tuple[SeedProject, ...]


TENANT_ONE = SeedTenant(
    slug="demo-company-a",
    name="Fiktives Demo-Unternehmen A",
    users=(
        SeedUser("admin@demo-a.invalid", "Demo A Admin", Role.tenant_admin),
        SeedUser("reviewer@demo-a.invalid", "Demo A Reviewer", Role.reviewer),
        SeedUser("member@demo-a.invalid", "Demo A Member", Role.member),
        SeedUser("auditor@demo-a.invalid", "Demo A Auditor", Role.auditor),
    ),
    customers=(
        SeedCustomer("Fiktiver Kunde Alpha", "K-1001", ("stadtwerke-musterstadt.test",)),
        SeedCustomer("Fiktiver Kunde Beta", "K-1002", ("nordbau.test", "nordbau-gmbh.test")),
    ),
    projects=(
        SeedProject(
            "Trinkwasserleitung Nord",
            "P-2026-001",
            "K-1001",
            "Erneuerung der Trinkwasserleitung im Stadtteil Nord.",
        ),
        SeedProject(
            "Baugrunduntersuchung Hafen",
            "P-2026-002",
            "K-1002",
            "Baugrundgutachten und Gruendungsberatung Hafenerweiterung.",
        ),
    ),
)

TENANT_TWO = SeedTenant(
    slug="demo-unternehmen",
    name="Fiktives Demo-Unternehmen B",
    users=(
        SeedUser("admin@demo-b.invalid", "Demo Admin", Role.tenant_admin),
        SeedUser("reviewer@demo-b.invalid", "Demo Reviewer", Role.reviewer),
    ),
    customers=(
        SeedCustomer("Fiktiver Kunde Gamma", "D-500", ("beispiel-handels.test",)),
        SeedCustomer("Fiktiver Kunde Delta", "D-501", ("muster-logistik.test",)),
    ),
    projects=(
        SeedProject(
            "Lagerhalle Sued",
            "D-P-100",
            "D-500",
            "Neubau einer Lagerhalle inklusive Aussenanlagen.",
        ),
        SeedProject(
            "Fuhrpark Digitalisierung",
            "D-P-101",
            "D-501",
            "Digitalisierung der Fuhrparkverwaltung.",
        ),
    ),
)

PLATFORM_ADMIN = SeedUser(
    "platform@mailflow-demo.invalid", "MailFlow Platform Admin", Role.platform_admin, True
)

SEED_TENANTS = (TENANT_ONE, TENANT_TWO)


async def _get_or_create_user(
    session: AsyncSession, spec: SeedUser, password_hash: str
) -> User:
    result = await session.execute(select(User).where(User.email == spec.email))
    user = result.scalar_one_or_none()
    if user is None:
        user = User(
            email=spec.email,
            display_name=spec.display_name,
            password_hash=password_hash,
            status=UserStatus.active,
            is_platform_admin=spec.is_platform_admin,
        )
        session.add(user)
        await session.flush()
    else:
        user.display_name = spec.display_name
        user.password_hash = password_hash
        user.status = UserStatus.active
        user.is_platform_admin = spec.is_platform_admin
    return user


async def _seed_tenant(session: AsyncSession, spec: SeedTenant, password_hash: str) -> Tenant:
    result = await session.execute(select(Tenant).where(Tenant.slug == spec.slug))
    tenant = result.scalar_one_or_none()
    if tenant is None:
        tenant = Tenant(name=spec.name, slug=spec.slug, status=TenantStatus.active)
        session.add(tenant)
        await session.flush()

    for user_spec in spec.users:
        user = await _get_or_create_user(session, user_spec, password_hash)
        membership = (
            await session.execute(
                select(TenantMembership).where(
                    TenantMembership.tenant_id == tenant.id,
                    TenantMembership.user_id == user.id,
                )
            )
        ).scalar_one_or_none()
        if membership is None:
            session.add(
                TenantMembership(
                    tenant_id=tenant.id,
                    user_id=user.id,
                    role=user_spec.role,
                    status=MembershipStatus.active,
                )
            )
        else:
            membership.role = user_spec.role
            membership.status = MembershipStatus.active

    customers: dict[str, Customer] = {}
    for customer_spec in spec.customers:
        existing = (
            await session.execute(
                select(Customer).where(
                    Customer.tenant_id == tenant.id,
                    Customer.customer_number == customer_spec.customer_number,
                )
            )
        ).scalar_one_or_none()
        if existing is None:
            existing = Customer(
                tenant_id=tenant.id,
                name=customer_spec.name,
                customer_number=customer_spec.customer_number,
                known_email_domains=list(customer_spec.domains),
            )
            session.add(existing)
            await session.flush()
        customers[customer_spec.customer_number] = existing

    for project_spec in spec.projects:
        existing_project = (
            await session.execute(
                select(Project).where(
                    Project.tenant_id == tenant.id,
                    Project.project_number == project_spec.number,
                )
            )
        ).scalar_one_or_none()
        if existing_project is None:
            session.add(
                Project(
                    tenant_id=tenant.id,
                    customer_id=customers[project_spec.customer_number].id,
                    name=project_spec.name,
                    project_number=project_spec.number,
                    description=project_spec.description,
                )
            )

    settings_seed = {
        "mail.import.window_days": {"value": 30},
        "mail.import.max_messages": {"value": 200},
        "review.require_human_approval": {"value": True},
    }
    for key, value in settings_seed.items():
        existing_setting = (
            await session.execute(
                select(TenantSetting).where(
                    TenantSetting.tenant_id == tenant.id, TenantSetting.key == key
                )
            )
        ).scalar_one_or_none()
        if existing_setting is None:
            session.add(TenantSetting(tenant_id=tenant.id, key=key, value=value))

    await session.flush()
    return tenant


async def seed(session: AsyncSession, *, password: str) -> None:
    password_hash = hash_password(password)
    for spec in SEED_TENANTS:
        await _seed_tenant(session, spec, password_hash)
    # The platform admin holds no membership: elevation is a separate concept.
    await _get_or_create_user(session, PLATFORM_ADMIN, password_hash)


async def main() -> int:
    load_env()
    settings = get_settings()
    if settings.env == "production":
        print("refusing to seed a production environment", file=sys.stderr)
        return 2

    password = os.getenv(DEFAULT_PASSWORD_ENV)
    if not password:
        print(
            f"{DEFAULT_PASSWORD_ENV} is not set. "
            "Set it in .env (see .env.example) before seeding.",
            file=sys.stderr,
        )
        return 2
    if len(password) < 12:
        print(f"{DEFAULT_PASSWORD_ENV} must be at least 12 characters", file=sys.stderr)
        return 2

    url = str(settings.database_owner_url)
    engine = create_async_engine(url, echo=False)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as session:
            await seed(session, password=password)
            await session.commit()
    finally:
        await engine.dispose()

    print("Seeded tenants:")
    for spec in SEED_TENANTS:
        print(f"  - {spec.name} ({spec.slug})")
        for user in spec.users:
            print(f"      {user.email}  role={user.role.value}")
    print(f"  - platform admin: {PLATFORM_ADMIN.email}")
    print(f"Password for all seeded accounts: value of ${DEFAULT_PASSWORD_ENV}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
