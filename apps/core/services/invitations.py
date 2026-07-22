"""Organization invitation services."""

from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from apps.core.models import AuditLog, Context, Invitation, Membership, PersonalLedger


class InvitationError(ValueError):
    pass


@transaction.atomic
def invite_member(context: Context, email: str, role: str, invited_by) -> Invitation:
    """Invite an email to a context. If the email already belongs to a user,
    they're notified; either way accepting the token creates the membership."""
    email = email.strip().lower()
    if Membership.objects.filter(context=context, user__email=email, state=Membership.State.ACTIVE).exists():
        raise InvitationError("That email is already an active member.")
    role = (role or Membership.Role.MEMBER).strip().lower()
    valid_roles = {c.value for c in Membership.Role}
    if role not in valid_roles:
        raise InvitationError(f"Invalid role '{role}'. Must be one of: {', '.join(sorted(valid_roles))}")
    invitation = Invitation.objects.create(
        context=context,
        email=email,
        role=role or Membership.Role.MEMBER,
        invited_by=invited_by,
        expires_at=timezone.now() + timedelta(days=14),
    )
    accept_url = f"/invitations/{invitation.token}/accept/"
    send_mail(
        subject=f"You're invited to {context.name}",
        message=f"{getattr(invited_by, 'username', 'Someone')} invited you to {context.name}. " f"Accept: {accept_url}",
        from_email=getattr(settings, "DEFAULT_FROM_EMAIL", "noreply@example.com"),
        recipient_list=[email],
        fail_silently=True,
    )
    AuditLog.objects.create(
        actor=invited_by,
        context=context,
        action="invitation.sent",
        object_type="Invitation",
        object_id=str(invitation.id),
        metadata={"email": email, "role": role},
    )
    return invitation


@transaction.atomic
def accept_invitation(token: str, user) -> Membership:
    invitation = Invitation.objects.select_for_update().filter(token=token).first()
    if invitation is None or invitation.status != Invitation.Status.PENDING:
        raise InvitationError("Invitation not found or already used.")
    if invitation.expires_at and invitation.expires_at < timezone.now():
        invitation.status = Invitation.Status.EXPIRED
        invitation.save(update_fields=["status", "updated_at"])
        raise InvitationError("Invitation has expired.")
    user_email = (getattr(user, "email", "") or "").strip().lower()
    if not user_email or user_email != invitation.email.strip().lower():
        raise InvitationError("This invitation was sent to a different email address.")
    membership, _ = Membership.objects.get_or_create(
        context=invitation.context, user=user, defaults={"role": invitation.role, "state": Membership.State.ACTIVE}
    )
    membership.role = invitation.role
    membership.state = Membership.State.ACTIVE
    membership.save(update_fields=["role", "state", "updated_at"])
    invitation.status = Invitation.Status.ACCEPTED
    invitation.accepted_at = timezone.now()
    invitation.save(update_fields=["status", "accepted_at", "updated_at"])
    AuditLog.objects.create(
        actor=user,
        context=invitation.context,
        action="invitation.accepted",
        object_type="Invitation",
        object_id=str(invitation.id),
    )
    return membership


@transaction.atomic
def revoke_invitation(invitation: Invitation, actor) -> Invitation:
    if invitation.status == Invitation.Status.PENDING:
        invitation.status = Invitation.Status.REVOKED
        invitation.save(update_fields=["status", "updated_at"])
    return invitation


@transaction.atomic
def self_serve_signup(username: str, email: str, password: str, referral_code: str = "") -> tuple:
    """Create a user plus their private personal-ledger context and owner
    membership — the PLG entry point. Honors a referral code."""
    from apps.core.services.growth import apply_referral, track

    User = get_user_model()
    if User.objects.filter(username=username).exists():
        raise InvitationError("That username is taken.")
    user = User.objects.create_user(username=username, email=email.strip().lower())
    user.set_password(password)
    user.save()
    context = Context.objects.create(type=Context.Type.PERSONAL, name=f"{username} Personal", base_currency="USD")
    PersonalLedger.objects.create(context=context, owner=user)
    Membership.objects.create(context=context, user=user, role=Membership.Role.OWNER)
    AuditLog.objects.create(
        actor=user, context=context, action="user.signed_up", object_type="User", object_id=str(user.id)
    )
    track(user, "signup")
    if referral_code:
        apply_referral(referral_code, user)
    return user, context
