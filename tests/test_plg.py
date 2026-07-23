"""Tests for product-led growth features."""

from __future__ import annotations

import base64
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import (
    AccountingConnection,
    BankConnection,
    BankTransaction,
    BusinessUnit,
    Context,
    Expense,
    Membership,
    Organization,
    OrganizationMembership,
    Payment,
    Settlement,
    Subscription,
    WebhookDelivery,
    WebhookEndpoint,
    Workspace,
)
from apps.core.services import accounting, bankfeed, billing, invitations, pay
from apps.core.services.expenses import ExpenseInput, create_expense
from apps.core.services.sso import SSOError, sso_authenticate
from apps.core.services.workflows import approve

User = get_user_model()
PNG = b"\x89PNG\r\n\x1a\n" + b"payload"


def _user(n, email=None):
    return User.objects.create_user(n, email=email or f"{n}@example.com")


def _group(name="G"):
    return Context.objects.create(type=Context.Type.GROUP, name=name, base_currency="USD")


def _business(slug="acme", plan=None):
    org = Organization.objects.create(name=slug, slug=slug)
    ws = Workspace.objects.create(organization=org, name="HQ", slug=f"hq-{slug}")
    ctx = Context.objects.create(type=Context.Type.BUSINESS, name=f"{slug} biz", base_currency="USD")
    BusinessUnit.objects.create(context=ctx, workspace=ws)
    if plan:
        actor = _user(f"{slug}_owner")
        billing.subscribe(org, plan, actor, trial_days=0)
    return org, ctx


# ------------------------------------------------------------------ billing


@pytest.mark.django_db
def test_billing_subscribe_and_entitlements():
    org, ctx = _business("acme", plan=None)
    # No subscription -> free plan -> business features disabled.
    assert billing.has_feature(ctx, "approvals") is False
    owner = _user("owner")
    sub = billing.subscribe(org, "business", owner, trial_days=14)
    assert sub.status == Subscription.Status.TRIALING
    assert sub.gateway_customer_id and sub.gateway_subscription_id
    assert billing.has_feature(ctx, "approvals") is True
    assert billing.has_feature(ctx, "sso") is False  # enterprise-only
    invoice = billing.issue_invoice(sub)
    assert invoice.status == invoice.Status.PAID


# ------------------------------------------------------------------ invitations + signup


@pytest.mark.django_db
def test_invitation_flow_and_signup():
    ctx = _group()
    admin = _user("admin")
    Membership.objects.create(context=ctx, user=admin, role=Membership.Role.OWNER)
    inv = invitations.invite_member(ctx, "newbie@example.com", "member", admin)
    assert len(mail.outbox) == 1
    # New user signs up self-serve, then accepts.
    newbie, personal = invitations.self_serve_signup("newbie", "newbie@example.com", "pw12345!")
    assert personal.type == Context.Type.PERSONAL
    membership = invitations.accept_invitation(inv.token, newbie)
    assert membership.state == Membership.State.ACTIVE
    inv.refresh_from_db()
    assert inv.status == inv.Status.ACCEPTED


# ------------------------------------------------------------------ SSO


@pytest.mark.django_db
def test_sso_jit_provisioning():
    from apps.core.models import SSOConnection

    org = Organization.objects.create(name="Acme", slug="acme")
    SSOConnection.objects.create(organization=org, provider="simulated", email_domain="acme.io")
    user, conn = sso_authenticate("jane@acme.io")
    assert user.username == "jane@acme.io"
    with pytest.raises(SSOError):
        sso_authenticate("nobody@nodomain.com")


# ------------------------------------------------------------------ email ingest


@pytest.mark.django_db
def test_email_ingest_creates_draft(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    from apps.core.services.ingest import ingest_receipt_email

    ctx = _group()
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice)
    result = ingest_receipt_email(ctx, "alice@example.com", "lunch.png", "image/png", PNG, text_hint="TOTAL 42.50")
    assert result["expense_id"] is not None
    expense = Expense.objects.get(pk=result["expense_id"])
    assert expense.status == Expense.Status.DRAFT
    assert expense.original_amount == Decimal("42.50")
    assert expense.receipt_id == result["receipt_id"]


# ------------------------------------------------------------------ accounting


@pytest.mark.django_db
def test_accounting_sync():
    org, ctx = _business("acme", plan="business")
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice, role=Membership.Role.EMPLOYEE)
    create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=alice.id,
            created_by_id=alice.id,
            description="Dinner",
            amount=Decimal("20.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[alice.id],
        ),
        submit=True,
    )
    conn = AccountingConnection.objects.create(organization=org, provider="simulated")
    assert accounting.sync_context(conn, ctx) == 1
    assert accounting.sync_context(conn, ctx) == 0  # idempotent


# ------------------------------------------------------------------ bank feed


@pytest.mark.django_db
def test_bank_feed_sync_and_automatch():
    ctx = _group()
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice)
    create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=alice.id,
            created_by_id=alice.id,
            description="Coffee",
            amount=Decimal("4.50"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[alice.id],
        ),
        submit=True,
    )
    conn = BankConnection.objects.create(context=ctx, provider="simulated", institution="SimBank")
    assert bankfeed.sync_transactions(conn) == 1
    assert bankfeed.auto_match(conn) == 1
    assert conn.transactions.filter(status=BankTransaction.Status.MATCHED).count() == 1


