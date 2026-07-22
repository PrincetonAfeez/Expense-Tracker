"""Core domain models for orgs, expenses, and memberships."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


class TimestampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Organization(TimestampedModel):
    name = models.CharField(max_length=180)
    slug = models.SlugField(unique=True)
    base_currency = models.CharField(max_length=3, default="USD")
    timezone = models.CharField(max_length=80, default="UTC")
    status = models.CharField(max_length=24, default="active")
    region = models.CharField(max_length=24, default="us")  # data-residency region
    deleted_at = models.DateTimeField(null=True, blank=True)  # tenant tombstone

    def __str__(self) -> str:
        return self.name


class Workspace(TimestampedModel):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="workspaces")
    name = models.CharField(max_length=180)
    slug = models.SlugField()
    reimbursement_currency = models.CharField(max_length=3, default="USD")
    timezone = models.CharField(max_length=80, default="UTC")

    class Meta:
        unique_together = [("organization", "slug")]

    def __str__(self) -> str:
        return f"{self.organization}: {self.name}"


class ContextQuerySet(models.QuerySet):
    def visible_to(self, user):
        if not user.is_authenticated:
            return self.none()
        if user.is_superuser:
            return self
        return self.filter(memberships__user=user, memberships__state=Membership.State.ACTIVE).distinct()

    def for_organization(self, organization):
        return self.filter(business_unit__workspace__organization=organization)


class Context(TimestampedModel):
    class Type(models.TextChoices):
        PERSONAL = "personal_ledger", "Personal ledger"
        GROUP = "shared_group", "Shared group"
        BUSINESS = "business_unit", "Business unit"

    type = models.CharField(max_length=32, choices=Type.choices)
    name = models.CharField(max_length=180)
    base_currency = models.CharField(max_length=3, default="USD")
    status = models.CharField(max_length=24, default="active")

    objects = ContextQuerySet.as_manager()

    def __str__(self) -> str:
        return self.name


class Membership(TimestampedModel):
    class Role(models.TextChoices):
        OWNER = "owner", "Owner"
        MEMBER = "member", "Member"
        ADMIN = "admin", "Admin"
        EMPLOYEE = "employee", "Employee"
        APPROVER = "approver", "Approver"
        FINANCE = "finance", "Finance"
        SUPPORT_READONLY = "support_readonly", "Support readonly"

    class State(models.TextChoices):
        INVITED = "invited", "Invited"
        ACTIVE = "active", "Active"
        SUSPENDED = "suspended", "Suspended"
        REMOVED = "removed", "Removed"

    context = models.ForeignKey(Context, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="expense_memberships")
    role = models.CharField(max_length=32, choices=Role.choices, default=Role.MEMBER)
    state = models.CharField(max_length=24, choices=State.choices, default=State.ACTIVE)

    class Meta:
        unique_together = [("context", "user")]
        indexes = [models.Index(fields=["user", "state"]), models.Index(fields=["context", "role", "state"])]

    def __str__(self) -> str:
        return f"{self.user} in {self.context} ({self.role})"


class PersonalLedger(TimestampedModel):
    context = models.OneToOneField(Context, on_delete=models.CASCADE, related_name="personal_ledger")
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="personal_ledgers")
    timezone = models.CharField(max_length=80, default="UTC")


class SharedGroup(TimestampedModel):
    context = models.OneToOneField(Context, on_delete=models.CASCADE, related_name="shared_group")
    name = models.CharField(max_length=180)
    settlement_policy = models.CharField(max_length=80, default="members_can_record")


class BusinessUnit(TimestampedModel):
    context = models.OneToOneField(Context, on_delete=models.CASCADE, related_name="business_unit")
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="business_units")
    policy_set = models.ForeignKey("PolicySet", on_delete=models.SET_NULL, null=True, blank=True)
    approver_assignment = models.CharField(max_length=80, default="workspace_default")


class Category(TimestampedModel):
    context = models.ForeignKey(Context, on_delete=models.CASCADE, related_name="categories")
    name = models.CharField(max_length=120)
    kind = models.CharField(max_length=40, default="expense")

    class Meta:
        unique_together = [("context", "name")]

    def __str__(self) -> str:
        return self.name


class Merchant(TimestampedModel):
    context = models.ForeignKey(Context, on_delete=models.CASCADE, related_name="merchants")
    raw_name = models.CharField(max_length=180)
    normalized_name = models.CharField(max_length=180)
    domain = models.CharField(max_length=180, blank=True)
    default_category = models.ForeignKey(
        "Category", on_delete=models.SET_NULL, null=True, blank=True, related_name="default_for_merchants"
    )

    class Meta:
        indexes = [models.Index(fields=["context", "normalized_name"])]
        unique_together = [("context", "normalized_name")]

    def clean(self) -> None:
        if self.default_category is not None and self.default_category.context_id != self.context_id:
            raise ValidationError("default_category must belong to the same context as the merchant.")

    def __str__(self) -> str:
        return self.normalized_name


class MerchantAlias(TimestampedModel):
    context = models.ForeignKey(Context, on_delete=models.CASCADE, related_name="merchant_aliases")
    merchant = models.ForeignKey(Merchant, on_delete=models.CASCADE, related_name="aliases")
    raw_text = models.CharField(max_length=180)
    normalized = models.CharField(max_length=180, db_index=True)
    source = models.CharField(max_length=40, default="manual")
    confidence = models.DecimalField(max_digits=5, decimal_places=4, default=Decimal("1.0000"))

    class Meta:
        unique_together = [("context", "normalized")]


class VendorNormalizationRule(TimestampedModel):
    context = models.ForeignKey(
        Context, on_delete=models.CASCADE, related_name="vendor_rules", null=True, blank=True
    )
    pattern = models.CharField(
        max_length=200, help_text="Case-insensitive substring or regex matched against raw text."
    )
    is_regex = models.BooleanField(default=False)
    merchant_name = models.CharField(max_length=180)
    priority = models.PositiveIntegerField(default=100)

    class Meta:
        ordering = ["priority", "id"]


class Receipt(TimestampedModel):
    context = models.ForeignKey(Context, on_delete=models.CASCADE, related_name="receipts")
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    file = models.FileField(upload_to="receipts/%Y/%m/")
    original_filename = models.CharField(max_length=255)
    content_type = models.CharField(max_length=120)
    size_bytes = models.PositiveIntegerField(default=0)
    checksum = models.CharField(max_length=64, db_index=True)
    upload_source = models.CharField(max_length=40, default="web")
    deleted_at = models.DateTimeField(null=True, blank=True)

    @staticmethod
    def checksum_for_bytes(content: bytes) -> str:
        return hashlib.sha256(content).hexdigest()


class Expense(TimestampedModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SUBMITTED = "submitted", "Submitted"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        NEEDS_INFO = "needs_info", "Needs info"
        REIMBURSED = "reimbursed", "Reimbursed"
        VOIDED = "voided", "Voided"

    idempotency_key = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    context = models.ForeignKey(Context, on_delete=models.PROTECT, related_name="expenses")
    payer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="paid_expenses")
    date = models.DateField(default=timezone.localdate)
    merchant = models.ForeignKey(Merchant, on_delete=models.SET_NULL, null=True, blank=True)
    category = models.ForeignKey(Category, on_delete=models.SET_NULL, null=True, blank=True)
    project = models.ForeignKey("Project", on_delete=models.SET_NULL, null=True, blank=True, related_name="expenses")
    cost_center = models.ForeignKey(
        "CostCenter", on_delete=models.SET_NULL, null=True, blank=True, related_name="expenses"
    )
    tags = models.ManyToManyField("Tag", blank=True, related_name="expenses")
    reimbursement_batch = models.ForeignKey(
        "ReimbursementBatch", on_delete=models.SET_NULL, null=True, blank=True, related_name="expenses"
    )
    description = models.CharField(max_length=240)
    memo = models.TextField(blank=True)
    original_amount = models.DecimalField(max_digits=15, decimal_places=3)
    original_currency = models.CharField(max_length=3)
    fx_rate = models.DecimalField(max_digits=20, decimal_places=10, default=Decimal("1"))
    fx_rate_source = models.CharField(max_length=80, default="manual")
    fx_rate_overridden = models.BooleanField(default=False)
    fx_override_reason = models.TextField(blank=True)
    fx_rate_date = models.DateField(default=timezone.localdate)
    converted_amount = models.DecimalField(max_digits=15, decimal_places=3)
    context_base_currency = models.CharField(max_length=3)
    receipt = models.ForeignKey(Receipt, on_delete=models.SET_NULL, null=True, blank=True)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.DRAFT)
    source = models.CharField(max_length=40, default="web")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="created_expenses")
    voided_at = models.DateTimeField(null=True, blank=True)
    void_reason = models.TextField(blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["context", "date"]),
            models.Index(fields=["context", "status"]),
            models.Index(fields=["payer", "date"]),
            models.Index(fields=["context", "-created_at"]),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(original_amount__gt=0),
                name="expense_original_amount_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(converted_amount__gt=0),
                name="expense_converted_amount_positive",
            ),
        ]

    def clean(self) -> None:
        if self.original_amount is None or self.original_amount <= 0:
            raise ValidationError("Expense amount must be positive.")

    @property
    def is_posted(self) -> bool:
        return self.status in {
            self.Status.SUBMITTED,
            self.Status.APPROVED,
            self.Status.REIMBURSED,
        }

    def __str__(self) -> str:
        return f"{self.description} ({self.converted_amount} {self.context_base_currency})"


class Split(TimestampedModel):
    class Method(models.TextChoices):
        EQUAL = "equal", "Equal"
        EXACT = "exact", "Exact"
        SHARES = "shares", "Shares"

    expense = models.ForeignKey(Expense, on_delete=models.CASCADE, related_name="splits")
    participant = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="expense_splits")
    method = models.CharField(max_length=16, choices=Method.choices)
    shares = models.PositiveIntegerField(default=1)
    allocated_amount = models.DecimalField(max_digits=15, decimal_places=3)
    allocation_rank = models.PositiveIntegerField(default=0)

    class Meta:
        unique_together = [("expense", "participant")]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(allocated_amount__gt=0),
                name="split_allocated_amount_positive",
            ),
        ]


class LedgerEntry(TimestampedModel):
    class EntryType(models.TextChoices):
        EXPENSE_SHARE = "expense_share", "Expense share"
        PAYMENT = "payment", "Payment"
        SETTLEMENT = "settlement", "Settlement"
        REVERSAL = "reversal", "Reversal"
        ADJUSTMENT = "adjustment", "Adjustment"
        FX_DIFFERENCE = "fx_difference", "FX difference"
        REIMBURSEMENT = "reimbursement", "Reimbursement"

    context = models.ForeignKey(Context, on_delete=models.PROTECT, related_name="ledger_entries")
    account_ref = models.CharField(max_length=180)
    amount = models.DecimalField(max_digits=15, decimal_places=3)
    entry_type = models.CharField(max_length=32, choices=EntryType.choices)
    source_type = models.CharField(max_length=80)
    source_id = models.CharField(max_length=80)
    related_entry = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)

    class Meta:
        indexes = [
            models.Index(fields=["context", "account_ref"]),
            models.Index(fields=["source_type", "source_id"]),
            models.Index(fields=["entry_type"]),
        ]

    def save(self, *args, **kwargs):
        if self.pk and LedgerEntry.objects.filter(pk=self.pk).exists():
            raise ValidationError("Ledger entries are append-only and cannot be updated.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Ledger entries are append-only and cannot be deleted.")


class Settlement(TimestampedModel):
    context = models.ForeignKey(Context, on_delete=models.PROTECT, related_name="settlements")
    payer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="settlements_paid")
    payee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="settlements_received")
    original_amount = models.DecimalField(max_digits=15, decimal_places=3)
    original_currency = models.CharField(max_length=3)
    fx_rate = models.DecimalField(max_digits=20, decimal_places=10, default=Decimal("1"))
    converted_amount = models.DecimalField(max_digits=15, decimal_places=3)
    realized_fx_difference = models.DecimalField(max_digits=15, decimal_places=3, default=Decimal("0.00"))
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="recorded_settlements"
    )
    reversed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(original_amount__gt=0),
                name="settlement_original_amount_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(converted_amount__gt=0),
                name="settlement_converted_amount_positive",
            ),
        ]


class Budget(TimestampedModel):
    context = models.ForeignKey(Context, on_delete=models.CASCADE, related_name="budgets")
    category = models.ForeignKey(Category, on_delete=models.CASCADE)
    month = models.DateField()
    amount = models.DecimalField(max_digits=15, decimal_places=3)
    currency = models.CharField(max_length=3, default="USD")

    class Meta:
        unique_together = [("context", "category", "month")]
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="budget_amount_positive"),
        ]


class PolicySet(TimestampedModel):
    name = models.CharField(max_length=180)
    receipt_threshold = models.DecimalField(max_digits=15, decimal_places=3, default=Decimal("25.00"))
    require_memo_over = models.DecimalField(max_digits=15, decimal_places=3, default=Decimal("100.00"))
    category_limit = models.DecimalField(max_digits=15, decimal_places=3, default=Decimal("500.00"))
    duplicate_window_days = models.PositiveIntegerField(default=7)
    hard_block_missing_receipt = models.BooleanField(default=False)

    def __str__(self) -> str:
        return self.name


class PolicyEvaluation(TimestampedModel):
    class Severity(models.TextChoices):
        PASS = "pass", "Pass"
        WARNING = "warning", "Warning"
        BLOCK = "block", "Block"

    expense = models.ForeignKey(Expense, on_delete=models.CASCADE, related_name="policy_evaluations")
    policy_set = models.ForeignKey(PolicySet, on_delete=models.PROTECT)
    severity = models.CharField(max_length=16, choices=Severity.choices)
    code = models.CharField(max_length=80)
    message = models.TextField()
    snapshot = models.JSONField(default=dict)


class ApprovalTransition(TimestampedModel):
    expense = models.ForeignKey(Expense, on_delete=models.CASCADE, related_name="approval_transitions")
    from_status = models.CharField(max_length=24)
    to_status = models.CharField(max_length=24)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    delegated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="delegated_transitions"
    )
    reason = models.TextField(blank=True)


def _default_request_id():
    from apps.core.request_context import get_request_id

    return get_request_id()


def _default_client_ip():
    from apps.core.request_context import get_client_ip

    return get_client_ip()


class AuditLog(TimestampedModel):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    context = models.ForeignKey(Context, on_delete=models.SET_NULL, null=True, blank=True)
    action = models.CharField(max_length=120)
    object_type = models.CharField(max_length=80)
    object_id = models.CharField(max_length=80)
    metadata = models.JSONField(default=dict)
    request_id = models.CharField(max_length=64, blank=True, default=_default_request_id)
    ip_address = models.CharField(max_length=45, blank=True, default=_default_client_ip)

    class Meta:
        indexes = [models.Index(fields=["object_type", "object_id"]), models.Index(fields=["request_id"])]


class OutboxEvent(TimestampedModel):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        PROCESSED = "processed", "Processed"
        FAILED = "failed", "Failed (dead-letter)"

    topic = models.CharField(max_length=120)
    payload = models.JSONField(default=dict)
    idempotency_key = models.CharField(max_length=120, unique=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    processed_at = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveIntegerField(default=0)
    max_attempts = models.PositiveIntegerField(default=5)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)

    class Meta:
        indexes = [models.Index(fields=["status", "next_attempt_at"]), models.Index(fields=["processed_at"])]


class FxRate(TimestampedModel):
    provider = models.CharField(max_length=80, default="manual")
    base_currency = models.CharField(max_length=3)
    quote_currency = models.CharField(max_length=3)
    rate_date = models.DateField()
    units_quote_per_base = models.DecimalField(max_digits=20, decimal_places=10)

    class Meta:
        unique_together = [("provider", "base_currency", "quote_currency", "rate_date")]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(units_quote_per_base__gt=0),
                name="fx_rate_units_quote_per_base_positive",
            ),
        ]


class APIToken(TimestampedModel):
    """Scoped, revocable API token. Only the SHA-256 hash is stored; the raw
    key is shown exactly once at creation time."""

    VALID_SCOPES = ("read", "write")

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="api_tokens")
    name = models.CharField(max_length=120)
    prefix = models.CharField(max_length=12, db_index=True)
    hashed_key = models.CharField(max_length=64, unique=True)
    scopes = models.CharField(
        max_length=120, default="read,write", help_text="Comma-separated scopes, e.g. 'read,write'."
    )
    last_used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["prefix", "revoked_at"])]

    @staticmethod
    def hash_key(raw_key: str) -> str:
        return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()

    @classmethod
    def issue(cls, user, name: str, scopes: str = "read,write", ttl_days: int | None = None) -> tuple["APIToken", str]:
        from django.conf import settings
        from django.utils import timezone

        clean = ",".join(s for s in (p.strip() for p in scopes.split(",")) if s in cls.VALID_SCOPES) or "read"
        prefix = secrets.token_hex(4)
        secret = secrets.token_urlsafe(32)
        raw_key = f"{prefix}.{secret}"
        days = getattr(settings, "API_TOKEN_TTL_DAYS", 90) if ttl_days is None else ttl_days
        expires_at = timezone.now() + timezone.timedelta(days=days) if days else None
        token = cls.objects.create(
            user=user, name=name, prefix=prefix, hashed_key=cls.hash_key(raw_key), scopes=clean, expires_at=expires_at
        )
        return token, raw_key

    def has_scope(self, scope: str) -> bool:
        return scope in {s.strip() for s in self.scopes.split(",")}

    @property
    def is_active(self) -> bool:
        from django.utils import timezone

        if self.revoked_at is not None:
            return False
        return self.expires_at is None or self.expires_at > timezone.now()

    def __str__(self) -> str:
        return f"{self.name} ({self.prefix}…)"


class IdempotencyRecord(TimestampedModel):
    """Stores the outcome of a side-effecting request so a retry with the same
    Idempotency-Key returns the original response instead of repeating work."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True)
    key = models.CharField(max_length=200)
    method = models.CharField(max_length=10)
    path = models.CharField(max_length=255)
    request_fingerprint = models.CharField(max_length=64)
    response_status = models.PositiveIntegerField()
    response_body = models.JSONField(default=dict)

    class Meta:
        unique_together = [("user", "method", "path", "key")]
        indexes = [models.Index(fields=["key"])]


