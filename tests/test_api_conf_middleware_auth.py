"""Tests for API config, middleware, and authentication."""
 
from __future__ import annotations

import json
from unittest import mock

import pytest
from django.core.cache import cache
from django.test import RequestFactory
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIRequestFactory, force_authenticate

from apps.core.api_conf import _code_for_status, exception_handler
from apps.core.authentication import APITokenAuthentication, HasTokenScope
from apps.core.middleware import LoginRateLimitMiddleware, RequestIDMiddleware, client_ip
from apps.core.models import APIToken, IdempotencyRecord
from apps.core.request_context import clear_request_context, get_client_ip, get_request_id, set_request_context
from apps.core.services.billing import FeatureRequired
from apps.core.services.pay import PaymentFailed
from apps.core.services.policies import PolicyBlocked, PolicyEvaluation
from apps.core.services.workflows import TransitionError
from tests.helpers import api_client, group, member, user


def test_client_ip_direct():
    factory = RequestFactory()
    request = factory.get("/", REMOTE_ADDR="203.0.113.5")
    assert client_ip(request) == "203.0.113.5"


def test_client_ip_trusted_proxy():
    factory = RequestFactory()
    request = factory.get("/", REMOTE_ADDR="10.0.0.1", HTTP_X_FORWARDED_FOR="198.51.100.2, 10.0.0.1")
    with mock.patch("apps.core.middleware.settings") as st:
        st.TRUSTED_PROXY_IPS = ["10.0.0.1"]
        assert client_ip(request) == "198.51.100.2"


def test_request_context_roundtrip():
    set_request_context("req-abc", "127.0.0.1")
    assert get_request_id() == "req-abc"
    assert get_client_ip() == "127.0.0.1"
    clear_request_context()
    assert get_request_id() == ""


@pytest.mark.django_db
def test_request_id_middleware_sets_header():
    factory = RequestFactory()

    def get_response(request):
        from django.http import HttpResponse

        return HttpResponse("ok")

    mw = RequestIDMiddleware(get_response)
    request = factory.get("/")
    response = mw(request)
    assert response["X-Request-ID"]
    assert hasattr(request, "request_id")


def test_code_for_status_mapping():
    assert _code_for_status(400) == "invalid_request"
    assert _code_for_status(409) == "conflict"
    assert _code_for_status(418) == "error"


def test_exception_handler_domain_errors():
    factory = APIRequestFactory()
    request = factory.post("/api/v1/expenses/")
    request.request_id = "rid-1"
    ctx = {"request": request, "view": None}

    for exc, code, status in [
        (PolicyBlocked("blocked", []), "policy_blocked", 409),
        (TransitionError("bad state"), "conflict", 409),
        (PaymentFailed("gateway"), "payment_failed", 409),
        (FeatureRequired("sso"), "upgrade_required", 403),
        (PermissionError("nope"), "forbidden", 403),
        (ValueError("bad"), "invalid_request", 400),
    ]:
        resp = exception_handler(exc, ctx)
        assert resp.status_code == status
        assert resp.data["code"] == code
        assert resp.data["request_id"] == "rid-1"


def test_exception_handler_drf_validation():
    factory = APIRequestFactory()
    request = factory.post("/api/v1/expenses/")
    request.request_id = "rid-2"
    ctx = {"request": request, "view": None}
    resp = exception_handler(ValidationError({"amount": ["Invalid"]}), ctx)
    assert resp.status_code == 400
    assert resp.data["code"] == "invalid_request"
    assert "amount" in resp.data["fields"]


@pytest.mark.django_db
def test_api_token_auth_invalid_header():
    factory = APIRequestFactory()
    request = factory.get("/", HTTP_AUTHORIZATION="Api-Key")
    auth = APITokenAuthentication()
    with pytest.raises(Exception, match="Invalid API key header"):
        auth.authenticate(request)


@pytest.mark.django_db
def test_api_token_auth_expired_rejected():
    from django.utils import timezone

    alice = user("alice")
    token_obj, raw = APIToken.issue(alice, "exp", scopes="read", ttl_days=0)
    token_obj.expires_at = timezone.now() - timezone.timedelta(hours=1)
    token_obj.save(update_fields=["expires_at"])
    factory = APIRequestFactory()
    request = factory.get("/", HTTP_AUTHORIZATION=f"Api-Key {raw}")
    auth = APITokenAuthentication()
    with pytest.raises(Exception, match="Invalid, revoked, or expired"):
        auth.authenticate(request)


@pytest.mark.django_db
def test_has_token_scope_blocks_write():
    from django.utils import timezone
    from rest_framework.test import APIClient

    alice = user("alice")
    ctx = group()
    member(ctx, alice)
    _, raw = APIToken.issue(alice, "ro", scopes="read")
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Api-Key {raw}")
    assert client.post(
        "/api/v1/expenses/",
        {
            "context": ctx.id,
            "description": "x",
            "amount": "10.00",
            "currency": "USD",
            "date": str(timezone.localdate()),
        },
        format="json",
    ).status_code == 403


@pytest.mark.django_db
def test_idempotency_conflict_on_different_body():
    from django.utils import timezone
    from rest_framework.test import APIClient

    alice = user("alice")
    ctx = group()
    member(ctx, alice)
    client = APIClient()
    client.force_login(alice)
    key = "conflict-key-1"
    body1 = {
        "context": ctx.id,
        "description": "a",
        "amount": "10.00",
        "currency": "USD",
        "date": str(timezone.localdate()),
    }
    body2 = {**body1, "description": "b"}
    r1 = client.post("/api/v1/expenses/", body1, format="json", HTTP_IDEMPOTENCY_KEY=key)
    assert r1.status_code == 201
    r2 = client.post("/api/v1/expenses/", body2, format="json", HTTP_IDEMPOTENCY_KEY=key)
    assert r2.status_code == 409
    assert r2.json()["code"] == "conflict"


@pytest.mark.django_db
def test_idempotency_requires_auth():
    from django.test import Client

    client = Client()
    resp = client.post(
        "/api/v1/expenses/",
        data=json.dumps({"description": "x"}),
        content_type="application/json",
        HTTP_IDEMPOTENCY_KEY="anon-key",
    )
    assert resp.status_code == 401


@pytest.mark.django_db
def test_guest_settle_rate_limit(settings):
    cache.clear()
    settings.LOGIN_RATELIMIT_MAX_ATTEMPTS = 2
    settings.LOGIN_RATELIMIT_WINDOW_SECONDS = 60

    def get_response(request):
        from django.http import HttpResponse

        return HttpResponse("fail", status=500)

    mw = LoginRateLimitMiddleware(get_response)
    factory = RequestFactory()
    for _ in range(2):
        req = factory.post("/settle/some-token/", REMOTE_ADDR="1.2.3.4")
        mw(req)
    blocked = mw(factory.post("/settle/some-token/", REMOTE_ADDR="1.2.3.4"))
    assert blocked.status_code == 429
