"""Tests for deeper/extended platform features."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.core.models import (
    ActivationEvent,
    ApprovalRule,
    BankConnection,
    BankTransaction,
    BusinessUnit,
    CardAuthorization,
    Category,
    Context,
    Expense,
    MarketplaceApp,
    Membership,
    Organization,
    RateSchedule,
    Workspace,
)
from apps.core.services import compliance, crypto, finops, growth, intelligence, marketplace, money_depth
from apps.core.services.approvals_chain import approve_step
from apps.core.services.expenses import ExpenseInput, create_expense, submit_expense

User = get_user_model()


def _user(n):
    return User.objects.create_user(n, email=f"{n}@example.com")


def _group(name="G", cur="USD"):
    return Context.objects.create(type=Context.Type.GROUP, name=name, base_currency=cur)


def _business(slug="acme"):
    org = Organization.objects.create(name=slug, slug=slug)
    ws = Workspace.objects.create(organization=org, name="HQ", slug=f"hq-{slug}")
    ctx = Context.objects.create(type=Context.Type.BUSINESS, name=f"{slug}", base_currency="USD")
    BusinessUnit.objects.create(context=ctx, workspace=ws)
    return org, ctx


def _expense(ctx, user, amount="10.00", submit=True, category=None, date_=None):
    return create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=user.id,
            created_by_id=user.id,
            description="x",
            amount=Decimal(amount),
            currency="USD",
            date=date_ or timezone.localdate(),
            participant_ids=[user.id],
            category_id=category.id if category else None,
        ),
        submit=submit,
    )


# ---------------------------------------------------------------- growth loop


@pytest.mark.django_db
def test_activation_funnel_and_referral():
    alice = _user("alice")
    ctx = _group()
    Membership.objects.create(context=ctx, user=alice)
    growth.track(alice, "signup")
    _expense(ctx, alice)
    assert ActivationEvent.objects.filter(user=alice, event="first_expense").exists()
    counts = growth.funnel_counts()
    assert counts["signup"] >= 1 and counts["first_expense"] >= 1

    ref = growth.get_or_create_referral_code(alice)
    from apps.core.services.invitations import self_serve_signup

    newbie, _ = self_serve_signup("newbie", "newbie@example.com", "pw123456", referral_code=ref.code)
    ref.refresh_from_db()
    assert ref.status == ref.Status.CONVERTED
    from apps.core.models import AccountCredit

    assert AccountCredit.objects.filter(user=alice, reason="referral_referrer").exists()
    assert AccountCredit.objects.filter(user=newbie, reason="referral_referee").exists()


@pytest.mark.django_db
def test_guest_settle_link_no_account():
    ctx = _group("Trip")
    alice = _user("alice")
    bob = _user("bob")
    Membership.objects.create(context=ctx, user=alice)
    Membership.objects.create(context=ctx, user=bob)
    _expense(ctx, alice, amount="100.00", submit=True)  # single payer; bob not owing here
    # bob owes alice via a 2-way split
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
    link = growth.create_guest_settle_link(ctx, bob, alice, Decimal("20.00"), "USD", bob)
    payment = growth.redeem_guest_settle_link(link.token)
    assert payment.status == payment.Status.SUCCEEDED
    link.refresh_from_db()
    assert link.status == link.Status.SETTLED
    with pytest.raises(ValueError):  # single-use
        growth.redeem_guest_settle_link(link.token)


# ---------------------------------------------------------------- intelligence


@pytest.mark.django_db
def test_auto_coding_and_anomaly_and_forecast():
    org, ctx = _business()
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice, role=Membership.Role.EMPLOYEE)
    from apps.core.models import Merchant

    m = Merchant.objects.create(context=ctx, raw_name="Uber", normalized_name="UBER")
    food = Category.objects.create(context=ctx, name="Travel")
    # history: this merchant coded to Travel
    create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=alice.id,
            created_by_id=alice.id,
            description="ride",
            amount=Decimal("20.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[alice.id],
            merchant_id=m.id,
            category_id=food.id,
        ),
        submit=True,
    )
    # new uncoded expense with same merchant -> suggestion
    e2 = create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=alice.id,
            created_by_id=alice.id,
            description="ride2",
            amount=Decimal("22.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[alice.id],
            merchant_id=m.id,
        ),
        submit=True,
    )
    assert intelligence.apply_auto_coding(e2) is True
    e2.refresh_from_db()
    assert e2.category_id == food.id

    # anomaly: a huge outlier vs peers
    for amt in ("18.00", "19.00", "21.00"):
        create_expense(
            ExpenseInput(
                context=ctx,
                payer_id=alice.id,
                created_by_id=alice.id,
                description="c",
                amount=Decimal(amt),
                currency="USD",
                date=timezone.localdate(),
                participant_ids=[alice.id],
                category_id=food.id,
            ),
            submit=True,
        )
    big = create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=alice.id,
            created_by_id=alice.id,
            description="big",
            amount=Decimal("500.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[alice.id],
            category_id=food.id,
        ),
        submit=True,
    )
    codes = {f.code for f in intelligence.detect_anomalies(big)}
    assert "outlier_amount" in codes

    forecast = intelligence.forecast_spend(ctx)
    assert Decimal(forecast["forecast_next_month"]) > 0
    summary = intelligence.run_ap_agent(ctx)
    assert summary["open_anomalies"] >= 1


# ------------------------------------------------------------ money depth


@pytest.mark.django_db
def test_multi_step_approval_chain():
    org, ctx = _business()
    emp = _user("emp")
    approver = _user("approver")
    finance = _user("finance")
    Membership.objects.create(context=ctx, user=emp, role=Membership.Role.EMPLOYEE)
    Membership.objects.create(context=ctx, user=approver, role=Membership.Role.APPROVER)
    Membership.objects.create(context=ctx, user=finance, role=Membership.Role.FINANCE)
    ApprovalRule.objects.create(context=ctx, order=1, approver_role="approver")
    ApprovalRule.objects.create(context=ctx, order=2, min_amount=Decimal("100"), approver_role="finance")
    expense = _expense(ctx, emp, amount="200.00", submit=True)
    assert expense.approval_steps.count() == 2
    r1 = approve_step(expense, approver)
    assert r1["final"] is False
    r2 = approve_step(expense, finance)
    assert r2["final"] is True
    expense.refresh_from_db()
    assert expense.status == Expense.Status.APPROVED


@pytest.mark.django_db
def test_spend_request_po_and_cards():
    org, ctx = _business()
    emp = _user("emp")
    finance = _user("finance")
    Membership.objects.create(context=ctx, user=emp, role=Membership.Role.EMPLOYEE)
    Membership.objects.create(context=ctx, user=finance, role=Membership.Role.FINANCE)
    sr = money_depth.create_spend_request(ctx, emp, Decimal("500"), "USD", "conference")
    sr = money_depth.decide_spend_request(sr, finance, True)
    assert sr.status == sr.Status.APPROVED

    # 3-way match needs an expense with a receipt at the PO amount
    from apps.core.services.receipts import upload_receipt

    exp = _expense(ctx, emp, amount="300.00", submit=True)
    r = upload_receipt(ctx, emp, "r.png", "image/png", b"\x89PNG\r\n\x1a\n data")
    exp.receipt = r
    exp.save(update_fields=["receipt"])
    po = money_depth.create_purchase_order(ctx, finance, "PO-1", "Acme Supplies", Decimal("300.00"))
    assert money_depth.three_way_match(po)["matched"] is True

    card = money_depth.issue_card(ctx, emp, spend_limit=Decimal("1000"), per_txn_limit=Decimal("500"))
    assert money_depth.authorize(card, Decimal("600")).decision == CardAuthorization.Decision.DECLINED  # per-txn
    assert money_depth.authorize(card, Decimal("400")).decision == CardAuthorization.Decision.APPROVED
    assert money_depth.authorize(card, Decimal("700")).decision == CardAuthorization.Decision.DECLINED  # spend limit


@pytest.mark.django_db
def test_period_lock_blocks_posting_and_rates():
    org, ctx = _business()
    emp = _user("emp")
    Membership.objects.create(context=ctx, user=emp, role=Membership.Role.EMPLOYEE)
    draft = _expense(ctx, emp, amount="10.00", submit=False)
    money_depth.lock_period(ctx, timezone.localdate(), emp)
    with pytest.raises(PermissionError):
        submit_expense(draft, emp)

    RateSchedule.objects.create(
        context=ctx,
        kind=RateSchedule.Kind.MILEAGE,
        currency="USD",
        rate=Decimal("0.5000"),
        effective_date=timezone.localdate(),
    )
    assert money_depth.mileage_amount(ctx, Decimal("100"), timezone.localdate()) == Decimal("50.00")


# ------------------------------------------------------------ trust


@pytest.mark.django_db
def test_field_encryption_roundtrip_and_tamper():
    token = crypto.encrypt("super-secret-api-key")
    assert token != "super-secret-api-key"
    assert crypto.decrypt(token) == "super-secret-api-key"
    import base64

    raw = bytearray(base64.b64decode(token))
    raw[-1] ^= 0x01
    with pytest.raises(ValueError):
        crypto.decrypt(base64.b64encode(bytes(raw)).decode())


@pytest.mark.django_db
def test_gdpr_anonymize_and_export():
    ctx = _group()
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice)
    _expense(ctx, alice, submit=True)
    job = compliance.export_user_data(alice)
    assert job.status == job.Status.READY and job.row_count >= 1

    compliance.anonymize_user(alice)
    alice.refresh_from_db()
    assert alice.email == "" and alice.is_active is False
    assert Membership.objects.get(context=ctx, user=alice).state == Membership.State.REMOVED


# ------------------------------------------------------------ finops / platform


@pytest.mark.django_db
def test_saas_detection_and_consolidation():
    org, ctx = _business()
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice, role=Membership.Role.EMPLOYEE)
    _expense(ctx, alice, amount="99.00", submit=True)
    conn = BankConnection.objects.create(context=ctx, provider="simulated")
    today = timezone.localdate()
    for i in range(2):
        BankTransaction.objects.create(
            connection=conn,
            external_id=f"t{i}",
            date=today - timedelta(days=30 * i),
            amount=Decimal("9.99"),
            description="Netflix",
            merchant_name="NETFLIX",
        )
    assert finops.detect_subscriptions(ctx) == 1
    report = finops.consolidated_report(org)
    assert Decimal(report["grand_total"]) >= Decimal("99.00")


@pytest.mark.django_db
def test_marketplace_install_mints_token():
    org = Organization.objects.create(name="Acme", slug="acme")
    dev = _user("dev")
    app = MarketplaceApp.objects.create(name="Zapier", slug="zapier", scopes=["read"])
    inst = marketplace.install_app(app, org, dev)
    assert inst.api_token is not None
    assert inst._raw_key  # shown once
