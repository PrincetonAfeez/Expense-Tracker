"""Support tooling and helpdesk helpers."""

from __future__ import annotations

from apps.core.models import (
    ApprovalTransition,
    AuditLog,
    Context,
    Expense,
    OrganizationMembership,
    SupportAccessLog,
)


class SupportAccessDenied(PermissionError):
    pass


class SupportTargetNotFound(LookupError):
    pass


def _support_org_ids(actor) -> set[int]:
    return set(
        OrganizationMembership.objects.filter(
            user=actor,
            role=OrganizationMembership.Role.SUPPORT_READONLY,
            state=OrganizationMembership.State.ACTIVE,
        ).values_list("organization_id", flat=True)
    )


def _require_support(actor) -> set[int] | None:
    """Return the set of organization ids the actor may support, or None for a
    superuser (all). Raises if the actor has no support access at all."""
    if actor.is_superuser:
        return None
    org_ids = _support_org_ids(actor)
    if not org_ids:
        raise SupportAccessDenied("Support console access requires a support_readonly org role.")
    return org_ids


def _log(actor, target_type: str, target_id: str, action: str, reason: str) -> None:
    SupportAccessLog.objects.create(
        actor=actor, target_type=target_type, target_id=str(target_id), action=action, reason=reason
    )


def expense_timeline(actor, expense_id: int, reason: str) -> dict:
    """Read-only, audited support lookup of an expense's workflow timeline.

    Support users never mutate financial data, every access is logged, and a
    support user may only inspect expenses within organizations they support
    (superusers may inspect any). Raises SupportTargetNotFound when the expense
    is absent or out of the actor's support scope.
    """
    org_ids = _require_support(actor)
    if not reason.strip():
        raise ValueError("A reason is required for support access.")
    expense = Expense.objects.select_related("context", "payer").filter(pk=expense_id).first()
    if expense is not None and org_ids is not None:
        in_scope = Context.objects.filter(
            pk=expense.context_id, business_unit__workspace__organization_id__in=org_ids
        ).exists()
        if not in_scope:
            expense = None
    if expense is None:
        # Log the denied attempt too, then signal not-found (avoids leaking existence).
        _log(actor, "Expense", expense_id, "support.expense_timeline.denied", reason)
        raise SupportTargetNotFound("Expense not found or outside your support scope.")
    _log(actor, "Expense", expense_id, "support.expense_timeline", reason)
    transitions = list(
        ApprovalTransition.objects.filter(expense=expense)
        .order_by("id")
        .values("from_status", "to_status", "actor_id", "created_at")
    )
    audits = list(
        AuditLog.objects.filter(object_type="Expense", object_id=str(expense_id))
        .order_by("id")
        .values("action", "actor_id", "created_at")
    )
    return {
        "expense": {
            "id": expense.id,
            "status": expense.status,
            "context": expense.context.name,
            "converted_amount": str(expense.converted_amount),
            "base_currency": expense.context_base_currency,
        },
        "transitions": transitions,
        "audit": audits,
    }
