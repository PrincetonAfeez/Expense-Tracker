"""Tests from round-two remediation."""

from __future__ import annotations

from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import (
    APIToken,
    BusinessUnit,
    Context,
    Expense,
    IdempotencyRecord,
    Membership,
    NotificationDelivery,
    Organization,
    OrganizationMembership,
    Project,
    ReimbursementBatch,
    Tag,
    Workspace,
)
from apps.core.services.expenses import ExpenseInput, create_expense, resubmit_expense
from apps.core.services.receipts import ReceiptValidationError, upload_receipt
from apps.core.services.support import SupportTargetNotFound, expense_timeline
from apps.core.services.workflows import (
    approve,
    create_reimbursement_batch,
    mark_batch_paid,
    request_more_info,
)

User = get_user_model()


def _user(name):
    return User.objects.create_user(name, email=f"{name}@example.com")


def _business(slug):
    org = Organization.objects.create(name=slug, slug=slug)
    ws = Workspace.objects.create(organization=org, name="HQ", slug=f"hq-{slug}")
    ctx = Context.objects.create(type=Context.Type.BUSINESS, name=f"{slug} biz", base_currency="USD")
    BusinessUnit.objects.create(context=ctx, workspace=ws)
    return org, ctx


# ---------------------------------------------------------------- C1


@pytest.mark.django_db
def test_token_creation_is_not_cached_by_idempotency():
    alice = _user("alice")
    client = APIClient()
    client.force_login(alice)
    r1 = client.post("/api/v1/api-tokens/", {"name": "t"}, format="json", HTTP_IDEMPOTENCY_KEY="k")
    r2 = client.post("/api/v1/api-tokens/", {"name": "t"}, format="json", HTTP_IDEMPOTENCY_KEY="k")
    assert r1.status_code == 201 and r2.status_code == 201
    # No secret-bearing response was persisted, and the retry was NOT replayed.
    assert not IdempotencyRecord.objects.filter(path__contains="api-tokens").exists()
    assert APIToken.objects.filter(user=alice).count() == 2
    assert r2.get("Idempotent-Replay") is None


# ---------------------------------------------------------------- C2


