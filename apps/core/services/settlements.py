"""Settlement calculation and payout services."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from apps.core.models import AuditLog, Context, OutboxEvent, Settlement
from apps.core.services.access import require_admin
from apps.core.services.money_depth import assert_period_open
from apps.core.services.expenses import ensure_context_member
from apps.core.services.fx import convert
from apps.core.services.ledger import account_for_user, balances_for_context, post_settlement_ledger, reverse_source
from apps.core.services.money import as_decimal, quantize_fx, quantize_money


@dataclass(frozen=True)
class SettlementInput:
    context: Context
    payer_id: int
    payee_id: int
    amount: Decimal
    currency: str
    recorded_by_id: int
    date: object = None
    # Base-currency amount of debt this settlement is intended to clear. When it
    # differs from the converted cash value, the residual is a realized FX diff.
    clears_base_amount: Decimal | None = None


@transaction.atomic
def record_settlement(data: SettlementInput) -> Settlement:
    from apps.core.services.access import assert_settlement_recording_allowed

    ensure_context_member(data.context, data.recorded_by_id)
    assert_settlement_recording_allowed(data.context, data.recorded_by_id, data.payer_id)
    settlement_date = data.date or timezone.localdate()
    assert_period_open(data.context, settlement_date)
    # Serialize settlements per context so two concurrent recordings can't both
    # pass the over-settlement check and overshoot the debt.
    Context.objects.select_for_update().get(pk=data.context.pk)
    if data.payer_id == data.payee_id:
        raise ValueError("A settlement payer and payee must differ.")
    # Both parties must be active members, or the settlement would post ledger
    # entries to phantom accounts that were never in the context.
    from apps.core.models import Membership

    member_ids = set(
        Membership.objects.filter(
            context=data.context, user_id__in=[data.payer_id, data.payee_id], state=Membership.State.ACTIVE
        ).values_list("user_id", flat=True)
    )
    missing = {data.payer_id, data.payee_id} - member_ids
    if missing:
        raise ValueError(f"Settlement parties are not active members of this context: {sorted(missing)}")
    original_amount = as_decimal(data.amount)
    if original_amount <= 0:
        raise ValueError("Settlement amount must be positive.")
    converted, rate = convert(original_amount, data.currency, data.context.base_currency, data.date)
    clears = (
        quantize_money(data.clears_base_amount, data.context.base_currency)
        if data.clears_base_amount is not None
        else converted
    )
    if clears <= 0:
        raise ValueError("clears_base_amount must be positive.")
    if clears < converted:
        raise ValueError("clears_base_amount cannot under-clear the cash amount being transferred.")
    if (
        data.currency.upper() == data.context.base_currency.upper()
        and data.clears_base_amount is not None
        and clears != converted
    ):
        raise ValueError("Same-currency settlements must clear the full converted amount.")
    realized_fx_difference = converted - clears
    # Guard against over-settlement: the payer cannot clear more than they owe.
    outstanding = -balances_for_context(data.context).get(account_for_user(data.payer_id), Decimal("0.00"))
    if clears > outstanding:
        raise ValueError(f"Settlement clears {clears} but payer only owes {outstanding} in this context.")
    settlement = Settlement.objects.create(
        context=data.context,
        payer_id=data.payer_id,
        payee_id=data.payee_id,
        original_amount=original_amount,
        original_currency=data.currency.upper(),
        fx_rate=quantize_fx(rate),
        converted_amount=converted,
        realized_fx_difference=realized_fx_difference,
        recorded_by_id=data.recorded_by_id,
    )
    post_settlement_ledger(settlement, _user(data.recorded_by_id))
    AuditLog.objects.create(
        actor_id=data.recorded_by_id,
        context=data.context,
        action="settlement.recorded",
        object_type="Settlement",
        object_id=str(settlement.id),
        metadata={"converted_amount": str(converted), "fx_difference": str(realized_fx_difference)},
    )
    OutboxEvent.objects.create(
        topic="settlement.recorded",
        payload={"settlement_id": settlement.id, "context_id": data.context.id},
        idempotency_key=f"settlement.recorded:{settlement.id}",
    )
    return settlement


@transaction.atomic
def reverse_settlement(settlement: Settlement, actor, reason: str = "") -> Settlement:
    ensure_context_member(settlement.context, actor.id)
    require_admin(settlement.context, actor.id)
    return _finalize_settlement_reversal(settlement, actor, reason)


@transaction.atomic
def compensate_settlement(settlement: Settlement, actor, reason: str = "") -> Settlement:
    """Reverse a settlement after a failed gateway transfer (recorder or admin)."""
    from apps.core.services.access import has_admin_role

    ensure_context_member(settlement.context, actor.id)
    if settlement.recorded_by_id != actor.id and not has_admin_role(settlement.context, actor.id):
        raise PermissionError("Only the settlement recorder or an admin may compensate a failed payment.")
    return _finalize_settlement_reversal(settlement, actor, reason)


def _finalize_settlement_reversal(settlement: Settlement, actor, reason: str) -> Settlement:
    settlement = Settlement.objects.select_for_update().get(pk=settlement.pk)
    if settlement.reversed_at is not None:
        return settlement
    reverse_source(settlement.context, "Settlement", str(settlement.id), actor)
    settlement.reversed_at = timezone.now()
    settlement.save(update_fields=["reversed_at", "updated_at"])
    AuditLog.objects.create(
        actor=actor,
        context=settlement.context,
        action="settlement.reversed",
        object_type="Settlement",
        object_id=str(settlement.id),
        metadata={"reason": reason},
    )
    return settlement


def _user(user_id: int):
    from django.contrib.auth import get_user_model

    return get_user_model().objects.get(pk=user_id)
