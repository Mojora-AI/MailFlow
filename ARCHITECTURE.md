# Architecture — MailFlow

**Scope:** conceptual description of checked October 2026 source snapshots. This is not a deployment diagram, independent security audit or production operating manual.

## Component boundaries

| Layer | Responsibility | Documented technology |
|---|---|---|
| Workspace | Mailbox and mail view, document review, approval, search and status | React, TypeScript, Vite, React Router |
| Application API | Authentication and permission context, tenant scope, input validation, versioned REST API | FastAPI / Pydantic |
| Import adapter | Delegated read-only Microsoft Graph access; initial/incremental import and retries | OAuth 2.0, Microsoft Graph adapter |
| Document workbench | Attachment discovery, sanitisation, quarantine, deterministic extraction, proposed assignment and review | Python, structured invoice and PDF text parsers |
| Review and archive | Explicit review/approval, local archive record and duplicate/collision handling | Application-level services |
| Persistence | Tenant, membership, mailbox and document records; audit and job state | PostgreSQL, SQLAlchemy, Alembic |
| Storage | Separate roots for quarantined originals and released copies | Documented local storage adapter |

A later development branch contains service-authenticated integration with Mojora Assistant, alongside a selectable standalone mode and coordinated job processing. This is a separate documented branch state, not evidence of an active public deployment.

## Typical workflow

1. Connect an authorised mailbox with delegated reading permissions, then select what to import.
2. Import message metadata and sanitised content. When explicitly enabled, isolate selected attachment bytes in quarantine.
3. Extract structured invoice data or supported text deterministically. Keep extraction uncertainty visible; document forms that need unsupported OCR enter review.
4. Present extracted fields and proposed customer/project assignment to an authorised reviewer. The reviewer can correct, recheck, or decline a proposal.
5. Preview an archive destination and explicitly approve an intended release. Keep the original unchanged and record the disposition and audit information.

## Trust and review boundaries

The outside mailbox provider remains separate from the internal database and document store. The source design includes tenant-aware permission checks, row-level restrictions and audit handling; this is not an independent guarantee of isolation or compliance. The application does not send mail or modify the original mailbox in its documented read-only design. Production authentication, backup/recovery, access control, storage and data handling require case-specific validation.
