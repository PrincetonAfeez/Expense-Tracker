# Unified Expense Tracker

A Django + HTMX + DRF expense platform built around one unified expense core for personal ledgers, group splitting, and business reimbursements.

**Tests:** 218+ pytest cases (PostgreSQL in CI; SQLite optional locally). **Coverage:** ~76% on `apps.core` with the expanded suite.

## What is implemented

- Unified `Expense` model with context overlays for personal, shared group, and business usage.
- Decimal-only money helpers, captured FX rates (canonical direction, full-precision triangulation, transaction-date selection), and convert-then-split allocation.
- Append-only `LedgerEntry` source of truth for balances, reversals, and settlement math — immutability enforced both in the model layer and by a **database trigger** (no update/delete path for posted entries).
- Largest-remainder split reconciliation for equal and shares splits.
- Settlement recording/reversal with realized **FX-difference** postings so balances clear exactly to zero.
- Business approval workflow (submit → approve/reject → reimburse, plus void/reversal) with row-locked transitions, role checks, and segregation of duties; policy engine evaluated (and hard-blocking) on submission.
- HTMX-ready Django templates for dashboard, expense entry, group balances, and approvals.
- DRF API under `/api/v1/`: contexts, expenses (create/submit/approve/reject/reimburse/void), balances, settlement suggestions, settlements, ledger entries, and API tokens — with a stable JSON error envelope, cursor pagination, request-level idempotency (`Idempotency-Key`), hashed/revocable API tokens, and per-request `X-Request-ID`.
- Security hardening: CSP + security headers, HTTPS redirect (prod), secure cookies/HSTS, fail-fast on missing `SECRET_KEY`.
- Audit log and transactional outbox with an idempotent `process_outbox` worker.
- Docker/PostgreSQL scaffolding (secure-by-default compose), liveness/readiness health checks, seed data, **218+ automated tests**, and CI (lint, migrations, `pip-audit`, Docker build).

## Subsystems

- **Taxonomy:** first-class `Tag`, `Project`, `CostCenter` (Expense FKs + tags M2M), with scoped CRUD API.
- **Merchant normalization:** `MerchantAlias` + `VendorNormalizationRule`; `normalize_merchant` resolves card-processor noise (e.g. `SQ *BLUE BOTTLE` → Blue Bottle) and caches aliases.
- **Receipts + OCR:** validated uploads (content-type/extension/size/filename-sanitization/no-executables), `ReceiptCapture` review pipeline with a swappable local OCR provider.
- **Duplicate detection:** `DuplicateExpenseCandidate` with reason codes, run on submission, resolvable via API.
- **Budgets + reporting:** timezone-correct budget-vs-actual, over-budget outbox events, and personal/group/business report selectors.
- **Business workflow:** approver delegation (bounded windows), `needs_info`, reimbursement batches (create + mark-paid) — all row-locked with segregation of duties.
- **Notifications:** `NotificationPreference`/`Template`/`Delivery`; user opt-out via `/api/v1/notification-preferences/`; the outbox worker dispatches idempotently and sends via the email backend.
- **Exports:** `ExportJob` for CSV, audit, PDF, and receipt-bundle ZIP exports, access-scoped, downloadable via API.
- **Org roles + isolation:** `OrganizationMembership`; deny-by-default org-scoped queries; org tombstone via `POST /api/v1/organizations/{id}/delete/` (owner/admin).
- **Support console:** audited, read-only expense timeline gated on a `support_readonly` org role.
- **Split builder:** server-authoritative HTMX preview (`/expenses/split-preview/`) that recomputes allocations and never trusts client totals.

New API surface (scoped, cursor-paginated): `/api/v1/{tags,projects,cost-centers,merchants,categories,budgets,receipts,receipt-captures,duplicates,reimbursement-batches,notifications,notification-preferences,exports,delegations,memberships}/`, `/api/v1/expenses/{id}/{needs-info,update-draft,discard,resubmit,approve-step}/`, `/api/v1/contexts/{id}/report/`, `/api/v1/receipts/{id}/signed-url/`, `/api/v1/organizations/{id}/{consolidated,delete}/`, `/api/v1/me/{export,delete,referral}/`, and `/api/v1/support/expenses/{id}/timeline/`.

## PLG / commercialization

Product-led growth layer — consumers land in free personal/group, invite friends, and orgs upgrade to paid business. External integrations use pluggable providers with a **simulated/local default** (swap via settings, exactly like OCR/storage):

