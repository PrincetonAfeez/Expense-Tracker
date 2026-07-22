# Threat Model

Lightweight STRIDE-style model for the Unified Expense Tracker. This is an
internal security review artifact; it does **not** replace an independent
third-party penetration test, which is recommended before serving regulated
customers (see security-review.md).

## Assets
- Financial records: ledger entries, settlements, invoices (integrity-critical).
- Audit log (tamper-evidence).
- PII: user identity, expense descriptions, receipts.
- Credentials: passwords (hashed), API tokens (hashed), field-encrypted secrets.

## Trust boundaries
- Unauthenticated internet → web/API (Django + DRF).
- Authenticated tenant user → their contexts/orgs only (scoped managers).
- Worker → database + external providers (simulated by default).

## STRIDE

| Threat | Vector | Mitigation | Residual |
|--------|--------|------------|----------|
| **Spoofing** | Credential stuffing on `/login`,`/signup` | `LoginRateLimitMiddleware` (per-IP+user 429); PBKDF2 hashing; API tokens hashed + expiring | MFA not implemented (documented) |
| **Tampering** | Alter/delete ledger or audit rows | DB triggers: ledger append-only (no UPDATE/DELETE), audit log delete-protected | UPDATE of audit content not DB-blocked (app never updates it) |
| **Repudiation** | Deny an action | AuditLog with actor/request_id/IP on every workflow transition | — |
| **Information disclosure** | Cross-tenant read | `visible_to`/`_visible_contexts`/org scoping enforced + tested; enumerable IDs gated by authz | Per-endpoint negative coverage partial |
| **Information disclosure** | Secrets at rest | Field encryption (enc/MAC subkeys); only hashes stored for passwords/tokens | Bring-your-own-KMS recommended in prod |
| **DoS** | Request floods | DRF throttles (per-user/anon), login throttle; readiness gating | Needs shared REDIS_URL to hold globally |
| **Elevation of privilege** | Non-admin performs admin op | `_require_admin`/role gates on cards, anomalies, memberships, installs, spend decisions | — |

## Exposed surfaces
`/login`,`/signup`,`/sso/login` (throttled) · `/api/v1/*` (authed, throttled) ·
`/settle/{token}` (POST-gated, single-use) · `/api/v1/inbound-email/` (sender+context validated).

## Known accepted limitations
No MFA; SSO/integrations simulated by default; single-region; malware scanning is
a no-op hook by default (`RECEIPT_MALWARE_SCANNER`).
