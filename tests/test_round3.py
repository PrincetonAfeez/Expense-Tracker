"""Tests from round-three remediation."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import (
    AuditLog,
    BusinessUnit,
    Context,
    ExportJob,
    Expense,
    FxRate,
    IdempotencyRecord,
    Membership,
    OutboxEvent,
    Organization,
    Split,
    Workspace,
)
from apps.core.services.expenses import ExpenseInput, create_expense
from apps.core.services.fx import convert
from apps.core.services.settlements import SettlementInput, record_settlement
from apps.core.services.workflows import approve

User = get_user_model()
PNG = b"\x89PNG\r\n\x1a\n" + b"data"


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


# ------------------------------------------------------------------ R1


@pytest.mark.django_db
def test_non_member_participant_rejected():
    ctx = _group()
    alice = _user("alice")
    stranger = _user("stranger")
    Membership.objects.create(context=ctx, user=alice)
    with pytest.raises(ValueError):
        create_expense(
            ExpenseInput(
                context=ctx,
                payer_id=alice.id,
                created_by_id=alice.id,
                description="x",
                amount=Decimal("10.00"),
                currency="USD",
                date=timezone.localdate(),
                participant_ids=[alice.id, stranger.id],
            ),
            submit=True,
        )
    # Bad user id no longer 500s — it's a clean domain error.
    with pytest.raises(ValueError):
        create_expense(
            ExpenseInput(
                context=ctx,
                payer_id=alice.id,
                created_by_id=alice.id,
                description="x",
                amount=Decimal("10.00"),
                currency="USD",
                date=timezone.localdate(),
                participant_ids=[alice.id, 999999],
            ),
        )


# ------------------------------------------------------------------ R2


@pytest.mark.django_db
def test_settlement_to_non_member_rejected():
    ctx = _group()
    alice = _user("alice")
    bob = _user("bob")
    outsider = _user("outsider")
    Membership.objects.create(context=ctx, user=alice)
    Membership.objects.create(context=ctx, user=bob)
    with pytest.raises(ValueError):
        record_settlement(
            SettlementInput(
                context=ctx,
                payer_id=bob.id,
                payee_id=outsider.id,
                amount=Decimal("5.00"),
                currency="USD",
                recorded_by_id=alice.id,
            )
        )


# ------------------------------------------------------------------ R3


@pytest.mark.django_db
def test_zero_decimal_currency_split():
    ctx = _group(currency="JPY")
    users = [_user(f"u{i}") for i in range(3)]
    for u in users:
        Membership.objects.create(context=ctx, user=u)
    expense = create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=users[0].id,
            created_by_id=users[0].id,
            description="Ramen",
            amount=Decimal("1000"),
            currency="JPY",
            date=timezone.localdate(),
            participant_ids=[u.id for u in users],
        ),
        submit=True,
    )
    amounts = sorted(s.allocated_amount for s in expense.splits.all())
    # ¥1000 across 3 -> whole yen, no fractional sen, and reconciles exactly.
    assert amounts == [Decimal("333.00"), Decimal("333.00"), Decimal("334.00")]
    assert sum(amounts) == Decimal("1000")


# ------------------------------------------------------------------ R4


@pytest.mark.django_db
def test_receipt_download_is_access_controlled(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    from apps.core.services.receipts import upload_receipt

    ctx = _group()
    alice = _user("alice")
    outsider = _user("outsider")
    Membership.objects.create(context=ctx, user=alice)
    receipt = upload_receipt(ctx, alice, "r.png", "image/png", PNG)

    owner = APIClient()
    owner.force_authenticate(alice)
    ok = owner.get(f"/api/v1/receipts/{receipt.id}/download/")
    assert ok.status_code == 200
    assert b"".join(ok.streaming_content) == PNG

    other = APIClient()
    other.force_authenticate(outsider)
    assert other.get(f"/api/v1/receipts/{receipt.id}/download/").status_code == 404


# ------------------------------------------------------------------ R5


@pytest.mark.django_db
def test_outbox_dead_letters_poison_events():
    from django.core.management import call_command

    # An export.requested event pointing at an unknown export type makes the
    # handler raise; with max_attempts=1 it must dead-letter, not loop forever.
    job = ExportJob.objects.create(requested_by=_user("alice"), export_type="bogus", status=ExportJob.Status.QUEUED)
    event = OutboxEvent.objects.create(
        topic="export.requested", payload={"export_id": job.id}, idempotency_key="poison-1", max_attempts=1
    )
    call_command("process_outbox")
    event.refresh_from_db()
    assert event.status == OutboxEvent.Status.FAILED
    assert event.attempts == 1
    assert event.last_error


# ------------------------------------------------------------------ R6


@pytest.mark.django_db
def test_fx_falls_back_to_most_recent_rate():
    today = timezone.localdate()
    FxRate.objects.create(
        base_currency="EUR",
        quote_currency="USD",
        rate_date=today - timedelta(days=3),
        units_quote_per_base=Decimal("1.10"),
    )
    converted, rate = convert(Decimal("10.00"), "EUR", "USD", transaction_date=today)
    assert rate == Decimal("1.10")
    assert converted == Decimal("11.00")


# ------------------------------------------------------------------ R9


@pytest.mark.django_db
def test_workflow_transitions_are_audited():
    org, ctx = _business()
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
    approve(expense, manager)
    assert AuditLog.objects.filter(object_type="Expense", object_id=str(expense.id), action="expense.approved").exists()


# ------------------------------------------------------------------ R13


@pytest.mark.django_db
def test_exact_split_via_api():
    ctx = _group()
    alice = _user("alice")
    bob = _user("bob")
    Membership.objects.create(context=ctx, user=alice)
    Membership.objects.create(context=ctx, user=bob)
    client = APIClient()
    client.force_authenticate(alice)
    resp = client.post(
        "/api/v1/expenses/",
        {
            "context": ctx.id,
            "description": "Dinner",
            "amount": "30.00",
            "currency": "USD",
            "date": str(timezone.localdate()),
            "split_method": "exact",
            "exact_amounts": {str(alice.id): "20.00", str(bob.id): "10.00"},
        },
        format="json",
    )
    assert resp.status_code == 201, resp.data
    expense = Expense.objects.get(pk=resp.data["id"])
    got = {s.participant_id: s.allocated_amount for s in expense.splits.all()}
    assert got == {alice.id: Decimal("20.00"), bob.id: Decimal("10.00")}
    assert all(s.method == Split.Method.EXACT for s in expense.splits.all())


# ------------------------------------------------------------------ R8


@pytest.mark.django_db
def test_prune_operational_data():
    from django.core.management import call_command

    rec = IdempotencyRecord.objects.create(
        user=_user("alice"),
        key="k",
        method="POST",
        path="/api/v1/expenses/",
        request_fingerprint="f",
        response_status=201,
        response_body={},
    )
    IdempotencyRecord.objects.filter(pk=rec.pk).update(created_at=timezone.now() - timedelta(days=5))
    call_command("prune_operational_data")
    assert not IdempotencyRecord.objects.filter(pk=rec.pk).exists()
