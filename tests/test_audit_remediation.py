"""Tests for audit remediation changes."""

from __future__ import annotations

from decimal import Decimal
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.test import override_settings
from rest_framework.test import APIClient

from apps.core.models import Context, Membership, Organization, SSOConnection, Workspace
from apps.core.services import assistant
from apps.core.services.integration_http import IntegrationTimeout, run_with_timeout
from apps.core.services.integration_wrap import TimedPaymentGateway
from apps.core.services.openapi_schema import build_openapi_paths
from apps.core.services.payment_gateway import SimulatedGateway
from apps.core.services.signed_media import issue_download_token, verify_download_token

User = get_user_model()


def _user(n):
    return User.objects.create_user(n, email=f"{n}@example.com")


@pytest.mark.django_db
def test_openapi_schema_covers_router_registry():
    from apps.core.api import api_router

    paths = build_openapi_paths(api_router)
    assert len(paths) >= 40
    assert "/api/v1/expenses/" in paths
    assert "/api/v1/receipts/{id}/signed-url/" in paths


def test_gateway_timeout_raises_integration_timeout():
    gateway = TimedPaymentGateway(SimulatedGateway())

    def slow_payout(*args, **kwargs):
        import time

        time.sleep(2)
        return gateway.inner.payout(*args, **kwargs)

    gateway.inner.payout = slow_payout
    with override_settings(INTEGRATION_TIMEOUT_SECONDS=0.01):
        with pytest.raises(IntegrationTimeout):
            gateway.payout("user:1", Decimal("1.00"), "USD")


def test_signed_receipt_download_token_roundtrip():
    token = issue_download_token("receipt", 42, 7)
    verify_download_token(token, "receipt", 42, 7)
    with pytest.raises(PermissionError):
        verify_download_token(token, "receipt", 43, 7)


@pytest.mark.django_db
def test_receipt_signed_url_endpoint():
    from apps.core.models import Receipt

    ctx = Context.objects.create(type=Context.Type.GROUP, name="G", base_currency="USD")
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice)
    receipt = Receipt.objects.create(
        context=ctx,
        uploaded_by=alice,
        original_filename="r.jpg",
        content_type="image/jpeg",
        file="receipts/r.jpg",
    )
    client = APIClient()
    client.force_authenticate(alice)
    resp = client.get(f"/api/v1/receipts/{receipt.id}/signed-url/")
    assert resp.status_code == 200
    assert "token=" in resp.json()["url"]


@pytest.mark.django_db
def test_oidc_sso_validates_token_claims():
    from apps.core.services.sso import SSOError, validate_sso_assertion

    org = Organization.objects.create(name="Acme", slug="acme")
    Workspace.objects.create(organization=org, name="HQ", slug="hq")
    conn = SSOConnection.objects.create(
        organization=org,
        provider="oidc",
        email_domain="acme.com",
        config={"issuer": "https://idp.example", "client_id": "client"},
    )
    with mock.patch("apps.core.services.sso.http_json_request", return_value=(200, {"jwks_uri": "https://idp/jwks"})):
        with mock.patch("apps.core.services.sso.PyJWKClient") as jwks:
            jwks.return_value.get_signing_key_from_jwt.return_value = mock.Mock(key="secret")
            with mock.patch("apps.core.services.sso.jwt.decode", return_value={"email": "bob@acme.com"}):
                validate_sso_assertion(conn, "bob@acme.com", {"id_token": "tok"})
    with pytest.raises(SSOError):
        validate_sso_assertion(conn, "bob@acme.com", {})


def test_assistant_caps_large_responses():
    with override_settings(AI_MAX_OUTPUT_TOKENS=20):
        capped = assistant._cap_ai_response({"results": [{"x": i} for i in range(100)]}, 20)
    assert capped.get("truncated") is True
    assert len(capped["results"]) <= 5


def test_run_with_timeout_completes_fast_calls():
    assert run_with_timeout(lambda: 42) == 42
