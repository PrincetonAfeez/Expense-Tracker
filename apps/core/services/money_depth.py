"""Extended money/settlement calculation helpers."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from apps.core.models import (
    AccountingPeriod,
    Card,
    CardAuthorization,
    Context,
    Expense,
    PurchaseOrder,
    RateSchedule,
    SpendRequest,
)
from apps.core.services.expenses import ensure_context_member

# ---- spend pre-authorization ----------------------------------------------


@transaction.atomic
def create_spend_request(context, requester, amount, currency, justification="") -> SpendRequest:
    ensure_context_member(context, requester.id)
    amount = Decimal(str(amount))
    if amount <= 0:
        raise ValueError("Spend request amount must be positive.")
    return SpendRequest.objects.create(
        context=context, requester=requester, amount=amount, currency=currency.upper(), justification=justification
    )


@transaction.atomic
def decide_spend_request(request: SpendRequest, actor, approved: bool) -> SpendRequest:
    from apps.core.services.workflows import APPROVER_ROLES, TransitionError

    from apps.core.models import Membership

    request = SpendRequest.objects.select_for_update().get(pk=request.pk)
    if request.status != SpendRequest.Status.PENDING:
        raise TransitionError("Only pending spend requests can be decided.")
    # reuse the workflow role gate against the request's context
    membership = request.context.memberships.filter(user=actor, state=Membership.State.ACTIVE).first()
    if membership is None or membership.role not in APPROVER_ROLES:
        raise PermissionError("Only approvers can decide spend requests.")
    if actor.id == request.requester_id:
        raise PermissionError("Segregation of duties: requester cannot approve their own spend request.")
    request.status = SpendRequest.Status.APPROVED if approved else SpendRequest.Status.REJECTED
    request.decided_by = actor
    request.decided_at = timezone.now()
    request.save(update_fields=["status", "decided_by", "decided_at", "updated_at"])
    return request


# ---- purchase orders + 3-way match ----------------------------------------


@transaction.atomic
def create_purchase_order(context, actor, number, vendor_name, amount, currency="USD") -> PurchaseOrder:
    ensure_context_member(context, actor.id)
    return PurchaseOrder.objects.create(
        context=context,
        number=number,
        vendor_name=vendor_name,
        amount=amount,
        currency=currency.upper(),
        created_by=actor,
    )


@transaction.atomic
def three_way_match(po: PurchaseOrder) -> dict:
    """Match a PO to an expense with the same amount that has a receipt attached
    (PO + receipt + expense = three-way). Returns the match result."""
    candidate = (
        Expense.objects.filter(
            context=po.context,
            original_amount=po.amount,
            original_currency=po.currency,
            receipt__isnull=False,
        )
        .exclude(purchase_orders__isnull=False)
        .order_by("id")
        .first()
    )
    if candidate is None:
        return {"matched": False, "reason": "no expense with matching amount, currency, and a receipt"}
    po.matched_expense = candidate
    po.status = PurchaseOrder.Status.MATCHED
    po.save(update_fields=["matched_expense", "status", "updated_at"])
    return {"matched": True, "expense_id": candidate.id, "po": po.number}


# ---- virtual cards + simulated authorization ------------------------------


@transaction.atomic
def issue_card(context, holder, spend_limit=Decimal("1000"), per_txn_limit=Decimal("500"), blocked_mccs=None) -> Card:
    ensure_context_member(context, holder.id)
    import secrets

    return Card.objects.create(
        context=context,
        holder=holder,
        last4=f"{secrets.randbelow(10000):04d}",
        spend_limit=spend_limit,
        per_txn_limit=per_txn_limit,
        blocked_mccs=blocked_mccs or [],
    )


@transaction.atomic
def authorize(card: Card, amount: Decimal, merchant_name="", mcc="") -> CardAuthorization:
    """Real-time-style authorization against card controls (status, per-txn
    limit, blocked MCCs, and cumulative spend limit) — the point-of-purchase
    control competitors (Ramp/Brex) win on."""
    if amount <= 0:
        raise ValueError("Authorization amount must be positive.")
    card = Card.objects.select_for_update().get(pk=card.pk)
    reason = ""
    if card.status != Card.Status.ACTIVE:
        reason = f"card {card.status}"
    elif amount > card.per_txn_limit:
        reason = "exceeds per-transaction limit"
    elif mcc and mcc in (card.blocked_mccs or []):
        reason = "merchant category blocked"
    else:
        locked_amounts = list(
            CardAuthorization.objects.select_for_update()
            .filter(card=card, decision=CardAuthorization.Decision.APPROVED)
            .values_list("amount", flat=True)
        )
        spent = sum(locked_amounts, Decimal("0"))
        from apps.core.services.money import quantize_db_amount

        if quantize_db_amount(spent, card.context.base_currency) + amount > card.spend_limit:
            reason = "exceeds card spend limit"
    decision = CardAuthorization.Decision.DECLINED if reason else CardAuthorization.Decision.APPROVED
    return CardAuthorization.objects.create(
        card=card,
        amount=amount,
        currency=card.context.base_currency,
        merchant_name=merchant_name,
        mcc=mcc,
        decision=decision,
        reason=reason,
    )


# ---- period close / lock ---------------------------------------------------


@transaction.atomic
def lock_period(context: Context, month: date, actor) -> AccountingPeriod:
    first = month.replace(day=1)
    period, _ = AccountingPeriod.objects.get_or_create(context=context, month=first)
    period.status = AccountingPeriod.Status.LOCKED
    period.locked_by = actor
    period.locked_at = timezone.now()
    period.save(update_fields=["status", "locked_by", "locked_at", "updated_at"])
    return period


def assert_period_open(context: Context, when: date) -> None:
    """Block posting into a locked accounting period (month-end close)."""
    first = when.replace(day=1)
    if AccountingPeriod.objects.filter(context=context, month=first, status=AccountingPeriod.Status.LOCKED).exists():
        raise PermissionError(f"Accounting period {first:%Y-%m} is locked; cannot post.")


# ---- mileage / per-diem ----------------------------------------------------


def _rate(context, kind, when, location=""):
    qs = RateSchedule.objects.filter(kind=kind, effective_date__lte=when).filter(models_q(context))
    if location:
        qs = qs.filter(location=location)
    return qs.order_by("-effective_date").first()


def models_q(context):
    from django.db.models import Q

    return Q(context=context) | Q(context__isnull=True)


def mileage_amount(context, km: Decimal, when: date) -> Decimal:
    rate = _rate(context, RateSchedule.Kind.MILEAGE, when)
    if rate is None:
        raise ValueError("No mileage rate configured.")
    from apps.core.services.money import quantize_money

    return quantize_money(Decimal(km) * rate.rate, rate.currency)


def per_diem_amount(context, location: str, days: int, when: date) -> Decimal:
    rate = _rate(context, RateSchedule.Kind.PER_DIEM, when, location=location)
    if rate is None:
        raise ValueError("No per-diem rate configured for that location.")
    from apps.core.services.money import quantize_money

    return quantize_money(Decimal(days) * rate.rate, rate.currency)
