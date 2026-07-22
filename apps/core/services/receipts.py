"""Receipt upload and attachment services."""

from __future__ import annotations

import os
import re
from decimal import Decimal

from django.core.files.base import ContentFile

from apps.core.models import AuditLog, Context, Expense, Receipt, ReceiptCapture
from apps.core.services.ocr import get_ocr_provider

ALLOWED_CONTENT_TYPES = {"image/jpeg", "image/png", "image/webp", "application/pdf"}
ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".pdf"}
MAX_RECEIPT_BYTES = 10 * 1024 * 1024  # 10 MB


class ReceiptValidationError(ValueError):
    """Raised when an uploaded receipt fails validation."""


def sanitize_filename(name: str) -> str:
    base = os.path.basename(name or "").replace("\\", "/").split("/")[-1]
    base = re.sub(r"[^A-Za-z0-9._-]", "_", base).strip("._") or "receipt"
    return base[:255]


def sniff_content_type(content: bytes) -> str | None:
    """Detect the true file type from magic bytes, so a renamed executable
    labeled image/png is rejected (spec §11.1: no executable uploads)."""
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith(b"%PDF"):
        return "application/pdf"
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    return None


def validate_upload(filename: str, content_type: str, content: bytes) -> str:
    safe_name = sanitize_filename(filename)
    ext = os.path.splitext(safe_name)[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ReceiptValidationError(f"Unsupported file extension: {ext or '(none)'}.")
    if content_type not in ALLOWED_CONTENT_TYPES:
        raise ReceiptValidationError(f"Unsupported content type: {content_type}.")
    if len(content) == 0:
        raise ReceiptValidationError("Empty file.")
    if len(content) > MAX_RECEIPT_BYTES:
        raise ReceiptValidationError("File exceeds the maximum allowed size.")
    detected = sniff_content_type(content)
    if detected is None:
        raise ReceiptValidationError("File content does not match an allowed image/PDF type.")
    if detected != content_type:
        raise ReceiptValidationError(f"Declared content type {content_type} does not match file content {detected}.")
    # Pluggable malware scan (no-op by default; real scanner in production).
    from apps.core.services.malware import scan_upload

    scan_upload(safe_name, content)
    return safe_name


def upload_receipt(
    context: Context, uploaded_by, filename: str, content_type: str, content: bytes, source: str = "web"
) -> Receipt:
    safe_name = validate_upload(filename, content_type, content)
    checksum = Receipt.checksum_for_bytes(content)
    receipt = Receipt(
        context=context,
        uploaded_by=uploaded_by,
        original_filename=safe_name,
        content_type=content_type,
        size_bytes=len(content),
        checksum=checksum,
        upload_source=source,
    )
    receipt.file.save(safe_name, ContentFile(content), save=False)
    receipt.save()
    AuditLog.objects.create(
        actor=uploaded_by,
        context=context,
        action="receipt.uploaded",
        object_type="Receipt",
        object_id=str(receipt.id),
        metadata={"checksum": checksum, "size": len(content)},
    )
    from apps.core.services.growth import track

    track(uploaded_by, "first_receipt")
    return receipt


def run_ocr(receipt: Receipt, text_hint: str = "") -> ReceiptCapture:
    """Produce a ReceiptCapture using the configured OCR provider
    (``OCR_PROVIDER`` setting). Low-confidence results go to review."""
    provider = get_ocr_provider()
    result = provider.extract(receipt, text_hint)
    return ReceiptCapture.objects.create(
        receipt=receipt,
        provider=provider.name,
        review_status=ReceiptCapture.Review.PENDING,
        **result.as_dict(),
    )


def accept_capture(capture: ReceiptCapture, actor, expense: Expense | None = None) -> ReceiptCapture:
    capture.review_status = ReceiptCapture.Review.ACCEPTED
    if expense is not None:
        capture.expense = expense
        if expense.receipt_id is None:
            expense.receipt = capture.receipt
            expense.save(update_fields=["receipt", "updated_at"])
    capture.save(update_fields=["review_status", "expense", "updated_at"])
    return capture


def correct_capture(capture: ReceiptCapture, actor, **fields) -> ReceiptCapture:
    allowed = {"extracted_merchant", "extracted_date", "extracted_amount", "extracted_currency"}
    for key, value in fields.items():
        if key not in allowed:
            continue
        if key == "extracted_amount" and value not in (None, ""):
            try:
                value = Decimal(str(value))
            except (ArithmeticError, ValueError):
                raise ValueError("extracted_amount must be a decimal value.")
        setattr(capture, key, value)
    capture.review_status = ReceiptCapture.Review.CORRECTED
    capture.save()
    return capture
