"""Extended coverage for service-layer modules."""

from __future__ import annotations

from decimal import Decimal

import pytest
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.utils import timezone

from apps.core.models import (
    DuplicateExpenseCandidate,
    Membership,
    NotificationDelivery,
    NotificationPreference,
    OrganizationMembership,
    Receipt,
    ReceiptCapture,
    WebhookDelivery,
    WebhookEndpoint,
)
from apps.core.models_depth import ApprovalRule
from apps.core.services.approvals_chain import build_approval_chain, next_pending_step, reset_approval_chain
from apps.core.services.compliance import access_review
from apps.core.services.notifications import is_enabled, queue_notification
from apps.core.services.org import assert_context_writable, assert_org_access
from apps.core.services.receipts import accept_capture, correct_capture, sanitize_filename, sniff_content_type
from apps.core.services.webhooks import deliver_pending_webhooks
from tests.helpers import api_client, business, expense, group, member, user

PNG = b"\x89PNG\r\n\x1a\n" + b"x"


@pytest.mark.django_db
def test_notifications_respect_opt_out():
    alice = user("alice")
    NotificationPreference.objects.create(user=alice, topic="expense.submitted", channel="email", enabled=False)
    assert is_enabled(alice, "expense.submitted", "email") is False
    delivery = queue_notification(alice, "expense.submitted", "dedupe-1", {"expense_id": 1})
    assert delivery is None


@pytest.mark.django_db
def test_notifications_dedupe_key():
    alice = user("alice")
    d1 = queue_notification(alice, "expense.approved", "dedupe-2", {"expense_id": 2})
    d2 = queue_notification(alice, "expense.approved", "dedupe-2", {"expense_id": 2})
    assert d1 is not None and d2 is not None
    assert d1.id == d2.id
    assert NotificationDelivery.objects.filter(dedupe_key="dedupe-2").count() == 1


@pytest.mark.django_db
def test_webhook_delivery_simulated():
    org, ctx, _ = business("wh")
    admin = user("admin")
    member(ctx, admin, Membership.Role.ADMIN)
    endpoint = WebhookEndpoint.objects.create(
        context=ctx, created_by=admin, url="https://example.com/hook", topics=["expense.submitted"]
    )
    WebhookDelivery.objects.create(
        endpoint=endpoint,
        event_topic="expense.submitted",
        payload={"expense_id": 1},
        status=WebhookDelivery.Status.PENDING,
    )
    delivered = deliver_pending_webhooks(limit=10)
    assert delivered >= 1


@pytest.mark.django_db
def test_org_access_and_context_writable():
    org, ctx, _ = business("orgacc")
    owner = user("owner")
    outsider = user("outsider")
    OrganizationMembership.objects.create(organization=org, user=owner, role=OrganizationMembership.Role.OWNER)
    assert_org_access(owner, org)
    with pytest.raises(PermissionError):
        assert_org_access(outsider, org)
    assert_context_writable(ctx) is None
    org.status = "suspended"
    org.save(update_fields=["status"])
    with pytest.raises(PermissionError):
        assert_context_writable(ctx)


@pytest.mark.django_db
def test_compliance_access_review():
    org, ctx, _ = business("comp")
    owner = user("owner")
    member(ctx, owner, Membership.Role.OWNER)
    OrganizationMembership.objects.create(organization=org, user=owner, role=OrganizationMembership.Role.OWNER)
    review = access_review(org)
    assert "org_roles" in review
    assert "context_roles" in review


@pytest.mark.django_db
def test_receipt_sanitize_and_sniff():
    assert sanitize_filename("../../evil.exe") == "evil.exe"
    assert sniff_content_type(PNG) == "image/png"
    assert sniff_content_type(b"not-a-file") is None


@pytest.mark.django_db
def test_accept_and_correct_capture(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    ctx = group()
    alice = user("alice")
    member(ctx, alice)
    exp = expense(ctx, alice, submit=False)
    receipt = Receipt.objects.create(
        context=ctx,
        uploaded_by=alice,
        original_filename="r.png",
        content_type="image/png",
        size_bytes=len(PNG),
        checksum=Receipt.checksum_for_bytes(PNG),
        file=ContentFile(PNG, name="r.png"),
    )
    capture = ReceiptCapture.objects.create(
        receipt=receipt,
        provider="test",
        extracted_merchant="Cafe",
        extracted_amount=Decimal("9.99"),
        extracted_currency="USD",
    )
    accept_capture(capture, alice, expense=exp)
    capture.refresh_from_db()
    assert capture.review_status == ReceiptCapture.Review.ACCEPTED
    exp.refresh_from_db()
    assert exp.receipt_id == receipt.id
    corrected = correct_capture(capture, alice, extracted_amount="10.50")
    assert corrected.review_status == ReceiptCapture.Review.CORRECTED
    assert corrected.extracted_amount == Decimal("10.50")


@pytest.mark.django_db
def test_approval_chain_build_and_reset():
    org, ctx, _ = business("chain")
    emp, mgr = user("emp"), user("mgr")
    member(ctx, emp)
    member(ctx, mgr, Membership.Role.APPROVER)
    ApprovalRule.objects.create(
        context=ctx,
        min_amount=Decimal("0.00"),
        approver_role=Membership.Role.APPROVER,
        order=1,
        active=True,
    )
    exp = expense(ctx, emp, submit=True)
    assert exp.approval_steps.exists()
    assert next_pending_step(exp) is not None
    reset_approval_chain(exp)
    assert next_pending_step(exp) is not None


@pytest.mark.django_db
def test_api_duplicate_resolve():
    ctx = group()
    alice = user("alice")
    member(ctx, alice, Membership.Role.ADMIN)
    e1 = expense(ctx, alice, amount="15.00", submit=True)
    e2 = expense(ctx, alice, amount="15.00", submit=True)
    from apps.core.services.duplicates import detect_duplicates

    detect_duplicates(e2)
    cand = DuplicateExpenseCandidate.objects.filter(expense=e2).first()
    resp = api_client(alice).post(f"/api/v1/duplicates/{cand.id}/resolve/", {"status": "dismissed"}, format="json")
    assert resp.status_code == 200


@pytest.mark.django_db
def test_api_support_timeline_requires_reason():
    org, ctx, _ = business("sup")
    emp = user("emp")
    member(ctx, emp)
    exp = expense(ctx, emp, submit=True)
    support = user("support")
    OrganizationMembership.objects.create(
        organization=org, user=support, role=OrganizationMembership.Role.SUPPORT_READONLY
    )
    client = api_client(support)
    denied = client.get(f"/api/v1/support/expenses/{exp.id}/timeline/")
    assert denied.status_code == 400
    ok = client.get(f"/api/v1/support/expenses/{exp.id}/timeline/", {"reason": "ticket-99"})
    assert ok.status_code == 200


@pytest.mark.django_db
def test_api_my_referral_and_gdpr_export():
    alice = user("alice")
    client = api_client(alice)
    ref = client.get("/api/v1/me/referral/")
    assert ref.status_code == 200
    assert "code" in ref.data
    export = client.post("/api/v1/me/export/")
    assert export.status_code == 200
    assert "export_id" in export.data


@pytest.mark.django_db
def test_seed_demo_command():
    call_command("seed_demo")
    from django.contrib.auth import get_user_model

    assert get_user_model().objects.filter(username="alice").exists()


@pytest.mark.django_db
def test_dump_db_rejects_sqlite():
    from django.core.management.base import CommandError

    with pytest.raises(CommandError, match="PostgreSQL"):
        call_command("dump_db")
