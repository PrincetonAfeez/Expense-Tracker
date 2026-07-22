"""Multi-step expense approval chain logic."""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from apps.core.models import ApprovalRule, ApprovalStep, ApproverDelegation, Expense, Membership


def build_approval_chain(expense: Expense) -> list[ApprovalStep]:
    """Materialize the ordered approval steps for an expense from the context's
    ApprovalRules (amount/category conditions). No rules → no chain (falls back
    to single-step approve())."""
    rules = ApprovalRule.objects.filter(context=expense.context, active=True).filter(
        min_amount__lte=expense.converted_amount
    )
    steps = []
    order = 1
    for rule in rules.order_by("order", "id"):
        if rule.category_id and rule.category_id != expense.category_id:
            continue
        step, created = ApprovalStep.objects.get_or_create(
            expense=expense,
            order=order,
            defaults={"approver_role": rule.approver_role, "approver_user": rule.approver_user},
        )
        if created:
            steps.append(step)
        order += 1
    return steps


def reset_approval_chain(expense: Expense) -> list[ApprovalStep]:
    """Drop and rebuild approval steps (e.g. after resubmit from NEEDS_INFO)."""
    expense.approval_steps.all().delete()
    return build_approval_chain(expense)


def next_pending_step(expense: Expense) -> ApprovalStep | None:
    return expense.approval_steps.filter(status=ApprovalStep.Status.PENDING).order_by("order").first()


def _has_role(expense: Expense, user_id: int, allowed_roles: set[str]) -> bool:
    membership = Membership.objects.filter(
        context=expense.context, user_id=user_id, state=Membership.State.ACTIVE
    ).first()
    return membership is not None and membership.role in allowed_roles


def _resolve_step_approver(expense: Expense, step: ApprovalStep, actor):
    """Return delegated_by when acting via delegation, else None."""
    if Membership.objects.filter(context=expense.context, user=actor, state=Membership.State.ACTIVE).first() is None:
        raise PermissionError("Actor is not an active member of this context.")
    if step.approver_user_id and step.approver_user_id == actor.id:
        return None
    if step.approver_role and _has_role(expense, actor.id, {step.approver_role}):
        return None
    now = timezone.now()
    for delegation in ApproverDelegation.objects.filter(
        context=expense.context, delegate=actor, revoked_at__isnull=True, starts_at__lte=now, ends_at__gte=now
    ).select_related("delegator"):
        delegator = delegation.delegator
        if step.approver_user_id and delegator.id == step.approver_user_id:
            return delegator
        if step.approver_role and _has_role(expense, delegator.id, {step.approver_role}):
            return delegator
    raise PermissionError("You are not the assigned approver for this step.")


@transaction.atomic
def approve_step(expense: Expense, actor) -> dict:
    """Approve the current pending step. When the final step is approved, the
    expense transitions to APPROVED. Segregation of duties still applies."""
    from apps.core.services.workflows import TransitionError, _transition

    expense = Expense.objects.select_for_update().get(pk=expense.pk)
    if expense.status != Expense.Status.SUBMITTED:
        raise TransitionError("Approval steps can only be acted on while the expense is submitted.")
    step = next_pending_step(expense)
    if step is None:
        raise TransitionError("No pending approval step.")
    if expense.created_by_id == actor.id:
        raise PermissionError("Segregation of duties: approver cannot be the submitter.")
    delegated_by = _resolve_step_approver(expense, step, actor)
    step.status = ApprovalStep.Status.APPROVED
    step.acted_by = actor
    step.acted_at = timezone.now()
    step.save(update_fields=["status", "acted_by", "acted_at", "updated_at"])

    remaining = next_pending_step(expense)
    if remaining is None:
        _transition(expense, actor, Expense.Status.APPROVED, delegated_by=delegated_by)
        return {"step": step.order, "final": True, "status": expense.status}
    return {"step": step.order, "final": False, "next_step": remaining.order}


def _authorized(step: ApprovalStep, actor, expense: Expense) -> bool:
    """Used by can_approve_expense selectors."""
    try:
        _resolve_step_approver(expense, step, actor)
        return True
    except PermissionError:
        return False
