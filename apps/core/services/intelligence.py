"""Spend intelligence and analytics services."""

from __future__ import annotations

import statistics
from decimal import Decimal

from django.db.models import Count, Sum

from apps.core.models import AnomalyFlag, BusinessUnit, Category, Context, Expense
from apps.core.selectors import POSTED_STATUSES

# ---- auto-coding -----------------------------------------------------------


def suggest_category(expense: Expense) -> Category | None:
    """Suggest a category from history: the category most often used with this
    expense's merchant in the same context, else the vendor directory default."""
    if expense.merchant_id:
        best = (
            Expense.objects.filter(context=expense.context, merchant_id=expense.merchant_id, category__isnull=False)
            .exclude(pk=expense.pk)
            .values("category")
            .annotate(n=Count("id"))
            .order_by("-n")
            .first()
        )
        if best:
            return Category.objects.filter(pk=best["category"]).first()
        from apps.core.services.growth import suggest_vendor

        vendor = suggest_vendor(expense.merchant.normalized_name)
        if vendor and vendor.default_category_name:
            return Category.objects.filter(context=expense.context, name=vendor.default_category_name).first()
    return None


def apply_auto_coding(expense: Expense) -> bool:
    if expense.category_id is None:
        cat = suggest_category(expense)
        if cat:
            expense.category = cat
            expense.save(update_fields=["category", "updated_at"])
            return True
    return False


# ---- anomaly / fraud detection ---------------------------------------------


def _policy_limit(context: Context) -> Decimal | None:
    bu = BusinessUnit.objects.filter(context=context).select_related("policy_set").first()
    return bu.policy_set.category_limit if bu and bu.policy_set else None


def detect_anomalies(expense: Expense) -> list[AnomalyFlag]:
    """Flag suspicious expenses: category outliers, round numbers, weekend
    business spend, and over-policy amounts."""
    flags = []

    def flag(code, severity, **detail):
        obj, created = AnomalyFlag.objects.get_or_create(
            expense=expense, code=code, defaults={"severity": severity, "detail": detail}
        )
        if created:
            flags.append(obj)

    amt = expense.converted_amount
    if expense.category_id:
        peers = list(
            Expense.objects.filter(context=expense.context, category_id=expense.category_id, status__in=POSTED_STATUSES)
            .exclude(pk=expense.pk)
            .values_list("converted_amount", flat=True)
        )
        if len(peers) >= 3:
            med = statistics.median(peers)
            if med > 0 and amt > med * 3:
                flag("outlier_amount", "warning", median=str(med), amount=str(amt))

    if amt >= Decimal("100") and amt % Decimal("100") == 0:
        flag("round_number", "info", amount=str(amt))

    if expense.context.type == Context.Type.BUSINESS and expense.date.weekday() >= 5:
        flag("weekend", "info", weekday=expense.date.weekday())

    limit = _policy_limit(expense.context)
    if limit is not None and amt >= limit:
        flag("over_policy", "warning", limit=str(limit), amount=str(amt))

    return flags


# ---- forecasting -----------------------------------------------------------


def forecast_spend(context: Context, months: int = 3) -> dict:
    """Project next-period spend as the moving average of recent monthly totals."""
    rows = (
        Expense.objects.filter(context=context, status__in=POSTED_STATUSES)
        .values("date__year", "date__month")
        .annotate(total=Sum("converted_amount"))
        .order_by("-date__year", "-date__month")[:months]
    )
    from apps.core.services.money import quantize_db_amount

    totals = [quantize_db_amount(r["total"], context.base_currency) for r in rows]
    avg = sum(totals, Decimal("0")) / len(totals) if totals else Decimal("0")
    return {
        "months_sampled": len(totals),
        "recent_totals": [str(t) for t in totals],
        "forecast_next_month": str(quantize_db_amount(avg, context.base_currency)),
        "currency": context.base_currency,
    }


# ---- agentic AP ------------------------------------------------------------


AP_AGENT_BATCH_LIMIT = 500


def run_ap_agent(context: Context, limit: int = AP_AGENT_BATCH_LIMIT) -> dict:
    """Autonomous AP pass: auto-code un-coded expenses and flag anomalies across
    the context's posted expenses. Returns a summary of what it did.

    A single synchronous pass is bounded to ``limit`` expenses (oldest first) so
    a large context can't wedge a request; ``truncated`` signals more remain to
    be processed on a subsequent call. Swap to a task queue for unbounded runs.
    """
    coded, flagged = 0, 0
    base = Expense.objects.filter(context=context, status__in=POSTED_STATUSES).order_by("id")
    total = base.count()
    for expense in base[:limit]:
        if apply_auto_coding(expense):
            coded += 1
        flagged += len(detect_anomalies(expense))
    return {
        "auto_coded": coded,
        "anomalies_flagged": flagged,
        "processed": min(total, limit),
        "truncated": total > limit,
        "open_anomalies": AnomalyFlag.objects.filter(expense__context=context, status=AnomalyFlag.Status.OPEN).count(),
    }
