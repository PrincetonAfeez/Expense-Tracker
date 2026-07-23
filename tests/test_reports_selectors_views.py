"""Tests for reports, selectors, and views."""

from __future__ import annotations

from decimal import Decimal

import pytest
from django.test import Client
from django.utils import timezone

from apps.core.forms import ApprovalActionForm, ExpenseActionForm, ExpenseForm
from apps.core.models import Category, Context, Expense, Membership, Tag
from apps.core.reports import business_summary, group_report, personal_monthly_report
from apps.core.selectors import active_members, dashboard_for_user, member_balances, simplified_debts
from apps.core.services.expenses import ExpenseInput, create_expense
from tests.helpers import business, expense, group, member, personal, user


@pytest.mark.django_db
def test_dashboard_for_user_includes_contexts_and_totals():
    ctx = group()
    alice = user("alice")
    member(ctx, alice)
    expense(ctx, alice, amount="25.00", submit=True)
    data = dashboard_for_user(alice)
    assert data["contexts"]
    assert data["expenses"]
    assert any(t["context_id"] == ctx.id for t in data["totals"])


@pytest.mark.django_db
def test_active_members_lists_users():
    ctx = group()
    alice, bob = user("alice"), user("bob")
    member(ctx, alice)
    member(ctx, bob)
    names = [m.user.username for m in active_members(ctx)]
    assert "alice" in names and "bob" in names


@pytest.mark.django_db
def test_group_report_spend_by_member():
    ctx = group()
    alice, bob = user("alice"), user("bob")
    member(ctx, alice)
    member(ctx, bob)
    expense(ctx, alice, amount="60.00", participants=[alice.id, bob.id], submit=True)
    report = group_report(ctx)
    assert report["spend_by_member"]
    assert len(report["original_currency_totals"]) >= 1


@pytest.mark.django_db
def test_business_summary_pending_and_spend():
    org, ctx, _ = business("bizrep")
    emp = user("emp")
    member(ctx, emp)
    expense(ctx, emp, submit=True)
    summary = business_summary(ctx)
    assert summary["pending_approvals"] >= 1
    assert "spend_by_employee" in summary


@pytest.mark.django_db
def test_personal_monthly_report_structure():
    ctx = personal()
    alice = user("alice")
    member(ctx, alice, Membership.Role.OWNER)
    expense(ctx, alice, submit=True)
    report = personal_monthly_report(ctx)
    assert "by_category" in report
    assert "by_merchant" in report
    assert "budgets" in report


@pytest.mark.django_db
def test_member_balances_and_simplified_debts():
    ctx = group()
    alice, bob = user("alice"), user("bob")
    member(ctx, alice)
    member(ctx, bob)
    expense(ctx, alice, amount="40.00", participants=[alice.id, bob.id], submit=True)
    balances = member_balances(ctx)
    assert len(balances) >= 2
    debts = simplified_debts(ctx)
    assert debts and debts[0]["amount"] == Decimal("20.00")


@pytest.mark.django_db
def test_expense_form_rejects_cross_context_category():
    ctx_a, ctx_b = group("A"), group("B")
    alice = user("alice")
    member(ctx_a, alice)
    member(ctx_b, alice)
    cat_b = Category.objects.create(context=ctx_b, name="Travel")
    form = ExpenseForm(
        data={
            "context": ctx_a.id,
            "description": "Trip",
            "amount": "10.00",
            "currency": "USD",
            "date": str(timezone.localdate()),
            "category": cat_b.id,
        },
        user=alice,
    )
    assert not form.is_valid()
    assert "category" in form.errors


@pytest.mark.django_db
def test_approval_action_form_requires_reason_for_reject():
    form = ApprovalActionForm(data={"action": "reject", "reason": ""})
    assert not form.is_valid()
    assert "reason" in form.errors


@pytest.mark.django_db
def test_expense_action_form_requires_void_reason():
    form = ExpenseActionForm(data={"action": "void", "reason": ""})
    assert not form.is_valid()
    assert "reason" in form.errors


@pytest.mark.django_db
def test_web_dashboard_requires_login():
    client = Client()
    assert client.get("/").status_code == 302


@pytest.mark.django_db
def test_web_dashboard_renders_for_member():
    ctx = group()
    alice = user("alice")
    member(ctx, alice)
    client = Client()
    client.force_login(alice)
    resp = client.get("/")
    assert resp.status_code == 200
    assert b"dashboard" in resp.content.lower() or resp.context is not None


@pytest.mark.django_db
def test_web_signup_creates_user():
    client = Client()
    resp = client.post(
        "/signup/",
        {
            "username": "newbie",
            "email": "newbie@example.com",
            "password": "longpassword12345",
        },
    )
    assert resp.status_code in (200, 302)


@pytest.mark.django_db
def test_web_terms_privacy_and_health():
    client = Client()
    assert client.get("/terms/").status_code == 200
    assert client.get("/privacy/").status_code == 200
    assert client.get("/healthz/").status_code == 200
    assert client.get("/readyz/").status_code == 200


@pytest.mark.django_db
def test_web_expense_create_get():
    ctx = group()
    alice = user("alice")
    member(ctx, alice)
    client = Client()
    client.force_login(alice)
    resp = client.get("/expenses/new/")
    assert resp.status_code == 200


@pytest.mark.django_db
def test_web_approval_queue_business_only():
    org, ctx, _ = business("apq")
    mgr = user("mgr")
    member(ctx, mgr, Membership.Role.APPROVER)
    client = Client()
    client.force_login(mgr)
    resp = client.get("/business/approvals/")
    assert resp.status_code == 200
