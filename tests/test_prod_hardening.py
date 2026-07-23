"""Tests for production hardening changes."""

from __future__ import annotations


import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.db import DatabaseError, transaction
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import (
    APIToken,
    AuditLog,
    BusinessUnit,
    Context,
    Organization,
    OrganizationMembership,
    SSOConnection,
    Workspace,
)

User = get_user_model()


def _user(n, pw="password12345"):
    return User.objects.create_user(n, email=f"{n}@example.com", password=pw)


def _business(slug="acme"):
    org = Organization.objects.create(name=slug, slug=slug)
    ws = Workspace.objects.create(organization=org, name="HQ", slug=f"hq-{slug}")
    ctx = Context.objects.create(type=Context.Type.BUSINESS, name=slug, base_currency="USD")
    BusinessUnit.objects.create(context=ctx, workspace=ws)
    return org, ctx


# ---- H3: login brute-force lockout -----------------------------------------


@pytest.mark.django_db
def test_login_bruteforce_lockout(settings):
    settings.LOGIN_RATELIMIT_MAX_ATTEMPTS = 3
    cache.clear()
    _user("victim")
    client = APIClient()
    # 3 failed attempts allowed, 4th is locked out with 429.
    for _ in range(3):
        r = client.post("/login/", {"username": "victim", "password": "wrong"})
        assert r.status_code != 429
    r = client.post("/login/", {"username": "victim", "password": "wrong"})
    assert r.status_code == 429


@pytest.mark.django_db
def test_login_success_resets_counter(settings):
    settings.LOGIN_RATELIMIT_MAX_ATTEMPTS = 3
    cache.clear()
    _user("alice", pw="password12345")
    client = APIClient()
    client.post("/login/", {"username": "alice", "password": "wrong"})
    ok = client.post("/login/", {"username": "alice", "password": "password12345"})
    assert ok.status_code == 302  # success clears the counter


# ---- L1: API token expiry --------------------------------------------------


@pytest.mark.django_db
def test_api_token_expiry_enforced(settings):
    settings.API_TOKEN_TTL_DAYS = 90
    user = _user("dev")
    token, raw = APIToken.issue(user, "ci")
    assert token.expires_at is not None and token.is_active
    # Expire it.
    token.expires_at = timezone.now() - timezone.timedelta(seconds=1)
    token.save(update_fields=["expires_at"])
    assert token.is_active is False
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Api-Key {raw}")
    assert client.get("/api/v1/contexts/").status_code == 401


@pytest.mark.django_db
def test_api_token_ttl_zero_never_expires(settings):
    settings.API_TOKEN_TTL_DAYS = 0
    token, _ = APIToken.issue(_user("dev2"), "永")
    assert token.expires_at is None and token.is_active


# ---- M3: audit log is delete-protected -------------------------------------


@pytest.mark.django_db
def test_audit_log_delete_blocked():
    log = AuditLog.objects.create(action="test.event", object_type="X", object_id="1")
    with pytest.raises(DatabaseError):
        with transaction.atomic():
            AuditLog.objects.filter(pk=log.pk).delete()
    # Still present after the blocked delete.
    assert AuditLog.objects.filter(pk=log.pk).exists()


# ---- M5: tenant (organization) deletion ------------------------------------


@pytest.mark.django_db
def test_delete_organization_tombstones_and_hides():
    from apps.core.services.org import delete_organization, visible_organizations

    org, ctx = _business()
    owner = _user("owner")
    OrganizationMembership.objects.create(organization=org, user=owner, role=OrganizationMembership.Role.OWNER)
    assert org in visible_organizations(owner)
    delete_organization(org, owner)
    org.refresh_from_db()
    assert org.status == "deleted" and org.deleted_at is not None
    assert org not in visible_organizations(owner)
    assert AuditLog.objects.filter(action="organization.deleted", object_id=str(org.id)).exists()


# ---- L12: pluggable malware scanner blocks a bad upload --------------------


@pytest.mark.django_db
def test_malware_scanner_blocks_upload(settings, tmp_path, monkeypatch):
    settings.MEDIA_ROOT = str(tmp_path)
    from apps.core.services import malware, receipts

    class Blocker:
        name = "blocker"

        def scan(self, filename, content):
            raise malware.MalwareDetected("infected")

    monkeypatch.setattr(malware, "get_scanner", lambda: Blocker())
    ctx = Context.objects.create(type=Context.Type.GROUP, name="G", base_currency="USD")
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 64
    with pytest.raises(malware.MalwareDetected):
        receipts.upload_receipt(ctx, _user("u"), "r.png", "image/png", png)


# ---- M4: SSO conformance against the simulated IdP -------------------------


@pytest.mark.django_db
def test_sso_jit_provisions_user():
    from apps.core.services.sso import sso_authenticate

    org = Organization.objects.create(name="Corp", slug="corp")
    SSOConnection.objects.create(organization=org, email_domain="corp.example", provider="simulated", is_active=True)
    user, connection = sso_authenticate("newhire@corp.example")
    assert user.username == "newhire@corp.example"
    assert not user.has_usable_password()  # SSO-managed
    assert AuditLog.objects.filter(action="user.sso_login", object_id=str(user.id)).exists()


# ---- L2: password reset flow sends a single-use link -----------------------


@pytest.mark.django_db
def test_ops_alert_healthy_and_unhealthy():
    from io import StringIO

    from django.core.management import call_command

    from apps.core.models import OutboxEvent

    # Healthy: DB reachable, no dead-letters, no backlog -> exit 0 (no raise).
    out = StringIO()
    call_command("ops_alert", stdout=out)
    assert '"healthy": true' in out.getvalue()

    # A dead-lettered event trips the alert -> non-zero exit (SystemExit).
    OutboxEvent.objects.create(topic="x", payload={}, idempotency_key="dl-1", status=OutboxEvent.Status.FAILED)
    with pytest.raises(SystemExit):
        call_command("ops_alert")


@pytest.mark.django_db
def test_password_reset_sends_email(settings):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    mail.outbox = []
    _user("resetme")
    client = APIClient()
    r = client.post("/password-reset/", {"email": "resetme@example.com"})
    assert r.status_code == 302  # -> password_reset_done
    assert len(mail.outbox) == 1
    assert "reset" in mail.outbox[0].body.lower()
