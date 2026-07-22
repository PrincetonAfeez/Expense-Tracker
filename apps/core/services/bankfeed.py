"""Bank feed import and matching services."""

from __future__ import annotations

from datetime import timedelta

from django.db import transaction
from django.utils.module_loading import import_string

from apps.core.models import BankConnection, BankTransaction, Context, Expense
from apps.core.selectors import POSTED_STATUSES
from apps.core.services.integration_http import IntegrationTimeout, run_with_timeout


class BankFeedProvider:
    """Interface for bank/card transaction feeds (Plaid/Teller/Finicity). The
    simulator derives transactions from the context's posted expenses so the
    auto-match demo has something to reconcile."""

    name = "base"

    def fetch_transactions(self, connection) -> list[dict]:  # pragma: no cover - abstract
        raise NotImplementedError


class SimulatedBankFeed(BankFeedProvider):
    name = "simulated"

    def fetch_transactions(self, connection) -> list[dict]:
        txns = []
        expenses = Expense.objects.filter(context=connection.context, status__in=POSTED_STATUSES).order_by("id")
        for e in expenses:
            txns.append(
                {
                    "external_id": f"simtxn-{e.id}",
                    "date": e.date,
                    "amount": e.original_amount,
                    "currency": e.original_currency,
                    "description": e.description,
                    "merchant_name": e.merchant.normalized_name if e.merchant else e.description,
                }
            )
        return txns


def get_provider() -> BankFeedProvider:
    from django.conf import settings

    dotted = getattr(settings, "BANK_FEED_PROVIDER", "apps.core.services.bankfeed.SimulatedBankFeed")
    return import_string(dotted)()


@transaction.atomic
def sync_transactions(connection: BankConnection) -> int:
    """Pull transactions from the provider into BankTransaction rows (idempotent
    on external_id). Returns the number of new rows."""
    created = 0
    provider = get_provider()
    if provider.name == "simulated":
        transactions = provider.fetch_transactions(connection)
    else:
        try:
            transactions = run_with_timeout(provider.fetch_transactions, connection)
        except IntegrationTimeout:
            return 0
    for t in transactions:
        _, was_created = BankTransaction.objects.get_or_create(
            connection=connection,
            external_id=t["external_id"],
            defaults={
                "date": t["date"],
                "amount": t["amount"],
                "currency": t.get("currency", "USD"),
                "description": t.get("description", "")[:240],
                "merchant_name": t.get("merchant_name", "")[:180],
            },
        )
        created += int(was_created)
    return created


@transaction.atomic
def auto_match(connection: BankConnection, day_window: int = 3) -> int:
    """Match unmatched bank transactions to expenses by amount + currency and a
    small date window. Returns the number matched."""
    context: Context = connection.context
    matched = 0
    for txn in connection.transactions.filter(status=BankTransaction.Status.UNMATCHED):
        candidate = (
            Expense.objects.filter(
                context=context,
                original_amount=txn.amount,
                original_currency=txn.currency,
                date__gte=txn.date - timedelta(days=day_window),
                date__lte=txn.date + timedelta(days=day_window),
            )
            .exclude(bank_transactions__isnull=False)
            .order_by("id")
            .first()
        )
        if candidate:
            txn.matched_expense = candidate
            txn.status = BankTransaction.Status.MATCHED
            txn.save(update_fields=["matched_expense", "status", "updated_at"])
            matched += 1
    return matched
