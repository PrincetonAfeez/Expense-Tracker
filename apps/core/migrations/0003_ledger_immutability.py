"""Enforces ledger immutability constraints."""

from __future__ import annotations

from django.db import migrations

POSTGRES_FORWARD = [
    """
    CREATE OR REPLACE FUNCTION core_ledgerentry_no_mutate() RETURNS trigger AS $$
    BEGIN
        RAISE EXCEPTION 'LedgerEntry is append-only (UPDATE/DELETE not permitted)';
    END;
    $$ LANGUAGE plpgsql;
    """,
    """
    DROP TRIGGER IF EXISTS core_ledgerentry_immutable ON core_ledgerentry;
    CREATE TRIGGER core_ledgerentry_immutable
        BEFORE UPDATE OR DELETE ON core_ledgerentry
        FOR EACH ROW EXECUTE FUNCTION core_ledgerentry_no_mutate();
    """,
]
POSTGRES_REVERSE = [
    "DROP TRIGGER IF EXISTS core_ledgerentry_immutable ON core_ledgerentry;",
    "DROP FUNCTION IF EXISTS core_ledgerentry_no_mutate();",
]

SQLITE_FORWARD = [
    """
    CREATE TRIGGER core_ledgerentry_no_update
        BEFORE UPDATE ON core_ledgerentry
    BEGIN
        SELECT RAISE(ABORT, 'LedgerEntry is append-only: UPDATE is not permitted');
    END;
    """,
    """
    CREATE TRIGGER core_ledgerentry_no_delete
        BEFORE DELETE ON core_ledgerentry
    BEGIN
        SELECT RAISE(ABORT, 'LedgerEntry is append-only: DELETE is not permitted');
    END;
    """,
]
SQLITE_REVERSE = [
    "DROP TRIGGER IF EXISTS core_ledgerentry_no_update;",
    "DROP TRIGGER IF EXISTS core_ledgerentry_no_delete;",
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
    # Other vendors: Python-level guard on the model still applies.


def backwards(apps, schema_editor):
    vendor = schema_editor.connection.vendor
    if vendor == "postgresql":
        _run(POSTGRES_REVERSE)(apps, schema_editor)
    elif vendor == "sqlite":
        _run(SQLITE_REVERSE)(apps, schema_editor)


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0002_apitoken_idempotencyrecord_and_more"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
