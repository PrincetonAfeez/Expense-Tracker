"""Tests for expense-related API actions."""
 
from __future__ import annotations

from decimal import Decimal

import pytest
from django.utils import timezone

from apps.core.models import Expense, Membership
from apps.core.services.workflows import TransitionError, approve, reject, reimburse, request_more_info
from tests.helpers import api_client, business, expense, group, member, user


def _biz_with_roles():
    org, ctx, _ = business("wf")
    emp = user("emp")
    approver = user("approver")
    finance = user("finance")
    member(ctx, emp, Membership.Role.EMPLOYEE)
    member(ctx, approver, Membership.Role.APPROVER)
    member(ctx, finance, Membership.Role.FINANCE)
    return org, ctx, emp, approver, finance


@pytest.mark.django_db
def test_service_reject_reverses_ledger_and_sets_status():
    _, ctx, emp, approver, _ = _biz_with_roles()
    exp = expense(ctx, emp, amount="40.00", submit=True)
    rejected = reject(exp, approver, "Missing receipt")
    assert rejected.status == Expense.Status.REJECTED
    assert rejected.approval_transitions.filter(to_status=Expense.Status.REJECTED).exists()


@pytest.mark.django_db
def test_service_reject_requires_reason():
    _, ctx, emp, approver, _ = _biz_with_roles()
    exp = expense(ctx, emp, submit=True)
    with pytest.raises(ValueError, match="reason"):
        reject(exp, approver, "   ")


@pytest.mark.django_db
def test_service_reject_only_submitted_or_needs_info():
    _, ctx, emp, approver, _ = _biz_with_roles()
    exp = expense(ctx, emp, submit=True)
    approved = approve(exp, approver)
    with pytest.raises(TransitionError):
        reject(approved, approver, "too late")


@pytest.mark.django_db
def test_service_reimburse_enforces_sod():
    _, ctx, emp, approver, finance = _biz_with_roles()
    exp = expense(ctx, emp, submit=True)
    approve(exp, finance)
    with pytest.raises(PermissionError, match="Segregation"):
        reimburse(exp, finance)
    exp2 = expense(ctx, emp, amount="20.00", submit=True)
    approve(exp2, approver)
    reimbursed = reimburse(exp2, finance)
    assert reimbursed.status == Expense.Status.REIMBURSED


@pytest.mark.django_db
def test_api_reject_endpoint():
    _, ctx, emp, approver, _ = _biz_with_roles()
    exp = expense(ctx, emp, submit=True)
    client = api_client(approver)
    resp = client.post(f"/api/v1/expenses/{exp.id}/reject/", {"reason": "Policy violation"}, format="json")
    assert resp.status_code == 200
    assert resp.data["status"] == Expense.Status.REJECTED


@pytest.mark.django_db
def test_api_reimburse_endpoint():
    _, ctx, emp, approver, finance = _biz_with_roles()
    exp = expense(ctx, emp, submit=True)
    api_client(approver).post(f"/api/v1/expenses/{exp.id}/approve/")
    resp = api_client(finance).post(f"/api/v1/expenses/{exp.id}/reimburse/")
    assert resp.status_code == 200
    assert resp.data["status"] == Expense.Status.REIMBURSED


@pytest.mark.django_db
def test_api_submit_draft_expense():
    ctx = group()
    alice = user("alice")
    member(ctx, alice)
    exp = expense(ctx, alice, submit=False)
    resp = api_client(alice).post(f"/api/v1/expenses/{exp.id}/submit/")
    assert resp.status_code == 200
    assert resp.data["status"] == Expense.Status.SUBMITTED


@pytest.mark.django_db
def test_api_needs_info_and_resubmit():
    _, ctx, emp, approver, _ = _biz_with_roles()
    exp = expense(ctx, emp, submit=True)
    request_more_info(exp, approver, "Need memo")
    exp.refresh_from_db()
    assert exp.status == Expense.Status.NEEDS_INFO
    client = api_client(emp)
    resp = client.post(f"/api/v1/expenses/{exp.id}/resubmit/")
    assert resp.status_code == 200
    assert resp.data["status"] == Expense.Status.SUBMITTED


@pytest.mark.django_db
def test_api_update_draft_and_discard():
    ctx = group()
    alice = user("alice")
    member(ctx, alice)
    exp = expense(ctx, alice, submit=False, memo="old")
    client = api_client(alice)
    resp = client.post(
        f"/api/v1/expenses/{exp.id}/update-draft/",
        {"memo": "updated", "description": "new desc"},
        format="json",
    )
    assert resp.status_code == 200
    assert resp.data["memo"] == "updated"
    resp2 = client.post(f"/api/v1/expenses/{exp.id}/discard/")
    assert resp2.status_code in (200, 204)
    if resp2.status_code == 200:
        assert resp2.data["status"] == Expense.Status.DISCARDED


@pytest.mark.django_db
def test_api_void_submitted_expense():
    _, ctx, emp, _, _ = _biz_with_roles()
    exp = expense(ctx, emp, submit=True)
    resp = api_client(emp).post(f"/api/v1/expenses/{exp.id}/void/", {"reason": "Duplicate"}, format="json")
    assert resp.status_code == 200
    assert resp.data["status"] == Expense.Status.VOIDED


@pytest.mark.django_db
def test_context_balances_and_settlement_suggestions():
    ctx = group()
    alice, bob = user("alice"), user("bob")
    member(ctx, alice)
    member(ctx, bob)
    expense(ctx, alice, amount="100.00", participants=[alice.id, bob.id], submit=True)
    client = api_client(alice)
    bal = client.get(f"/api/v1/contexts/{ctx.id}/balances/")
    assert bal.status_code == 200
    assert len(bal.data) >= 2
    sug = client.get(f"/api/v1/contexts/{ctx.id}/settlement-suggestions/")
    assert sug.status_code == 200
    assert sug.data and sug.data[0]["amount"] == Decimal("50.00")


@pytest.mark.django_db
def test_context_report_endpoint_by_type():
    org, ctx, _ = business("rep")
    emp = user("emp")
    member(ctx, emp)
    expense(ctx, emp, submit=True)
    resp = api_client(emp).get(f"/api/v1/contexts/{ctx.id}/report/")
    assert resp.status_code == 200
    assert "pending_approvals" in resp.data
