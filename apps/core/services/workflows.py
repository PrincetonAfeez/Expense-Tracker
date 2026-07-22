"""Workflow engine and automation services."""

from __future__ import annotations

from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from apps.core.models import (
    ApprovalTransition,
    ApproverDelegation,
    AuditLog,
    Expense,
    Membership,
    OutboxEvent,
    ReimbursementBatch,
)

APPROVER_ROLES = {Membership.Role.APPROVER, Membership.Role.FINANCE, Membership.Role.ADMIN, Membership.Role.OWNER}
REIMBURSER_ROLES = {Membership.Role.FINANCE, Membership.Role.ADMIN, Membership.Role.OWNER}


class TransitionError(ValueError):
    """Invalid state-machine transition (maps to HTTP 409)."""


def _reverse_expense_ledger(expense: Expense, actor) -> None:
    from apps.core.services.ledger import reverse_source

    reverse_source(expense.context, "Expense", str(expense.id), actor)


@transaction.atomic
def approve_expense(expense: Expense, actor) -> Expense:
    """Approve via multi-step chain when steps exist, else single-step approve."""
    from apps.core.services.approvals_chain import approve_step, next_pending_step

    if next_pending_step(expense) is not None:
        approve_step(expense, actor)
        expense.refresh_from_db()
        return expense
    return approve(expense, actor)


def _membership(expense: Expense, user_id: int):
    return Membership.objects.filter(context=expense.context, user_id=user_id, state=Membership.State.ACTIVE).first()


def _has_role(expense: Expense, user_id: int, allowed_roles: set[str]) -> bool:
    membership = _membership(expense, user_id)
    return membership is not None and membership.role in allowed_roles


def _resolve_approver(expense: Expense, actor, allowed_roles: set[str]):
    """Return delegated_by (or None) for an authorized approver.

    The actor may act directly (has the role) or as an active delegate of
    someone who has the role. Returns the delegating user when acting via
    delegation, else None. Raises PermissionError if unauthorized.
    """
    if _membership(expense, actor.id) is None:
        raise PermissionError("Actor is not an active member of this context.")
    if _has_role(expense, actor.id, allowed_roles):
        return None
    now = timezone.now()
    for delegation in ApproverDelegation.objects.filter(
        context=expense.context, delegate=actor, revoked_at__isnull=True, starts_at__lte=now, ends_at__gte=now
    ).select_related("delegator"):
        if _has_role(expense, delegation.delegator_id, allowed_roles):
            return delegation.delegator
    raise PermissionError("Actor's role is not permitted to perform this action.")


def _transition(expense: Expense, actor, to_status: str, reason: str = "", delegated_by=None) -> Expense:
    from_status = expense.status
    expense.status = to_status
    expense.save(update_fields=["status", "updated_at"])
    ApprovalTransition.objects.create(
        expense=expense,
        from_status=from_status,
        to_status=to_status,
        actor=actor,
        delegated_by=delegated_by,
        reason=reason,
    )
    AuditLog.objects.create(
        actor=actor,
        context=expense.context,
        action=f"expense.{to_status}",
        object_type="Expense",
        object_id=str(expense.id),
        metadata={
            "from": from_status,
            "to": to_status,
            "reason": reason,
            "delegated_by": getattr(delegated_by, "id", None),
        },
    )
    OutboxEvent.objects.create(
        topic=f"expense.{to_status}",
        payload={"expense_id": expense.id, "context_id": expense.context_id, "reason": reason},
        idempotency_key=f"expense.{to_status}:{expense.id}:{from_status}",
    )
    return expense


@transaction.atomic
def approve(expense: Expense, actor) -> Expense:
    expense = Expense.objects.select_for_update().get(pk=expense.pk)
    delegated_by = _resolve_approver(expense, actor, APPROVER_ROLES)
    if expense.created_by_id == actor.id:
        raise PermissionError("Segregation of duties: approver cannot be the submitter.")
    if expense.status != Expense.Status.SUBMITTED:
        raise TransitionError("Only submitted expenses can be approved.")
    from apps.core.services.approvals_chain import next_pending_step

    if next_pending_step(expense) is not None:
        raise TransitionError(
            "This expense has a multi-step approval chain; use approve-step instead of approve."
        )
    return _transition(expense, actor, Expense.Status.APPROVED, delegated_by=delegated_by)


REJECTABLE_STATUSES = {Expense.Status.SUBMITTED, Expense.Status.NEEDS_INFO}


@transaction.atomic
def reject(expense: Expense, actor, reason: str) -> Expense:
    if not reason.strip():
        raise ValueError("A rejection reason is required.")
    expense = Expense.objects.select_for_update().get(pk=expense.pk)
    delegated_by = _resolve_approver(expense, actor, APPROVER_ROLES)
    if expense.status not in REJECTABLE_STATUSES:
        raise TransitionError("Only submitted or needs-info expenses can be rejected.")
    _reverse_expense_ledger(expense, actor)
    _cancel_pending_approval_steps(expense, actor)
    return _transition(expense, actor, Expense.Status.REJECTED, reason, delegated_by=delegated_by)


