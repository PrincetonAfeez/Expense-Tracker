# Compliance Control Mapping

Maps in-repo controls to common SOC 2 / GDPR expectations. This is a
self-assessment to orient an audit, not a certification.

## GDPR

| Requirement | Implementation | Reference |
|-------------|----------------|-----------|
| Right to access / portability | User data export | `POST /api/v1/me/export/`, `services/compliance.export_user_data` |
| Right to erasure | Anonymize (scrub PII, delete receipts, keep pseudonymous ledger) | `POST /api/v1/me/delete/`, `services/compliance.anonymize_user` |
| Data minimization in logs | No PII/secrets in logs | `settings.LOGGING` policy note |
| Encryption of secrets | Field encryption (enc/MAC subkeys) | `services/crypto.py` |
| Data residency | Per-org `region` | `Organization.region` |
| Retention limits | Prune operational data; archive audit via backup | `prune_operational_data --audit-retention-days` reports eligible rows; audit log never deleted (DB trigger) |
| Records of processing / subprocessors | Maintained list | [subprocessors.md](subprocessors.md) |
| Tenant offboarding | Org tombstone deletion | `services/org.delete_organization` |

## SOC 2 (illustrative Trust Services Criteria)

| Criterion | Control | Reference |
|-----------|---------|-----------|
| CC6.1 Logical access | Server-side authz, role gates, hashed tokens | settings REST perms; `_require_admin` |
| CC6.6 Boundary protection | CSP/security headers, TLS/HSTS, throttling | `SecurityHeadersMiddleware`, settings |
| CC7.2 Monitoring | Health/readiness, structured logs, Sentry | docs/runbooks/monitoring.md |
| CC7.3/7.4 Incident response | Documented process + severities | docs/runbooks/incident-response.md |
| A1.2 Availability | SLOs, load testing, DR | docs/slo.md, docs/load-testing.md, docs/runbooks/disaster-recovery.md |
| C1.1 Confidentiality | Encryption at rest for secrets; tenant isolation | crypto.py; isolation tests |
| PI1 Processing integrity | Append-only ledger, idempotent outbox | migration 0003; outbox |

## Gaps (tracked)
- External penetration test (docs/security/security-review.md).
- Formal audit-log **deletion** is intentionally blocked (append-only trigger); retention is enforced via scheduled `dump_db` archival and `--audit-retention-days` reporting in `prune_operational_data`.
- MFA (accepted limitation).