- **Billing & entitlements:** `Plan`/`Subscription`/`Invoice`, a simulated `PaymentGateway` (`PAYMENT_GATEWAY` setting), a free→pro→business→enterprise ladder, and plan-gated features (`has_feature`/`require_feature`). API: `/plans/`, `/subscriptions/` (subscribe/change-plan/cancel/pay-invoice), `/invoices/`.
- **Onboarding:** self-serve `/signup/` (creates a private personal ledger), `Invitation` model + email invites + accept flow (`/api/v1/invitations/`, `/invitations/{token}/accept/`).
- **SSO:** `SSOConnection` + OIDC JWT validation (JWKS) with simulated fallback for dev; JIT provisioning at `/sso/login/`.
- **Adoption:** email→expense ingestion (`/api/v1/inbound-email/`), PWA (`/manifest.webmanifest`, `/sw.js`, `/capture/`), real-OCR-ready capture pipeline.
- **Finance integrations:** simulated **accounting sync** (QBO/Xero-shaped, `/accounting-connections/{id}/sync/`) and **bank/card feed** with auto-match (`/bank-connections/` + `sync`/`auto-match`).
- **Money movement (simulated gateway):** group **settle-up** and ACH-style **reimbursement payouts** (`/payments/settle-up/`, `/payments/payout/`) — the settlement ledger and the transfer commit or roll back together.
- **Platform:** outbound **webhooks** (`WebhookEndpoint`, HMAC-signed, delivered from the outbox with backoff/dead-letter — also how Slack/Teams integrate), and an **AI reporting assistant** (`/api/v1/assistant/ask/`, pluggable `AI_PROVIDER`, local heuristic default, responses include `disclosure` + `ai_generated` flags).

Swap any simulator for a real provider via settings — `PAYMENT_GATEWAY`, `OCR_PROVIDER`, `ACCOUNTING_CONNECTOR`, `BANK_FEED_PROVIDER`, `AI_PROVIDER`, `WEBHOOK_SENDER`, `DEFAULT_FILE_STORAGE` — no caller changes.

## Feature depth (market-readiness layer)

Built on the PLG plumbing, all external touchpoints simulated/local (swap via settings):

- **Growth loop:** activation-funnel instrumentation, referral codes + credits, **guest settle without an account** (magic-link `/settle/{token}/` → simulated gateway), a cross-tenant **vendor directory** (network-effect data asset), and upgrade hints in feature-gated 403s (`upgrade_required` + `upgrade_to`).
- **Intelligence:** auto-coding (merchant→category history), anomaly/fraud flags (outlier/round-number/weekend/over-policy), spend **forecasting**, and an **agentic AP** pass (`/contexts/{id}/ap-agent/`). Pluggable via `AI_PROVIDER`.
- **Money-workflow depth:** multi-step **approval chains** (conditional `ApprovalRule` routing), spend **pre-authorization requests**, **PO 3-way match**, simulated **virtual cards** with real-time authorization controls (per-txn/spend-limit/blocked-MCC), **period close/lock** (blocks posting to locked months), and **mileage/per-diem** rate cards.
- **Trust & compliance:** GDPR **anonymize** (scrub PII, keep the immutable ledger) + **data export**, dependency-free **field encryption** (`SecretVault`; swap for KMS), data-residency `region`, and a SOC2-style access-review report.
- **FinOps & platform:** **SaaS-spend detection** from the bank feed, multi-entity **consolidation**, a **scheduler** command (`run_scheduler`), Sentry-guarded observability, and a **marketplace** app registry that mints scoped API tokens on install.

## Production deploy checklist

- Install pinned deps: `pip install -r requirements.lock` (exact versions verified in CI). `requirements.txt` holds compatible-release ranges; Dependabot proposes weekly updates.
- Set real env vars (never ship the dev `.env`, which has `DEBUG=True` + a weak key + SQLite): `DEBUG=False`, a long random `SECRET_KEY`, real `ALLOWED_HOSTS`, a PostgreSQL `DATABASE_URL`, and **`REDIS_URL`** (required in production — the app refuses to start without it; throttling **and** the login brute-force lockout count against the shared cache).
- Behind a reverse proxy also set **`CSRF_TRUSTED_ORIGINS`**, **`TRUSTED_PROXY_IPS`**, and **`INBOUND_EMAIL_WEBHOOK_SECRET`** if you enable email ingest.
- `python manage.py check --deploy` must pass (only a low-entropy `SECRET_KEY` should ever warn).
- Run migrations on PostgreSQL: the append-only ledger **and audit-log** triggers and money-precision columns are created there. Concurrency guarantees (double-submit serialization, over-settlement prevention, ledger immutability) are proven by `tests/test_concurrency.py` against real Postgres row locking — CI runs them.
- Run a worker for the outbox with graceful drain: `python manage.py process_outbox --forever` (SIGTERM finishes the in-flight batch before exiting). Schedule `run_scheduler` and periodic `prune_operational_data`.
- **Backups/DR:** schedule `dump_db`, ship dumps off-host, and rehearse `restore_db` — see [docs/runbooks/backup-restore.md](docs/runbooks/backup-restore.md) and [docs/runbooks/disaster-recovery.md](docs/runbooks/disaster-recovery.md) (RPO ≤ 1h, RTO ≤ 4h).
- **Monitoring/alerting:** wire uptime on `/readyz/`, error tracking (`SENTRY_DSN`), and outbox dead-letter alerts. Run `python manage.py ops_alert` on a short cron/monitor — it evaluates DB reachability + dead-letters + backlog age and **exits non-zero to page** on-call. See [docs/runbooks/monitoring.md](docs/runbooks/monitoring.md); incident process and on-call: [docs/runbooks/incident-response.md](docs/runbooks/incident-response.md).
- **Security scanning:** CI's `security-scan` job runs `pip-audit --strict` (dependency CVEs) on every push; report issues per [SECURITY.md](SECURITY.md).
- **Staging:** deploy with `docker compose -f docker-compose.yml -f docker-compose.staging.yml up --build` (see `docker-compose.staging.yml`) using production-like PostgreSQL + Redis before promoting to prod.

