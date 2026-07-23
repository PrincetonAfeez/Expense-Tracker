"""Feature-level end-to-end style tests."""

from __future__ import annotations

import io
import zipfile
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import (
    BusinessUnit,
    Context,
    ExportJob,
    Membership,
    NotificationDelivery,
    Organization,
    ReceiptCapture,
    Tag,
    Workspace,
)
from apps.core.services.expenses import ExpenseInput, create_expense
from apps.core.services.exports import generate_export, request_export
from apps.core.services.receipts import run_ocr, upload_receipt

User = get_user_model()
PNG = b"\x89PNG\r\n\x1a\n" + b"payload-bytes"


def _user(name):
    return User.objects.create_user(name, email=f"{name}@example.com")


def _group(name="Trip"):
    return Context.objects.create(type=Context.Type.GROUP, name=name, base_currency="USD")


def _business(slug="acme"):
    org = Organization.objects.create(name=slug, slug=slug)
    ws = Workspace.objects.create(organization=org, name="HQ", slug=f"hq-{slug}")
    ctx = Context.objects.create(type=Context.Type.BUSINESS, name=f"{slug} biz", base_currency="USD")
    BusinessUnit.objects.create(context=ctx, workspace=ws)
    return org, ctx


def _make_expense(ctx, user, desc="Snacks", amount="10.00"):
    return create_expense(
        ExpenseInput(
            context=ctx,
            payer_id=user.id,
            created_by_id=user.id,
            description=desc,
            amount=Decimal(amount),
            currency="USD",
            date=timezone.localdate(),
            participant_ids=[user.id],
        ),
        submit=True,
    )


# ------------------------------------------------------------------ PDF export


@pytest.mark.django_db
def test_pdf_export_produces_valid_pdf(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    ctx = _group()
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice)
    _make_expense(ctx, alice)
    job = request_export(alice, ExportJob.Type.PDF_EXPENSES, context=ctx)
    generate_export(job)
    job.refresh_from_db()
    assert job.status == ExportJob.Status.READY
    assert job.content_type == "application/pdf"
    job.file.open("rb")
    data = job.file.read()
    assert data.startswith(b"%PDF")
    assert data.rstrip().endswith(b"%%EOF")


# ------------------------------------------------------------ ZIP receipt bundle


@pytest.mark.django_db
def test_receipt_bundle_zip(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    ctx = _group()
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice)
    upload_receipt(ctx, alice, "lunch.png", "image/png", PNG)
    job = request_export(alice, ExportJob.Type.RECEIPT_BUNDLE, context=ctx)
    generate_export(job)
    job.refresh_from_db()
    assert job.status == ExportJob.Status.READY
    assert job.content_type == "application/zip"
    assert job.row_count == 1
    job.file.open("rb")
    with zipfile.ZipFile(io.BytesIO(job.file.read())) as zf:
        names = zf.namelist()
    assert any(n.endswith("lunch.png") for n in names)


# ------------------------------------------------------------------ OCR provider


@pytest.mark.django_db
def test_ocr_provider_is_pluggable(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    ctx = _group()
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice)
    receipt = upload_receipt(ctx, alice, "r.png", "image/png", PNG)
    capture = run_ocr(receipt, text_hint="Total 42.50")
    assert capture.provider == "local-sim"
    assert capture.extracted_amount == Decimal("42.50")
    assert capture.review_status == ReceiptCapture.Review.PENDING


# --------------------------------------------------------- multi-channel notify


@pytest.mark.django_db
def test_notifications_fan_out_email_and_in_app():
    org, ctx = _business()
    emp = _user("emp")
    manager = _user("manager")
    Membership.objects.create(context=ctx, user=emp, role=Membership.Role.EMPLOYEE)
    Membership.objects.create(context=ctx, user=manager, role=Membership.Role.APPROVER)
    _make_expense(ctx, emp, desc="Taxi", amount="30.00")
    call_command("process_outbox")
    channels = set(
        NotificationDelivery.objects.filter(user=manager, topic="expense.submitted").values_list("channel", flat=True)
    )
    assert channels == {"email", "in_app"}
    # Only the email channel actually sends mail.
    assert len(mail.outbox) == 1


# ------------------------------------------------------------------ CSP per-path


@pytest.mark.django_db
def test_csp_is_strict_on_app_relaxed_on_admin(client):
    app = client.get("/healthz/")
    assert "style-src 'self';" in app["Content-Security-Policy"]
    assert "'unsafe-inline'" not in app["Content-Security-Policy"]
    admin = client.get("/admin/login/")
    assert "'unsafe-inline'" in admin["Content-Security-Policy"]


# -------------------------------------------------------------- query counts


@pytest.mark.django_db
def test_expense_list_has_no_n_plus_one(django_assert_max_num_queries):
    ctx = _group()
    alice = _user("alice")
    Membership.objects.create(context=ctx, user=alice)
    tag = Tag.objects.create(context=ctx, name="t")
    client = APIClient()
    client.force_authenticate(alice)

    def list_query_count():
        with CaptureQueriesContext(connection) as cap:
            resp = client.get("/api/v1/expenses/")
            assert resp.status_code == 200
        return len(cap.captured_queries)

    _make_expense(ctx, alice, desc="One")
    Expense = ctx.expenses.first()
    Expense.tags.add(tag)
    q_one = list_query_count()
    for i in range(4):
        e = _make_expense(ctx, alice, desc=f"E{i}")
        e.tags.add(tag)
    q_many = list_query_count()
    # Query count must not grow with the number of expenses (no N+1).
    assert q_one == q_many
