"""Role and permission model.

Authorization is expressed as *permissions*; roles are only a bundle of them.
The backend is the single source of truth - the frontend uses the same names to
hide controls, but that is a usability feature, never a security control.

``platform_admin`` deserves a word: platform-wide elevation lives on
``users.is_platform_admin`` and **not** on a tenant membership.  A platform admin
must still explicitly select a tenant before touching tenant data, and doing so
is written to the audit trail.  This keeps "global operator" and "member of this
company" as two separate, auditable concepts.
"""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    platform_admin = "platform_admin"
    tenant_admin = "tenant_admin"
    reviewer = "reviewer"
    member = "member"
    auditor = "auditor"


class Permission(StrEnum):
    # tenant / configuration
    tenant_read = "tenant:read"
    tenant_manage = "tenant:manage"
    settings_read = "settings:read"
    settings_manage = "settings:manage"
    membership_read = "membership:read"
    membership_manage = "membership:manage"

    # business objects
    customer_read = "customer:read"
    customer_manage = "customer:manage"
    project_read = "project:read"
    project_manage = "project:manage"

    # governance
    audit_read = "audit:read"

    # microsoft 365 integration
    integration_read = "integration:read"
    integration_manage = "integration:manage"
    mailbox_read = "mailbox:read"
    mailbox_manage = "mailbox:manage"
    message_read = "message:read"
    attachment_read = "attachment:read"
    attachment_download = "attachment:download"
    sync_read = "sync:read"
    sync_trigger = "sync:trigger"

    # document processing (Phase 3)
    document_read = "document:read"
    #: Fetch the bytes from Graph and run classification/extraction.
    document_process = "document:process"
    #: Confirm, correct or reject a proposal. This is the human decision, so it
    #: is a permission of its own rather than a side effect of reading.
    document_review = "document:review"
    #: Release a reviewed document into the archive. Separate from
    #: ``document_review`` so "may check" and "may commit" can be split.
    document_archive = "document:archive"

    # automation (Phase 4)
    automation_read = "automation:read"
    #: Change the automation mode, the sync interval and the thresholds. A
    #: separate permission because switching a tenant to automatic archiving is
    #: the single most consequential setting in the product.
    automation_manage = "automation:manage"
    rule_read = "rule:read"
    rule_manage = "rule:manage"


_READ_ONLY_BASE = frozenset(
    {
        Permission.tenant_read,
        Permission.customer_read,
        Permission.project_read,
        Permission.integration_read,
        Permission.mailbox_read,
    }
)

TENANT_ADMIN_PERMISSIONS = frozenset(Permission)

REVIEWER_PERMISSIONS = _READ_ONLY_BASE | {
    Permission.settings_read,
    Permission.membership_read,
    Permission.customer_manage,
    Permission.project_manage,
    Permission.message_read,
    Permission.attachment_read,
    Permission.attachment_download,
    Permission.sync_read,
    Permission.sync_trigger,
    # The reviewer role exists precisely for this work.
    Permission.document_read,
    Permission.document_process,
    Permission.document_review,
    Permission.document_archive,
    # A reviewer sees how the automation is configured and owns the rules that
    # encode their own decisions - but may not switch the tenant into automatic
    # archiving. That stays with the administration.
    Permission.automation_read,
    Permission.rule_read,
    Permission.rule_manage,
}

MEMBER_PERMISSIONS = _READ_ONLY_BASE | {
    Permission.message_read,
    Permission.attachment_read,
    # A member may look at what was found, but may neither start processing nor
    # decide an assignment nor archive anything.
    Permission.document_read,
    Permission.automation_read,
}

# The auditor inspects governance data.  Deliberately *not* granted message or
# attachment access: audit duties do not require reading customer correspondence
# (purpose limitation, GDPR Art. 5(1)(b)).
AUDITOR_PERMISSIONS = _READ_ONLY_BASE | {
    Permission.audit_read,
    Permission.sync_read,
    Permission.settings_read,
    Permission.membership_read,
    # Governance duties include knowing what the system decides on its own.
    Permission.automation_read,
    Permission.rule_read,
}

ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.platform_admin: TENANT_ADMIN_PERMISSIONS,
    Role.tenant_admin: TENANT_ADMIN_PERMISSIONS,
    Role.reviewer: frozenset(REVIEWER_PERMISSIONS),
    Role.member: frozenset(MEMBER_PERMISSIONS),
    Role.auditor: frozenset(AUDITOR_PERMISSIONS),
}

#: Roles a tenant admin may assign inside their own tenant.  ``platform_admin``
#: is intentionally absent - it cannot be granted through the tenant API.
ASSIGNABLE_ROLES: frozenset[Role] = frozenset(
    {Role.tenant_admin, Role.reviewer, Role.member, Role.auditor}
)


def permissions_for(role: Role) -> frozenset[Permission]:
    return ROLE_PERMISSIONS[role]


def role_has(role: Role, permission: Permission) -> bool:
    return permission in ROLE_PERMISSIONS[role]
