# Implementation status

## Baseline

All 14 existing offline CLI tests passed using the project virtual environment. The CLI owns source preparation, OpenAI file and container lifecycle, DOCX validation, optional verification, and atomic output writes. Both existing prompts define translation behavior.

## Implemented

- Next.js App Router workspace and FastAPI API with PostgreSQL migrations, private filesystem storage, and scoped admin, consultancy, translator, reviewer, and student access.
- Local admin bootstrap, in-app staff and student provisioning, Argon2id, revocable hashed sessions, Origin and CSRF checks, and Redis-backed login throttling.
- Person workspaces, private uploads, scoped duplicate detection, individual upload progress, bounded structured identification and manual grouping with ordered cross-upload pages.
- Durable PostgreSQL job state, a separate dispatcher, Redis queue routing, Celery workers, cancellation, bounded rate-limit retry, and stale-job reconciliation.
- CLI engine integration, immutable source snapshots, editable DOCX versions, manual corrected DOCX versions, review notes, optional LibreOffice previews, SSE notifications and asynchronous ZIP exports.
- Compose services, Nginx TLS example, Alembic, local skill instructions, audit and token records, and a dry-run retention command.

## Verification

- 14 existing CLI tests and three web integration tests passed. The web suite passed with SQLite and with a disposable PostgreSQL 17 instance.
- PostgreSQL applied revision `6c3613bf50c6`. Alembic schema check reported no new operations.
- Next.js production build and Chromium workflow passed with mocked API responses. The browser rendered two synthetic PDFs and exercised grouping, review, notifications, and both download actions.
- A local HTTP smoke test passed through Next.js, FastAPI, PostgreSQL and a separate Celery worker using a simulated Redis TCP server. It covered sign-in, multipart upload, single-document identification, corrected version download, asynchronous ZIP export, SSE and sign-out.
- Python and production npm dependency scans reported no known vulnerabilities after the Pillow and multipart-parser upgrades.

## Remaining work and deployment checks

- Docker Compose, production Nginx, real Redis and LibreOffice were unavailable in the host verification environment. Confirm the complete service topology, restart behavior, converter output and resource isolation before production use.
- Live OpenAI identification, translation and verification require an approved source and accessible models. The opt-in live test was skipped.
- Cost estimates and budgets, periodic log retention, calibrated application-level resource budgets for complex PDFs, and remote usage reconciliation are outside the current implementation.
- Large inputs use page batches and route batch-edge cases to manual review. Source previews and the engine adapter rasterize source pages, which can reduce very fine detail compared with direct CLI PDF input.
- Automatic retry is limited to provider rate-limit responses. Interrupted jobs require an explicit retry because the remote request may already have executed.
