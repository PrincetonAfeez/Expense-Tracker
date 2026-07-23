"""Tests from round-four remediation."""

from __future__ import annotations

from decimal import Decimal
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import (
    AuditLog,
    Budget,
    BusinessUnit,
    Category,
    Context,
    Expense,
    Membership,
    NotificationDelivery,
    Organization,
    Workspace,
)
from apps.core.services.expenses import ExpenseError, ExpenseInput, create_expense, update_expense
from apps.core.services import notifications as notif

User = get_user_model()


def _user(n):
    return User.objects.create_user(n, email=f"{n}@example.com")


def _group(name="G", currency="USD"):
    return Context.objects.create(type=Context.Type.GROUP, name=name, base_currency=currency)


def _business(slug="acme"):
    org = Organization.objects.create(name=slug, slug=slug)
    ws = Workspace.objects.create(organization=org, name="HQ", slug=f"hq-{slug}")
    ctx = Context.objects.create(type=Context.Type.BUSINESS, name=f"{slug} biz", base_currency="USD")
    BusinessUnit.objects.create(context=ctx, workspace=ws)
    return org, ctx


def _draft(ctx, user, amount="10.00", currency="USD"):
    return create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=user.id,
            created_by_id=user.id,
            description="x",
            amount=Decimal(amount),
            currency=currency,
            date=timezone.localdate(),
            participant_ids=[user.id],
        ),
        submit=False,
    )


# ------------------------------------------------------------------ S1


@pytest.mark.django_db
def test_expense_patch_and_delete_are_blocked():
    ctx = _group()
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice)
    expense = _draft(ctx, alice)
    client = APIClient()
    client.force_authenticate(alice)
    # Raw PATCH/PUT/DELETE are not allowed on expenses.
    assert (
        client.patch(f"/api/v1/expenses/{expense.id}/", {"original_amount": "9999.00"}, format="json").status_code
        == 405
    )
    assert client.delete(f"/api/v1/expenses/{expense.id}/").status_code == 405
    expense.refresh_from_db()
    assert expense.original_amount == Decimal("10.00")


@pytest.mark.django_db
def test_draft_edit_recomputes_and_posted_is_immutable():
    ctx = _group()
    alice = _user("alice")
    bob = _user("bob")
    Membership.objects.create(context=ctx, user=alice)
    Membership.objects.create(context=ctx, user=bob)
    draft = _draft(ctx, alice)
    updated = update_expense(draft, alice, {"amount": Decimal("20.00"), "participant_ids": [alice.id, bob.id]})
    assert updated.original_amount == Decimal("20.00")
    assert updated.converted_amount == Decimal("20.00")
    assert sorted(s.allocated_amount for s in updated.splits.all()) == [Decimal("10.00"), Decimal("10.00")]
    # Once submitted it can no longer be edited.
    from apps.core.services.expenses import submit_expense

    submit_expense(draft, alice)
    with pytest.raises(ExpenseError):
        update_expense(draft, alice, {"amount": Decimal("5.00")})


@pytest.mark.django_db
def test_discard_only_drafts():
    ctx = _group()
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice)
    from apps.core.services.expenses import discard_draft, submit_expense

    draft = _draft(ctx, alice)
    discard_draft(draft, alice)
    assert not Expense.objects.filter(pk=draft.id).exists()
    posted = _draft(ctx, alice)
    submit_expense(posted, alice)
    with pytest.raises(ExpenseError):
        discard_draft(posted, alice)


# ------------------------------------------------------------------ S2


