"""Extended domain models for deeper platform features."""

from __future__ import annotations

import secrets
from decimal import Decimal

from django.conf import settings
from django.db import models

from apps.core.models import TimestampedModel

# ---------------------------------------------------------------------------
# Growth loop
# ---------------------------------------------------------------------------


class GuestSettleLink(TimestampedModel):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SETTLED = "settled", "Settled"
        EXPIRED = "expired", "Expired"

    context = models.ForeignKey("Context", on_delete=models.CASCADE, related_name="guest_settle_links")
    payer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="guest_settle_as_payer")
    payee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="guest_settle_as_payee")
    amount = models.DecimalField(max_digits=15, decimal_places=3)
    currency = models.CharField(max_length=3, default="USD")
    token = models.CharField(max_length=64, unique=True, default=secrets.token_urlsafe)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    expires_at = models.DateTimeField(null=True, blank=True)
    settled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="guest_settle_amount_positive"),
        ]


class Referral(TimestampedModel):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        CONVERTED = "converted", "Converted"

    referrer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="referrals_made")
    code = models.CharField(max_length=64, unique=True, default=secrets.token_hex)
    referred_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="referred_by"
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    reward_cents = models.PositiveIntegerField(default=500)
    converted_at = models.DateTimeField(null=True, blank=True)


class AccountCredit(TimestampedModel):
    """Account-level credit (e.g. referral reward) applied against invoices."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="credits")
    amount_cents = models.PositiveIntegerField()
    currency = models.CharField(max_length=3, default="USD")
    reason = models.CharField(max_length=120)
    consumed = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(amount_cents__gt=0), name="account_credit_amount_positive"),
        ]


class ActivationEvent(TimestampedModel):
    """Funnel instrumentation: first time a user hits an activation milestone."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="activation_events")
    event = models.CharField(max_length=60)  # signup, first_expense, first_split, first_settle, first_receipt
    metadata = models.JSONField(default=dict)

    class Meta:
        unique_together = [("user", "event")]
        indexes = [models.Index(fields=["event"])]


class VendorDirectory(TimestampedModel):
    """Cross-tenant normalized vendor catalogue — a network-effect data asset
    that improves normalization/categorization as usage grows."""

    normalized_name = models.CharField(max_length=180, unique=True)
    canonical_name = models.CharField(max_length=180, blank=True)
    domain = models.CharField(max_length=180, blank=True)
    default_category_name = models.CharField(max_length=120, blank=True)
    occurrences = models.PositiveIntegerField(default=0)


# ---------------------------------------------------------------------------
# Intelligence
# ---------------------------------------------------------------------------


class AnomalyFlag(TimestampedModel):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        DISMISSED = "dismissed", "Dismissed"
        CONFIRMED = "confirmed", "Confirmed"

    expense = models.ForeignKey("Expense", on_delete=models.CASCADE, related_name="anomaly_flags")
    code = models.CharField(max_length=60)  # outlier_amount, round_number, weekend, duplicate_like, over_policy
    severity = models.CharField(max_length=16, default="warning")
    detail = models.JSONField(default=dict)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN)
    resolved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        unique_together = [("expense", "code")]
        indexes = [models.Index(fields=["status"])]


# ---------------------------------------------------------------------------
# Money-workflow depth
# ---------------------------------------------------------------------------


class ApprovalRule(TimestampedModel):
    """Conditional approval routing for a business context (evaluated in order)."""

    context = models.ForeignKey("Context", on_delete=models.CASCADE, related_name="approval_rules")
    order = models.PositiveIntegerField(default=1)
    min_amount = models.DecimalField(max_digits=15, decimal_places=3, default=Decimal("0"))
    category = models.ForeignKey("Category", on_delete=models.SET_NULL, null=True, blank=True)
    approver_role = models.CharField(max_length=32, blank=True)  # e.g. approver, finance
    approver_user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["order", "id"]


class ApprovalStep(TimestampedModel):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    expense = models.ForeignKey("Expense", on_delete=models.CASCADE, related_name="approval_steps")
    order = models.PositiveIntegerField()
    approver_role = models.CharField(max_length=32, blank=True)
    approver_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="approval_steps"
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    acted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="acted_steps"
    )
    acted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["order", "id"]
        unique_together = [("expense", "order")]


class SpendRequest(TimestampedModel):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    context = models.ForeignKey("Context", on_delete=models.CASCADE, related_name="spend_requests")
    requester = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="spend_requests")
    amount = models.DecimalField(max_digits=15, decimal_places=3)
    currency = models.CharField(max_length=3, default="USD")
    justification = models.TextField(blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="decided_spend_requests",
    )
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="spend_request_amount_positive"),
        ]


class PurchaseOrder(TimestampedModel):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        MATCHED = "matched", "Matched"
        CLOSED = "closed", "Closed"

    context = models.ForeignKey("Context", on_delete=models.CASCADE, related_name="purchase_orders")
    number = models.CharField(max_length=60)
    vendor_name = models.CharField(max_length=180)
    amount = models.DecimalField(max_digits=15, decimal_places=3)
    currency = models.CharField(max_length=3, default="USD")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    matched_expense = models.ForeignKey(
        "Expense", on_delete=models.SET_NULL, null=True, blank=True, related_name="purchase_orders"
    )

    class Meta:
        unique_together = [("context", "number")]
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="purchase_order_amount_positive"),
        ]


