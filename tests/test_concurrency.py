"""Concurrency and race-condition tests."""

from __future__ import annotations

import threading
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from apps.core.models import Context, Expense, LedgerEntry, Membership, Settlement
from apps.core.services.expenses import ExpenseInput, create_expense, submit_expense
from apps.core.services.ledger import balances_for_context
from apps.core.services.settlements import SettlementInput, record_settlement

pg_only = pytest.mark.skipif(connection.vendor != "postgresql", reason="requires PostgreSQL row locking")
User = get_user_model()


def _run_in_parallel(target, n=2):
    """Start N threads that rendezvous at a barrier, then run target(index).
    Each closes its own DB connection afterwards."""
    barrier = threading.Barrier(n)
    results: list = [None] * n

    def wrapped(i):
        try:
            barrier.wait()
            results[i] = ("ok", target(i))
        except Exception as exc:  # noqa: BLE001
            results[i] = ("error", type(exc).__name__)
        finally:
            connection.close()

    threads = [threading.Thread(target=wrapped, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


@pg_only
@pytest.mark.django_db(transaction=True)
def test_concurrent_submit_posts_ledger_exactly_once():
    alice = User.objects.create_user("alice_c", email="a@e.com")
    ctx = Context.objects.create(type=Context.Type.GROUP, name="Race", base_currency="USD")
    Membership.objects.create(context=ctx, user=alice)
    expense = create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=alice.id,
            created_by_id=alice.id,
            description="x",
            amount=Decimal("30.00"),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[alice.id],
        ),
        submit=False,
    )

    def submit(_i):
        return submit_expense(Expense.objects.get(pk=expense.pk), alice).status

    results = _run_in_parallel(submit, n=2)
    statuses = sorted(r[0] for r in results)
    # Exactly one submit succeeds; the other is serialized behind the row lock
    # and rejected because the row is no longer DRAFT.
    assert statuses == ["error", "ok"]
    payments = LedgerEntry.objects.filter(source_id=str(expense.pk), entry_type=LedgerEntry.EntryType.PAYMENT).count()
    assert payments == 1


@pg_only
@pytest.mark.django_db(transaction=True)
def test_concurrent_settlements_cannot_oversettle():
    alice = User.objects.create_user("alice_s", email="a@e.com")
    bob = User.objects.create_user("bob_s", email="b@e.com")
    ctx = Context.objects.create(type=Context.Type.GROUP, name="Settle", base_currency="USD")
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

    def settle(_i):
        return record_settlement(
            SettlementInput(
                context=ctx,
                payer_id=bob.id,
                payee_id=alice.id,
                amount=Decimal("50.00"),
                currency="USD",
                recorded_by_id=bob.id,
                clears_base_amount=Decimal("50.00"),
            )
        ).id

    results = _run_in_parallel(settle, n=2)
    statuses = sorted(r[0] for r in results)
    assert statuses == ["error", "ok"]  # one settles the $50 debt, the other is rejected
    assert Settlement.objects.filter(context=ctx).count() == 1
    assert balances_for_context(ctx).get(f"user:{bob.id}", Decimal("0")) == Decimal("0.00")


@pg_only
@pytest.mark.django_db(transaction=True)
def test_postgres_trigger_blocks_ledger_mutation():
    alice = User.objects.create_user("alice_t", email="a@e.com")
    ctx = Context.objects.create(type=Context.Type.GROUP, name="Trig", base_currency="USD")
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
    entry = LedgerEntry.objects.filter(source_id=str(expense.pk)).first()
    # The plpgsql BEFORE UPDATE/DELETE trigger rejects mutation at the DB layer,
    # independent of the Python save() guard.
    with pytest.raises(DatabaseError):
        with transaction.atomic():
            LedgerEntry.objects.filter(pk=entry.pk).update(amount=Decimal("0.00"))
    with pytest.raises(DatabaseError):
        with transaction.atomic():
            LedgerEntry.objects.filter(pk=entry.pk).delete()
