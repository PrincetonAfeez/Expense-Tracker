"""Expense split allocation services."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Iterable

from django.contrib.auth import get_user_model

from apps.core.models import Expense, Membership, Split
from apps.core.services.money import from_minor_units, minor_units, quantize_money


def ensure_members(expense: Expense, participant_ids) -> None:
    """Every split participant must be an active member of the expense's context.
    Prevents splitting onto non-members (phantom ledger accounts) and 500s on
    unknown user ids."""
    ids = set(participant_ids)
    member_ids = set(
        Membership.objects.filter(context=expense.context, user_id__in=ids, state=Membership.State.ACTIVE).values_list(
            "user_id", flat=True
        )
    )
    missing = ids - member_ids
    if missing:
        raise ValueError(f"Participants are not active members of this context: {sorted(missing)}")


@dataclass(frozen=True)
class Allocation:
    participant_id: int
    amount: Decimal
    rank: int


def allocate_largest_remainder(
    total: Decimal, weighted_participants: Iterable[tuple[int, int]], currency: str = "USD"
) -> list[Allocation]:
    participants = [(participant_id, int(weight)) for participant_id, weight in weighted_participants]
    if not participants:
        raise ValueError("At least one participant is required.")
    if any(weight <= 0 for _, weight in participants):
        raise ValueError("Shares must be positive integers.")

    total_cents = minor_units(total, currency)
    total_weight = sum(weight for _, weight in participants)
    raw = [(participant_id, total_cents * weight, weight) for participant_id, weight in participants]
    floors = [
        (participant_id, numerator // total_weight, numerator % total_weight) for participant_id, numerator, _ in raw
    ]
    allocated = sum(floor for _, floor, _ in floors)
    remainder = total_cents - allocated
    ranked = sorted(floors, key=lambda item: (-item[2], item[0]))
    bonus = {participant_id: 0 for participant_id, _, _ in floors}
    for participant_id, _, _ in ranked[:remainder]:
        bonus[participant_id] += 1

    ordered = []
    for rank, (participant_id, floor, _) in enumerate(sorted(floors, key=lambda item: item[0]), start=1):
        ordered.append(Allocation(participant_id, from_minor_units(floor + bonus[participant_id], currency), rank))
    if sum((item.amount for item in ordered), Decimal("0.00")) != quantize_money(total, currency):
        raise AssertionError("Split allocation failed to reconcile.")
    return ordered


def replace_splits(
    expense: Expense, method: str, participant_ids: list[int], shares: list[int] | None = None
) -> list[Split]:
    if method == Split.Method.EQUAL:
        weights = [(participant_id, 1) for participant_id in participant_ids]
    elif method == Split.Method.SHARES:
        if shares is None or len(shares) != len(participant_ids):
            raise ValueError("Shares must match participants.")
        weights = list(zip(participant_ids, shares, strict=True))
    else:
        raise ValueError("Use create_exact_splits for exact amount splits.")

    ensure_members(expense, participant_ids)
    allocations = allocate_largest_remainder(expense.converted_amount, weights, expense.context_base_currency)
    expense.splits.all().delete()
    users = get_user_model().objects.in_bulk(participant_ids)
    created = []
    for allocation in allocations:
        created.append(
            Split.objects.create(
                expense=expense,
                participant=users[allocation.participant_id],
                method=method,
                shares=dict(weights)[allocation.participant_id],
                allocated_amount=allocation.amount,
                allocation_rank=allocation.rank,
            )
        )
    return created


def create_exact_splits(expense: Expense, exact_amounts: dict[int, Decimal]) -> list[Split]:
    currency = expense.context_base_currency
    total = sum((quantize_money(amount, currency) for amount in exact_amounts.values()), Decimal("0.00"))
    if total != expense.converted_amount:
        raise ValueError("Exact splits must sum to the converted expense total.")
    ensure_members(expense, exact_amounts.keys())
    expense.splits.all().delete()
    users = get_user_model().objects.in_bulk(exact_amounts.keys())
    return [
        Split.objects.create(
            expense=expense,
            participant=users[participant_id],
            method=Split.Method.EXACT,
            allocated_amount=quantize_money(amount, currency),
            allocation_rank=index,
        )
        for index, (participant_id, amount) in enumerate(sorted(exact_amounts.items()), start=1)
    ]
