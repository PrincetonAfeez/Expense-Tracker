"""Shared helpers and factories for tests."""
 
from __future__ import annotations

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.core.models import BusinessUnit, Context, Membership, Organization, PolicySet, Workspace
from apps.core.services import billing
from apps.core.services.expenses import ExpenseInput, create_expense

User = get_user_model()


def user(name: str, password: str = "password12345"):
    return User.objects.create_user(name, email=f"{name}@example.com", password=password)


def group(name: str = "Trip", currency: str = "USD") -> Context:
    return Context.objects.create(type=Context.Type.GROUP, name=name, base_currency=currency)


def personal(name: str = "Personal", currency: str = "USD") -> Context:
    return Context.objects.create(type=Context.Type.PERSONAL, name=name, base_currency=currency)


def business(slug: str = "acme", *, plan: str | None = "business", policy: PolicySet | None = None):
    org = Organization.objects.create(name=slug.title(), slug=slug)
    ws = Workspace.objects.create(organization=org, name="HQ", slug=f"hq-{slug}")
    ctx = Context.objects.create(type=Context.Type.BUSINESS, name=f"{slug} biz", base_currency="USD")
    bu = BusinessUnit.objects.create(context=ctx, workspace=ws, policy_set=policy)
    if plan:
        owner = user(f"{slug}_owner")
        billing.subscribe(org, plan, owner, trial_days=0)
    return org, ctx, bu


def member(context: Context, u, role: str = Membership.Role.MEMBER):
    return Membership.objects.create(context=context, user=u, role=role)


def expense(
    context: Context,
    payer,
    *,
    amount: str = "10.00",
    currency: str = "USD",
    submit: bool = False,
    memo: str = "",
    participants=None,
):
    participants = participants or [payer.id]
    return create_expense(
        ExpenseInput(
            context=context,
            payer_id=payer.id,
            created_by_id=payer.id,
            description="test expense",
            amount=Decimal(amount),
            currency=currency,
            date=timezone.localdate(),
            participant_ids=participants,
            memo=memo,
        ),
        submit=submit,
    )


def api_client(u):
    from rest_framework.test import APIClient

    client = APIClient()
    client.force_authenticate(u)
    return client
