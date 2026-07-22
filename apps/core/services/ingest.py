"""Data ingestion pipeline services."""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from apps.core.models import AuditLog, Context, Membership
from apps.core.services.expenses import ExpenseInput, create_expense
from apps.core.services.receipts import accept_capture, run_ocr, upload_receipt


class IngestError(ValueError):
    pass


@transaction.atomic
def ingest_receipt_email(
    context: Context, sender_email: str, filename: str, content_type: str, content: bytes, text_hint: str = ""
) -> dict:
    """Inbound-email → expense: upload the attached receipt, OCR it, and (when an
    amount is extracted) create a DRAFT expense pre-filled from the receipt so
    the user just reviews and submits. Mirrors Expensify/Ramp email forwarding."""
    User = get_user_model()
    user = User.objects.filter(email__iexact=sender_email.strip()).first()
    if (
        user is None
        or not Membership.objects.filter(context=context, user=user, state=Membership.State.ACTIVE).exists()
    ):
        raise IngestError("Sender is not an active member of this context.")

    receipt = upload_receipt(context, user, filename, content_type, content, source="email")
    capture = run_ocr(receipt, text_hint=text_hint)

    expense = None
    if capture.extracted_amount and capture.extracted_amount > 0:
        expense = create_expense(
            ExpenseInput(
                context=context,
                payer_id=user.id,
                created_by_id=user.id,
                description=capture.extracted_merchant or "Emailed receipt",
                amount=capture.extracted_amount,
                currency=capture.extracted_currency or context.base_currency,
                date=capture.extracted_date or timezone.localdate(),
                participant_ids=[user.id],
            ),
            submit=False,  # user reviews the draft
        )
        expense.receipt = receipt
        expense.save(update_fields=["receipt", "updated_at"])
        accept_capture(capture, user, expense=expense)

    AuditLog.objects.create(
        actor=user,
        context=context,
        action="receipt.ingested_email",
        object_type="Receipt",
        object_id=str(receipt.id),
        metadata={"created_expense": getattr(expense, "id", None)},
    )
    return {"receipt_id": receipt.id, "capture_id": capture.id, "expense_id": getattr(expense, "id", None)}