@pytest.mark.django_db
def test_three_decimal_currency_split():
    ctx = _group(currency="BHD")  # 3 decimal places
    users = [_user(f"u{i}") for i in range(3)]
    for u in users:
        Membership.objects.create(context=ctx, user=u)
    expense = create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=users[0].id,
            created_by_id=users[0].id,
            description="Coffee",
            amount=Decimal("1.000"),
            currency="BHD",
            date=timezone.localdate(),
            participant_ids=[u.id for u in users],
        ),
        submit=True,
    )
    amounts = sorted(s.allocated_amount for s in expense.splits.all())
    # 1.000 BHD across 3 -> thousandths, reconciling exactly (no truncation).
    assert amounts == [Decimal("0.333"), Decimal("0.333"), Decimal("0.334")]
    assert sum(amounts) == Decimal("1.000")


# ------------------------------------------------------------------ S3


@pytest.mark.django_db
def test_failed_notification_is_retried_then_dead_letters():
    alice = _user("alice")
    notif.queue_notification(alice, "expense.approved", "d1", {"expense_id": 1})
    delivery = NotificationDelivery.objects.get(dedupe_key="d1")
    # Force the email backend to fail, then confirm retry scheduling and eventual dead-letter.
    with mock.patch("apps.core.services.notifications.send_mail", side_effect=RuntimeError("smtp down")):
        for _ in range(delivery.max_attempts):
            NotificationDelivery.objects.filter(status=NotificationDelivery.Status.FAILED).update(
                next_attempt_at=timezone.now()
            )
            notif.deliver_pending()
    delivery.refresh_from_db()
    assert delivery.status == NotificationDelivery.Status.FAILED
    assert delivery.attempts >= delivery.max_attempts
    assert delivery.next_attempt_at is None  # terminal dead-letter


# ------------------------------------------------------------------ S4


@pytest.mark.django_db
def test_budget_exceeded_notifies_members():
    ctx = Context.objects.create(type=Context.Type.PERSONAL, name="P", base_currency="USD")
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice)
    cat = Category.objects.create(context=ctx, name="Food")
    Budget.objects.create(context=ctx, category=cat, month=timezone.localdate().replace(day=1), amount=Decimal("5.00"))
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
    call_command("process_outbox")
    assert NotificationDelivery.objects.filter(user=alice, topic="budget.exceeded").exists()


# ------------------------------------------------------------------ S6 / S8


@pytest.mark.django_db
def test_taxonomy_writes_require_admin_role():
    ctx = _group()
    admin = _user("admin")
    member = _user("member")
    Membership.objects.create(context=ctx, user=admin, role=Membership.Role.OWNER)
    Membership.objects.create(context=ctx, user=member, role=Membership.Role.MEMBER)

    member_client = APIClient()
    member_client.force_authenticate(member)
    assert member_client.post("/api/v1/tags/", {"context": ctx.id, "name": "x"}, format="json").status_code == 403

    admin_client = APIClient()
    admin_client.force_authenticate(admin)
    assert admin_client.post("/api/v1/tags/", {"context": ctx.id, "name": "x"}, format="json").status_code == 201


@pytest.mark.django_db
def test_membership_management_is_admin_gated():
    ctx = _group()
    admin = _user("admin")
    newbie = _user("newbie")
    Membership.objects.create(context=ctx, user=admin, role=Membership.Role.OWNER)
    client = APIClient()
    client.force_authenticate(admin)
    resp = client.post("/api/v1/memberships/", {"context": ctx.id, "user": newbie.id, "role": "member"}, format="json")
    assert resp.status_code == 201
    assert Membership.objects.filter(context=ctx, user=newbie, state=Membership.State.ACTIVE).exists()


# ------------------------------------------------------------------ S7


@pytest.mark.django_db
def test_audit_captures_request_id():
    ctx = _group()
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice)
    client = APIClient()
    client.force_authenticate(alice)
    client.post(
        "/api/v1/expenses/",
        {
            "context": ctx.id,
            "description": "x",
            "amount": "10.00",
            "currency": "USD",
            "date": str(timezone.localdate()),
        },
        format="json",
        HTTP_X_REQUEST_ID="req-abc-123",
    )
    audit = AuditLog.objects.filter(action="expense.created").latest("id")
    assert audit.request_id == "req-abc-123"
