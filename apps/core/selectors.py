"""Read-side query helpers and data selectors."""

from __future__ import annotations

from decimal import Decimal

from django.db.models import Sum

from apps.core.models import Context, Expense, Membership
from apps.core.services.ledger import balances_for_context
from apps.core.services.money import quantize_db_amount

POSTED_STATUSES = {Expense.Status.SUBMITTED, Expense.Status.APPROVED, Expense.Status.REIMBURSED}


def dashboard_for_user(user):
    contexts = Context.objects.visible_to(user).prefetch_related("memberships")
    expenses = (
        Expense.objects.filter(context__in=contexts)
        .select_related("context", "payer", "category")
        .order_by("-date", "-id")[:25]
    )
    totals = []
    for ctx in contexts:
        total = Expense.objects.filter(context=ctx, status__in=POSTED_STATUSES).aggregate(t=Sum("converted_amount"))[
            "t"
        ]
        totals.append(
            {
                "context_id": ctx.id,
                "context__type": ctx.type,
                "context_name": ctx.name,
                "currency": ctx.base_currency,
                "total": quantize_db_amount(total, ctx.base_currency),
            }
        )
    return {"contexts": contexts, "expenses": expenses, "totals": totals}


def member_balances(context: Context) -> list[dict]:
    balances = balances_for_context(context)
    rows = []
    for account_ref, balance in sorted(balances.items()):
        if not account_ref.startswith("user:"):
            continue
        rows.append({"account_ref": account_ref, "balance": balance})
    return rows


def simplified_debts(context: Context) -> list[dict]:
    """Greedy debt simplification from ledger balances (negative = owes, positive = owed)."""
    creditors: list[list] = []
    debtors: list[list] = []
    for account_ref, balance in balances_for_context(context).items():
        if not account_ref.startswith("user:"):
            continue
        if balance > 0:
            creditors.append([account_ref, balance])
        elif balance < 0:
            debtors.append([account_ref, -balance])
    creditors.sort(key=lambda row: row[1], reverse=True)
    debtors.sort(key=lambda row: row[1], reverse=True)
    suggestions = []
    i = j = 0
    while i < len(debtors) and j < len(creditors):
        amount = min(debtors[i][1], creditors[j][1])
        if amount > 0:
            suggestions.append(
                {
                    "from": debtors[i][0],
                    "to": creditors[j][0],
                    "amount": quantize_db_amount(amount, context.base_currency),
                    "currency": context.base_currency,
                }
            )
        debtors[i][1] -= amount
        creditors[j][1] -= amount
        if debtors[i][1] == 0:
            i += 1
        if creditors[j][1] == 0:
            j += 1
    return suggestions


def active_members(context: Context):
    return (
        Membership.objects.filter(context=context, state=Membership.State.ACTIVE)
        .select_related("user")
        .order_by("user__username")
    )
