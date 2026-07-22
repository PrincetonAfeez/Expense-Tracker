# Runbook — Backup & Restore

Financial records (ledger, audit log, invoices) are the system of record and must
survive infrastructure loss. This runbook covers automated backups and a **tested**
restore. An untested backup is not a backup.

## What is backed up

The entire PostgreSQL database via `pg_dump --format=custom` (schema + data,
including the append-only ledger triggers). Uploaded receipts live in object
storage (`DEFAULT_FILE_STORAGE`) — enable that bucket's own versioning/replication
separately.

## Taking a backup

```bash
python manage.py dump_db --out-dir backups --label nightly
# → backups/expense_tracker-20260707T0300Z-nightly.dump
```

Schedule it on the worker/cron (RPO target: 24h nightly + 1h WAL/PITR if the
managed database supports it — see docs/runbooks/disaster-recovery.md). **Ship the
dump off-host** (S3/GCS with versioning) immediately; a backup on the same host as
the database does not survive host loss.

Retention: keep 7 daily, 4 weekly, 12 monthly. Encrypt at rest in the bucket.

## Restoring (tested procedure)

Restore is **destructive** to the target. Practice against a scratch database at
least quarterly and record the date/result below.

```bash
# 1. Provision an empty database and point DATABASE_URL at it.
createdb expense_restore_test
export DATABASE_URL=postgres://expense:expense@localhost:5432/expense_restore_test

# 2. Restore the dump (drops existing objects first).
python manage.py restore_db backups/expense_tracker-YYYYMMDDT....dump --clean --yes

# 3. Verify integrity.
python manage.py migrate --check          # schema matches code
python manage.py check                    # app boots
python -m pytest tests/test_concurrency.py -q   # ledger triggers intact
```

Success criteria: `migrate --check` reports no missing migrations, ledger
immutability tests pass, and row counts for `core_ledgerentry` / `core_auditlog`
match the source within the RPO window.

## Restore-test log

| Date       | Dump tested                              | Result | Verification | Operator |
|------------|------------------------------------------|--------|--------------|----------|
| 2026-07-07 | expense_tracker-20260707T175429Z-drill   | PASS   | `dump_db` → `restore_db --clean` into scratch DB `expense_restore_test`; `migrate --check` clean; row counts identical (ledger=5, audit=3, expense=2, users=4); both append-only triggers (`core_ledgerentry_immutable`, `core_auditlog_immutable`) present and a `DELETE` on the restored ledger was rejected with "LedgerEntry is append-only". | full round-trip executed |
