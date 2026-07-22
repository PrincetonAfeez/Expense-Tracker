"""Report generation and aggregation helpers."""

from __future__ import annotations

from datetime import date

from django.db.models import Count, Sum

from apps.core.models import Expense, LedgerEntry, PolicyEvaluation
from apps.core.selectors import POSTED_STATUSES
from apps.core.services.budgets import _month_bounds, budget_status
from apps.core.services.money import quantize_db_amount


def _q(rows, currency):
    """Quantize the 'total' of each aggregate row to the given currency so
    analytics are exact on SQLite (float SUM) and PostgreSQL alike."""
    for r in rows:
        if "total" in r:
            r["total"] = quantize_db_amount(r["total"], currency)
    return rows


def personal_monthly_report(context, month: date | None = None) -> dict:
    from apps.core.services.budgets import current_month, context_timezone

    base = context.base_currency
    month = month or current_month(context_timezone(context))
    first, nxt = _month_bounds(month)
    expense_qs = Expense.objects.filter(
        context=context, status__in=POSTED_STATUSES, date__gte=first, date__lt=nxt
    )
    by_category = _q(
        list(
            expense_qs.values("category__name")
            .annotate(total=Sum("converted_amount"), count=Count("id"))
            .order_by("-total")
        ),
        base,
    )
    by_merchant = _q(
        list(
            expense_qs.values("merchant__normalized_name")
            .annotate(total=Sum("converted_amount"))
            .order_by("-total")[:20]
        ),
        base,
    )
    return {"budgets": budget_status(context, month), "by_category": by_category, "by_merchant": by_merchant}


def group_report(context) -> dict:
    base = context.base_currency
    from apps.core.models import Split

    by_member = _q(
        list(
            Split.objects.filter(expense__context=context, expense__status__in=POSTED_STATUSES)
            .values("participant_id")
            .annotate(total=Sum("allocated_amount"))
            .order_by("-total")
        ),
        base,
    )
    fx_exposure = [
        {"original_currency": r["original_currency"], "total": quantize_db_amount(r["total"], r["original_currency"])}
        for r in Expense.objects.filter(context=context, status__in=POSTED_STATUSES)
        .values("original_currency")
        .annotate(total=Sum("original_amount"))
        .order_by("original_currency")
    ]
    return {"spend_by_member": by_member, "original_currency_totals": fx_exposure}


def business_summary(context) -> dict:
    base = context.base_currency
    pending = Expense.objects.filter(context=context, status=Expense.Status.SUBMITTED).count()
    approved_unreimbursed = Expense.objects.filter(context=context, status=Expense.Status.APPROVED).count()
    spend_by_employee = _q(
        list(
            Expense.objects.filter(context=context, status__in=POSTED_STATUSES)
            .values("payer_id")
            .annotate(total=Sum("converted_amount"))
            .order_by("-total")
        ),
        base,
    )
    policy_violations = list(
        PolicyEvaluation.objects.filter(expense__context=context)
        .exclude(severity=PolicyEvaluation.Severity.PASS)
        .values("code")
        .annotate(count=Count("id"))
        .order_by("-count")
    )
    realized_fx_differences = _q(
        list(
            LedgerEntry.objects.filter(context=context, entry_type=LedgerEntry.EntryType.FX_DIFFERENCE)
            .values("account_ref")
            .annotate(total=Sum("amount"))
        ),
        base,
    )
    return {
        "pending_approvals": pending,
        "approved_not_reimbursed": approved_unreimbursed,
        "spend_by_employee": spend_by_employee,
        "policy_violations": policy_violations,
        "realized_fx_differences": realized_fx_differences,
    }
