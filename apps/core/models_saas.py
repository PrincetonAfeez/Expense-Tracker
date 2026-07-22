"""SaaS-oriented models such as plans and marketplace."""

from __future__ import annotations

import secrets

from django.conf import settings
from django.db import models

from apps.core.models import TimestampedModel

# ---------------------------------------------------------------------------
# Billing & entitlements
# ---------------------------------------------------------------------------


class Plan(TimestampedModel):
    class Interval(models.TextChoices):
        MONTH = "month", "Monthly"
        YEAR = "year", "Yearly"

    code = models.SlugField(unique=True)  # free, pro, business, enterprise
    name = models.CharField(max_length=80)
    price_cents = models.PositiveIntegerField(default=0)
    currency = models.CharField(max_length=3, default="USD")
    interval = models.CharField(max_length=8, choices=Interval.choices, default=Interval.MONTH)
    features = models.JSONField(default=list)  # e.g. ["approvals","cards","accounting_sync","sso"]
    seat_limit = models.PositiveIntegerField(null=True, blank=True)  # null = unlimited
    is_active = models.BooleanField(default=True)

    def __str__(self) -> str:
        return f"{self.name} ({self.code})"


class Subscription(TimestampedModel):
    class Status(models.TextChoices):
        TRIALING = "trialing", "Trialing"
        ACTIVE = "active", "Active"
        PAST_DUE = "past_due", "Past due"
        CANCELED = "canceled", "Canceled"

    organization = models.OneToOneField("Organization", on_delete=models.CASCADE, related_name="subscription")
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.TRIALING)
    trial_end = models.DateTimeField(null=True, blank=True)
    current_period_start = models.DateTimeField(null=True, blank=True)
    current_period_end = models.DateTimeField(null=True, blank=True)
    canceled_at = models.DateTimeField(null=True, blank=True)
    gateway_customer_id = models.CharField(max_length=120, blank=True)
    gateway_subscription_id = models.CharField(max_length=120, blank=True)

    class Meta:
        indexes = [models.Index(fields=["status"])]

    @property
    def is_current(self) -> bool:
        return self.status in {self.Status.TRIALING, self.Status.ACTIVE}


class Invoice(TimestampedModel):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        PAID = "paid", "Paid"
        VOID = "void", "Void"

    subscription = models.ForeignKey(Subscription, on_delete=models.CASCADE, related_name="invoices")
    amount_cents = models.PositiveIntegerField(default=0)
    currency = models.CharField(max_length=3, default="USD")
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.OPEN)
    period_start = models.DateTimeField(null=True, blank=True)
    period_end = models.DateTimeField(null=True, blank=True)
    issued_at = models.DateTimeField(null=True, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    gateway_invoice_id = models.CharField(max_length=120, blank=True)


# ---------------------------------------------------------------------------
# Onboarding / invitations
# ---------------------------------------------------------------------------


class Invitation(TimestampedModel):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        ACCEPTED = "accepted", "Accepted"
        REVOKED = "revoked", "Revoked"
        EXPIRED = "expired", "Expired"

    context = models.ForeignKey("Context", on_delete=models.CASCADE, related_name="invitations")
    email = models.EmailField()
    role = models.CharField(max_length=32, default="member")
    token = models.CharField(max_length=64, unique=True, default=secrets.token_urlsafe)
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="sent_invitations"
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    expires_at = models.DateTimeField(null=True, blank=True)
    accepted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["email", "status"]), models.Index(fields=["token"])]


# ---------------------------------------------------------------------------
# SSO
# ---------------------------------------------------------------------------


class SSOConnection(TimestampedModel):
    organization = models.ForeignKey("Organization", on_delete=models.CASCADE, related_name="sso_connections")
    provider = models.CharField(max_length=40, default="simulated")  # simulated | oidc | saml
    email_domain = models.CharField(max_length=180, db_index=True)  # auto-provision users on this domain
    is_active = models.BooleanField(default=True)
    config = models.JSONField(default=dict)  # client_id, issuer, etc.

    class Meta:
        unique_together = [("provider", "email_domain")]


# ---------------------------------------------------------------------------
# Accounting connectors
# ---------------------------------------------------------------------------


class AccountingConnection(TimestampedModel):
    organization = models.ForeignKey("Organization", on_delete=models.CASCADE, related_name="accounting_connections")
    provider = models.CharField(max_length=40, default="simulated")  # qbo | xero | simulated
    is_active = models.BooleanField(default=True)
    config = models.JSONField(default=dict)
    last_sync_at = models.DateTimeField(null=True, blank=True)