# ---------------------------------------------------------------------------
# Taxonomy dimensions
# ---------------------------------------------------------------------------


class Tag(TimestampedModel):
    context = models.ForeignKey(Context, on_delete=models.CASCADE, related_name="tags")
    name = models.CharField(max_length=120)

    class Meta:
        unique_together = [("context", "name")]

    def __str__(self) -> str:
        return self.name


class Project(TimestampedModel):
    context = models.ForeignKey(Context, on_delete=models.CASCADE, related_name="projects")
    code = models.CharField(max_length=80)
    name = models.CharField(max_length=180)
    client_name = models.CharField(max_length=180, blank=True)
    active = models.BooleanField(default=True)

    class Meta:
        unique_together = [("context", "code")]

    def __str__(self) -> str:
        return f"{self.code} — {self.name}"


class CostCenter(TimestampedModel):
    context = models.ForeignKey(Context, on_delete=models.CASCADE, related_name="cost_centers")
    code = models.CharField(max_length=80)
    name = models.CharField(max_length=180)

    class Meta:
        unique_together = [("context", "code")]

    def __str__(self) -> str:
        return f"{self.code} — {self.name}"


# ---------------------------------------------------------------------------
# Receipts / OCR capture
# ---------------------------------------------------------------------------


class ReceiptCapture(TimestampedModel):
    class Review(models.TextChoices):
        PENDING = "pending", "Pending"
        ACCEPTED = "accepted", "Accepted"
        CORRECTED = "corrected", "Corrected"
        REJECTED = "rejected", "Rejected"

    receipt = models.ForeignKey(Receipt, on_delete=models.CASCADE, related_name="captures")
    expense = models.ForeignKey(
        Expense, on_delete=models.SET_NULL, null=True, blank=True, related_name="receipt_captures"
    )
    provider = models.CharField(max_length=80, default="local-sim")
    extracted_merchant = models.CharField(max_length=180, blank=True)
    extracted_date = models.DateField(null=True, blank=True)
    extracted_amount = models.DecimalField(max_digits=15, decimal_places=3, null=True, blank=True)
    extracted_currency = models.CharField(max_length=3, blank=True)
    confidence = models.DecimalField(max_digits=5, decimal_places=4, default=Decimal("0.0000"))
    review_status = models.CharField(max_length=16, choices=Review.choices, default=Review.PENDING)
    raw_extraction = models.JSONField(default=dict)


