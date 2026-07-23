"""Security posture and hardening tests."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from apps.core.models import BusinessUnit, Context, Membership, Organization, Workspace

User = get_user_model()


def _user(n):
    return User.objects.create_user(n, email=f"{n}@example.com")


@pytest.mark.django_db
def test_cross_org_expense_list_isolated():
    org_a = Organization.objects.create(name="A", slug="a")
    org_b = Organization.objects.create(name="B", slug="b")
    ws_a = Workspace.objects.create(organization=org_a, name="HQ", slug="hqa")
    ws_b = Workspace.objects.create(organization=org_b, name="HQ", slug="hqb")
    ctx_a = Context.objects.create(type=Context.Type.BUSINESS, name="A biz", base_currency="USD")
    ctx_b = Context.objects.create(type=Context.Type.BUSINESS, name="B biz", base_currency="USD")
    BusinessUnit.objects.create(context=ctx_a, workspace=ws_a)
    BusinessUnit.objects.create(context=ctx_b, workspace=ws_b)
    admin_a = _user("admin_a")
    Membership.objects.create(context=ctx_a, user=admin_a, role=Membership.Role.OWNER)
    client = APIClient()
    client.force_authenticate(admin_a)
    ids = {row["id"] for row in client.get("/api/v1/contexts/").json()["results"]}
    assert ctx_a.id in ids
    assert ctx_b.id not in ids


@pytest.mark.django_db
def test_anonymous_api_denied():
    client = APIClient()
    assert client.get("/api/v1/expenses/").status_code in {401, 403}
