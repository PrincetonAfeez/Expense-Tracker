"""Compliance and policy-related services."""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from apps.core.models import APIToken, AuditLog, ExportJob, Membership


@transaction.atomic
def anonymize_user(user, actor=None) -> None:
    """GDPR erasure: scrub PII while preserving the immutable ledger and audit
    trail under an anonymized identity (financial records must be retained)."""
    uid = user.id
    user.username = f"deleted_user_{uid}"
    user.email = ""
    user.first_name = ""
    user.last_name = ""
    user.set_unusable_password()
    user.is_active = False
    user.save()
    APIToken.objects.filter(user=user, revoked_at__isnull=True).update(revoked_at=timezone.now())
    Membership.objects.filter(user=user).exclude(state=Membership.State.REMOVED).update(state=Membership.State.REMOVED)

    # Scrub free-text PII the user authored (the ledger keeps its pseudonymous
    # account_ref; monetary records are retained). Receipt blobs are deleted.
    from django.db.models import Q

    from apps.core.models import Expense, Receipt

    Expense.objects.filter(Q(payer=user) | Q(created_by=user)).update(description="[redacted]", memo="")
    for receipt in Receipt.objects.filter(uploaded_by=user, deleted_at__isnull=True):
        try:
            receipt.file.delete(save=False)
        except Exception:  # pragma: no cover - storage best-effort
            pass
        receipt.original_filename = "[redacted]"
        receipt.deleted_at = timezone.now()
        receipt.save(update_fields=["original_filename", "deleted_at", "updated_at"])

    AuditLog.objects.create(
        actor=actor or user,
        action="user.anonymized",
        object_type="User",
        object_id=str(uid),
        metadata={"reason": "gdpr_erasure"},
    )


def export_user_data(user) -> ExportJob:
    """Create + generate a GDPR data export of everything tied to the user."""
    from apps.core.services.exports import generate_export

    job = ExportJob.objects.create(
        requested_by=user, export_type=ExportJob.Type.USER_DATA, status=ExportJob.Status.QUEUED
    )
    return generate_export(job)


def access_review(organization) -> dict:
    """SOC2-style access review: who has what role across the org's contexts."""
    from apps.core.models import Context, OrganizationMembership

    contexts = Context.objects.filter(business_unit__workspace__organization=organization)
    context_roles = list(
        Membership.objects.filter(context__in=contexts, state=Membership.State.ACTIVE)
        .values("context__name", "user__username", "role")
        .order_by("context__name", "role")
    )
    org_roles = list(
        OrganizationMembership.objects.filter(
            organization=organization, state=OrganizationMembership.State.ACTIVE
        ).values("user__username", "role")
    )
    return {"org_roles": org_roles, "context_roles": context_roles}
