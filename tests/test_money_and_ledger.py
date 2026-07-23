"""Tests for money helpers and ledger posting."""

from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.utils import timezone
from hypothesis import HealthCheck, given, settings, strategies as st

from apps.core.models import Context, FxRate, LedgerEntry, Membership, Split
from apps.core.selectors import simplified_debts
from apps.core.services.expenses import ExpenseInput, create_expense
from apps.core.services.money import as_decimal
from apps.core.services.splits import allocate_largest_remainder


@pytest.mark.django_db
def test_float_money_is_rejected():
    with pytest.raises(TypeError):
        as_decimal(10.2)


@settings(suppress_health_check=[HealthCheck.too_slow], deadline=None)
@given(
    cents=st.integers(min_value=1, max_value=100_000),
    weights=st.lists(st.integers(min_value=1, max_value=20), min_size=1, max_size=20),
)
def test_largest_remainder_reconciles(cents, weights):
    total = Decimal(cents) / Decimal("100")
    allocations = allocate_largest_remainder(total, [(idx + 1, weight) for idx, weight in enumerate(weights)])
    assert sum((item.amount for item in allocations), Decimal("0.00")) == total.quantize(Decimal("0.01"))


@pytest.mark.django_db
def test_expense_posts_append_only_ledger_entries():
    User = get_user_model()
    alice = User.objects.create_user("alice")
    bob = User.objects.create_user("bob")
    context = Context.objects.create(type=Context.Type.GROUP, name="Trip", base_currency="USD")
    Membership.objects.create(context=context, user=alice)
    Membership.objects.create(context=context, user=bob)
    expense = create_expense(
        ExpenseInput(
            context=context,
            payer_id=alice.id,
            created_by_id=alice.id,
            description="Snacks",
            amount=Decimal("10.01"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[alice.id, bob.id],
            split_method=Split.Method.EQUAL,
        ),
        submit=True,
    )

    entries = list(LedgerEntry.objects.filter(source_type="Expense", source_id=str(expense.id)).order_by("amount"))
    assert [entry.amount for entry in entries] == [Decimal("-5.01"), Decimal("-5.00"), Decimal("10.01")]
    entries[0].amount = Decimal("0.00")
    with pytest.raises(ValidationError):
        entries[0].save()


@pytest.mark.django_db
def test_mixed_currency_expense_captures_transaction_date_rate():
    User = get_user_model()
    alice = User.objects.create_user("alice")
    context = Context.objects.create(type=Context.Type.PERSONAL, name="Personal", base_currency="USD")
    Membership.objects.create(context=context, user=alice)
    today = timezone.localdate()
    FxRate.objects.create(
        base_currency="EUR", quote_currency="USD", rate_date=today, units_quote_per_base=Decimal("1.1000000000")
    )
    expense = create_expense(
        ExpenseInput(
            context=context,
            payer_id=alice.id,
            created_by_id=alice.id,
            description="Coffee",
            amount=Decimal("10.00"),
            currency="EUR",
            date=today,
            participant_ids=[alice.id],
        )
    )
    FxRate.objects.filter(base_currency="EUR", quote_currency="USD", rate_date=today).update(
        units_quote_per_base=Decimal("1.9000000000")
    )
    expense.refresh_from_db()
    assert expense.fx_rate == Decimal("1.1000000000")
    assert expense.converted_amount == Decimal("11.00")


@pytest.mark.django_db
def test_settlement_suggestions_fold_ledger():
    User = get_user_model()
    alice = User.objects.create_user("alice")
    bob = User.objects.create_user("bob")
    context = Context.objects.create(type=Context.Type.GROUP, name="Dinner", base_currency="USD")
    Membership.objects.create(context=context, user=alice)
    Membership.objects.create(context=context, user=bob)
    create_expense(
        ExpenseInput(
            context=context,
            payer_id=alice.id,
            created_by_id=alice.id,
            description="Dinner",
            amount=Decimal("20.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[alice.id, bob.id],
        ),
        submit=True,
    )
    suggestions = simplified_debts(context)
    assert suggestions == [
        {"from": f"user:{bob.id}", "to": f"user:{alice.id}", "amount": Decimal("10.00"), "currency": "USD"}
    ]