## Rollback

- **Bad deploy (code):** redeploy the previous container image tag (`docker compose pull && docker compose up -d web worker scheduler`). If a migration shipped with the bad deploy, reverse it with `python manage.py migrate core <previous_migration>` — ledger/audit immutability triggers ship with reversible `backwards` handlers (see `0015_auditlog_immutability`).
- **Bad migration only:** take a fresh `dump_db` before reversing, then `migrate core <name>` to the prior migration and smoke-test `/readyz/` plus a sample expense submit/approve.
- **Data loss:** follow [disaster recovery](docs/runbooks/disaster-recovery.md) — restore the latest off-host dump via `restore_db`, then redeploy the known-good image tag.
- Full incident flow: [incident response](docs/runbooks/incident-response.md).

## Operations & runbooks

- [Backup & restore](docs/runbooks/backup-restore.md) · [Disaster recovery](docs/runbooks/disaster-recovery.md) · [Monitoring](docs/runbooks/monitoring.md) · [Incident response](docs/runbooks/incident-response.md)
- [SLOs](docs/slo.md) · [Load testing](docs/load-testing.md)
- Security: [Threat model](docs/security/threat-model.md) · [Security review](docs/security/security-review.md) · [Pentest scope](docs/security/pentest-scope.md)
- Compliance: [Control mapping](docs/compliance/control-mapping.md) · [Subprocessors](docs/compliance/subprocessors.md)
- ADRs: [docs/adr/](docs/adr/)

## Accepted limitations (out of scope by design)

- **MFA** is not implemented; password login + optional SSO only. Add TOTP/WebAuthn before offering it contractually.
- **Malware scanning** on uploads is a pluggable no-op by default (`RECEIPT_MALWARE_SCANNER`); uploads are still type/size/magic-byte validated. Point it at a real scanner (e.g. ClamAV) in production.
- **API deprecation policy:** only `/api/v1/` exists. Breaking changes ship under a new version prefix; a version is supported for ≥180 days after its successor GA and removals are announced in release notes.
- **Noisy-neighbor:** throttling is per-user, and plan entitlements gate features; there are no per-tenant compute quotas. Add per-org rate limits before high-fan-out tenants.
- External providers (payment, OCR, bank, accounting, SSO, AI) are simulated/local by default and swapped via settings.

## Migration notes

Migration `0004` replaces the free-text `Expense.project_code`/`cost_center`
columns with FKs to `Project`/`CostCenter`. On a database that already holds
expense rows, run a data migration first to map existing text values to
`Project`/`CostCenter` records — otherwise that column data is dropped. Fresh
installs are unaffected.

## Still deferred

Real third-party OCR and object-storage *providers* (the interfaces ship — `OCR_PROVIDER` and the Django `STORAGES`/`DEFAULT_FILE_STORAGE` swap — with a local simulator + filesystem default) and additional notification channels beyond email/in-app (e.g. SMS). Multi-step approval chains **are** implemented (conditional `ApprovalRule` routing — see "Feature depth"); only the earlier single-level delegation shipped in the base workflow.

Exports now include CSV, audit, **PDF**, and **receipt-bundle ZIP**, written through Django storage (filesystem in dev, object storage in prod via config). Notifications fan out to **email + in-app**.

## Reliability & correctness hardening

