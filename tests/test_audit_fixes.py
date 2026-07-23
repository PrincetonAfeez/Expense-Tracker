"""Tests covering audit-driven bug fixes."""

from __future__ import annotations

import base64
from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import (
    AnomalyFlag,
    BankConnection,
    BankTransaction,
    BusinessUnit,
    Context,
    MarketplaceApp,
    Membership,
    Organization,
    SubscriptionSpend,
    Workspace,
)
from apps.core.services import compliance, crypto, finops, intelligence, marketplace, money_depth
from apps.core.services.expenses import ExpenseInput, create_expense

User = get_user_model()

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


def _user(n):
    return User.objects.create_user(n, email=f"{n}@example.com")


def _group(name="G", cur="USD"):
    return Context.objects.create(type=Context.Type.GROUP, name=name, base_currency=cur)


def _business(slug="acme"):
    org = Organization.objects.create(name=slug, slug=slug)
    ws = Workspace.objects.create(organization=org, name="HQ", slug=f"hq-{slug}")
    ctx = Context.objects.create(type=Context.Type.BUSINESS, name=slug, base_currency="USD")
    BusinessUnit.objects.create(context=ctx, workspace=ws)
    return org, ctx


def _expense(ctx, user, amount="10.00", submit=True, currency="USD"):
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
        submit=submit,
    )


# ---- A1: inbound-email may not spoof another member's receipt --------------


