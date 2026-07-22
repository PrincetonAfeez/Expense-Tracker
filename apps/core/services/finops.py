"""FinOps reporting and cost insight services."""

from __future__ import annotations

import statistics
from decimal import Decimal

from django.db.models import Count, Sum

from apps.core.models import BankTransaction, Context, Expense, Organization, SubscriptionSpend
from apps.core.selectors import POSTED_STATUSES
from apps.core.services.fx import RateUnavailable
from apps.core.services.money import quantize_db_amount


def _classify_cadence(days: float) -> str | None:
    """Map a median inter-charge interval to a subscription cadence, or None if
    it doesn't look periodic."""
    if 25 <= days <= 35:
        return SubscriptionSpend.Cadence.MONTHLY
    if 5 <= days <= 9:
        return SubscriptionSpend.Cadence.WEEKLY
    if 350 <= days <= 380:
        return SubscriptionSpend.Cadence.ANNUAL
    if 84 <= days <= 98:
        return SubscriptionSpend.Cadence.QUARTERLY
    return None


def detect_subscriptions(context: Context) -> int:
    """Identify recurring SaaS/subscription spend from the bank feed (a hot
    adjacent category). A merchant is a subscription only when it recurs on a
    regular cadence AND at a stable amount — a count of 2+ alone produces false
    positives (e.g. two ad-hoc purchases at the same shop). Returns the number
    of active subscriptions tracked."""
    candidates = (
        BankTransaction.objects.filter(connection__context=context)
        .values("merchant_name")
        .annotate(n=Count("id"))
        .filter(n__gte=2)
    )
    tracked = 0
    active_merchants: set[str] = set()
    for row in candidates:
        txns = list(
            BankTransaction.objects.filter(connection__context=context, merchant_name=row["merchant_name"]).order_by(
                "date", "id"
            )
        )
        dates = [t.date for t in txns]
        amounts = [t.amount for t in txns]

        # Amount stability: charges must cluster tightly around the median.
        median_amt = statistics.median(amounts)
        if median_amt <= 0:
            continue
        stable = all(abs(a - median_amt) <= median_amt * Decimal("0.15") for a in amounts)

        # Cadence regularity: consistent inter-charge spacing at a known period.
        intervals = [(dates[i] - dates[i - 1]).days for i in range(1, len(dates))]
        cadence = _classify_cadence(statistics.median(intervals)) if intervals else None
        regular = bool(intervals) and max(intervals) - min(intervals) <= 7

        if not (stable and cadence and regular):
            SubscriptionSpend.objects.filter(context=context, merchant_name=row["merchant_name"]).update(
                status=SubscriptionSpend.Status.CANCELED
            )
            continue

        latest = txns[-1]
        active_merchants.add(row["merchant_name"])
        SubscriptionSpend.objects.update_or_create(
            context=context,
            merchant_name=row["merchant_name"],
            defaults={
                "amount": latest.amount,
                "currency": latest.currency,
                "cadence": cadence,
                "occurrences": row["n"],
                "last_seen": latest.date,
                "status": SubscriptionSpend.Status.ACTIVE,
            },
        )
        tracked += 1
    # Merchants that no longer qualify (dropped below threshold) should not linger as active.
    SubscriptionSpend.objects.filter(context=context, status=SubscriptionSpend.Status.ACTIVE).exclude(
        merchant_name__in=active_merchants
    ).update(status=SubscriptionSpend.Status.CANCELED)
    return tracked


def consolidated_report(organization: Organization, as_of=None) -> dict:
    """Multi-entity consolidation: roll spend up across every business context in
    the organization (holding-company / accounting-firm view)."""
    from apps.core.services.fx import convert
    from apps.core.services.money import quantize_money

    reporting_currency = organization.base_currency
    contexts = Context.objects.filter(business_unit__workspace__organization=organization)
    per_entity = []
    grand_total = Decimal("0")
    fx_warnings: list[str] = []
    complete = True
    for ctx in contexts:
        total = Expense.objects.filter(context=ctx, status__in=POSTED_STATUSES).aggregate(t=Sum("converted_amount"))[
            "t"
        ]
        total = quantize_db_amount(total, ctx.base_currency)
        converted_total = total
        reporting_total = str(total)
        if ctx.base_currency.upper() != reporting_currency.upper():
            try:
                converted_total, _ = convert(total, ctx.base_currency, reporting_currency, as_of)
                converted_total = quantize_money(converted_total, reporting_currency)
                reporting_total = str(converted_total)
                grand_total += converted_total
            except RateUnavailable:
                complete = False
                fx_warnings.append(f"No FX rate for {ctx.base_currency}->{reporting_currency} ({ctx.name})")
                reporting_total = None
        else:
            grand_total += converted_total
        per_entity.append(
            {
                "context": ctx.name,
                "currency": ctx.base_currency,
                "total": str(total),
                "reporting_total": reporting_total,
            }
        )
    result = {
        "organization": organization.name,
        "reporting_currency": reporting_currency,
        "as_of": str(as_of) if as_of else None,
        "entities": per_entity,
        "complete": complete,
        "grand_total": str(quantize_money(grand_total, reporting_currency)) if complete else None,
    }
    if fx_warnings:
        result["fx_warnings"] = fx_warnings
    return result
