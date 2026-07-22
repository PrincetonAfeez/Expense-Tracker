"""Budget tracking and enforcement services."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.db.models import Sum
from django.utils import timezone

from apps.core.models import Budget, BusinessUnit, Context, Expense, OutboxEvent, PersonalLedger
from apps.core.selectors import POSTED_STATUSES
from apps.core.services.fx import RateUnavailable, convert
from apps.core.services.money import quantize_db_amount, quantize_money


def context_timezone(context: Context) -> str:
    """Resolve the configured timezone for period boundaries: personal ledger tz,
    else the business unit's workspace/organization tz, else the server tz."""
    ledger = PersonalLedger.objects.filter(context=context).first()
    if ledger:
        return ledger.timezone
    bu = BusinessUnit.objects.filter(context=context).select_related("workspace__organization").first()
    if bu:
        return bu.workspace.timezone or bu.workspace.organization.timezone
    return timezone.get_current_timezone_name()


def _budget_in_base(budget, context: Context) -> Decimal:
    """Budget amount expressed in the context base currency."""
    if not budget.currency or budget.currency.upper() == context.base_currency.upper():
        return budget.amount
    try:
        converted, _ = convert(budget.amount, budget.currency, context.base_currency)
        return converted
    except RateUnavailable:
        return quantize_money(budget.amount, context.base_currency)


def current_month(tz_name: str) -> date:
    """First day of the current month in the configured timezone (not the
    server-global clock)."""
    now_local = timezone.now().astimezone(ZoneInfo(tz_name))
    return now_local.date().replace(day=1)


def _month_bounds(month: date) -> tuple[date, date]:
    first = month.replace(day=1)
    nxt = first.replace(year=first.year + 1, month=1) if first.month == 12 else first.replace(month=first.month + 1)
    return first, nxt


def normalize_budget_month(month: date) -> date:
    return month.replace(day=1)


def actual_spend(context: Context, category_id: int, month: date) -> Decimal:
    first, nxt = _month_bounds(month)
    total = Expense.objects.filter(
        context=context,
        category_id=category_id,
        status__in=POSTED_STATUSES,
        date__gte=first,
        date__lt=nxt,
    ).aggregate(total=Sum("converted_amount"))["total"]
    return quantize_db_amount(total, context.base_currency)


def budget_status(context: Context, month: date | None = None) -> list[dict]:
    month = month or current_month(context_timezone(context))
    first, _ = _month_bounds(month)
    rows = []
    for budget in Budget.objects.filter(context=context, month=first).select_related("category"):
        actual = actual_spend(context, budget.category_id, first)
        budgeted = _budget_in_base(budget, context)
        rows.append(
            {
                "category": budget.category.name,
                "category_id": budget.category_id,
                "budgeted": budgeted,
                "budget_currency": context.base_currency,
                "actual": actual,
                "remaining": budgeted - actual,
                "exceeded": actual > budgeted,
            }
        )
    return rows


def check_over_budget(expense: Expense) -> bool:
    """Emit a budget.exceeded outbox event when an expense pushes its category
    over budget for its month. Returns True if over budget."""
    if expense.category_id is None:
        return False
    first, _ = _month_bounds(expense.date.replace(day=1))
    budget = Budget.objects.filter(context=expense.context, category_id=expense.category_id, month=first).first()
    if budget is None:
        return False
    actual = actual_spend(expense.context, expense.category_id, first)
    budgeted = _budget_in_base(budget, expense.context)
    if actual > budgeted:
        # Key per breaching expense so later breaches (incl. in later months)
        # still alert, rather than one alert per category-month forever.
        OutboxEvent.objects.get_or_create(
            idempotency_key=f"budget.exceeded:{expense.id}",
            defaults={
                "topic": "budget.exceeded",
                "payload": {
                    "context_id": expense.context_id,
                    "category_id": expense.category_id,
                    "month": first.isoformat(),
                    "actual": str(actual),
                    "budget": str(budgeted),
                },
            },
        )
        return True
    return False
