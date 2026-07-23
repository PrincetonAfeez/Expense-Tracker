"""Tests for platform subsystems and integrations."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.management import call_command
from django.utils import timezone

from apps.core.models import (
    Budget,
    BusinessUnit,
    Category,
    Context,
    DuplicateExpenseCandidate,
    ExportJob,
    Expense,
    Membership,
    NotificationDelivery,
    Organization,
    OrganizationMembership,
    ReceiptCapture,
    VendorNormalizationRule,
    Workspace,
)
from apps.core.services import budgets as budget_svc
from apps.core.services.expenses import ExpenseInput, create_expense
from apps.core.services.exports import generate_export, request_export
from apps.core.services.merchants import normalize_merchant
from apps.core.services.org import business_contexts_for_org_admin
from apps.core.services.receipts import ReceiptValidationError, run_ocr, upload_receipt
from apps.core.services.support import SupportAccessDenied, expense_timeline
from apps.core.services.workflows import (
    approve,
    create_reimbursement_batch,
    mark_batch_paid,
    request_more_info,
)


def _user(name, email=True):
    return get_user_model().objects.create_user(name, email=f"{name}@example.com" if email else "")


def _group(name="Trip"):
    return Context.objects.create(type=Context.Type.GROUP, name=name, base_currency="USD")


def _business():
    org = Organization.objects.create(name="Acme", slug=f"acme-{timezone.now().timestamp()}")
    ws = Workspace.objects.create(organization=org, name="HQ", slug="hq")
    ctx = Context.objects.create(type=Context.Type.BUSINESS, name="Acme Biz", base_currency="USD")
    BusinessUnit.objects.create(context=ctx, workspace=ws)
    return org, ctx


# ---------------------------------------------------------------- merchants


@pytest.mark.django_db
def test_merchant_normalization_rule_and_alias_reuse():
    ctx = _group()
    VendorNormalizationRule.objects.create(pattern="UBER", merchant_name="Uber")
    m1 = normalize_merchant(ctx, "UBER TRIP HELP.UBER.COM")
    assert m1.normalized_name == "UBER"
    m2 = normalize_merchant(ctx, "UBER TRIP HELP.UBER.COM")
    assert m2.id == m1.id  # alias short-circuit
    blue = normalize_merchant(ctx, "SQ *BLUE BOTTLE")
    assert blue.normalized_name == "BLUE BOTTLE"


# ---------------------------------------------------------------- receipts


@pytest.mark.django_db
def test_receipt_upload_validation(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    ctx = _group()
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice)
    png = b"\x89PNG\r\n\x1a\n" + b"realpngpayload"
    with pytest.raises(ReceiptValidationError):
        upload_receipt(ctx, alice, "evil.exe", "application/octet-stream", b"MZ...")
    with pytest.raises(ReceiptValidationError):
        upload_receipt(ctx, alice, "big.png", "image/png", b"\x89PNG\r\n\x1a\n" + b"x" * (10 * 1024 * 1024 + 1))
    receipt = upload_receipt(ctx, alice, "../../etc/passwd.png", "image/png", png)
    assert receipt.original_filename == "passwd.png"  # path traversal stripped
    capture = run_ocr(receipt, text_hint="TOTAL 42.50")
    assert capture.extracted_amount == Decimal("42.50")
    assert capture.review_status == ReceiptCapture.Review.PENDING


# ------------------------------------------------------------- duplicates


@pytest.mark.django_db
def test_duplicate_detection_on_submit():
    ctx = _group()
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice)
    today = timezone.localdate()
    common = dict(
        context=ctx, payer_id=alice.id, created_by_id=alice.id, currency="USD", date=today, participant_ids=[alice.id]
    )
    create_expense(ExpenseInput(description="Lunch", amount=Decimal("12.00"), **common), submit=True)
    second = create_expense(ExpenseInput(description="Lunch", amount=Decimal("12.00"), **common), submit=True)
    assert DuplicateExpenseCandidate.objects.filter(expense=second).exists()


# --------------------------------------------------------------- budgets


@pytest.mark.django_db
def test_budget_status_and_over_budget_event():
    ctx = Context.objects.create(type=Context.Type.PERSONAL, name="P", base_currency="USD")
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice)
    cat = Category.objects.create(context=ctx, name="Food")
    month = timezone.localdate().replace(day=1)
    Budget.objects.create(context=ctx, category=cat, month=month, amount=Decimal("10.00"))
    create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=alice.id,
            created_by_id=alice.id,
            description="Food",
            amount=Decimal("25.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[alice.id],
            category_id=cat.id,
        ),
        submit=True,
    )
    status = budget_svc.budget_status(ctx, month)
    assert status[0]["exceeded"] is True
    assert status[0]["actual"] == Decimal("25.00")


# ------------------------------------------------- delegation / needs_info


@pytest.mark.django_db
def test_delegated_approval_and_needs_info():
    org, ctx = _business()
    emp = _user("emp")
    manager = _user("manager")
    delegate = _user("delegate")
    Membership.objects.create(context=ctx, user=emp, role=Membership.Role.EMPLOYEE)
    Membership.objects.create(context=ctx, user=manager, role=Membership.Role.APPROVER)
    Membership.objects.create(context=ctx, user=delegate, role=Membership.Role.MEMBER)
    from apps.core.models import ApproverDelegation

    now = timezone.now()
    ApproverDelegation.objects.create(
        context=ctx,
        delegator=manager,
        delegate=delegate,
        starts_at=now - timedelta(hours=1),
        ends_at=now + timedelta(hours=1),
    )
    expense = create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=emp.id,
            created_by_id=emp.id,
            description="Taxi",
            amount=Decimal("30.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[emp.id],
        ),
        submit=True,
    )
    approved = approve(expense, delegate)
    assert approved.status == Expense.Status.APPROVED
    transition = approved.approval_transitions.get(to_status=Expense.Status.APPROVED)
    assert transition.delegated_by_id == manager.id

    # needs_info path on a fresh expense
    other = create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=emp.id,
            created_by_id=emp.id,
            description="Hotel",
            amount=Decimal("50.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[emp.id],
        ),
        submit=True,
    )
    result = request_more_info(other, manager, "Need itemized receipt")
    assert result.status == Expense.Status.NEEDS_INFO


# --------------------------------------------------- reimbursement batch


@pytest.mark.django_db
def test_reimbursement_batch_marks_expenses_paid():
    org, ctx = _business()
    emp = _user("emp")
    approver = _user("approver")
    finance = _user("finance")
    Membership.objects.create(context=ctx, user=emp, role=Membership.Role.EMPLOYEE)
    Membership.objects.create(context=ctx, user=approver, role=Membership.Role.APPROVER)
    Membership.objects.create(context=ctx, user=finance, role=Membership.Role.FINANCE)
    expense = create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=emp.id,
            created_by_id=emp.id,
            description="Flight",
            amount=Decimal("200.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[emp.id],
        ),
        submit=True,
    )
    approve(expense, approver)
    batch = create_reimbursement_batch(ctx, finance, [expense.id])
    assert batch.total_amount == Decimal("200.00")
    mark_batch_paid(batch, finance)
    expense.refresh_from_db()
    assert expense.status == Expense.Status.REIMBURSED
    assert expense.reimbursement_batch_id == batch.id


# ------------------------------------------------------------- notifications


@pytest.mark.django_db
def test_outbox_processing_sends_notifications():
    org, ctx = _business()
    emp = _user("emp")
    manager = _user("manager")
    Membership.objects.create(context=ctx, user=emp, role=Membership.Role.EMPLOYEE)
    Membership.objects.create(context=ctx, user=manager, role=Membership.Role.APPROVER)
    create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=emp.id,
            created_by_id=emp.id,
            description="Snacks",
            amount=Decimal("10.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[emp.id],
        ),
        submit=True,
    )
    call_command("process_outbox")
    # Submission notifies the approver (not the submitter) and an email is sent.
    assert NotificationDelivery.objects.filter(user=manager, status=NotificationDelivery.Status.SENT).exists()
    assert len(mail.outbox) >= 1
    # Idempotent: re-running does not double-send.
    before = len(mail.outbox)
    call_command("process_outbox")
    assert len(mail.outbox) == before


# ------------------------------------------------------------------ exports


@pytest.mark.django_db
def test_export_generates_scoped_csv():
    ctx = _group()
    alice = _user("alice")
    outsider = _user("outsider")
    Membership.objects.create(context=ctx, user=alice)
    create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=alice.id,
            created_by_id=alice.id,
            description="Snacks",
            amount=Decimal("10.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[alice.id],
        ),
        submit=True,
    )
    job = request_export(alice, ExportJob.Type.CSV_EXPENSES, context=ctx)
    generate_export(job)
    job.refresh_from_db()
    assert job.status == ExportJob.Status.READY
    assert job.row_count == 1
    assert "Snacks" in job.content
    # Outsider cannot export a context they can't see.
    with pytest.raises(PermissionError):
        request_export(outsider, ExportJob.Type.CSV_EXPENSES, context=ctx)


# --------------------------------------------------------------- org isolation


@pytest.mark.django_db
def test_org_admin_isolation():
    org_a, ctx_a = _business()
    org_b, ctx_b = _business()
    finance_a = _user("finance_a")
    OrganizationMembership.objects.create(organization=org_a, user=finance_a, role=OrganizationMembership.Role.FINANCE)
    visible = set(business_contexts_for_org_admin(finance_a).values_list("id", flat=True))
    assert ctx_a.id in visible
    assert ctx_b.id not in visible


# ---------------------------------------------------------------- support


@pytest.mark.django_db
def test_support_console_requires_role_and_audits():
    org, ctx = _business()
    emp = _user("emp")
    support = _user("support")
    Membership.objects.create(context=ctx, user=emp, role=Membership.Role.EMPLOYEE)
    expense = create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=emp.id,
            created_by_id=emp.id,
            description="Snacks",
            amount=Decimal("10.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[emp.id],
        ),
        submit=True,
    )
    with pytest.raises(SupportAccessDenied):
        expense_timeline(emp, expense.id, "poking around")
    OrganizationMembership.objects.create(
        organization=org, user=support, role=OrganizationMembership.Role.SUPPORT_READONLY
    )
    with pytest.raises(ValueError):
        expense_timeline(support, expense.id, "")  # reason required
    data = expense_timeline(support, expense.id, "ticket-123")
    assert data["expense"]["id"] == expense.id
    from apps.core.models import SupportAccessLog

    assert SupportAccessLog.objects.filter(actor=support, target_id=str(expense.id)).exists()


# ------------------------------------------------------- HTMX split-builder


@pytest.mark.django_db
def test_split_preview_reconciles(client):
    ctx = _group()
    alice = _user("alice")
    bob = _user("bob")
    Membership.objects.create(context=ctx, user=alice)
    Membership.objects.create(context=ctx, user=bob)
    client.force_login(alice)
    resp = client.post(
        "/expenses/split-preview/",
        {"context": ctx.id, "amount": "10.01", "split_method": "equal", "participants": [alice.id, bob.id]},
    )
    assert resp.status_code == 200
    body = resp.content.decode()
    assert "5.01" in body and "5.00" in body
    assert "reconciles" in body


# ------------------------------------------------------------------ API smoke


@pytest.mark.django_db
def test_new_api_endpoints_smoke():
    from rest_framework.test import APIClient

    ctx = _group()
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice)
    client = APIClient()
    client.force_authenticate(alice)
    for path in [
        "/api/v1/tags/",
        "/api/v1/projects/",
        "/api/v1/budgets/",
        "/api/v1/duplicates/",
        "/api/v1/notifications/",
        "/api/v1/exports/",
        "/api/v1/delegations/",
    ]:
        assert client.get(path).status_code == 200, path
    # Report action
    assert client.get(f"/api/v1/contexts/{ctx.id}/report/").status_code == 200
