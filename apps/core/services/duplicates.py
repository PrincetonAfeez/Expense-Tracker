"""Duplicate expense detection services."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from apps.core.models import BusinessUnit, DuplicateExpenseCandidate, Expense


def _window_days(expense: Expense) -> int:
    bu = BusinessUnit.objects.filter(context=expense.context).select_related("policy_set").first()
    if bu and bu.policy_set:
        return bu.policy_set.duplicate_window_days
    return 7


def detect_duplicates(expense: Expense) -> list[DuplicateExpenseCandidate]:
    """Flag likely duplicates: same context + payer, same amount/currency, near
    date, and (when present) same merchant or receipt checksum."""
    window = _window_days(expense)
    lo = expense.date - timedelta(days=window)
    hi = expense.date + timedelta(days=window)
    candidates_qs = (
        Expense.objects.filter(
            context=expense.context,
            payer_id=expense.payer_id,
            original_amount=expense.original_amount,
            original_currency=expense.original_currency,
            date__range=(lo, hi),
        )
        .exclude(pk=expense.pk)
        .exclude(status=Expense.Status.VOIDED)
    )
    created: list[DuplicateExpenseCandidate] = []
    for other in candidates_qs:
        reasons = ["same_payer", "same_amount", "same_currency", "near_date"]
        confidence = Decimal("0.60")
        if expense.merchant_id and expense.merchant_id == other.merchant_id:
            reasons.append("same_merchant")
            confidence += Decimal("0.20")
        if expense.receipt_id and expense.receipt_id == other.receipt_id:
            reasons.append("same_receipt")
            confidence += Decimal("0.20")
        if (expense.description or "").strip().lower() == (other.description or "").strip().lower():
            reasons.append("same_description")
            confidence += Decimal("0.10")
        confidence = min(confidence, Decimal("1.0000"))
        candidate, was_created = DuplicateExpenseCandidate.objects.get_or_create(
            expense=expense,
            possible_duplicate=other,
            defaults={"confidence": confidence, "reason_codes": reasons},
        )
        if was_created:
            created.append(candidate)
        # Record the reverse direction too, so the older expense's review queue
        # also surfaces the pair.
        DuplicateExpenseCandidate.objects.get_or_create(
            expense=other,
            possible_duplicate=expense,
            defaults={"confidence": confidence, "reason_codes": reasons},
        )
    return created
