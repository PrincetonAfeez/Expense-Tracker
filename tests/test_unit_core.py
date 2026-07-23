"""Unit tests for core application modules."""

from __future__ import annotations

from decimal import Decimal

import pytest

from django.utils import timezone

from apps.core.models import (
    AccountCredit,
    BusinessUnit,
    Context,
    Expense,
    Membership,
    Merchant,
    Organization,
    PolicyEvaluation,
    PolicySet,
    Referral,
    SharedGroup,
    VendorDirectory,
    Workspace,
)
from apps.core.services.access import (
    assert_gateway_settle_actor,
    assert_membership_role_change,
    assert_settlement_recording_allowed,
    can_approve_expense,
    has_admin_role,
    require_admin,
)
from apps.core.services.crypto import decrypt, encrypt, get_secret, put_secret
from apps.core.services.duplicates import detect_duplicates
from apps.core.services.fx import RateUnavailable, convert
from apps.core.services.growth import apply_referral, get_or_create_referral_code, learn_vendor, suggest_vendor
from apps.core.services.money import as_decimal, minor_units, quantize_db_amount, quantize_money
from apps.core.services.org import delete_organization, org_role
from apps.core.services.policies import PolicyBlocked, evaluate_policy, evaluate_submission_policy
from apps.core.services.splits import allocate_largest_remainder
from tests.helpers import business, expense, group, member, user


@pytest.mark.django_db
def test_policy_hard_blocks_missing_receipt():
    ps = PolicySet.objects.create(
        receipt_threshold=Decimal("5.00"),
        hard_block_missing_receipt=True,
        require_memo_over=Decimal("1000.00"),
        category_limit=Decimal("1000.00"),
    )
    org, ctx, _ = business("pol", policy=ps)
    emp = user("emp")
    member(ctx, emp, Membership.Role.EMPLOYEE)
    exp = expense(ctx, emp, amount="50.00", submit=False)
    with pytest.raises(PolicyBlocked) as exc:
        evaluate_submission_policy(exp)
    assert exc.value.evaluations
    assert PolicyEvaluation.objects.filter(expense=exp, code="receipt_required", severity="block").exists()


@pytest.mark.django_db
def test_policy_warning_for_missing_memo_only():
    ps = PolicySet.objects.create(
        receipt_threshold=Decimal("1000.00"),
        hard_block_missing_receipt=True,
        require_memo_over=Decimal("10.00"),
        category_limit=Decimal("1000.00"),
    )
    org, ctx, _ = business("pol2", policy=ps)
    emp = user("emp")
    member(ctx, emp)
    exp = expense(ctx, emp, amount="25.00", memo="")
    evals = evaluate_policy(exp, ps)
    assert any(e.code == "memo_required" and e.severity == PolicyEvaluation.Severity.WARNING for e in evals)


@pytest.mark.django_db
def test_policy_noop_for_group_context():
    ctx = group()
    alice = user("alice")
    member(ctx, alice)
    exp = expense(ctx, alice, amount="100.00")
    assert evaluate_submission_policy(exp) == []


@pytest.mark.django_db
def test_settlement_policy_payer_only():
    ctx = group()
    SharedGroup.objects.create(context=ctx, settlement_policy="payer_only")
    alice, bob = user("alice"), user("bob")
    member(ctx, alice)
    member(ctx, bob)
    assert_settlement_recording_allowed(ctx, alice.id, alice.id)
    with pytest.raises(PermissionError):
        assert_settlement_recording_allowed(ctx, bob.id, alice.id)


@pytest.mark.django_db
def test_gateway_settle_actor_requires_payer_or_admin():
    ctx = group()
    alice, bob = user("alice"), user("bob")
    member(ctx, alice)
    member(ctx, bob, Membership.Role.ADMIN)
    assert_gateway_settle_actor(ctx, alice.id, alice.id)
    assert_gateway_settle_actor(ctx, bob.id, alice.id)
    with pytest.raises(PermissionError):
        assert_gateway_settle_actor(ctx, alice.id, bob.id)


