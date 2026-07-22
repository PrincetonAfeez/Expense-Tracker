"""Growth, referral, and PLG services."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from apps.core.models import (
    AccountCredit,
    ActivationEvent,
    Context,
    GuestSettleLink,
    Merchant,
    Referral,
    VendorDirectory,
)

# Ordered activation funnel milestones.
FUNNEL = ["signup", "first_expense", "first_split", "first_receipt", "first_settle"]


def track(user, event: str, **metadata) -> None:
    """Record the first time a user reaches an activation milestone (idempotent)."""
    if user is None or not getattr(user, "id", None):
        return
    ActivationEvent.objects.get_or_create(user=user, event=event, defaults={"metadata": metadata})


def funnel_counts() -> dict:
    counts = {e: ActivationEvent.objects.filter(event=e).values("user").distinct().count() for e in FUNNEL}
    return counts


# ---- referrals -------------------------------------------------------------


def get_or_create_referral_code(user) -> Referral:
    ref, _ = Referral.objects.get_or_create(referrer=user, referred_user__isnull=True, defaults={})
    return ref


@transaction.atomic
def apply_referral(code: str, new_user) -> AccountCredit | None:
    """On signup with a referral code, credit both referrer and referee."""
    ref = Referral.objects.select_for_update().filter(code=code, status=Referral.Status.PENDING).first()
    if ref is None or ref.referrer_id == new_user.id:
        return None
    ref.referred_user = new_user
    ref.status = Referral.Status.CONVERTED
    ref.converted_at = timezone.now()
    ref.save(update_fields=["referred_user", "status", "converted_at", "updated_at"])
    AccountCredit.objects.create(user=ref.referrer, amount_cents=ref.reward_cents, reason="referral_referrer")
    return AccountCredit.objects.create(user=new_user, amount_cents=ref.reward_cents, reason="referral_referee")


# ---- guest settle (no-account magic link) ----------------------------------


@transaction.atomic
def create_guest_settle_link(context: Context, payer, payee, amount: Decimal, currency: str, actor) -> GuestSettleLink:
    from apps.core.services.expenses import ensure_context_member

    ensure_context_member(context, actor.id)
    for user in (payer, payee):
        ensure_context_member(context, user.id)
    amount = Decimal(str(amount))
    if amount <= 0:
        raise ValueError("Guest settle amount must be positive.")
    return GuestSettleLink.objects.create(
        context=context,
        payer=payer,
        payee=payee,
        amount=amount,
        currency=currency.upper(),
        expires_at=timezone.now() + timedelta(days=7),
    )


@transaction.atomic
def redeem_guest_settle_link(token: str):
    """Settle a debt via a magic link WITHOUT the payer logging in — removes the
    #1 friction in the PLG settle loop. Runs the same gateway-backed settlement."""
    from apps.core.services.pay import settle_up

    link = GuestSettleLink.objects.select_for_update().filter(token=token).first()
    if link is None or link.status != GuestSettleLink.Status.PENDING:
        raise ValueError("Settle link not found or already used.")
    if link.expires_at and link.expires_at < timezone.now():
        link.status = GuestSettleLink.Status.EXPIRED
        link.save(update_fields=["status", "updated_at"])
        raise ValueError("Settle link has expired.")
    payment = settle_up(link.context, link.payer_id, link.payee_id, link.amount, link.currency, link.payer)
    link.status = GuestSettleLink.Status.SETTLED
    link.settled_at = timezone.now()
    link.save(update_fields=["status", "settled_at", "updated_at"])
    track(link.payer, "first_settle")
    return payment


# ---- network-effect vendor directory ---------------------------------------


def learn_vendor(merchant: Merchant) -> VendorDirectory:
    """Aggregate a normalized merchant into the cross-tenant vendor directory,
    a data asset that improves normalization/categorization as usage grows."""
    entry, created = VendorDirectory.objects.get_or_create(
        normalized_name=merchant.normalized_name,
        defaults={
            "canonical_name": merchant.raw_name[:180],
            "domain": merchant.domain,
            "default_category_name": (merchant.default_category.name if merchant.default_category_id else ""),
            "occurrences": 1,
        },
    )
    if not created:
        entry.occurrences += 1
        if not entry.domain and merchant.domain:
            entry.domain = merchant.domain
        entry.save(update_fields=["occurrences", "domain", "updated_at"])
    return entry


def suggest_vendor(normalized_name: str) -> VendorDirectory | None:
    return VendorDirectory.objects.filter(normalized_name=normalized_name).first()
