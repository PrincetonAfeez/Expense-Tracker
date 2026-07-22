# Security Review

## Internal review checklist (self-assessed)

| Control | Status | Evidence |
|---------|--------|----------|
| Passwords hashed (modern KDF + salt) | ✅ | Django default PBKDF2; `AUTH_PASSWORD_VALIDATORS` |
| API tokens hashed + revocable + expiring | ✅ | `APIToken` (SHA-256, `revoked_at`, `expires_at`, TTL default) |
| Brute-force protection on interactive auth | ✅ | `LoginRateLimitMiddleware` |
| Authorization server-side on every route | ✅ | `IsAuthenticated` + `HasTokenScope` defaults; role gates |
| Tenant isolation | ✅ | scoped managers + `tests/test_subsystems.py::test_org_admin_isolation` |
| Cross-tenant write protection (spend/PO/ingest/install) | ✅ | audit fixes A1–A4 + `tests/test_audit_fixes.py` |
| Ledger immutability | ✅ | DB trigger + `tests/test_concurrency.py` |
| Audit-log delete protection | ✅ | migration `0015_auditlog_immutability` |
| Secrets not in source/history | ✅ | `.env` gitignored; placeholders only |
| Security headers + CSP | ✅ | `SecurityHeadersMiddleware`; HSTS/secure cookies in prod |
| CSRF on state-changing web requests | ✅ | Django CSRF middleware |
| Upload validation (type/size/magic-bytes/filename) | ✅ | `services/receipts.py` |
| Malware scanning | ⚠️ pluggable no-op | `RECEIPT_MALWARE_SCANNER` (wire a real scanner in prod) |
| MFA | ❌ accepted limitation | not implemented |
| Dependency advisories | ✅ | pinned + Dependabot + `pip-audit --strict` in CI `security-scan` job |
| Coordinated disclosure process | ✅ | `SECURITY.md` |
| Runtime image excludes dev tooling | ✅ | `requirements.txt` (runtime) vs `requirements-dev.txt` |

## Automated scan results

Last run: 2026-07-07, `pip-audit -r requirements.lock` (runtime deps) → **0 known
vulnerabilities**. (A prior scan of the combined dev set flagged `black` 25.12.0 /
CVE-2026-32274, remediated by bumping to 26.3.1 in `requirements-dev.txt` and by
excluding dev tooling from the runtime image.) `pip-audit --strict` now gates CI.

## External penetration test

Internal automated posture tests live in `tests/test_security_posture.py` and
`tests/test_audit_remediation.py` (tenant isolation, auth gates, signed media,
integration timeouts). **Schedule a third-party penetration test before onboarding
regulated/enterprise customers.** Scope checklist: [pentest-scope.md](pentest-scope.md).

## Reporting

Security contact and coordinated-disclosure process: publish a `SECURITY.md` /
security.txt with an intake address before public launch.