@pytest.mark.django_db
def test_last_owner_cannot_be_demoted():
    ctx = group()
    owner = user("owner")
    m = member(ctx, owner, Membership.Role.OWNER)
    with pytest.raises(PermissionError):
        assert_membership_role_change(owner, ctx, Membership.Role.ADMIN, target_membership=m)


@pytest.mark.django_db
def test_submitter_cannot_approve():
    org, ctx, _ = business("ap")
    emp, mgr = user("emp"), user("mgr")
    member(ctx, emp, Membership.Role.EMPLOYEE)
    member(ctx, mgr, Membership.Role.APPROVER)
    exp = expense(ctx, emp, submit=True)
    assert can_approve_expense(mgr, exp) is True
    assert can_approve_expense(emp, exp) is False


def test_money_helpers():
    assert as_decimal("10.5") == Decimal("10.5")
    assert quantize_money(Decimal("10.999"), "USD") == Decimal("11.00")
    assert minor_units(Decimal("100"), "JPY") == 100
    assert minor_units(Decimal("1.234"), "BHD") == 1234


@pytest.mark.django_db
def test_fx_convert_and_capture():
    from apps.core.models import FxRate

    today = timezone.localdate()
    FxRate.objects.create(
        base_currency="USD",
        quote_currency="EUR",
        rate_date=today,
        units_quote_per_base=Decimal("0.90"),
    )
    amount, rate = convert(Decimal("100"), "USD", "EUR", today)
    assert amount == Decimal("90.00")
    assert rate == Decimal("0.90")
    with pytest.raises(RateUnavailable):
        convert(Decimal("1"), "USD", "XXX", today)


def test_splits_allocate_largest_remainder():
    rows = allocate_largest_remainder(Decimal("10.01"), [(1, 1), (2, 1)], "USD")
    assert sum(r.amount for r in rows) == Decimal("10.01")


@pytest.mark.django_db
def test_crypto_roundtrip():
    token = encrypt("secret-value")
    assert decrypt(token) == "secret-value"
    put_secret("svc", "1", "key1", "payload")
    assert get_secret("svc", "1", "key1") == "payload"


@pytest.mark.django_db
def test_duplicate_detection_on_similar_expenses():
    ctx = group()
    alice = user("alice")
    member(ctx, alice)
    e1 = expense(ctx, alice, amount="12.34", submit=True)
    e2 = expense(ctx, alice, amount="12.34", submit=True)
    detect_duplicates(e2)
    from apps.core.models import DuplicateExpenseCandidate

    assert DuplicateExpenseCandidate.objects.filter(expense=e2).exists()
    cand = DuplicateExpenseCandidate.objects.filter(expense=e2).first()
    assert cand is not None
    assert cand.possible_duplicate_id == e1.id


@pytest.mark.django_db
def test_delete_organization_tombstones():
    from apps.core.models import OrganizationMembership
    from apps.core.services.org import delete_organization, org_role, visible_organizations

    org, ctx, _ = business("del")
    owner = user("owner")
    OrganizationMembership.objects.create(organization=org, user=owner, role=OrganizationMembership.Role.OWNER)
    member(ctx, owner, Membership.Role.OWNER)
    assert org in visible_organizations(owner)
    delete_organization(org, owner)
    org.refresh_from_db()
    assert org.status == "deleted"
    assert org_role(owner, org) is None


@pytest.mark.django_db
def test_referral_apply_once():
    referrer = user("ref")
    newbie = user("new")
    ref = get_or_create_referral_code(referrer)
    credit = apply_referral(ref.code, newbie)
    assert credit is not None
    assert AccountCredit.objects.filter(user=referrer).exists()
    assert apply_referral(ref.code, user("other")) is None


@pytest.mark.django_db
def test_vendor_directory_learn_and_suggest():
    m = Merchant.objects.create(context=group(), raw_name="Blue Bottle", normalized_name="blue bottle")
    entry = learn_vendor(m)
    assert entry.occurrences >= 1
    assert suggest_vendor("blue bottle") is not None