@pytest.mark.django_db
def test_a1_inbound_email_rejects_sender_spoof(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    ctx = _group()
    alice = _user("alice")
    bob = _user("bob")
    Membership.objects.create(context=ctx, user=alice)
    Membership.objects.create(context=ctx, user=bob)
    client = APIClient()
    client.force_authenticate(alice)
    # alice tries to attribute a receipt to bob by spoofing sender_email
    r = client.post(
        "/api/v1/inbound-email/",
        {
            "context": ctx.id,
            "sender_email": "bob@example.com",
            "filename": "r.png",
            "content_type": "image/png",
            "content_base64": base64.b64encode(PNG).decode(),
        },
        format="json",
    )
    assert r.status_code == 403


@pytest.mark.django_db
def test_a1_inbound_email_rejects_foreign_context(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    mine = _group("Mine")
    theirs = _group("Theirs")
    alice = _user("alice")
    Membership.objects.create(context=mine, user=alice)
    client = APIClient()
    client.force_authenticate(alice)
    r = client.post(
        "/api/v1/inbound-email/",
        {
            "context": theirs.id,
            "sender_email": "alice@example.com",
            "filename": "r.png",
            "content_type": "image/png",
            "content_base64": base64.b64encode(PNG).decode(),
        },
        format="json",
    )
    assert r.status_code == 404


# ---- A2: spend-request create is scoped to a visible context ---------------


@pytest.mark.django_db
def test_a2_spend_request_create_rejects_foreign_context():
    _, mine = _business("mine")
    _, theirs = _business("theirs")
    alice = _user("alice")
    Membership.objects.create(context=mine, user=alice, role=Membership.Role.EMPLOYEE)
    client = APIClient()
    client.force_authenticate(alice)
    r = client.post(
        "/api/v1/spend-requests/",
        {"context": theirs.id, "amount": "50", "currency": "USD", "justification": "x"},
        format="json",
    )
    assert r.status_code == 404


# ---- A3: guest-settle does not move money on GET ---------------------------


@pytest.mark.django_db
def test_a3_guest_settle_get_does_not_settle():
    from apps.core.services import growth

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
            description="Dinner",
            amount=Decimal("40.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[alice.id, bob.id],
        ),
        submit=True,
    )
    link = growth.create_guest_settle_link(ctx, bob, alice, Decimal("20.00"), "USD", bob)
    client = APIClient()
    r = client.get(f"/settle/{link.token}/")
    assert r.status_code == 200
    link.refresh_from_db()
    assert link.status == link.Status.PENDING  # GET is a no-op
    r = client.post(f"/settle/{link.token}/", follow=True)
    assert r.status_code == 200
    link.refresh_from_db()
    assert link.status == link.Status.SETTLED


# ---- A4: marketplace install requires org owner/admin ----------------------


@pytest.mark.django_db
def test_a4_marketplace_install_requires_admin():
    org = Organization.objects.create(name="Acme", slug="acme")
    outsider = _user("outsider")
    app = MarketplaceApp.objects.create(name="Zapier", slug="zapier", scopes=["read"], is_public=True)
    client = APIClient()
    client.force_authenticate(outsider)
    r = client.post(f"/api/v1/marketplace/{app.id}/install/", {"organization": org.id}, format="json")
    assert r.status_code == 403


# ---- A6: card authorize + anomaly resolve are role-gated -------------------


@pytest.mark.django_db
def test_a6_anomaly_resolve_requires_admin_and_valid_status():
    _, ctx = _business()
    emp = _user("emp")
    admin = _user("admin")
    Membership.objects.create(context=ctx, user=emp, role=Membership.Role.EMPLOYEE)
    Membership.objects.create(context=ctx, user=admin, role=Membership.Role.ADMIN)
    exp = _expense(ctx, emp, amount="500.00", submit=True)
    flag = AnomalyFlag.objects.create(expense=exp, code="round_number", severity="info")
    client = APIClient()
    client.force_authenticate(emp)
    assert (
        client.post(f"/api/v1/anomalies/{flag.id}/resolve/", {"status": "dismissed"}, format="json").status_code == 403
    )
    client.force_authenticate(admin)
    assert client.post(f"/api/v1/anomalies/{flag.id}/resolve/", {"status": "bogus"}, format="json").status_code == 400
    ok = client.post(f"/api/v1/anomalies/{flag.id}/resolve/", {"status": "dismissed"}, format="json")
    assert ok.status_code == 200


# ---- A7: GDPR anonymize scrubs authored PII and receipts -------------------


@pytest.mark.django_db
def test_a7_anonymize_scrubs_expense_text_and_receipts(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    from apps.core.services.receipts import upload_receipt

    ctx = _group()
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice)
    exp = create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=alice.id,
            created_by_id=alice.id,
            description="Dinner with client Jane",
            memo="private note",
            amount=Decimal("10.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[alice.id],
        ),
        submit=True,
    )
    receipt = upload_receipt(ctx, alice, "r.png", "image/png", PNG)
    compliance.anonymize_user(alice)
    exp.refresh_from_db()
    assert exp.description == "[redacted]" and exp.memo == ""
    receipt.refresh_from_db()
    assert receipt.deleted_at is not None


# ---- A8: run_ap_agent is bounded -------------------------------------------


@pytest.mark.django_db
def test_a8_run_ap_agent_is_bounded():
    _, ctx = _business()
    emp = _user("emp")
    Membership.objects.create(context=ctx, user=emp, role=Membership.Role.EMPLOYEE)
    for _ in range(3):
        _expense(ctx, emp, amount="10.00", submit=True)
    summary = intelligence.run_ap_agent(ctx, limit=2)
    assert summary["processed"] == 2
    assert summary["truncated"] is True


# ---- A10: subscription detection needs cadence + amount stability ----------


@pytest.mark.django_db
def test_a10_irregular_charges_are_not_subscriptions():
    _, ctx = _business()
    conn = BankConnection.objects.create(context=ctx, provider="simulated")
    today = timezone.localdate()
    # two ad-hoc purchases, wildly different amounts and spacing -> not a sub
    BankTransaction.objects.create(
        connection=conn,
        external_id="a",
        date=today,
        amount=Decimal("9.99"),
        description="Shop",
        merchant_name="CORNER STORE",
    )
    BankTransaction.objects.create(
        connection=conn,
        external_id="b",
        date=today - timedelta(days=3),
        amount=Decimal("120.00"),
        description="Shop",
        merchant_name="CORNER STORE",
    )
    assert finops.detect_subscriptions(ctx) == 0
    assert not SubscriptionSpend.objects.filter(
        context=ctx, merchant_name="CORNER STORE", status=SubscriptionSpend.Status.ACTIVE
    ).exists()


