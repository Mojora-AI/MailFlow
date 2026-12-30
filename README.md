# MailFlow

**A human-reviewed mail and document workflow — by Mojora AI.**

> Documentation-only project showcase · October 2026 development snapshot. The standalone and Assistant-integration implementations are historical development states, not a production-ready public service. This package contains no application source, mailbox content or credentials.

## Purpose

MailFlow is designed to help businesses organise incoming Outlook and Microsoft 365 correspondence and its attachments. Rather than allowing an assistant to send replies or archive uncertain documents on its own, the system is intended to collect, organise and propose; a person reviews consequential decisions.

## Documented implementation areas

- **Mail intake:** delegated Microsoft Graph connection for read-only access, explicit mailbox selection and controlled initial/incremental synchronisation; import status and retries.
- **Document preparation:** attachment discovery, quarantine and deterministic extraction from structured invoices, embedded PDF text and plain text. Scanned material and unsupported formats are directed to manual review; the standalone implementation does not supply OCR.
- **Review and assignment:** a document queue with source evidence, invoice-field correction, customer/project assignment, archive preview and explicit single or batch approval.
- **Archive:** local archive copies and records separate from originals; the documented storage interface anticipates other providers, but does not implement SharePoint or Azure Blob archiving.
- **Workspace controls:** tenant membership, role-based permissions, audit records, job status, notifications and search. Later development explored shared identity and service integration with Mojora Assistant.

## Architecture

![MailFlow conceptual architecture](architecture.svg)

The standalone application was built as a React/TypeScript web interface and a Python/FastAPI modular monolith, supported by PostgreSQL, SQLAlchemy and Alembic. A dedicated Microsoft adapter retrieves permitted mail; the application keeps attachment processing, review and archive decisions within its own workflow boundaries.

The later Assistant-integration branch introduces internal service operation, shared identity/permission context and background processing coordination. This showcase distinguishes that development branch from the default standalone snapshot; it does not assert that all integration features were deployed or accepted.

See [Architecture](ARCHITECTURE.md) for the conceptual components and data flow.

## Status and limits

The inspected primary repository describes a pre-release implementation. Its older README covers only the mail-import phase; later checked code contains the additional document and review workflow endpoints described above. No independent live-mailbox, production security, performance or regulatory acceptance test was conducted for this showcase. It does not claim Microsoft 365 mailbox write access, unrestricted autonomous email handling, built-in OCR, general LLM analysis, SharePoint/OneDrive storage or production compliance.

## Origin and rights

MailFlow originated as a Mojora AI application for human-in-the-loop processing of Microsoft 365 correspondence. It is not Microsoft Outlook or an official Microsoft product. Third-party technology names describe integration context only. This package contains original descriptions and diagrams, but no real correspondence, customer records, mail screenshots, tokens, private source, or third-party artwork. See [Third-party acknowledgements](NOTICE.md).