# ---------------------------------------------------------------------------
# Duplicate detection
# ---------------------------------------------------------------------------


class DuplicateExpenseCandidate(TimestampedModel):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        DISMISSED = "dismissed", "Dismissed"
        CONFIRMED = "confirmed_duplicate", "Confirmed duplicate"

    expense = models.ForeignKey(Expense, on_delete=models.CASCADE, related_name="duplicate_candidates")
    possible_duplicate = models.ForeignKey(Expense, on_delete=models.CASCADE, related_name="flagged_as_duplicate")
    confidence = models.DecimalField(max_digits=5, decimal_places=4, default=Decimal("0.0000"))
    reason_codes = models.JSONField(default=list)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.OPEN)
    resolved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        unique_together = [("expense", "possible_duplicate")]
        indexes = [models.Index(fields=["status"])]


# ---------------------------------------------------------------------------
# Business workflow: delegation & reimbursement batches
# ---------------------------------------------------------------------------


class ApproverDelegation(TimestampedModel):
    context = models.ForeignKey(Context, on_delete=models.CASCADE, related_name="approver_delegations")
    delegator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="delegations_made")
    delegate = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="delegations_received"
    )
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    reason = models.TextField(blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["context", "delegate"])]

    def is_active_at(self, when) -> bool:
        return self.revoked_at is None and self.starts_at <= when <= self.ends_at