class Card(TimestampedModel):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        FROZEN = "frozen", "Frozen"
        CANCELED = "canceled", "Canceled"

    context = models.ForeignKey("Context", on_delete=models.CASCADE, related_name="cards")
    holder = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="cards")
    last4 = models.CharField(max_length=4, default="0000")
    spend_limit = models.DecimalField(max_digits=15, decimal_places=3, default=Decimal("1000"))
    per_txn_limit = models.DecimalField(max_digits=15, decimal_places=3, default=Decimal("500"))
    blocked_mccs = models.JSONField(default=list)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE)


class CardAuthorization(TimestampedModel):
    class Decision(models.TextChoices):
        APPROVED = "approved", "Approved"
        DECLINED = "declined", "Declined"

    card = models.ForeignKey(Card, on_delete=models.CASCADE, related_name="authorizations")
    amount = models.DecimalField(max_digits=15, decimal_places=3)
    currency = models.CharField(max_length=3, default="USD")
    merchant_name = models.CharField(max_length=180, blank=True)
    mcc = models.CharField(max_length=8, blank=True)
    decision = models.CharField(max_length=16, choices=Decision.choices)
    reason = models.CharField(max_length=120, blank=True)
    matched_expense = models.ForeignKey(
        "Expense", on_delete=models.SET_NULL, null=True, blank=True, related_name="card_authorizations"
    )

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="card_authorization_amount_positive"),
        ]


class AccountingPeriod(TimestampedModel):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        LOCKED = "locked", "Locked"

    context = models.ForeignKey("Context", on_delete=models.CASCADE, related_name="accounting_periods")
    month = models.DateField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN)
    locked_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    locked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = [("context", "month")]


class RateSchedule(TimestampedModel):
    """Mileage (per-km) and per-diem (per-day) rate cards."""

    class Kind(models.TextChoices):
        MILEAGE = "mileage", "Mileage"
        PER_DIEM = "per_diem", "Per diem"

    context = models.ForeignKey(
        "Context", on_delete=models.CASCADE, null=True, blank=True, related_name="rate_schedules"
    )
    kind = models.CharField(max_length=16, choices=Kind.choices)
    location = models.CharField(max_length=120, blank=True)
    currency = models.CharField(max_length=3, default="USD")
    rate = models.DecimalField(max_digits=15, decimal_places=4)
    effective_date = models.DateField()

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(rate__gt=0), name="rate_schedule_rate_positive"),
        ]


# ---------------------------------------------------------------------------
# Trust & compliance
# ---------------------------------------------------------------------------


class EncryptedSecret(TimestampedModel):
    """Envelope-encrypted secret storage. Ciphertext only; plaintext never at
    rest. Keyed by owner so connectors/SSO configs can store credentials safely."""

    owner_type = models.CharField(max_length=80)
    owner_id = models.CharField(max_length=80)
    name = models.CharField(max_length=80)
    ciphertext = models.TextField()

    class Meta:
        unique_together = [("owner_type", "owner_id", "name")]


# ---------------------------------------------------------------------------
# FinOps / SaaS spend
# ---------------------------------------------------------------------------


class SubscriptionSpend(TimestampedModel):
    class Cadence(models.TextChoices):
        WEEKLY = "weekly", "Weekly"
        MONTHLY = "monthly", "Monthly"
        QUARTERLY = "quarterly", "Quarterly"
        ANNUAL = "annual", "Annual"

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        CANCELED = "canceled", "Canceled"
        UNUSED = "unused", "Possibly unused"

    context = models.ForeignKey("Context", on_delete=models.CASCADE, related_name="subscription_spends")
    merchant_name = models.CharField(max_length=180)
    cadence = models.CharField(max_length=16, choices=Cadence.choices, default=Cadence.MONTHLY)
    amount = models.DecimalField(max_digits=15, decimal_places=3)
    currency = models.CharField(max_length=3, default="USD")
    occurrences = models.PositiveIntegerField(default=0)
    last_seen = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE)

    class Meta:
        unique_together = [("context", "merchant_name")]
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="subscription_spend_amount_positive"),
        ]


# ---------------------------------------------------------------------------
# Platform / marketplace
# ---------------------------------------------------------------------------


class MarketplaceApp(TimestampedModel):
    name = models.CharField(max_length=120)
    slug = models.SlugField(unique=True)
    description = models.TextField(blank=True)
    developer = models.CharField(max_length=120, blank=True)
    scopes = models.JSONField(default=list)
    is_public = models.BooleanField(default=True)


class AppInstallation(TimestampedModel):
    app = models.ForeignKey(MarketplaceApp, on_delete=models.CASCADE, related_name="installations")
    organization = models.ForeignKey("Organization", on_delete=models.CASCADE, related_name="app_installations")
    installed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    api_token = models.ForeignKey("APIToken", on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        unique_together = [("app", "organization")]