class AccountingSyncLog(TimestampedModel):
    class Status(models.TextChoices):
        SYNCED = "synced", "Synced"
        FAILED = "failed", "Failed"

    connection = models.ForeignKey(AccountingConnection, on_delete=models.CASCADE, related_name="sync_logs")
    expense = models.ForeignKey("Expense", on_delete=models.SET_NULL, null=True, blank=True)
    external_id = models.CharField(max_length=120, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.SYNCED)
    message = models.TextField(blank=True)


# ---------------------------------------------------------------------------
# Bank / card feeds
# ---------------------------------------------------------------------------


class BankConnection(TimestampedModel):
    context = models.ForeignKey("Context", on_delete=models.CASCADE, related_name="bank_connections")
    provider = models.CharField(max_length=40, default="simulated")  # plaid | teller | simulated
    institution = models.CharField(max_length=120, blank=True)
    is_active = models.BooleanField(default=True)
    config = models.JSONField(default=dict)


class BankTransaction(TimestampedModel):
    class Status(models.TextChoices):
        UNMATCHED = "unmatched", "Unmatched"
        MATCHED = "matched", "Matched"
        IGNORED = "ignored", "Ignored"

    connection = models.ForeignKey(BankConnection, on_delete=models.CASCADE, related_name="transactions")
    external_id = models.CharField(max_length=120)
    date = models.DateField()
    amount = models.DecimalField(max_digits=15, decimal_places=3)
    currency = models.CharField(max_length=3, default="USD")
    description = models.CharField(max_length=240, blank=True)
    merchant_name = models.CharField(max_length=180, blank=True)
    matched_expense = models.ForeignKey(
        "Expense", on_delete=models.SET_NULL, null=True, blank=True, related_name="bank_transactions"
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.UNMATCHED)

    class Meta:
        unique_together = [("connection", "external_id")]
        indexes = [models.Index(fields=["status"]), models.Index(fields=["connection", "date"])]
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="bank_transaction_amount_positive"),
        ]


# ---------------------------------------------------------------------------
# Payments (settle-up, reimbursement payouts, subscription charges)
# ---------------------------------------------------------------------------


class Payment(TimestampedModel):
    class Kind(models.TextChoices):
        SETTLEMENT = "settlement", "Group settle-up"
        REIMBURSEMENT = "reimbursement", "Reimbursement payout"
        SUBSCRIPTION = "subscription", "Subscription charge"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"
        NEEDS_RECONCILE = "needs_reconcile", "Needs reconcile"

    kind = models.CharField(max_length=16, choices=Kind.choices)
    context = models.ForeignKey("Context", on_delete=models.SET_NULL, null=True, blank=True, related_name="payments")
    from_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="payments_sent"
    )
    to_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="payments_received"
    )
    amount = models.DecimalField(max_digits=15, decimal_places=3)
    currency = models.CharField(max_length=3, default="USD")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    gateway_ref = models.CharField(max_length=120, blank=True)
    source_type = models.CharField(max_length=80, blank=True)
    source_id = models.CharField(max_length=80, blank=True)
    idempotency_key = models.CharField(max_length=64, blank=True, default="")
    error = models.TextField(blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["kind", "status"]),
            models.Index(fields=["context", "idempotency_key"]),
        ]
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="payment_amount_positive"),
            models.UniqueConstraint(
                fields=["source_type", "source_id"],
                condition=models.Q(status="succeeded", source_type="Expense"),
                name="payment_unique_succeeded_expense_payout",
            ),
            models.UniqueConstraint(
                fields=["context", "idempotency_key"],
                condition=models.Q(
                    idempotency_key__gt="",
                    status__in=["pending", "succeeded", "needs_reconcile"],
                ),
                name="payment_unique_settle_idempotency_key",
            ),
        ]


# ---------------------------------------------------------------------------
# Outbound webhooks (platform integrations)
# ---------------------------------------------------------------------------


class WebhookEndpoint(TimestampedModel):
    context = models.ForeignKey(
        "Context", on_delete=models.CASCADE, null=True, blank=True, related_name="webhook_endpoints"
    )
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="webhook_endpoints")
    url = models.URLField()
    secret = models.CharField(max_length=64, default=secrets.token_hex)
    topics = models.JSONField(default=list)  # e.g. ["expense.approved","settlement.recorded"]; [] = all
    is_active = models.BooleanField(default=True)


class WebhookDelivery(TimestampedModel):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        DELIVERED = "delivered", "Delivered"
        FAILED = "failed", "Failed"

    endpoint = models.ForeignKey(WebhookEndpoint, on_delete=models.CASCADE, related_name="deliveries")
    event_topic = models.CharField(max_length=120)
    payload = models.JSONField(default=dict)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    attempts = models.PositiveIntegerField(default=0)
    max_attempts = models.PositiveIntegerField(default=5)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    response_status = models.PositiveIntegerField(null=True, blank=True)
    last_error = models.TextField(blank=True)

    class Meta:
        indexes = [models.Index(fields=["status", "next_attempt_at"])]
