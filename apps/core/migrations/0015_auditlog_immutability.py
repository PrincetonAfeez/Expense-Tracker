"""Enforces audit log immutability."""

from __future__ import annotations

from django.db import migrations

# AuditLog is an append-only record of record: the application only ever INSERTs
# rows (AuditLog.objects.create) and prune_operational_data explicitly never
# deletes it. This trigger enforces that at the database layer by blocking DELETE
# so audit history can't be erased/tampered with. UPDATE is intentionally left
# permitted so legitimate FK maintenance (actor/context on_delete=SET_NULL) still
# works; the app never updates audit content.

POSTGRES_FORWARD = [
    """
    CREATE OR REPLACE FUNCTION core_auditlog_no_delete() RETURNS trigger AS $$
    BEGIN
        RAISE EXCEPTION 'AuditLog is append-only (DELETE not permitted)';
    END;
    $$ LANGUAGE plpgsql;
    """,
    """
    DROP TRIGGER IF EXISTS core_auditlog_immutable ON core_auditlog;
    CREATE TRIGGER core_auditlog_immutable
        BEFORE DELETE ON core_auditlog
        FOR EACH ROW EXECUTE FUNCTION core_auditlog_no_delete();
    """,
]
POSTGRES_REVERSE = [
    "DROP TRIGGER IF EXISTS core_auditlog_immutable ON core_auditlog;",
    "DROP FUNCTION IF EXISTS core_auditlog_no_delete();",
]

SQLITE_FORWARD = [
    """
    CREATE TRIGGER core_auditlog_no_delete
        BEFORE DELETE ON core_auditlog
    BEGIN
        SELECT RAISE(ABORT, 'AuditLog is append-only: DELETE is not permitted');
    END;
    """,
]
SQLITE_REVERSE = [
    "DROP TRIGGER IF EXISTS core_auditlog_no_delete;",
]


def _run(statements):
    def inner(apps, schema_editor):
        for sql in statements:
            schema_editor.execute(sql)

    return inner


def forwards(apps, schema_editor):
    vendor = schema_editor.connection.vendor
    if vendor == "postgresql":
        _run(POSTGRES_FORWARD)(apps, schema_editor)
    elif vendor == "sqlite":
        _run(SQLITE_FORWARD)(apps, schema_editor)
    # Other vendors: no DB trigger; the append-only convention still holds.


def backwards(apps, schema_editor):
    vendor = schema_editor.connection.vendor
    if vendor == "postgresql":
        _run(POSTGRES_REVERSE)(apps, schema_editor)
    elif vendor == "sqlite":
        _run(SQLITE_REVERSE)(apps, schema_editor)


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0014_token_expiry_org_tombstone"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