class ReimbursementBatch(TimestampedModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        APPROVED_FOR_PAYMENT = "approved_for_payment", "Approved for payment"
        MARKED_PAID = "marked_paid", "Marked paid"
        VOIDED = "voided", "Voided"

    context = models.ForeignKey(Context, on_delete=models.PROTECT, related_name="reimbursement_batches")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    status = models.CharField(max_length=32, choices=Status.choices, default=Status.DRAFT)
    currency = models.CharField(max_length=3, default="USD")
    total_amount = models.DecimalField(max_digits=17, decimal_places=3, default=Decimal("0.00"))


# ---------------------------------------------------------------------------
# Notifications
# ---------------------------------------------------------------------------


class NotificationPreference(TimestampedModel):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notification_preferences"
    )
    topic = models.CharField(max_length=120)
    channel = models.CharField(max_length=20, default="email")
    enabled = models.BooleanField(default=True)

    class Meta:
        unique_together = [("user", "topic", "channel")]


class NotificationTemplate(TimestampedModel):
    topic = models.CharField(max_length=120, unique=True)
    subject = models.CharField(max_length=200)
    body = models.TextField()


class NotificationDelivery(TimestampedModel):
    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True, related_name="notifications"
    )
    topic = models.CharField(max_length=120)
    channel = models.CharField(max_length=20, default="email")
    subject = models.CharField(max_length=200)
    body = models.TextField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.QUEUED)
    attempts = models.PositiveIntegerField(default=0)
    max_attempts = models.PositiveIntegerField(default=5)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    dedupe_key = models.CharField(max_length=180, unique=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    error = models.TextField(blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["status"]),
            models.Index(fields=["user", "status"]),
            models.Index(fields=["status", "next_attempt_at"]),
        ]


