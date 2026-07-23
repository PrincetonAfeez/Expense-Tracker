"""Regression tests for assorted bug fixes."""

from __future__ import annotations

from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.db import DatabaseError, transaction
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import (
    APIToken,
    BusinessUnit,
    Context,
    Expense,
    FxRate,
    LedgerEntry,
    Membership,
    Organization,
    Workspace,
)
from apps.core.services.expenses import ExpenseError, ExpenseInput, create_expense, submit_expense
from apps.core.services.fx import capture_rate
from apps.core.services.ledger import FX_DIFFERENCE_ACCOUNT, balances_for_context
from apps.core.services.settlements import SettlementInput, record_settlement
from apps.core.services.workflows import approve
from apps.core.views import _participants_for


def _user(name):
    return get_user_model().objects.create_user(name)


def _group(name="Trip"):
    ctx = Context.objects.create(type=Context.Type.GROUP, name=name, base_currency="USD")
    return ctx


# ---------------------------------------------------------------- pagination


@pytest.mark.django_db
def test_api_list_endpoints_paginate_without_500():
    alice = _user("alice")
    client = APIClient()
    client.force_authenticate(alice)
    for path in ["/api/v1/contexts/", "/api/v1/expenses/", "/api/v1/ledger/", "/api/v1/settlements/"]:
        resp = client.get(path)
        assert resp.status_code == 200, (path, resp.status_code, resp.data)
        assert "results" in resp.data


# ------------------------------------------------------------- error envelope


@pytest.mark.django_db
def test_error_envelope_on_invalid_context():
    # A context the caller cannot see is not selectable (deny-by-default), so
    # this returns a 400 validation error wrapped in the stable envelope.
    alice = _user("alice")
    outsider = _user("outsider")
    ctx = _group()
    Membership.objects.create(context=ctx, user=alice)
    client = APIClient()
    client.force_authenticate(outsider)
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
    assert resp.status_code == 400
    assert set(resp.data.keys()) == {"code", "message", "fields", "request_id"}


@pytest.mark.django_db
def test_error_envelope_forbidden_on_wrong_role():
    org = Organization.objects.create(name="Acme", slug="acme2")
    ws = Workspace.objects.create(organization=org, name="HQ", slug="hq2")
    ctx = Context.objects.create(type=Context.Type.BUSINESS, name="Acme", base_currency="USD")
    BusinessUnit.objects.create(context=ctx, workspace=ws)
    emp = _user("emp")
    peer = _user("peer")
    Membership.objects.create(context=ctx, user=emp, role=Membership.Role.EMPLOYEE)
    Membership.objects.create(context=ctx, user=peer, role=Membership.Role.MEMBER)
    expense = create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=emp.id,
            created_by_id=emp.id,
            description="d",
            amount=Decimal("20.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[emp.id],
        ),
        submit=True,
    )
    client = APIClient()
    client.force_authenticate(peer)
    resp = client.post(f"/api/v1/expenses/{expense.id}/approve/")
    assert resp.status_code == 403
    assert resp.data["code"] == "forbidden"
    assert set(resp.data.keys()) == {"code", "message", "fields", "request_id"}


# --------------------------------------------------------- ledger immutability


@pytest.mark.django_db
def test_ledger_entries_cannot_be_updated_or_deleted_at_db_level():
    alice = _user("alice")
    ctx = _group()
    Membership.objects.create(context=ctx, user=alice)
    expense = create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=alice.id,
            created_by_id=alice.id,
            description="s",
            amount=Decimal("10.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[alice.id],
        ),
        submit=True,
    )
    entry = LedgerEntry.objects.filter(source_id=str(expense.id)).first()
    # Bypasses the Python save()/delete() guard -> must be stopped by the DB trigger.
    with pytest.raises(DatabaseError):
        with transaction.atomic():
            LedgerEntry.objects.filter(pk=entry.pk).update(amount=Decimal("0.00"))
    with pytest.raises(DatabaseError):
        with transaction.atomic():
            LedgerEntry.objects.filter(pk=entry.pk).delete()


# ------------------------------------------------- transition locking / idem


