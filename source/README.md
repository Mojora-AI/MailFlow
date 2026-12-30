# MailFlow — mock-only source edition

**An offline, local, human-reviewed document-workflow reference, by Mojora AI.**

This source edition is adapted from MailFlow's standalone October 2026 implementation. It keeps the actual Python/FastAPI and React/TypeScript application, tenant-aware data model, document processing/review, assignment and archive logic, with an in-memory simulation of the mailbox adapter. It processes only explicitly fictional demo mail. It is not a production deployment, Microsoft 365 connection, official Microsoft product or independently certified security/privacy implementation.

## What the edition keeps

- A local web workspace, local identity and permission context, tenant-specific data, audit and review queues.
- The original in-memory Graph-like adapter, seeded with fictional messages and a harmless text attachment. No real Microsoft account is contacted. The visible consent flow is a local simulation.
- Import, quarantine, deterministic supported text/XML/PDF extraction (no built-in OCR), field/assignment review, archive preview and explicit approval logic.
- Local archive and record handling, testable deterministic processing primitives, original domain contracts and database migrations.

## Deliberate restrictions

The live Microsoft transport has been removed. The configuration rejects production mode, external OCR, real provider credentials, non-demo database URLs and unattended automation. The web client points only to a local same-origin API. No original screenshots, logos, mail, customer data, runtime files, proprietary deployment instructions or Git history are included. The historic Assistant-integration branch is not included. Do not expose this reference implementation to an external network, feed it real correspondence or deploy it for customers. This restricted edition is not a claim that the original MailFlow or its third-party providers are licensed for unrestricted reuse.

## Local setup (isolated demo only)

Prerequisites: Python 3.12, Node.js 20+ (24 preferred), npm, Docker with Compose. Dependency installation/image retrieval may need Internet access; **the running mock application does not need a real mail service**. Commands below are provided for review; a full clean database/UI run is not yet certified for this restricted edition. Use a fresh disposable project directory, never your existing MailFlow or Assistant installation.

1. Run `python3.12 scripts/create_demo_env.py` from this repository. It creates a new local `.env`, mode 0600, with randomly generated credentials. It does not print them or overwrite existing configuration. Keep this file private and out of Git.
2. Start the dedicated local PostgreSQL database: `docker compose up -d demo-db`. It binds only to `127.0.0.1:15440`, with a separate project and volume. Never repurpose an existing database; if the port is occupied, stop and investigate without stopping unrelated services.
3. In `apps/backend`, create an isolated Python environment (`python3.12 -m venv .venv`), activate it, and install `python -m pip install -e '.[dev]'`.
4. From `apps/backend`, run `alembic upgrade head`, then `python -m mailflow.seeds.dev_seed`. This prepares fictional demo users and records in the dedicated demo database. The seed command prints the fictional account names but not their passwords. The password is the newly generated `MAILFLOW_SEED_PASSWORD` in the local `.env`.
5. Keep the current directory `apps/backend` and start the backend with `python -m uvicorn mailflow.main:app --host 127.0.0.1 --port 18130`.
6. In a separate shell, enter `apps/frontend`; install with `npm ci`; start `npm run dev`. Open `http://127.0.0.1:15280` and sign in with a fictional tenant administrator. Choose *Fiktives Demo-Postfach verbinden* in Integrations, enable the demo mailbox and start import. The only messages are synthetic.
7. On completion stop the backend and frontend and run `docker compose stop demo-db` from this repository. Do not use global Docker cleanup, volume deletion or existing production services.

## Tests and verification

A small selection of original deterministic unit checks is retained. In `apps/backend` run `python -m pytest -q tests/unit` with the local isolated environment; these tests use generated in-process credentials and do not require a database or Graph connection. The source-edition guard tests ensure external configuration is rejected. See `VERIFICATION.md` for the precise tests performed during preparation and remaining blockers. The original full database, browser and integration suites must be reviewed and then rerun in a separate disposable environment before any general release; the source edition is currently an engineering candidate.

## License

The Mojora-owned source and original documentation in this cleaned edition are licensed under MIT, permitting commercial use subject to the license notice. Third-party dependencies and their marks retain their own licenses and terms; they are not relicensed by Mojora AI. See `LICENSE` and `THIRD_PARTY_NOTICES.md`. The original private repository, history, data, binaries and provider products are not distributed here.