@pytest.mark.django_db
def test_a10_regular_monthly_charges_are_detected():
    _, ctx = _business()
    conn = BankConnection.objects.create(context=ctx, provider="simulated")
    today = timezone.localdate()
    for i in range(3):
        BankTransaction.objects.create(
            connection=conn,
            external_id=f"n{i}",
            date=today - timedelta(days=30 * i),
            amount=Decimal("9.99"),
            description="Netflix",
            merchant_name="NETFLIX",
        )
    assert finops.detect_subscriptions(ctx) == 1
    sub = SubscriptionSpend.objects.get(context=ctx, merchant_name="NETFLIX")
    assert sub.cadence == SubscriptionSpend.Cadence.MONTHLY


# ---- A11: crypto uses independent enc/MAC subkeys --------------------------


@pytest.mark.django_db
def test_a11_crypto_roundtrip_and_tamper():
    token = crypto.encrypt("super-secret")
    assert crypto.decrypt(token) == "super-secret"
    raw = bytearray(base64.b64decode(token))
    raw[20] ^= 0x01  # flip a ciphertext byte
    with pytest.raises(ValueError):
        crypto.decrypt(base64.b64encode(bytes(raw)).decode())


# ---- A14: re-installing an app revokes the previous token ------------------


@pytest.mark.django_db
def test_a14_reinstall_revokes_previous_token():
    org = Organization.objects.create(name="Acme", slug="acme")
    dev = _user("dev")
    app = MarketplaceApp.objects.create(name="Zapier", slug="zapier", scopes=["read"])
    first = marketplace.install_app(app, org, dev)
    old_token = first.api_token
    second = marketplace.install_app(app, org, dev)
    old_token.refresh_from_db()
    assert old_token.revoked_at is not None
    assert second.api_token_id != old_token.id
    second.api_token.refresh_from_db()
    assert second.api_token.revoked_at is None


# ---- A15: spend-request decisions use the ACTIVE membership state -----------


@pytest.mark.django_db
def test_a15_removed_approver_cannot_decide():
    _, ctx = _business()
    emp = _user("emp")
    approver = _user("approver")
    Membership.objects.create(context=ctx, user=emp, role=Membership.Role.EMPLOYEE)
    Membership.objects.create(context=ctx, user=approver, role=Membership.Role.APPROVER, state=Membership.State.REMOVED)
    sr = money_depth.create_spend_request(ctx, emp, Decimal("50"), "USD", "x")
    with pytest.raises(PermissionError):
        money_depth.decide_spend_request(sr, approver, True)


# ---- A16: three-way match must also match currency -------------------------


@pytest.mark.django_db
def test_a16_three_way_match_requires_matching_currency(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    from apps.core.services.receipts import upload_receipt

    _, ctx = _business()
    emp = _user("emp")
    finance = _user("finance")
    Membership.objects.create(context=ctx, user=emp, role=Membership.Role.EMPLOYEE)
    Membership.objects.create(context=ctx, user=finance, role=Membership.Role.FINANCE)
    # expense recorded in EUR; PO is 300 USD -> same number, different currency
    exp = _expense(ctx, emp, amount="300.00", submit=True)
    r = upload_receipt(ctx, emp, "r.png", "image/png", PNG)
    exp.receipt = r
    exp.original_currency = "EUR"
    exp.save(update_fields=["receipt", "original_currency"])
    po = money_depth.create_purchase_order(ctx, finance, "PO-1", "Acme", Decimal("300.00"), currency="USD")
    assert money_depth.three_way_match(po)["matched"] is False