# ---------------------------------------------------------------------------
# Exports
# ---------------------------------------------------------------------------


class ExportJob(TimestampedModel):
    class Type(models.TextChoices):
        CSV_EXPENSES = "csv_expenses", "CSV expenses"
        AUDIT = "audit", "Audit log"
        PDF_EXPENSES = "pdf_expenses", "PDF expense report"
        RECEIPT_BUNDLE = "receipt_bundle", "Receipt bundle (ZIP)"
        USER_DATA = "user_data", "User data (GDPR)"

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        PROCESSING = "processing", "Processing"
        READY = "ready", "Ready"
        FAILED = "failed", "Failed"
        EXPIRED = "expired", "Expired"

    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="export_jobs")
    context = models.ForeignKey(Context, on_delete=models.CASCADE, null=True, blank=True, related_name="export_jobs")
    export_type = models.CharField(max_length=40, choices=Type.choices)
    filters = models.JSONField(default=dict)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.QUEUED)
    file_name = models.CharField(max_length=200, blank=True)
    content = models.TextField(blank=True)  # inline text preview for CSV/audit exports
    # Binary/large artifacts are written through Django storage: local FileSystem
    # in dev, object storage (S3/GCS via django-storages) in prod — config only.
    file = models.FileField(upload_to="exports/%Y/%m/", blank=True, null=True)
    content_type = models.CharField(max_length=80, default="text/csv")
    row_count = models.PositiveIntegerField(default=0)
    completed_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["requested_by", "status"])]