@pytest.mark.django_db
def test_support_cannot_read_other_org_expenses():
    org_a, ctx_a = _business("orga")
    org_b, ctx_b = _business("orgb")
    emp_a = _user("empa")
    emp_b = _user("empb")
    Membership.objects.create(context=ctx_a, user=emp_a, role=Membership.Role.EMPLOYEE)
    Membership.objects.create(context=ctx_b, user=emp_b, role=Membership.Role.EMPLOYEE)
    exp_a = create_expense(
        ExpenseInput(
            context=ctx_a,
            payer_id=emp_a.id,
            created_by_id=emp_a.id,
            description="A",
            amount=Decimal("5.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[emp_a.id],
        ),
        submit=True,
    )
    exp_b = create_expense(
        ExpenseInput(
            context=ctx_b,
            payer_id=emp_b.id,
            created_by_id=emp_b.id,
            description="B",
            amount=Decimal("5.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[emp_b.id],
        ),
        submit=True,
    )
    support = _user("support")
    OrganizationMembership.objects.create(
        organization=org_a, user=support, role=OrganizationMembership.Role.SUPPORT_READONLY
    )
    assert expense_timeline(support, exp_a.id, "ticket")["expense"]["id"] == exp_a.id
    with pytest.raises(SupportTargetNotFound):
        expense_timeline(support, exp_b.id, "ticket")


# ---------------------------------------------------------------- C3


@pytest.mark.django_db
def test_read_scoped_token_cannot_write():
    alice = _user("alice")
    ctx = Context.objects.create(type=Context.Type.GROUP, name="G", base_currency="USD")
    Membership.objects.create(context=ctx, user=alice)
    _, raw = APIToken.issue(alice, "ro", scopes="read")
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Api-Key {raw}")
    assert client.get("/api/v1/contexts/").status_code == 200
    resp = client.post(
        "/api/v1/expenses/",
        {
            "context": ctx.id,
            "description": "x",
            "amount": "10.00",
            "currency": "USD",
            "date": str(timezone.localdate()),
        },
        format="json",
    )
    assert resp.status_code == 403


# ---------------------------------------------------------------- H1


@pytest.mark.django_db
def test_needs_info_can_be_resubmitted():
    org, ctx = _business("resub")
    emp = _user("emp")
    manager = _user("manager")
    Membership.objects.create(context=ctx, user=emp, role=Membership.Role.EMPLOYEE)
    Membership.objects.create(context=ctx, user=manager, role=Membership.Role.APPROVER)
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
    request_more_info(expense, manager, "receipt please")
    resubmitted = resubmit_expense(expense, emp)
    assert resubmitted.status == Expense.Status.SUBMITTED
    # Only the submitter can resubmit.
    other = create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=emp.id,
            created_by_id=emp.id,
            description="Hotel",
            amount=Decimal("40.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[emp.id],
        ),
        submit=True,
    )
    request_more_info(other, manager, "info")
    with pytest.raises(PermissionError):
        resubmit_expense(other, manager)


# ---------------------------------------------------------------- H2


@pytest.mark.django_db
def test_batch_not_marked_paid_when_reimburser_was_approver():
    org, ctx = _business("batch")
    emp = _user("emp")
    finance = _user("finance")
    Membership.objects.create(context=ctx, user=emp, role=Membership.Role.EMPLOYEE)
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
    approve(expense, finance)  # finance approves
    batch = create_reimbursement_batch(ctx, finance, [expense.id])
    with pytest.raises(ValueError):  # TransitionError -> ValueError subclass
        mark_batch_paid(batch, finance)  # same finance cannot reimburse what they approved
    batch.refresh_from_db()
    expense.refresh_from_db()
    assert batch.status != ReimbursementBatch.Status.MARKED_PAID
    assert expense.status == Expense.Status.APPROVED


# ---------------------------------------------------------------- H3


@pytest.mark.django_db
def test_expense_create_api_sets_taxonomy():
    alice = _user("alice")
    ctx = Context.objects.create(type=Context.Type.PERSONAL, name="P", base_currency="USD")
    Membership.objects.create(context=ctx, user=alice)
    tag = Tag.objects.create(context=ctx, name="travel")
    project = Project.objects.create(context=ctx, code="P1", name="Proj")
    client = APIClient()
    client.force_authenticate(alice)
    resp = client.post(
        "/api/v1/expenses/",
        {
            "context": ctx.id,
            "description": "x",
            "amount": "10.00",
            "currency": "USD",
            "date": str(timezone.localdate()),
            "project_id": project.id,
            "tag_ids": [tag.id],
        },
        format="json",
    )
    assert resp.status_code == 201, resp.data
    expense = Expense.objects.get(pk=resp.data["id"])
    assert expense.project_id == project.id
    assert list(expense.tags.values_list("id", flat=True)) == [tag.id]


@pytest.mark.django_db
def test_expense_create_api_rejects_cross_context_dimension():
    alice = _user("alice")
    ctx = Context.objects.create(type=Context.Type.PERSONAL, name="P", base_currency="USD")
    other = Context.objects.create(type=Context.Type.PERSONAL, name="O", base_currency="USD")
    Membership.objects.create(context=ctx, user=alice)
    foreign_project = Project.objects.create(context=other, code="X", name="X")
    client = APIClient()
    client.force_authenticate(alice)
    resp = client.post(
        "/api/v1/expenses/",
        {
            "context": ctx.id,
            "description": "x",
            "amount": "10.00",
            "currency": "USD",
            "date": str(timezone.localdate()),
            "project_id": foreign_project.id,
        },
        format="json",
    )
    assert resp.status_code == 400


# ---------------------------------------------------------------- H4


@pytest.mark.django_db
def test_submitted_notifies_approver_not_submitter():
    from django.core.management import call_command

    org, ctx = _business("notif")
    emp = _user("emp")
    manager = _user("manager")
    Membership.objects.create(context=ctx, user=emp, role=Membership.Role.EMPLOYEE)
    Membership.objects.create(context=ctx, user=manager, role=Membership.Role.APPROVER)
    create_expense(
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
    call_command("process_outbox")
    assert NotificationDelivery.objects.filter(user=manager, topic="expense.submitted").exists()
    assert not NotificationDelivery.objects.filter(user=emp, topic="expense.submitted").exists()


# ---------------------------------------------------------------- M1


@pytest.mark.django_db
def test_magic_byte_mismatch_rejected(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    ctx = Context.objects.create(type=Context.Type.GROUP, name="G", base_currency="USD")
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice)
    # .png extension + image/png declared, but the bytes are an MZ executable.
    with pytest.raises(ReceiptValidationError):
        upload_receipt(ctx, alice, "invoice.png", "image/png", b"MZ\x90\x00executable")


# ---------------------------------------------------------------- M3


@pytest.mark.django_db
def test_suspended_org_blocks_writes():
    org, ctx = _business("susp")
    org.status = "suspended"
    org.save(update_fields=["status"])
    emp = _user("emp")
    Membership.objects.create(context=ctx, user=emp, role=Membership.Role.EMPLOYEE)
    with pytest.raises(PermissionError):
        create_expense(
            ExpenseInput(
                context=ctx,
                payer_id=emp.id,
                created_by_id=emp.id,
                description="x",
                amount=Decimal("5.00"),
                currency="USD",
                date=timezone.localdate(),
                participant_ids=[emp.id],
            ),
        )