@pytest.mark.django_db
def test_submit_is_single_shot_and_ledger_posts_once():
    alice = _user("alice")
    ctx = _group()
    Membership.objects.create(context=ctx, user=alice)
    expense = create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=alice.id,
            created_by_id=alice.id,
            description="s",
            amount=Decimal("30.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[alice.id],
        ),
        submit=False,
    )
    submit_expense(expense, alice)
    with pytest.raises(ValueError):
        submit_expense(expense, alice)
    posted = LedgerEntry.objects.filter(source_id=str(expense.id), entry_type=LedgerEntry.EntryType.PAYMENT)
    assert posted.count() == 1


# --------------------------------------------------------------- FX triangulation


@pytest.mark.django_db
def test_fx_triangulates_through_provider_base():
    today = timezone.localdate()
    # EUR->USD direct; GBP->USD direct (so USD->GBP is an inverse leg).
    FxRate.objects.create(
        base_currency="EUR", quote_currency="USD", rate_date=today, units_quote_per_base=Decimal("1.10")
    )
    FxRate.objects.create(
        base_currency="GBP", quote_currency="USD", rate_date=today, units_quote_per_base=Decimal("1.25")
    )
    rate = capture_rate("EUR", "GBP", transaction_date=today)
    # EUR->USD (1.10) then USD->GBP (1/1.25) at full precision.
    assert rate == Decimal("1.10") * (Decimal("1") / Decimal("1.25"))


# ---------------------------------------------------- settlement + FX difference


@pytest.mark.django_db
def test_settlement_clears_payer_and_parks_fx_difference():
    alice = _user("alice")
    bob = _user("bob")
    ctx = _group("Dinner")
    Membership.objects.create(context=ctx, user=alice)
    Membership.objects.create(context=ctx, user=bob)
    today = timezone.localdate()
    FxRate.objects.create(
        base_currency="EUR", quote_currency="USD", rate_date=today, units_quote_per_base=Decimal("0.96")
    )
    create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=alice.id,
            created_by_id=alice.id,
            description="Dinner",
            amount=Decimal("100.00"),
            currency="USD",
            date=today,
            participant_ids=[alice.id, bob.id],
        ),
        submit=True,
    )
    # bob owes 50; he pays EUR 50 (=$48 cash) intended to clear the full $50 debt.
    record_settlement(
        SettlementInput(
            context=ctx,
            payer_id=bob.id,
            payee_id=alice.id,
            amount=Decimal("50.00"),
            currency="EUR",
            recorded_by_id=bob.id,
            clears_base_amount=Decimal("50.00"),
        )
    )
    balances = balances_for_context(ctx)
    assert balances[f"user:{bob.id}"] == Decimal("0.00")  # payer clears exactly
    assert balances[FX_DIFFERENCE_ACCOUNT] == Decimal("-2.00")  # 48 cash - 50 cleared
    assert sum(balances.values()) == Decimal("0.00")  # ledger stays balanced


# ---------------------------------------------------------- authorization / SoD


@pytest.mark.django_db
def test_only_authorized_roles_can_approve_and_not_submitter():
    org = Organization.objects.create(name="Acme", slug="acme")
    ws = Workspace.objects.create(organization=org, name="HQ", slug="hq")
    ctx = Context.objects.create(type=Context.Type.BUSINESS, name="Acme", base_currency="USD")
    BusinessUnit.objects.create(context=ctx, workspace=ws)
    emp = _user("emp")
    peer = _user("peer")
    manager = _user("manager")
    Membership.objects.create(context=ctx, user=emp, role=Membership.Role.EMPLOYEE)
    Membership.objects.create(context=ctx, user=peer, role=Membership.Role.MEMBER)
    Membership.objects.create(context=ctx, user=manager, role=Membership.Role.APPROVER)
    expense = create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=emp.id,
            created_by_id=emp.id,
            description="Dinner",
            amount=Decimal("20.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[emp.id],
        ),
        submit=True,
    )
    with pytest.raises(PermissionError):  # submitter cannot approve
        approve(expense, emp)
    with pytest.raises(PermissionError):  # wrong role cannot approve
        approve(expense, peer)
    approved = approve(expense, manager)
    assert approved.status == Expense.Status.APPROVED


# ------------------------------------------------------------- org isolation


