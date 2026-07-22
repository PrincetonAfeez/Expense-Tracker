"""Expense create/update and lifecycle services."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from apps.core.models import AuditLog, Context, Expense, Membership, OutboxEvent, Split
from apps.core.services.access import require_creator_or_admin
from apps.core.services.budgets import check_over_budget
from apps.core.services.duplicates import detect_duplicates
from apps.core.services.fx import convert
from apps.core.services.ledger import post_expense_ledger, reverse_source
from apps.core.services.money import as_decimal, quantize_fx
from apps.core.services.policies import evaluate_submission_policy
from apps.core.services.splits import create_exact_splits, replace_splits

# Largest value representable by DecimalField(max_digits=14, decimal_places=2).
MAX_MONEY = Decimal("10") ** 12


class ExpenseError(ValueError):
    """Domain error for invalid expense input."""


@dataclass(frozen=True)
class ExpenseInput:
    context: Context
    payer_id: int
    created_by_id: int
    description: str
    amount: Decimal
    currency: str
    date: object
    category_id: int | None = None
    merchant_id: int | None = None
    project_id: int | None = None
    cost_center_id: int | None = None
    tag_ids: list[int] | None = None
    memo: str = ""
    split_method: str = Split.Method.EQUAL
    participant_ids: list[int] | None = None
    shares: list[int] | None = None
    exact_amounts: dict[int, Decimal] | None = None
    source: str = "web"


def ensure_context_member(context: Context, user_id: int) -> None:
    if not Membership.objects.filter(context=context, user_id=user_id, state=Membership.State.ACTIVE).exists():
        raise PermissionError("User is not an active member of this context.")


def _ensure_writable(context: Context) -> None:
    from apps.core.services.org import assert_context_writable

    assert_context_writable(context)


def _validate_amounts(original: Decimal, converted: Decimal) -> None:
    if original <= 0:
        raise ExpenseError("Expense amount must be positive.")
    if original >= MAX_MONEY or converted >= MAX_MONEY:
        raise ExpenseError("Expense amount exceeds the maximum supported value.")


def validate_expense_dimensions(
    context: Context,
    *,
    category_id: int | None = None,
    merchant_id: int | None = None,
    project_id: int | None = None,
    cost_center_id: int | None = None,
    tag_ids: list[int] | None = None,
) -> None:
    """Ensure taxonomy FKs belong to the expense context."""
    from apps.core.models import Category, CostCenter, Merchant, Project, Tag

    checks = [
        (category_id, Category),
        (merchant_id, Merchant),
        (project_id, Project),
        (cost_center_id, CostCenter),
    ]
    for obj_id, model in checks:
        if obj_id is not None and not model.objects.filter(pk=obj_id, context=context).exists():
            raise ExpenseError(f"{model.__name__} {obj_id} does not belong to this context.")
    for tag_id in tag_ids or []:
        if not Tag.objects.filter(pk=tag_id, context=context).exists():
            raise ExpenseError(f"Tag {tag_id} does not belong to this context.")


@transaction.atomic
def create_expense(data: ExpenseInput, submit: bool = False) -> Expense:
    ensure_context_member(data.context, data.created_by_id)
    validate_expense_dimensions(
        data.context,
        category_id=data.category_id,
        merchant_id=data.merchant_id,
        project_id=data.project_id,
        cost_center_id=data.cost_center_id,
        tag_ids=data.tag_ids,
    )
    if (
        data.payer_id != data.created_by_id
        and not Membership.objects.filter(
            context=data.context, user_id=data.payer_id, state=Membership.State.ACTIVE
        ).exists()
    ):
        raise ExpenseError("Payer is not an active member of this context.")
    _ensure_writable(data.context)
    original_amount = as_decimal(data.amount)
    converted_amount, fx_rate = convert(original_amount, data.currency, data.context.base_currency, data.date)
    _validate_amounts(original_amount, converted_amount)
    expense = Expense.objects.create(
        context=data.context,
        payer_id=data.payer_id,
        created_by_id=data.created_by_id,
        date=data.date,
        description=data.description,
        memo=data.memo,
        original_amount=original_amount,
        original_currency=data.currency.upper(),
        fx_rate=quantize_fx(fx_rate),
        fx_rate_source="captured" if data.currency.upper() != data.context.base_currency else "identity",
        fx_rate_date=data.date,
        converted_amount=converted_amount,
        context_base_currency=data.context.base_currency,
        category_id=data.category_id,
        merchant_id=data.merchant_id,
        project_id=data.project_id,
        cost_center_id=data.cost_center_id,
        source=data.source,
        status=Expense.Status.SUBMITTED if submit else Expense.Status.DRAFT,
    )
    if data.tag_ids:
        expense.tags.set(data.tag_ids)
    if data.split_method == Split.Method.EXACT:
        if not data.exact_amounts:
            raise ExpenseError("Exact splits require exact_amounts.")
        create_exact_splits(expense, data.exact_amounts)
        split_count = len(data.exact_amounts)
    else:
        participants = data.participant_ids or [data.payer_id]
        replace_splits(expense, data.split_method, participants, data.shares)
        split_count = len(set(participants))
    # Resolve the creator once and reuse it for ledger posting + activation
    # tracking (avoids a second identical User lookup on the submit hot path).
    creator = actor_id_to_user(data.created_by_id)
    if submit:
        from apps.core.services.approvals_chain import build_approval_chain
        from apps.core.services.money_depth import assert_period_open

        assert_period_open(expense.context, expense.date)
        evaluate_submission_policy(expense)
        post_expense_ledger(expense, creator)
        detect_duplicates(expense)
        check_over_budget(expense)
        build_approval_chain(expense)
    AuditLog.objects.create(
        actor_id=data.created_by_id,
        context=data.context,
        action="expense.created",
        object_type="Expense",
        object_id=str(expense.id),
        metadata={"status": expense.status},
    )
    OutboxEvent.objects.create(
        topic="expense.submitted" if submit else "expense.created",
        payload={"expense_id": expense.id, "context_id": data.context.id},
        idempotency_key=f"expense.created:{expense.id}",
    )
    from apps.core.services.growth import track

    track(creator, "first_expense")
    if split_count > 1:
        track(creator, "first_split")
    return expense


def actor_id_to_user(user_id: int):
    from django.contrib.auth import get_user_model

    return get_user_model().objects.get(pk=user_id)


@transaction.atomic
def submit_expense(expense: Expense, actor) -> Expense:
    ensure_context_member(expense.context, actor.id)
    require_creator_or_admin(expense, actor)
    # Lock the row so two concurrent submits cannot both pass the status check
    # and double-post the ledger.
    expense = Expense.objects.select_for_update().get(pk=expense.pk)
    if expense.status != Expense.Status.DRAFT:
        raise ExpenseError("Only draft expenses can be submitted.")
    from apps.core.services.approvals_chain import build_approval_chain
    from apps.core.services.money_depth import assert_period_open

    assert_period_open(expense.context, expense.date)
    evaluate_submission_policy(expense)
    expense.status = Expense.Status.SUBMITTED
    expense.save(update_fields=["status", "updated_at"])
    post_expense_ledger(expense, actor)
    detect_duplicates(expense)
    check_over_budget(expense)
    build_approval_chain(expense)
    AuditLog.objects.create(
        actor=actor,
        context=expense.context,
        action="expense.submitted",
        object_type="Expense",
        object_id=str(expense.id),
    )
    OutboxEvent.objects.create(
        topic="expense.submitted",
        payload={"expense_id": expense.id, "context_id": expense.context_id},
        idempotency_key=f"expense.submitted:{expense.id}",
    )
    return expense


@transaction.atomic
def resubmit_expense(expense: Expense, actor) -> Expense:
    """Return a NEEDS_INFO expense to SUBMITTED after the submitter supplies the
    requested information. Re-evaluates policy; ledger is already posted from the
    original submission, so it is not re-posted."""
    ensure_context_member(expense.context, actor.id)
    expense = Expense.objects.select_for_update().get(pk=expense.pk)
    if expense.created_by_id != actor.id:
        raise PermissionError("Only the submitter can resubmit an expense.")
    if expense.status != Expense.Status.NEEDS_INFO:
        raise ExpenseError("Only expenses awaiting information can be resubmitted.")
    from apps.core.services.approvals_chain import reset_approval_chain
    from apps.core.services.money_depth import assert_period_open

    assert_period_open(expense.context, expense.date)
    evaluate_submission_policy(expense)
    expense.status = Expense.Status.SUBMITTED
    expense.save(update_fields=["status", "updated_at"])
    reset_approval_chain(expense)
    AuditLog.objects.create(
        actor=actor,
        context=expense.context,
        action="expense.resubmitted",
        object_type="Expense",
        object_id=str(expense.id),
    )
    OutboxEvent.objects.create(
        topic="expense.submitted",
        payload={"expense_id": expense.id, "context_id": expense.context_id},
        idempotency_key=f"expense.resubmitted:{expense.id}:{timezone.now().timestamp()}",
    )
    return expense


EDITABLE_FIELDS = {
    "description",
    "memo",
    "amount",
    "currency",
    "date",
    "category_id",
    "merchant_id",
    "project_id",
    "cost_center_id",
}


@transaction.atomic
def update_expense(expense: Expense, actor, changes: dict) -> Expense:
    """Edit a DRAFT expense through the service layer (never via raw PATCH).

    Posted expenses are immutable — corrections go through void/reversal. The
    context and payer are immutable; money changes re-run conversion and splits.
    """
    ensure_context_member(expense.context, actor.id)
    require_creator_or_admin(expense, actor)
    expense = Expense.objects.select_for_update().get(pk=expense.pk)
    if expense.status != Expense.Status.DRAFT:
        raise ExpenseError("Only draft expenses can be edited; posted expenses must be voided/reversed.")

    validate_expense_dimensions(
        expense.context,
        category_id=changes.get("category_id"),
        merchant_id=changes.get("merchant_id"),
        project_id=changes.get("project_id"),
        cost_center_id=changes.get("cost_center_id"),
        tag_ids=changes.get("tag_ids"),
    )

    money_changed = False
    for field in ("description", "memo", "category_id", "merchant_id", "project_id", "cost_center_id"):
        if field in changes:
            setattr(expense, field, changes[field])
    if "amount" in changes or "currency" in changes or "date" in changes:
        money_changed = True
        amount = as_decimal(changes.get("amount", expense.original_amount))
        currency = (changes.get("currency", expense.original_currency)).upper()
        exp_date = changes.get("date", expense.date)
        converted, rate = convert(amount, currency, expense.context.base_currency, exp_date)
        _validate_amounts(amount, converted)
        expense.original_amount = amount
        expense.original_currency = currency
        expense.date = exp_date
        expense.fx_rate = quantize_fx(rate)
        expense.converted_amount = converted
        expense.fx_rate_date = exp_date
    expense.save()
    if "tag_ids" in changes and changes["tag_ids"] is not None:
        expense.tags.set(changes["tag_ids"])

    # Re-allocate splits if the money changed or the participants/method changed.
    participants = changes.get("participant_ids")
    method = changes.get("split_method")
    if money_changed or participants is not None or method is not None:
        method = method or (expense.splits.first().method if expense.splits.exists() else Split.Method.EQUAL)
        participants = (
            participants or list(expense.splits.values_list("participant_id", flat=True)) or [expense.payer_id]
        )
        if method == Split.Method.EXACT and changes.get("exact_amounts"):
            create_exact_splits(expense, changes["exact_amounts"])
        else:
            replace_splits(expense, method, participants, changes.get("shares"))
    AuditLog.objects.create(
        actor=actor,
        context=expense.context,
        action="expense.updated",
        object_type="Expense",
        object_id=str(expense.id),
        metadata={"fields": sorted(changes.keys())},
    )
    return expense


@transaction.atomic
def discard_draft(expense: Expense, actor) -> None:
    """Hard-delete a DRAFT expense (no ledger entries exist yet). Posted
    expenses can never be deleted — they are voided/reversed (spec §28.1)."""
    ensure_context_member(expense.context, actor.id)
    require_creator_or_admin(expense, actor)
    expense = Expense.objects.select_for_update().get(pk=expense.pk)
    if expense.status != Expense.Status.DRAFT:
        raise ExpenseError("Only draft expenses can be discarded; posted expenses must be voided.")
    AuditLog.objects.create(
        actor=actor,
        context=expense.context,
        action="expense.discarded",
        object_type="Expense",
        object_id=str(expense.id),
    )
    expense.delete()


VOIDABLE_STATUSES = {Expense.Status.SUBMITTED, Expense.Status.APPROVED, Expense.Status.NEEDS_INFO}


@transaction.atomic
def void_expense(expense: Expense, actor, reason: str) -> Expense:
    ensure_context_member(expense.context, actor.id)
    require_creator_or_admin(expense, actor)
    expense = Expense.objects.select_for_update().get(pk=expense.pk)
    if expense.status == Expense.Status.VOIDED:
        return expense
    if expense.status not in VOIDABLE_STATUSES:
        raise ExpenseError("Only submitted, needs-info, or approved (unpaid) expenses can be voided.")
    from apps.core.models import Payment

    if Payment.objects.filter(source_type="Expense", source_id=str(expense.id)).exclude(
        status=Payment.Status.FAILED
    ).exists():
        raise ExpenseError("Cannot void an expense with a pending or succeeded gateway payment.")
    from apps.core.services.workflows import _cancel_pending_approval_steps

    _cancel_pending_approval_steps(expense, actor)
    reverse_source(expense.context, "Expense", str(expense.id), actor)
    expense.status = Expense.Status.VOIDED
    expense.void_reason = reason
    expense.voided_at = timezone.now()
    expense.save(update_fields=["status", "void_reason", "voided_at", "updated_at"])
    AuditLog.objects.create(
        actor=actor,
        context=expense.context,
        action="expense.voided",
        object_type="Expense",
        object_id=str(expense.id),
        metadata={"reason": reason},
    )
    return expense
