"""Billing and subscription business logic."""

from __future__ import annotations

from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from apps.core.models import (
    AuditLog,
    BusinessUnit,
    Context,
    Invoice,
    Organization,
    OutboxEvent,
    Plan,
    Subscription,
)
from apps.core.services.payment_gateway import get_payment_gateway

# Feature flags gated by plan.
FEATURES = {
    "receipts_ocr",
    "bank_feed",
    "advanced_analytics",
    "approvals",
    "accounting_sync",
    "payouts",
    "webhooks",
    "sso",
    "cards",
}

# Default plan catalogue (PLG ladder: free personal/group → paid business).
PLAN_CATALOG = [
    {"code": "free", "name": "Free", "price_cents": 0, "seat_limit": 5, "features": ["api_tokens"]},
    {
        "code": "pro",
        "name": "Pro",
        "price_cents": 900,
        "seat_limit": 10,
        "features": ["api_tokens", "receipts_ocr", "bank_feed", "advanced_analytics"],
    },
    {
        "code": "business",
        "name": "Business",
        "price_cents": 2900,
        "seat_limit": 100,
        "features": [
            "api_tokens",
            "receipts_ocr",
            "bank_feed",
            "advanced_analytics",
            "approvals",
            "accounting_sync",
            "payouts",
            "webhooks",
        ],
    },
    {
        "code": "enterprise",
        "name": "Enterprise",
        "price_cents": 9900,
        "seat_limit": None,
        "features": [
            "api_tokens",
            "receipts_ocr",
            "bank_feed",
            "advanced_analytics",
            "approvals",
            "accounting_sync",
            "payouts",
            "webhooks",
            "sso",
            "cards",
        ],
    },
]


def ensure_plans() -> None:
    for spec in PLAN_CATALOG:
        Plan.objects.update_or_create(
            code=spec["code"],
            defaults={
                "name": spec["name"],
                "price_cents": spec["price_cents"],
                "seat_limit": spec["seat_limit"],
                "features": spec["features"],
                "is_active": True,
            },
        )


def _free_plan() -> Plan:
    ensure_plans()
    return Plan.objects.get(code="free")


def plan_for_context(context: Context) -> Plan:
    """Business contexts inherit their organization's plan; personal/group
    contexts are on the free plan."""
    if context.type == Context.Type.BUSINESS:
        bu = BusinessUnit.objects.filter(context=context).select_related("workspace__organization").first()
        if bu:
            sub = Subscription.objects.filter(organization=bu.workspace.organization).select_related("plan").first()
            if sub and sub.is_current:
                return sub.plan
    return _free_plan()


class FeatureRequired(PermissionError):
    """Raised when a plan-gated feature is used without entitlement. Carries the
    feature and the minimum plan so the API can surface an upgrade prompt."""

    def __init__(self, feature: str):
        self.feature = feature
        self.min_plan = min_plan_for(feature)
        super().__init__(f"Your plan does not include '{feature}'. Upgrade to '{self.min_plan}' to enable it.")


def min_plan_for(feature: str) -> str | None:
    for spec in PLAN_CATALOG:
        if feature in spec["features"]:
            return spec["code"]
    return None


def has_feature(context: Context, feature: str) -> bool:
    return feature in (plan_for_context(context).features or [])


def require_feature(context: Context, feature: str) -> None:
    if not has_feature(context, feature):
        raise FeatureRequired(feature)


@transaction.atomic
def subscribe(organization: Organization, plan_code: str, actor, trial_days: int = 14) -> Subscription:
    ensure_plans()
    plan = Plan.objects.get(code=plan_code, is_active=True)
    gateway = get_payment_gateway()
    customer_ref = gateway.create_customer(organization.name, getattr(actor, "email", ""))
    result = gateway.create_subscription(customer_ref, plan.code, trial_days=trial_days)
    now = timezone.now()
    sub, _ = Subscription.objects.update_or_create(
        organization=organization,
        defaults={
            "plan": plan,
            "status": Subscription.Status.TRIALING if trial_days else Subscription.Status.ACTIVE,
            "trial_end": now + timedelta(days=trial_days) if trial_days else None,
            "current_period_start": now,
            "current_period_end": now + timedelta(days=30),
            "canceled_at": None,
            "gateway_customer_id": customer_ref,
            "gateway_subscription_id": result.ref,
        },
    )
    AuditLog.objects.create(
        actor=actor,
        action="subscription.created",
        object_type="Subscription",
        object_id=str(sub.id),
        metadata={"plan": plan.code, "trial_days": trial_days},
    )
    OutboxEvent.objects.create(
        topic="subscription.created",
        payload={"organization_id": organization.id, "plan": plan.code},
        idempotency_key=f"subscription.created:{sub.id}:{plan.code}",
    )
    return sub


@transaction.atomic
def change_plan(subscription: Subscription, plan_code: str, actor) -> Subscription:
    plan = Plan.objects.get(code=plan_code, is_active=True)
    subscription.plan = plan
    subscription.status = Subscription.Status.ACTIVE
    subscription.save(update_fields=["plan", "status", "updated_at"])
    AuditLog.objects.create(
        actor=actor,
        action="subscription.changed",
        object_type="Subscription",
        object_id=str(subscription.id),
        metadata={"plan": plan.code},
    )
    return subscription


@transaction.atomic
def cancel_subscription(subscription: Subscription, actor) -> Subscription:
    get_payment_gateway().cancel_subscription(subscription.gateway_subscription_id)
    subscription.status = Subscription.Status.CANCELED
    subscription.canceled_at = timezone.now()
    subscription.save(update_fields=["status", "canceled_at", "updated_at"])
    AuditLog.objects.create(
        actor=actor, action="subscription.canceled", object_type="Subscription", object_id=str(subscription.id)
    )
    return subscription


@transaction.atomic
def issue_invoice(subscription: Subscription) -> Invoice:
    """Charge the subscription for one period via the gateway and record an
    invoice. Idempotent per current period."""
    now = timezone.now()
    period_end = subscription.current_period_end or now
    invoice, created = Invoice.objects.get_or_create(
        subscription=subscription,
        period_start=subscription.current_period_start,
        period_end=period_end,
        defaults={"amount_cents": subscription.plan.price_cents, "currency": subscription.plan.currency},
    )
    if not created or invoice.status == Invoice.Status.PAID:
        return invoice
    from decimal import Decimal

    gateway = get_payment_gateway()
    result = gateway.charge(
        subscription.gateway_customer_id,
        Decimal(subscription.plan.price_cents) / Decimal(100),
        subscription.plan.currency,
        description=f"{subscription.plan.name} subscription",
    )
    invoice.gateway_invoice_id = result.ref
    invoice.issued_at = now
    if result.ok:
        invoice.status = Invoice.Status.PAID
        invoice.paid_at = now
        subscription.status = Subscription.Status.ACTIVE
    else:
        invoice.status = Invoice.Status.OPEN
        subscription.status = Subscription.Status.PAST_DUE
    invoice.save()
    subscription.save(update_fields=["status", "updated_at"])
    return invoice
