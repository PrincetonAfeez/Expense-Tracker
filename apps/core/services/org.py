"""Organization lifecycle and settings services."""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from apps.core.models import Context, Organization, OrganizationMembership


@transaction.atomic
def delete_organization(organization: Organization, actor) -> Organization:
    """Tenant deletion (tombstone). Financial records of record (ledger, audit
    log, invoices) are retained for compliance, but the tenant is deactivated:
    its status flips to 'deleted', all org + context memberships are removed,
    and every API token minted for org members via marketplace installs is
    revoked. Writes are already blocked once status != 'active' (see
    assert_context_writable), and the org drops out of visible_organizations
    because its memberships are removed."""
    from apps.core.models import AppInstallation, AuditLog, Membership

    now = timezone.now()
    organization.status = "deleted"
    organization.deleted_at = now
    organization.save(update_fields=["status", "deleted_at", "updated_at"])

    contexts = Context.objects.filter(business_unit__workspace__organization=organization)
    Membership.objects.filter(context__in=contexts).exclude(state=Membership.State.REMOVED).update(
        state=Membership.State.REMOVED
    )
    OrganizationMembership.objects.filter(organization=organization).exclude(
        state=OrganizationMembership.State.REMOVED
    ).update(state=OrganizationMembership.State.REMOVED)

    # Revoke credentials minted for installed marketplace apps.
    for inst in AppInstallation.objects.filter(organization=organization).select_related("api_token"):
        if inst.api_token_id and inst.api_token.revoked_at is None:
            inst.api_token.revoked_at = now
            inst.api_token.save(update_fields=["revoked_at", "updated_at"])

    AuditLog.objects.create(
        actor=actor,
        action="organization.deleted",
        object_type="Organization",
        object_id=str(organization.id),
        metadata={"contexts_tombstoned": contexts.count()},
    )
    return organization


def org_role(user, organization: Organization) -> str | None:
    membership = OrganizationMembership.objects.filter(
        organization=organization, user=user, state=OrganizationMembership.State.ACTIVE
    ).first()
    return membership.role if membership else None


def visible_organizations(user):
    if not user.is_authenticated:
        return Organization.objects.none()
    if user.is_superuser:
        return Organization.objects.all()
    return Organization.objects.filter(
        memberships__user=user, memberships__state=OrganizationMembership.State.ACTIVE
    ).distinct()


def business_contexts_for_org_admin(user):
    """Deny-by-default org isolation for the business side: a finance/admin sees
    business contexts only within organizations they belong to. A finance admin
    of org A can never see org B (spec §20.2)."""
    orgs = visible_organizations(user)
    return Context.objects.filter(
        type=Context.Type.BUSINESS,
        business_unit__workspace__organization__in=orgs,
    ).distinct()


def assert_org_access(user, organization: Organization) -> None:
    if user.is_superuser:
        return
    if org_role(user, organization) is None:
        raise PermissionError("Not a member of this organization.")


def assert_context_writable(context: Context) -> None:
    """Block writes to a business context whose owning organization is suspended
    (spec §28.2). No-op for personal/group contexts."""
    if context.type != Context.Type.BUSINESS:
        return
    bu = getattr(context, "business_unit", None)
    if bu is None:
        return
    org = bu.workspace.organization
    if org.status != "active":
        raise PermissionError(f"Organization '{org.name}' is {org.status}; writes are blocked.")
