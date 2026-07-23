"""Tests for settlements and billing APIs."""

from __future__ import annotations

from decimal import Decimal

import pytest
from django.utils import timezone

from apps.core.models import APIToken, Expense, Membership, OrganizationMembership, Subscription
from apps.core.services.billing import FeatureRequired, cancel_subscription, change_plan, ensure_plans, require_feature
from apps.core.services.settlements import SettlementInput, compensate_settlement, record_settlement, reverse_settlement
from tests.helpers import api_client, business, expense, group, member, user


def _group_with_debt():
    ctx = group("debts")
    alice, bob = user("alice"), user("bob")
    member(ctx, alice)
    member(ctx, bob, Membership.Role.ADMIN)
    expense(ctx, alice, amount="80.00", participants=[alice.id, bob.id], submit=True)
    return ctx, alice, bob


@pytest.mark.django_db
def test_reverse_settlement_via_service():
    ctx, alice, bob = _group_with_debt()
    settlement = record_settlement(
        SettlementInput(
            context=ctx,
            payer_id=bob.id,
            payee_id=alice.id,
            amount=Decimal("40.00"),
            currency="USD",
            recorded_by_id=bob.id,
            clears_base_amount=Decimal("40.00"),
        )
    )
    reversed_settlement = reverse_settlement(settlement, bob, "Entered wrong amount")
    assert reversed_settlement.reversed_at is not None


@pytest.mark.django_db
def test_compensate_settlement_by_recorder():
    ctx, alice, bob = _group_with_debt()
    settlement = record_settlement(
        SettlementInput(
            context=ctx,
            payer_id=bob.id,
            payee_id=alice.id,
            amount=Decimal("40.00"),
            currency="USD",
            recorded_by_id=bob.id,
            clears_base_amount=Decimal("40.00"),
        )
    )
    compensated = compensate_settlement(settlement, bob, "Gateway failed")
    assert compensated.reversed_at is not None


@pytest.mark.django_db
def test_api_settlement_reverse():
    ctx, alice, bob = _group_with_debt()
    settlement = record_settlement(
        SettlementInput(
            context=ctx,
            payer_id=bob.id,
            payee_id=alice.id,
            amount=Decimal("40.00"),
            currency="USD",
            recorded_by_id=bob.id,
            clears_base_amount=Decimal("40.00"),
        )
    )
    resp = api_client(bob).post(f"/api/v1/settlements/{settlement.id}/reverse/", {"reason": "mistake"}, format="json")
    assert resp.status_code == 200
    assert resp.data["reversed_at"] is not None


@pytest.mark.django_db
def test_api_token_revoke():
    alice = user("alice")
    ctx = group()
    member(ctx, alice)
    token_obj, raw = APIToken.issue(alice, "test", scopes="write")
    client = api_client(alice)
    resp = client.post(f"/api/v1/api-tokens/{token_obj.id}/revoke/")
    assert resp.status_code == 200
    token_obj.refresh_from_db()
    assert token_obj.revoked_at is not None


@pytest.mark.django_db
def test_billing_change_plan_and_cancel():
    org, ctx, _ = business("bill", plan="pro")
    owner = user("owner")
    OrganizationMembership.objects.create(organization=org, user=owner, role=OrganizationMembership.Role.OWNER)
    sub = Subscription.objects.get(organization=org)
    assert sub.plan.code == "pro"
    changed = change_plan(sub, "business", owner)
    assert changed.plan.code == "business"
    canceled = cancel_subscription(changed, owner)
    assert canceled.status == Subscription.Status.CANCELED


@pytest.mark.django_db
def test_api_billing_change_plan_cancel_and_invoices():
    org, ctx, _ = business("billapi", plan="pro")
    owner = user("owner")
    OrganizationMembership.objects.create(organization=org, user=owner, role=OrganizationMembership.Role.OWNER)
    sub = Subscription.objects.get(organization=org)
    client = api_client(owner)
    resp = client.post(f"/api/v1/subscriptions/{sub.id}/change-plan/", {"plan_code": "business"}, format="json")
    assert resp.status_code == 200
    assert resp.data["plan"] == "business"
    resp2 = client.post(f"/api/v1/subscriptions/{sub.id}/cancel/")
    assert resp2.status_code == 200
    assert resp2.data["status"] == Subscription.Status.CANCELED
    resp3 = client.post(f"/api/v1/subscriptions/{sub.id}/pay-invoice/")
    assert resp3.status_code == 200
    invoices = client.get("/api/v1/invoices/")
    assert invoices.status_code == 200


@pytest.mark.django_db
def test_require_feature_raises_on_free_group():
    ctx = group()
    alice = user("alice")
    member(ctx, alice)
    with pytest.raises(FeatureRequired):
        require_feature(ctx, "webhooks")


@pytest.mark.django_db
def test_plans_list_endpoint():
    ensure_plans()
    alice = user("alice")
    resp = api_client(alice).get("/api/v1/plans/")
    assert resp.status_code == 200
    rows = resp.data["results"] if isinstance(resp.data, dict) and "results" in resp.data else resp.data
    codes = {p["code"] for p in rows}
    assert "free" in codes and "business" in codes
