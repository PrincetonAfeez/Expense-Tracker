"""Payment and payout orchestration services."""

from __future__ import annotations

import logging
from decimal import Decimal

from django.db import transaction

from apps.core.models import Context, Expense, OutboxEvent, Payment, Settlement
from apps.core.services import billing
from apps.core.services.access import assert_gateway_settle_actor
from apps.core.services.payment_gateway import get_payment_gateway
from apps.core.services.settlements import SettlementInput, compensate_settlement, record_settlement
from apps.core.services.integration_http import IntegrationTimeout
from apps.core.services.workflows import TransitionError, assert_can_payout, reimburse

logger = logging.getLogger("apps.core.pay")


class PaymentFailed(RuntimeError):
    pass


def _acct(user_id) -> str:
    return f"user:{user_id}"


def _existing_expense_payout(expense: Expense) -> Payment | None:
    succeeded = Payment.objects.filter(
        source_type="Expense",
        source_id=str(expense.id),
        status=Payment.Status.SUCCEEDED,
    ).first()
    if succeeded is not None:
        return succeeded
    if Payment.objects.filter(
        source_type="Expense",
        source_id=str(expense.id),
        status__in=[Payment.Status.PENDING, Payment.Status.NEEDS_RECONCILE],
    ).exists():
        raise TransitionError("A payout for this expense is already in progress.")
    return None


def _existing_settle_payment(context: Context, idempotency_key: str) -> Payment | None:
    if not idempotency_key:
        return None
    return (
        Payment.objects.filter(
            context=context,
            kind=Payment.Kind.SETTLEMENT,
            idempotency_key=idempotency_key,
        )
        .exclude(status=Payment.Status.FAILED)
        .first()
    )


def _queue_reimbursement_reconcile(payment: Payment, expense: Expense, actor) -> None:
    OutboxEvent.objects.create(
        topic="payment.reconcile_reimbursement",
        payload={
            "payment_id": payment.id,
            "expense_id": expense.id,
            "actor_id": actor.id,
            "context_id": expense.context_id,
        },
    )


@transaction.atomic
def reconcile_reimbursement_payment(payment: Payment, actor) -> Payment:
    """Retry marking an expense reimbursed after gateway success."""
    payment = Payment.objects.select_for_update().get(pk=payment.pk)
    if payment.status != Payment.Status.NEEDS_RECONCILE:
        return payment
    if payment.kind != Payment.Kind.REIMBURSEMENT or payment.source_type != "Expense":
        raise PaymentFailed("Payment is not a reimbursement payout.")
    expense = Expense.objects.select_for_update().get(pk=int(payment.source_id))
    reimburse(expense, actor)
    payment.status = Payment.Status.SUCCEEDED
    payment.error = ""
    payment.save(update_fields=["status", "error", "updated_at"])
    return payment


def reconcile_pending_payouts(limit: int = 50) -> int:
    """Best-effort retry for payouts stuck after gateway success."""
    from django.contrib.auth import get_user_model

    User = get_user_model()
    reconciled = 0
    pending = Payment.objects.filter(
        status=Payment.Status.NEEDS_RECONCILE,
        kind=Payment.Kind.REIMBURSEMENT,
    ).order_by("id")[:limit]
    for payment in pending:
        actor_id = (
            OutboxEvent.objects.filter(
                topic="payment.reconcile_reimbursement",
                payload__payment_id=payment.id,
            )
            .order_by("-id")
            .values_list("payload", flat=True)
            .first()
            or {}
        ).get("actor_id")
        actor = User.objects.filter(pk=actor_id).first()
        if actor is None:
            logger.warning("pay.reconcile.skip payment=%s missing actor", payment.id)
            continue
        try:
            reconcile_reimbursement_payment(payment, actor)
            reconciled += 1
        except Exception:
            logger.exception("pay.reconcile.failed payment=%s", payment.id)
    return reconciled