@pytest.mark.django_db
def test_cross_org_isolation_business_contexts():
    org_a = Organization.objects.create(name="A", slug="a")
    org_b = Organization.objects.create(name="B", slug="b")
    ws_a = Workspace.objects.create(organization=org_a, name="A", slug="wa")
    ws_b = Workspace.objects.create(organization=org_b, name="B", slug="wb")
    ctx_a = Context.objects.create(type=Context.Type.BUSINESS, name="A biz", base_currency="USD")
    ctx_b = Context.objects.create(type=Context.Type.BUSINESS, name="B biz", base_currency="USD")
    BusinessUnit.objects.create(context=ctx_a, workspace=ws_a)
    BusinessUnit.objects.create(context=ctx_b, workspace=ws_b)
    finance_a = _user("finance_a")
    Membership.objects.create(context=ctx_a, user=finance_a, role=Membership.Role.FINANCE)
    visible = set(Context.objects.visible_to(finance_a).values_list("id", flat=True))
    assert ctx_a.id in visible
    assert ctx_b.id not in visible  # finance admin of org A must never see org B


# ---------------------------------------------------------- amount validation


@pytest.mark.django_db
def test_negative_amount_rejected_by_service_and_api():
    alice = _user("alice")
    ctx = _group()
    Membership.objects.create(context=ctx, user=alice)
    with pytest.raises(ExpenseError):
        create_expense(
            ExpenseInput(
                context=ctx,
                payer_id=alice.id,
                created_by_id=alice.id,
                description="x",
                amount=Decimal("-5.00"),
                currency="USD",
                date=timezone.localdate(),
                participant_ids=[alice.id],
            )
        )
    client = APIClient()
    client.force_authenticate(alice)
    resp = client.post(
        "/api/v1/expenses/",
        {
            "context": ctx.id,
            "description": "x",
            "amount": "-5.00",
            "currency": "USD",
            "date": str(timezone.localdate()),
        },
        format="json",
    )
    assert resp.status_code == 400


@pytest.mark.django_db
def test_void_sets_voided_at():
    from apps.core.services.expenses import void_expense

    alice = _user("alice")
    ctx = _group()
    Membership.objects.create(context=ctx, user=alice)
    expense = create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=alice.id,
            created_by_id=alice.id,
            description="x",
            amount=Decimal("10.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[alice.id],
        ),
        submit=True,
    )
    voided = void_expense(expense, alice, "duplicate")
    assert voided.voided_at is not None
    assert voided.status == Expense.Status.VOIDED


def test_business_expense_is_owed_to_payer_only():
    # _participants_for is a pure function; no DB needed.
    class Ctx:
        type = Context.Type.BUSINESS

    class U:
        id = 7

    assert _participants_for(Ctx(), U()) == [7]


# --------------------------------------------------------- idempotency middleware


@pytest.mark.django_db
def test_idempotency_key_prevents_duplicate_writes():
    alice = _user("alice")
    ctx = _group()
    Membership.objects.create(context=ctx, user=alice)
    client = APIClient()
    client.force_login(alice)
    payload = {
        "context": ctx.id,
        "description": "x",
        "amount": "10.00",
        "currency": "USD",
        "date": str(timezone.localdate()),
    }
    r1 = client.post("/api/v1/expenses/", payload, format="json", HTTP_IDEMPOTENCY_KEY="key-1")
    r2 = client.post("/api/v1/expenses/", payload, format="json", HTTP_IDEMPOTENCY_KEY="key-1")
    assert r1.status_code == 201
    assert r2.status_code == 201
    assert Expense.objects.filter(context=ctx).count() == 1
    assert r2.get("Idempotent-Replay") == "true"


# ---------------------------------------------------------------- token auth


@pytest.mark.django_db
def test_api_token_authenticates_and_is_hashed():
    alice = _user("alice")
    token, raw_key = APIToken.issue(alice, "ci")
    assert token.hashed_key != raw_key  # only the hash is stored
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Api-Key {raw_key}")
    resp = client.get("/api/v1/contexts/")
    assert resp.status_code == 200
    token.revoked_at = timezone.now()
    token.save(update_fields=["revoked_at"])
    resp2 = client.get("/api/v1/contexts/")
    assert resp2.status_code == 401