# ---------------------------------------------------------------------------
# Organization-level roles & support access
# ---------------------------------------------------------------------------


class OrganizationMembership(TimestampedModel):
    class Role(models.TextChoices):
        OWNER = "owner", "Owner"
        ADMIN = "admin", "Admin"
        FINANCE = "finance", "Finance"
        SUPPORT_READONLY = "support_readonly", "Support readonly"

    class State(models.TextChoices):
        ACTIVE = "active", "Active"
        SUSPENDED = "suspended", "Suspended"
        REMOVED = "removed", "Removed"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="org_memberships")
    role = models.CharField(max_length=32, choices=Role.choices, default=Role.FINANCE)
    state = models.CharField(max_length=16, choices=State.choices, default=State.ACTIVE)

    class Meta:
        unique_together = [("organization", "user")]
        indexes = [models.Index(fields=["user", "state"])]


class SupportAccessLog(TimestampedModel):
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="support_accesses"
    )
    target_type = models.CharField(max_length=80)
    target_id = models.CharField(max_length=80)
    action = models.CharField(max_length=120)
    reason = models.TextField(blank=True)
    metadata = models.JSONField(default=dict)


# PLG / commercialization models (billing, invitations, SSO, connectors,
# payments, webhooks) live in a submodule for readability. Imported here so
# Django discovers them under the ``core`` app.
from apps.core.models_saas import (  # noqa: E402,F401
    AccountingConnection,
    AccountingSyncLog,
    BankConnection,
    BankTransaction,
    Invitation,
    Invoice,
    Payment,
    Plan,
    SSOConnection,
    Subscription,
    WebhookDelivery,
    WebhookEndpoint,
)

# Feature-depth models (growth loop, intelligence, money-workflow depth, trust,
# FinOps, platform) — imported so Django discovers them under the ``core`` app.
from apps.core.models_depth import (  # noqa: E402,F401
    AccountCredit,
    AccountingPeriod,
    ActivationEvent,
    AnomalyFlag,
    AppInstallation,
    ApprovalRule,
    ApprovalStep,
    Card,
    CardAuthorization,
    EncryptedSecret,
    GuestSettleLink,
    MarketplaceApp,
    PurchaseOrder,
    RateSchedule,
    Referral,
    SpendRequest,
    SubscriptionSpend,
    VendorDirectory,
)