def settle_up(
    context: Context,
    payer_id: int,
    payee_id: int,
    amount: Decimal,
    currency: str,
    actor,
    *,
    idempotency_key: str = "",
) -> Payment:
    """Record a group settlement, then move money via the gateway outside the DB
    transaction. On gateway failure the settlement is reversed (compensating)."""
    billing.require_feature(context, "payouts")
    assert_gateway_settle_actor(context, actor.id, payer_id)
    idempotency_key = (idempotency_key or "").strip()
    existing = _existing_settle_payment(context, idempotency_key)
    if existing is not None:
        return existing
    with transaction.atomic():
        settlement = record_settlement(
            SettlementInput(
                context=context,
                payer_id=payer_id,
                payee_id=payee_id,
                amount=amount,
                currency=currency,
                recorded_by_id=actor.id,
            )
        )
        payment = Payment.objects.create(
            kind=Payment.Kind.SETTLEMENT,
            context=context,
            from_user_id=payer_id,
            to_user_id=payee_id,
            amount=amount,
            currency=currency.upper(),
            status=Payment.Status.PENDING,
            source_type="Settlement",
            source_id=str(settlement.id),
            idempotency_key=idempotency_key,
        )
    settlement_id = settlement.id
    payment_id = payment.id

    try:
        result = get_payment_gateway().transfer(
            _acct(payer_id), _acct(payee_id), amount, currency, description=f"Settle up in {context.name}"
        )
    except IntegrationTimeout as exc:
        with transaction.atomic():
            payment = Payment.objects.select_for_update().get(pk=payment_id)
            settlement = Settlement.objects.select_for_update().get(pk=settlement_id)
            payment.status = Payment.Status.FAILED
            payment.error = str(exc)
            payment.save(update_fields=["status", "error", "updated_at"])
            compensate_settlement(settlement, actor, reason="gateway transfer timed out")
        raise PaymentFailed(f"Settle-up payment timed out: {exc}") from exc

    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment_id)
        settlement = Settlement.objects.select_for_update().get(pk=settlement_id)
        if result.ok:
            payment.status = Payment.Status.SUCCEEDED
            payment.gateway_ref = result.ref
            payment.error = ""
            payment.save(update_fields=["status", "gateway_ref", "error", "updated_at"])
        else:
            payment.status = Payment.Status.FAILED
            payment.gateway_ref = result.ref
            payment.error = str(result.raw)
            payment.save(update_fields=["status", "gateway_ref", "error", "updated_at"])
            compensate_settlement(settlement, actor, reason="gateway transfer failed")
            raise PaymentFailed(f"Settle-up payment failed: {result.raw}")
    return payment


def payout_reimbursement(expense: Expense, actor) -> Payment:
    """Pay an approved business expense via the gateway, then mark reimbursed."""
    billing.require_feature(expense.context, "payouts")
    with transaction.atomic():
        expense = Expense.objects.select_for_update().get(pk=expense.pk)
        if expense.status != Expense.Status.APPROVED:
            raise PaymentFailed("Only approved expenses can be paid out.")
        existing = _existing_expense_payout(expense)
        if existing is not None:
            if existing.status == Payment.Status.NEEDS_RECONCILE:
                return reconcile_reimbursement_payment(existing, actor)
            return existing
        assert_can_payout(expense, actor)
        payment = Payment.objects.create(
            kind=Payment.Kind.REIMBURSEMENT,
            context=expense.context,
            to_user_id=expense.payer_id,
            amount=expense.converted_amount,
            currency=expense.context_base_currency,
            status=Payment.Status.PENDING,
            source_type="Expense",
            source_id=str(expense.id),
        )
    expense_id = expense.id
    payment_id = payment.id
    payer_id = expense.payer_id
    amount = expense.converted_amount
    currency = expense.context_base_currency

    try:
        result = get_payment_gateway().payout(
            _acct(payer_id), amount, currency, description=f"Reimbursement for expense {expense_id}"
        )
    except IntegrationTimeout as exc:
        with transaction.atomic():
            payment = Payment.objects.select_for_update().get(pk=payment_id)
            payment.status = Payment.Status.FAILED
            payment.error = str(exc)
            payment.save(update_fields=["status", "error", "updated_at"])
        raise PaymentFailed(f"Payout timed out: {exc}") from exc

    reconcile_error: PaymentFailed | None = None
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment_id)
        expense = Expense.objects.select_for_update().get(pk=expense_id)
        if not result.ok:
            payment.status = Payment.Status.FAILED
            payment.gateway_ref = result.ref
            payment.error = str(result.raw)
            payment.save(update_fields=["status", "gateway_ref", "error", "updated_at"])
            raise PaymentFailed(f"Payout failed: {result.raw}")
        try:
            reimburse(expense, actor)
        except Exception as exc:
            payment.status = Payment.Status.NEEDS_RECONCILE
            payment.gateway_ref = result.ref
            payment.error = f"Gateway succeeded but reimbursement failed: {exc}"
            payment.save(update_fields=["status", "gateway_ref", "error", "updated_at"])
            reconcile_error = PaymentFailed(str(payment.error))
        else:
            payment.status = Payment.Status.SUCCEEDED
            payment.gateway_ref = result.ref
            payment.error = ""
            payment.save(update_fields=["status", "gateway_ref", "error", "updated_at"])
            return payment
    if reconcile_error:
        _queue_reimbursement_reconcile(
            Payment.objects.get(pk=payment_id),
            Expense.objects.get(pk=expense_id),
            actor,
        )
        raise reconcile_error
    return payment
