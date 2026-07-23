"""Tests for remaining audit gap coverage."""

from __future__ import annotations

import pytest

from apps.core.models import NotificationPreference, OrganizationMembership
from apps.core.services import assistant
from apps.core.services.notifications import is_enabled, queue_notification
from apps.core.services.org import visible_organizations
from tests.helpers import api_client, business, user


@pytest.mark.django_db
def test_org_tombstone_api_requires_owner_and_reason():
    org, ctx, _ = business("tomb")
    owner = user("owner")
    outsider = user("outsider")
    OrganizationMembership.objects.create(organization=org, user=owner, role=OrganizationMembership.Role.OWNER)
    client = api_client(owner)
    denied = client.post(f"/api/v1/organizations/{org.id}/delete/", {}, format="json")
    assert denied.status_code == 400
    resp = client.post(
        f"/api/v1/organizations/{org.id}/delete/",
        {"reason": "Customer churn"},
        format="json",
    )
    assert resp.status_code == 200
    assert resp.data["status"] == "deleted"
    org.refresh_from_db()
    assert org.deleted_at is not None
    assert org not in visible_organizations(owner)
    assert api_client(outsider).post(
        f"/api/v1/organizations/{org.id}/delete/",
        {"reason": "hack"},
        format="json",
    ).status_code == 403


@pytest.mark.django_db
def test_notification_preference_api_opt_out():
    alice = user("alice")
    client = api_client(alice)
    resp = client.post(
        "/api/v1/notification-preferences/",
        {"topic": "expense.submitted", "channel": "email", "enabled": False},
        format="json",
    )
    assert resp.status_code == 201
    assert NotificationPreference.objects.filter(user=alice, topic="expense.submitted", enabled=False).exists()
    assert is_enabled(alice, "expense.submitted", "email") is False
    assert queue_notification(alice, "expense.submitted", "dedupe-tomb", {"expense_id": 1}) is None
    listed = client.get("/api/v1/notification-preferences/")
    assert listed.status_code == 200
    rows = listed.data["results"] if isinstance(listed.data, dict) and "results" in listed.data else listed.data
    assert any(p["topic"] == "expense.submitted" for p in rows)


@pytest.mark.django_db
def test_assistant_response_includes_disclosure():
    org, ctx, _ = business("ai")
    alice = user("alice")
    from apps.core.models import Membership

    Membership.objects.create(context=ctx, user=alice)
    result = assistant.ask(alice, "total spend")
    assert "provider" in result
    assert "ai_generated" in result
    assert "disclosure" in result
    assert result["ai_generated"] is False
    assert "Deterministic" in result["disclosure"]


@pytest.mark.django_db
def test_assistant_api_returns_disclosure_fields():
    org, ctx, _ = business("aiapi")
    alice = user("alice")
    from apps.core.models import Membership

    Membership.objects.create(context=ctx, user=alice)
    resp = api_client(alice).post("/api/v1/assistant/ask/", {"question": "by category"}, format="json")
    assert resp.status_code == 200
    assert resp.data.get("disclosure")
    assert "provider" in resp.data
