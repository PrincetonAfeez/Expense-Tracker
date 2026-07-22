"""Authorization and access-control helpers."""

from __future__ import annotations

from apps.core.models import Context, Expense, Membership, Organization, OrganizationMembership

ADMIN_ROLES = {
    Membership.Role.OWNER,
    Membership.Role.ADMIN,
    Membership.Role.FINANCE,
}

ORG_ADMIN_ROLES = {
    OrganizationMembership.Role.OWNER,
    OrganizationMembership.Role.ADMIN,
    OrganizationMembership.Role.FINANCE,
}

APPROVER_ROLES = {
    Membership.Role.APPROVER,
    Membership.Role.FINANCE,
    Membership.Role.ADMIN,
    Membership.Role.OWNER,
}


def membership(context: Context, user_id: int) -> Membership | None:
    return Membership.objects.filter(context=context, user_id=user_id, state=Membership.State.ACTIVE).first()


def has_admin_role(context: Context, user_id: int) -> bool:
    m = membership(context, user_id)
    return m is not None and m.role in ADMIN_ROLES


def has_owner_role(context: Context, user_id: int) -> bool:
    m = membership(context, user_id)
    return m is not None and m.role == Membership.Role.OWNER


def require_admin(context: Context, user_id: int) -> None:
    if not has_admin_role(context, user_id):
        raise PermissionError("Only owner/admin/finance roles may perform this action.")


def require_creator_or_admin(expense: Expense, actor) -> None:
    if expense.created_by_id == actor.id:
        return
    if has_admin_role(expense.context, actor.id):
        return
    raise PermissionError("Only the expense creator or an admin may perform this action.")


def require_org_admin(user, organization: Organization) -> None:
    if user.is_superuser:
        return
    m = OrganizationMembership.objects.filter(
        organization=organization, user=user, state=OrganizationMembership.State.ACTIVE
    ).first()
    if m is None or m.role not in ORG_ADMIN_ROLES:
        raise PermissionError("Only organization owner/admin/finance may perform this action.")


def settlement_policy_for(context: Context) -> str:
    shared = getattr(context, "shared_group", None)
    if shared is not None:
        return shared.settlement_policy or "members_can_record"
    return "members_can_record"


def assert_settlement_recording_allowed(context: Context, actor_id: int, payer_id: int) -> None:
    """Enforce group settlement policy for who may record a settlement."""
    policy = settlement_policy_for(context)
    if policy == "members_can_record":
        return
    if policy == "payer_only":
        if actor_id == payer_id or has_admin_role(context, actor_id):
            return
        raise PermissionError("This context only allows the payer or an admin to record settlements.")
    if policy == "admin_only":
        require_admin(context, actor_id)
        return
    raise PermissionError(f"Unknown settlement policy: {policy}")


def assert_gateway_settle_actor(context: Context, actor_id: int, payer_id: int) -> None:
    """Gateway-backed settle-up must be initiated by the payer or an admin."""
    if actor_id == payer_id or has_admin_role(context, actor_id):
        return
    raise PermissionError("Only the payer or an admin may initiate a gateway settle-up payment.")


def assert_membership_role_change(
    actor, context: Context, role: str, *, target_membership: Membership | None = None, removing: bool = False
) -> None:
    """Guard owner promotion/demotion and last-owner removal."""
    if role == Membership.Role.OWNER and not has_owner_role(context, actor.id) and not getattr(actor, "is_superuser", False):
        raise PermissionError("Only an existing owner may assign the owner role.")
    if target_membership and target_membership.role == Membership.Role.OWNER:
        active_owners = Membership.objects.filter(
            context=context, role=Membership.Role.OWNER, state=Membership.State.ACTIVE
        ).count()
        if active_owners <= 1 and (
            removing or role != Membership.Role.OWNER or target_membership.state == Membership.State.REMOVED
        ):
            raise PermissionError("Cannot remove or demote the last active owner.")


def can_approve_expense(user, expense: Expense) -> bool:
    """True when the user may approve/reject the expense (role or assigned step)."""
    from apps.core.models import ApprovalStep
    from apps.core.services.approvals_chain import next_pending_step

    m = membership(expense.context, user.id)
    if m is None:
        return False
    if expense.created_by_id == user.id:
        return False
    step = next_pending_step(expense)
    if step is not None:
        from apps.core.services.approvals_chain import _authorized

        return _authorized(step, user, expense)
    return m.role in APPROVER_ROLES