# ------------------------------------------------------------------ payments


@pytest.mark.django_db
def test_balances_are_exact_decimals_after_settle():
    """Regression for the SQLite float-SUM artifact: balances must be exact,
    quantized Decimals (no 7e-15 residue) after an awkward-cent settle-up."""
    from apps.core.selectors import member_balances
    from apps.core.services.ledger import balances_for_context

    ctx = _group("Trip")
    alice = _user("alice")
    bob = _user("bob")
    Membership.objects.create(context=ctx, user=alice)
    Membership.objects.create(context=ctx, user=bob)
    create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=alice.id,
            created_by_id=alice.id,
            description="Groceries",
            amount=Decimal("91.37"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[alice.id, bob.id],
        ),
        submit=True,
    )  # bob owes 45.68
    pay.settle_up(ctx, bob.id, alice.id, Decimal("45.68"), "USD", bob)

    bal = balances_for_context(ctx)
    for v in bal.values():
        assert isinstance(v, Decimal)
        assert v == v.quantize(Decimal("0.01"))  # no sub-cent float residue
    assert bal.get(f"user:{alice.id}", Decimal("0")) == Decimal("0.00")
    assert bal.get(f"user:{bob.id}", Decimal("0")) == Decimal("0.00")
    mb = {r["account_ref"]: r["balance"] for r in member_balances(ctx)}
    assert all(isinstance(x, Decimal) and x == x.quantize(Decimal("0.01")) for x in mb.values())


@pytest.mark.django_db
def test_settle_up_moves_money_and_clears_balance():
    ctx = _group("Dinner")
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
            amount=Decimal("100.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[alice.id, bob.id],
        ),
        submit=True,
    )  # bob owes 50
    payment = pay.settle_up(ctx, bob.id, alice.id, Decimal("50.00"), "USD", bob)
    assert payment.status == Payment.Status.SUCCEEDED
    assert Settlement.objects.filter(context=ctx).count() == 1


@pytest.mark.django_db
def test_payout_requires_feature_and_reimburses():
    org, ctx = _business("acme", plan="business")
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
    payment = pay.payout_reimbursement(expense, finance)
    assert payment.status == Payment.Status.SUCCEEDED
    expense.refresh_from_db()
    assert expense.status == Expense.Status.REIMBURSED

    # On the free plan the payout is blocked by entitlements.
    org2, ctx2 = _business("beta", plan=None)
    emp2 = _user("emp2")
    Membership.objects.create(context=ctx2, user=emp2, role=Membership.Role.EMPLOYEE)
    e2 = create_expense(
        ExpenseInput(
            context=ctx2,
            payer_id=emp2.id,
            created_by_id=emp2.id,
            description="x",
            amount=Decimal("10.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[emp2.id],
        ),
        submit=True,
    )
    with pytest.raises(PermissionError):
        pay.payout_reimbursement(e2, emp2)


# ------------------------------------------------------------------ webhooks


@pytest.mark.django_db
def test_webhooks_fan_out_and_deliver():
    ctx = _group()
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice)
    WebhookEndpoint.objects.create(created_by=alice, url="https://example.com/hook", topics=["expense.submitted"])
    create_expense(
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
    call_command("process_outbox")
    assert WebhookDelivery.objects.filter(
        event_topic="expense.submitted", status=WebhookDelivery.Status.DELIVERED
    ).exists()


# ------------------------------------------------------------------ assistant


@pytest.mark.django_db
def test_ai_assistant_parses_query():
    ctx = _group()
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice)
    for amt in ("600.00", "50.00"):
        create_expense(
            ExpenseInput(
                context=ctx,
                payer_id=alice.id,
                created_by_id=alice.id,
                description="x",
                amount=Decimal(amt),
                currency="USD",
                date=timezone.localdate(),
                participant_ids=[alice.id],
            ),
            submit=True,
        )
    from apps.core.services.assistant import ask

    result = ask(alice, "show expenses over 500 without receipts")
    assert "no receipt" in result["filters"]
    assert result["count"] == 1  # only the 600 one


# ------------------------------------------------------------------ API smoke


@pytest.mark.django_db
def test_plg_api_endpoints_smoke(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    org, ctx = _business("acme", plan="business")
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice, role=Membership.Role.OWNER)
    OrganizationMembership.objects.create(organization=org, user=alice, role=OrganizationMembership.Role.OWNER)
    client = APIClient()
    client.force_authenticate(alice)
    assert client.get("/api/v1/plans/").status_code == 200
    assert client.get("/api/v1/subscriptions/").status_code == 200
    assert client.get("/api/v1/payments/").status_code == 200
    assert client.get("/api/v1/webhook-endpoints/").status_code == 200
    # Inbound email endpoint
    r = client.post(
        "/api/v1/inbound-email/",
        {
            "context": ctx.id,
            "sender_email": "alice@example.com",
            "filename": "r.png",
            "content_type": "image/png",
            "content_base64": base64.b64encode(PNG).decode(),
            "text_hint": "TOTAL 9.99",
        },
        format="json",
    )
    assert r.status_code == 201
    # Assistant
    assert client.post("/api/v1/assistant/ask/", {"question": "total by category"}, format="json").status_code == 200
