# Runbook — Disaster Recovery

Scope: recovery from loss of the primary database or application region.

## Targets

| Metric | Target | Basis |
|--------|--------|-------|
| **RPO** (max data loss) | ≤ 1 hour | Nightly `dump_db` + hourly WAL/PITR on the managed Postgres. Without PITR, RPO degrades to the last nightly dump (≤ 24h). |
| **RTO** (max downtime)  | ≤ 4 hours | Time to provision a database, restore the latest off-host dump, redeploy the app image, and cut traffic over. |

## Failure scenarios & response

### 1. Primary database corruption / loss
1. Declare an incident (docs/runbooks/incident-response.md).
2. Provision a fresh PostgreSQL instance.
3. Restore the latest off-host dump: `python manage.py restore_db <dump> --clean --yes`
   (full procedure in backup-restore.md). If PITR is available, replay WAL to the
   last consistent point before corruption.
4. Verify: `migrate --check`, `check`, ledger-immutability tests.
5. Point `DATABASE_URL` at the restored instance; redeploy `web` + `worker`.
6. Confirm `/readyz/` returns 200 and reconcile ledger balances for a sample of
   contexts.

### 2. Region / host loss
1. Redeploy the container image (versioned; see Rollback in README) to a healthy
   region.
2. Restore the latest off-host dump as above.
3. Update DNS / load balancer to the new region.

### 3. Bad deploy (code, not data)
Roll back to the previous image tag and, if a migration was applied, reverse it
(migrations are reversible; the ledger/audit triggers ship with `backwards`).

## Data integrity guarantees that aid recovery
- Ledger is append-only (DB trigger) — a restore cannot silently lose posted
  entries without detection.
- Balances are folds over the ledger, not mutable counters, so they are
  reconstructable from a restored ledger.

## Post-recovery
Run a restore-test entry (backup-restore.md log) and a blameless post-incident
review (incident-response.md).