- **Currency metadata:** money helpers are ISO-4217 aware (JPY/KRW 0-decimal, BHD/KWD 3-decimal); split allocation reconciles at the correct minor unit per currency.
- **Membership validation:** split participants, payer, and settlement parties must be active members of the context (no phantom ledger accounts; no crash on unknown ids).
- **FX fallback:** conversion uses the most recent rate on or before the transaction date (weekends/holidays no longer fail).
- **Receipt access control:** authenticated, context-scoped, audited `GET /api/v1/receipts/{id}/download/`.
- **Outbox reliability:** exponential backoff, `max_attempts`, and a **dead-letter** status; hot queue/status columns are indexed.
- **Retention:** `python manage.py prune_operational_data` expires idempotency keys, processed outbox events, and sent notifications (never audit log or ledger).
- **Workflow auditing:** approve/reject/needs-info/reimburse now also write `AuditLog` entries.
- **Exact splits** are available via the API (`split_method: "exact"`, `exact_amounts`).
- **Immutable expenses:** the API exposes no raw `PATCH`/`PUT`/`DELETE` on expenses — edits go through draft-only `update-draft`/`discard` actions or `void`, preserving ledger integrity and tenancy.
- **3-decimal currencies:** money columns store thousandths, so BHD/KWD/OMR split and reconcile exactly.
- **Notification retry:** failed deliveries retry with backoff and dead-letter, mirroring the outbox.
- **Membership API:** owner/admin-gated `/api/v1/memberships/` (add/role/suspend/soft-remove); shared taxonomy writes require an admin/owner/finance role.
- **Audit correlation:** `AuditLog` records `request_id` and client IP (from `X-Request-ID`) and every workflow transition is audited.

## Run locally with Docker

```bash
docker compose up --build
```

Then open `http://localhost:8000` and log in as:

- `alice` / `password`
- `bob` / `password`
- `manager` / `password`

## Run locally without Docker

PostgreSQL is the default database, matching the product spec.

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.lock -r requirements-dev.txt
copy .env.example .env
python manage.py migrate
python manage.py seed_demo
python manage.py runserver
```

Match CI by installing **`requirements.lock`** (exact runtime pins) plus **`requirements-dev.txt`** (pytest, ruff, black, pip-audit, pytest-cov). The production Docker image installs **only** `requirements.lock`.

For the included tests only, SQLite can be used as a local convenience:

```bash
$env:USE_SQLITE_FOR_TESTS=1
pytest
```

## Testing & coverage

```bash
# Full suite (PostgreSQL — same as CI)
python -m pytest -q

# With coverage report (config in pyproject.toml)
python -m pytest tests/ --cov=apps.core --cov-report=term-missing:skip-covered -q

# Concurrency / row-lock proofs (PostgreSQL only)
$env:USE_SQLITE_FOR_TESTS=0
python -m pytest tests/test_concurrency.py -q

# Load smoke (k6 — not part of unit CI)
k6 run tests/load/k6_core.js
```

Shared factories live in `tests/helpers.py`. Lint/format: `ruff check .` and `black --check .` (rules in `pyproject.toml`).

## API

- `GET /api/v1/contexts/`
- `GET /api/v1/contexts/{id}/balances/`
- `GET /api/v1/contexts/{id}/settlement-suggestions/`
- `GET|POST /api/v1/expenses/`
- `POST /api/v1/expenses/{id}/submit/`
- `POST /api/v1/expenses/{id}/approve/`
- `POST /api/v1/expenses/{id}/reject/`
- `POST /api/v1/expenses/{id}/reimburse/`
- `POST /api/v1/expenses/{id}/void/`
- `GET|POST /api/v1/settlements/`
- `POST /api/v1/settlements/{id}/reverse/`
- `GET /api/v1/ledger/`
- `GET|POST /api/v1/api-tokens/` and `POST /api/v1/api-tokens/{id}/revoke/`
- `GET|POST /api/v1/notification-preferences/`
- `POST /api/v1/organizations/{id}/delete/` (tombstone; owner/admin + reason)
- `GET /api/v1/receipts/{id}/signed-url/`
- `GET|POST /api/v1/plans/` · `/subscriptions/` · `/invoices/`
- `GET /api/v1/schema/` (OpenAPI 3.0 path summary; staff-only when `DEBUG=False`)

Side-effecting writes accept an `Idempotency-Key` header and are replayed
safely on retry. Programmatic clients authenticate with
`Authorization: Api-Key <key>` (issued once via `/api/v1/api-tokens/`).

## Architecture notes

Money-affecting writes should enter through the service layer in `apps/core/services/`. Documents such as expenses and settlements describe the cause; ledger entries are the immutable effects. Balances and settlement suggestions are derived by folding ledger entries instead of reading mutable counters.
