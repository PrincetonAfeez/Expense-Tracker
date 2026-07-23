"""Extra integration tests for API endpoints."""

from __future__ import annotations

import pytest
from django.test import Client
from django.utils import timezone

from apps.core.models import ExportJob, Membership, OrganizationMembership, WebhookEndpoint
from apps.core.models_saas import BankConnection
from apps.core.services.integration_http import IntegrationHTTPError, run_with_timeout
from apps.core.services.integration_wrap import wrap_gateway
from apps.core.services.invitations import invite_member
from apps.core.services.openapi_schema import build_openapi_paths
from apps.core.services.payment_gateway import get_payment_gateway
from tests.helpers import api_client, business, group, member, user


@pytest.mark.django_db
def test_openapi_schema_paths_non_empty():
    from apps.core.api import api_router

    paths = build_openapi_paths(api_router)
    assert any("expenses" in p for p in paths)


@pytest.mark.django_db
def test_openapi_schema_staff_gate_when_not_debug(settings):
    settings.DEBUG = False
    staff = user("staff")
    staff.is_staff = True
    staff.save()
    anon = Client()
    assert anon.get("/api/v1/schema/").status_code in (302, 403)
    client = Client()
    client.force_login(staff)
    assert client.get("/api/v1/schema/").status_code == 200


@pytest.mark.django_db
def test_api_forecast_and_lock_period():
    org, ctx, _ = business("depth")
    admin = user("admin")
    member(ctx, admin, Membership.Role.ADMIN)
    client = api_client(admin)
    forecast = client.get(f"/api/v1/contexts/{ctx.id}/forecast/")
    assert forecast.status_code == 200
    lock = client.post(
        f"/api/v1/contexts/{ctx.id}/lock-period/",
        {"month": str(timezone.localdate().replace(day=1))},
        format="json",
    )
    assert lock.status_code == 200


@pytest.mark.django_db
def test_api_consolidated_report():
    org, ctx, _ = business("cons")
    owner = user("owner")
    OrganizationMembership.objects.create(organization=org, user=owner, role=OrganizationMembership.Role.OWNER)
    member(ctx, owner, Membership.Role.OWNER)
    resp = api_client(owner).get(f"/api/v1/organizations/{org.id}/consolidated/")
    assert resp.status_code == 200


@pytest.mark.django_db
def test_api_webhook_endpoint_create():
    org, ctx, _ = business("whapi")
    admin = user("admin")
    member(ctx, admin, Membership.Role.ADMIN)
    resp = api_client(admin).post(
        "/api/v1/webhook-endpoints/",
        {"context": ctx.id, "url": "https://example.com/hook", "topics": ["expense.submitted"]},
        format="json",
    )
    assert resp.status_code == 201
    assert WebhookEndpoint.objects.filter(context=ctx).exists()


@pytest.mark.django_db
def test_api_export_download_not_ready():
    alice = user("alice")
    ctx = group()
    member(ctx, alice)
    job = ExportJob.objects.create(
        requested_by=alice,
        context=ctx,
        export_type=ExportJob.Type.CSV_EXPENSES,
        status=ExportJob.Status.QUEUED,
    )
    resp = api_client(alice).get(f"/api/v1/exports/{job.id}/download/")
    assert resp.status_code == 409


@pytest.mark.django_db
def test_api_invitation_revoke():
    org, ctx, _ = business("inv")
    admin = user("admin")
    member(ctx, admin, Membership.Role.ADMIN)
    inv = invite_member(ctx, "newhire@example.com", Membership.Role.MEMBER, admin)
    resp = api_client(admin).post(f"/api/v1/invitations/{inv.id}/revoke/")
    assert resp.status_code == 200


@pytest.mark.django_db
def test_api_bank_transactions_list():
    org, ctx, _ = business("bank")
    admin = user("admin")
    member(ctx, admin, Membership.Role.ADMIN)
    conn = BankConnection.objects.create(context=ctx, provider="simulated", institution="Test Bank")
    resp = api_client(admin).get(f"/api/v1/bank-connections/{conn.id}/transactions/")
    assert resp.status_code == 200


def test_run_with_timeout_returns_result():
    assert run_with_timeout(lambda: 42, timeout=2) == 42


def test_wrap_gateway_timed():
    gateway = wrap_gateway(get_payment_gateway())
    assert gateway.name.startswith("timed-")


def test_integration_http_error_str():
    err = IntegrationHTTPError("timeout")
    assert "timeout" in str(err)
