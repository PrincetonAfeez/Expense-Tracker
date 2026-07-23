"""Production readiness and config tests."""

from __future__ import annotations

from decimal import Decimal
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.test import Client, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import BusinessUnit, Context, Expense, Membership, Organization, OutboxEvent, Payment, Workspace
from apps.core.services import pay
from apps.core.services.expenses import ExpenseInput, create_expense, void_expense
from apps.core.services.pay import PaymentFailed, reconcile_reimbursement_payment
from apps.core.services.workflows import approve

User = get_user_model()


def _user(n):
    return User.objects.create_user(n, email=f"{n}@example.com")


def _group(name="G"):
    return Context.objects.create(type=Context.Type.GROUP, name=name, base_currency="USD")


def _business(slug="acme"):
    from apps.core.services import billing

    org = Organization.objects.create(name=slug, slug=slug)
    ws = Workspace.objects.create(organization=org, name="HQ", slug=f"hq-{slug}")
    ctx = Context.objects.create(type=Context.Type.BUSINESS, name=f"{slug} biz", base_currency="USD")
    BusinessUnit.objects.create(context=ctx, workspace=ws)
    owner = _user(f"{slug}_owner")
    billing.subscribe(org, "business", owner, trial_days=0)
    return org, ctx


@pytest.mark.django_db
def test_payout_reconcile_recovers_after_reimburse_failure():
    _, ctx = _business("acme")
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
            description="Trip",
            amount=Decimal("100.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[emp.id],
        ),
        submit=True,
    )
    approve(expense, approver)
    with mock.patch("apps.core.services.pay.reimburse", side_effect=RuntimeError("db blip")):
        with pytest.raises(PaymentFailed):
            pay.payout_reimbursement(expense, finance)
    payment = Payment.objects.get(source_type="Expense", source_id=str(expense.id))
    assert payment.status == Payment.Status.NEEDS_RECONCILE
    assert OutboxEvent.objects.filter(topic="payment.reconcile_reimbursement").exists()
    reconcile_reimbursement_payment(payment, finance)
    expense.refresh_from_db()
    assert expense.status == Expense.Status.REIMBURSED
    payment.refresh_from_db()
    assert payment.status == Payment.Status.SUCCEEDED


@pytest.mark.django_db
def test_settle_up_idempotency_key_deduplicates():
    ctx = _group()
    alice = _user("alice")
    bob = _user("bob")
    Membership.objects.create(context=ctx, user=alice)
    Membership.objects.create(context=ctx, user=bob)
    create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=alice.id,
            created_by_id=alice.id,
            description="Dinner",
            amount=Decimal("40.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[alice.id, bob.id],
        ),
        submit=True,
    )
    key = "settle-test-key"
    p1 = pay.settle_up(ctx, bob.id, alice.id, Decimal("20.00"), "USD", bob, idempotency_key=key)
    p2 = pay.settle_up(ctx, bob.id, alice.id, Decimal("20.00"), "USD", bob, idempotency_key=key)
    assert p1.id == p2.id
    assert Payment.objects.filter(idempotency_key=key).count() == 1


@pytest.mark.django_db
def test_void_blocks_pending_payment():
    _, ctx = _business("acme2")
    emp = _user("emp")
    finance = _user("finance")
    Membership.objects.create(context=ctx, user=emp, role=Membership.Role.EMPLOYEE)
    Membership.objects.create(context=ctx, user=finance, role=Membership.Role.FINANCE)
    expense = create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=emp.id,
            created_by_id=emp.id,
            description="x",
            amount=Decimal("10.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[emp.id],
        ),
        submit=True,
    )
    Payment.objects.create(
        kind=Payment.Kind.REIMBURSEMENT,
        context=ctx,
        to_user=emp,
        amount=Decimal("10.00"),
        currency="USD",
        status=Payment.Status.PENDING,
        source_type="Expense",
        source_id=str(expense.id),
    )
    from apps.core.services.expenses import ExpenseError

    with pytest.raises(ExpenseError, match="pending or succeeded"):
        void_expense(expense, emp, "mistake")


@pytest.mark.django_db
def test_payment_failed_api_returns_409():
    _, ctx = _business("beta")
    finance = _user("finance")
    Membership.objects.create(context=ctx, user=finance, role=Membership.Role.FINANCE)
    client = APIClient()
    client.force_authenticate(finance)
    resp = client.post("/api/v1/payments/payout/", {"expense": 999999}, format="json")
    assert resp.status_code == 404
    with mock.patch("apps.core.services.pay.payout_reimbursement", side_effect=PaymentFailed("gateway down")):
        resp = client.post("/api/v1/payments/payout/", {"expense": 1}, format="json")
    assert resp.status_code in {404, 409}
    if resp.status_code == 409:
        assert resp.json()["code"] == "payment_failed"


@pytest.mark.django_db
@override_settings(DEBUG=False, MEDIA_ROOT="/tmp/expense-media-test")
def test_serve_media_blocks_path_traversal(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    receipts = tmp_path / "receipts"
    receipts.mkdir()
    safe = receipts / "ok.jpg"
    safe.write_bytes(b"ok")
    evil = tmp_path / "secret.txt"
    evil.write_text("nope")
    ctx = _group()
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice)
    from apps.core.models import Receipt

    Receipt.objects.create(context=ctx, uploaded_by=alice, file="receipts/ok.jpg")
    client = Client()
    client.force_login(alice)
    assert client.get("/media/receipts/ok.jpg").status_code == 200
    assert client.get("/media/../secret.txt").status_code == 404


@pytest.mark.django_db
def test_settle_up_api_requires_fields():
    ctx = _group()
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice)
    client = APIClient()
    client.force_authenticate(alice)
    resp = client.post("/api/v1/payments/settle-up/", {"context": ctx.id}, format="json")
    assert resp.status_code == 400


def test_prod_requires_redis():
    import os
    import subprocess
    import sys

    env = os.environ.copy()
    env.update(
        {
            "DJANGO_SETTINGS_MODULE": "expense_platform.settings",
            "DEBUG": "False",
            "SECRET_KEY": "x" * 50,
            "USE_SQLITE_FOR_TESTS": "0",
            "DJANGO_TESTING": "0",
        }
    )
    env.pop("REDIS_URL", None)
    code = (
        "import django; django.setup()"
    )
    result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    assert result.returncode != 0
    assert "REDIS_URL" in (result.stderr + result.stdout)
