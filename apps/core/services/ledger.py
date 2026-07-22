"""Double-entry ledger posting services."""

from __future__ import annotations

from decimal import Decimal

from django.db import transaction
from django.db.models import Sum

from apps.core.models import Context, Expense, LedgerEntry, Settlement
from apps.core.services.money import quantize_db_amount

FX_DIFFERENCE_ACCOUNT = "system:fx-difference"


def account_for_user(user_id: int) -> str:
    return f"user:{user_id}"


def balances_for_context(context: Context) -> dict[str, Decimal]:
    """Fold the ledger to per-account balances with a single SQL aggregate
    (not an O(n) Python loop). Results are quantized so the balance is exact on
    every backend (SQLite's SUM over decimals returns float)."""
    rows = context.ledger_entries.values("account_ref").annotate(total=Sum("amount"))
    return {row["account_ref"]: quantize_db_amount(row["total"], context.base_currency) for row in rows}


@transaction.atomic
def post_expense_ledger(expense: Expense, actor) -> list[LedgerEntry]:
    if LedgerEntry.objects.filter(context=expense.context, source_type="Expense", source_id=str(expense.id)).exists():
        return []
    entries = []
    entries.append(
        LedgerEntry.objects.create(
            context=expense.context,
            account_ref=account_for_user(expense.payer_id),
            amount=expense.converted_amount,
            entry_type=LedgerEntry.EntryType.PAYMENT,
            source_type="Expense",
            source_id=str(expense.id),
            created_by=actor,
        )
    )
    for split in expense.splits.select_related("participant"):
        entries.append(
            LedgerEntry.objects.create(
                context=expense.context,
                account_ref=account_for_user(split.participant_id),
                amount=-split.allocated_amount,
                entry_type=LedgerEntry.EntryType.EXPENSE_SHARE,
                source_type="Expense",
                source_id=str(expense.id),
                created_by=actor,
            )
        )
    return entries


@transaction.atomic
def reverse_source(context: Context, source_type: str, source_id: str, actor) -> list[LedgerEntry]:
    originals = list(
        LedgerEntry.objects.select_for_update()
        .filter(context=context, source_type=source_type, source_id=source_id)
        .exclude(entry_type=LedgerEntry.EntryType.REVERSAL)
    )
    already_reversed = set(
        LedgerEntry.objects.filter(
            context=context, source_type=source_type, source_id=source_id, entry_type=LedgerEntry.EntryType.REVERSAL
        ).values_list("related_entry_id", flat=True)
    )
    entries = []
    for entry in originals:
        if entry.id in already_reversed:
            continue
        entries.append(
            LedgerEntry.objects.create(
                context=context,
                account_ref=entry.account_ref,
                amount=-entry.amount,
                entry_type=LedgerEntry.EntryType.REVERSAL,
                source_type=source_type,
                source_id=source_id,
                related_entry=entry,
                created_by=actor,
            )
        )
    return entries


@transaction.atomic
def post_settlement_ledger(settlement: Settlement, actor) -> list[LedgerEntry]:
    """Post the balanced legs for a settlement.

    The payer's owed balance is credited by (cash value - realized FX diff) so
    it clears exactly; the payee is debited the cash value received; any
    realized FX difference is absorbed by the FX-difference account. The three
    legs always sum to zero.
    """
    if LedgerEntry.objects.filter(
        context=settlement.context, source_type="Settlement", source_id=str(settlement.id)
    ).exists():
        return []
    fx_diff = settlement.realized_fx_difference or Decimal("0.00")
    entries = [
        LedgerEntry.objects.create(
            context=settlement.context,
            account_ref=account_for_user(settlement.payer_id),
            amount=settlement.converted_amount - fx_diff,
            entry_type=LedgerEntry.EntryType.SETTLEMENT,
            source_type="Settlement",
            source_id=str(settlement.id),
            created_by=actor,
        ),
        LedgerEntry.objects.create(
            context=settlement.context,
            account_ref=account_for_user(settlement.payee_id),
            amount=-settlement.converted_amount,
            entry_type=LedgerEntry.EntryType.SETTLEMENT,
            source_type="Settlement",
            source_id=str(settlement.id),
            created_by=actor,
        ),
    ]
    if fx_diff:
        entries.append(
            LedgerEntry.objects.create(
                context=settlement.context,
                account_ref=FX_DIFFERENCE_ACCOUNT,
                amount=fx_diff,
                entry_type=LedgerEntry.EntryType.FX_DIFFERENCE,
                source_type="Settlement",
                source_id=str(settlement.id),
                created_by=actor,
            )
        )
    return entries