@transaction.atomic
def request_more_info(expense: Expense, actor, reason: str) -> Expense:
    if not reason.strip():
        raise ValueError("A reason is required to request more information.")
    expense = Expense.objects.select_for_update().get(pk=expense.pk)
    delegated_by = _resolve_approver(expense, actor, APPROVER_ROLES)
    if expense.status != Expense.Status.SUBMITTED:
        raise TransitionError("Only submitted expenses can be sent back for info.")
    return _transition(expense, actor, Expense.Status.NEEDS_INFO, reason, delegated_by=delegated_by)


@transaction.atomic
def reimburse(expense: Expense, actor, batch: ReimbursementBatch | None = None) -> Expense:
    expense = Expense.objects.select_for_update().get(pk=expense.pk)
    _resolve_approver(expense, actor, REIMBURSER_ROLES)
    if expense.status != Expense.Status.APPROVED:
        raise TransitionError("Only approved expenses can be reimbursed.")
    if expense.approval_transitions.filter(to_status=Expense.Status.APPROVED, actor=actor).exists():
        raise PermissionError("Segregation of duties: reimburser cannot be the approver.")
    if batch is not None:
        expense.reimbursement_batch = batch
        expense.save(update_fields=["reimbursement_batch", "updated_at"])
    return _transition(expense, actor, Expense.Status.REIMBURSED)


@transaction.atomic
def create_reimbursement_batch(context, actor, expense_ids: list[int], currency: str = "USD") -> ReimbursementBatch:
    if not _has_role_ctx(context, actor.id, REIMBURSER_ROLES):
        raise PermissionError("Only finance/admin roles can create reimbursement batches.")
    batch = ReimbursementBatch.objects.create(
        context=context, created_by=actor, currency=currency, status=ReimbursementBatch.Status.DRAFT
    )
    total = Decimal("0.00")
    expenses = list(
        Expense.objects.select_for_update().filter(
            pk__in=expense_ids,
            context=context,
            status=Expense.Status.APPROVED,
            reimbursement_batch__isnull=True,
        )
    )
    found_ids = {e.id for e in expenses}
    missing = [eid for eid in expense_ids if eid not in found_ids]
    if missing:
        raise TransitionError(
            f"Expenses not approved, not in context, or already in a batch: {missing}"
        )
    for expense in expenses:
        expense.reimbursement_batch = batch
        expense.save(update_fields=["reimbursement_batch", "updated_at"])
        total += expense.converted_amount
    batch.total_amount = total
    batch.save(update_fields=["total_amount", "updated_at"])
    AuditLog.objects.create(
        actor=actor,
        context=context,
        action="reimbursement_batch.created",
        object_type="ReimbursementBatch",
        object_id=str(batch.id),
        metadata={"total": str(total), "count": len(expenses)},
    )
    return batch


@transaction.atomic
def mark_batch_paid(batch: ReimbursementBatch, actor) -> ReimbursementBatch:
    if not _has_role_ctx(batch.context, actor.id, REIMBURSER_ROLES):
        raise PermissionError("Only finance/admin roles can mark batches paid.")
    batch = ReimbursementBatch.objects.select_for_update().get(pk=batch.pk)
    if batch.status == ReimbursementBatch.Status.MARKED_PAID:
        return batch
    approved = list(batch.expenses.select_for_update().filter(status=Expense.Status.APPROVED))
    # A batch cannot be marked paid while any item would be blocked by
    # segregation of duties — that would report unpaid expenses as paid.
    blocked = [
        e.id for e in approved if e.approval_transitions.filter(to_status=Expense.Status.APPROVED, actor=actor).exists()
    ]
    if blocked:
        raise TransitionError(
            f"Cannot mark batch paid: expenses {blocked} were approved by you and need a different reimburser."
        )
    for expense in approved:
        _transition(expense, actor, Expense.Status.REIMBURSED)
    batch.status = ReimbursementBatch.Status.MARKED_PAID
    batch.save(update_fields=["status", "updated_at"])
    return batch


def _has_role_ctx(context, user_id: int, allowed_roles: set[str]) -> bool:
    membership = Membership.objects.filter(context=context, user_id=user_id, state=Membership.State.ACTIVE).first()
    return membership is not None and membership.role in allowed_roles


def assert_can_payout(expense: Expense, actor) -> None:
    """Pre-flight finance role + segregation-of-duties before gateway I/O."""
    _resolve_approver(expense, actor, REIMBURSER_ROLES)
    if expense.approval_transitions.filter(to_status=Expense.Status.APPROVED, actor=actor).exists():
        raise PermissionError("Segregation of duties: reimburser cannot be the approver.")


def _cancel_pending_approval_steps(expense: Expense, actor) -> None:
    from apps.core.models import ApprovalStep

    now = timezone.now()
    expense.approval_steps.filter(status=ApprovalStep.Status.PENDING).update(
        status=ApprovalStep.Status.REJECTED,
        acted_by=actor,
        acted_at=now,
        updated_at=now,
    )
