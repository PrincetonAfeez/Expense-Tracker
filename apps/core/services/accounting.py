"""Accounting connection and sync services."""

from __future__ import annotations

import hashlib

from django.db import transaction
from django.utils import timezone
from django.utils.module_loading import import_string

from apps.core.models import AccountingConnection, AccountingSyncLog, Context, Expense
from apps.core.selectors import POSTED_STATUSES
from apps.core.services.integration_http import IntegrationTimeout, run_with_timeout


class AccountingConnector:
    """Interface for accounting integrations (QuickBooks/Xero/NetSuite). Swap via
    the ``ACCOUNTING_CONNECTOR`` setting; the simulator maps an expense to a
    deterministic external journal-entry id."""

    name = "base"

    def push_expense(self, connection, expense) -> str:  # pragma: no cover - abstract
        raise NotImplementedError


class SimulatedAccountingConnector(AccountingConnector):
    name = "simulated"

    def push_expense(self, connection, expense) -> str:
        digest = hashlib.sha1(f"{connection.id}:{expense.id}".encode()).hexdigest()[:12]
        return f"JE-{digest}"


def get_connector() -> AccountingConnector:
    from django.conf import settings

    dotted = getattr(settings, "ACCOUNTING_CONNECTOR", "apps.core.services.accounting.SimulatedAccountingConnector")
    return import_string(dotted)()


@transaction.atomic
def sync_expense(connection: AccountingConnection, expense: Expense) -> AccountingSyncLog:
    if AccountingSyncLog.objects.filter(
        connection=connection, expense=expense, status=AccountingSyncLog.Status.SYNCED
    ).exists():
        return AccountingSyncLog.objects.filter(connection=connection, expense=expense).first()
    connector = get_connector()
    try:
        if connector.name == "simulated":
            external_id = connector.push_expense(connection, expense)
        else:
            external_id = run_with_timeout(connector.push_expense, connection, expense)
        log = AccountingSyncLog.objects.create(
            connection=connection, expense=expense, external_id=external_id, status=AccountingSyncLog.Status.SYNCED
        )
    except Exception as exc:  # pragma: no cover - connector failure path
        log = AccountingSyncLog.objects.create(
            connection=connection, expense=expense, status=AccountingSyncLog.Status.FAILED, message=str(exc)[:500]
        )
    return log


def sync_context(connection: AccountingConnection, context: Context) -> int:
    """Push all posted-and-unsynced expenses for the context to the accounting
    system. Returns the number newly synced."""
    already = set(
        AccountingSyncLog.objects.filter(connection=connection, status=AccountingSyncLog.Status.SYNCED).values_list(
            "expense_id", flat=True
        )
    )
    count = 0
    for expense in Expense.objects.filter(context=context, status__in=POSTED_STATUSES).exclude(pk__in=already):
        if sync_expense(connection, expense).status == AccountingSyncLog.Status.SYNCED:
            count += 1
    connection.last_sync_at = timezone.now()
    connection.save(update_fields=["last_sync_at", "updated_at"])
    return count
