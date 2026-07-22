"""Receipt OCR extraction services."""

from __future__ import annotations

import re
from decimal import Decimal

from django.conf import settings
from django.utils.module_loading import import_string

_AMOUNT_RE = re.compile(r"(?:total|amount)\D{0,8}(\d+[.,]\d{2})", re.IGNORECASE)


class OCRResult:
    def __init__(self, merchant="", date=None, amount=None, currency="", confidence=Decimal("0.0000"), raw=None):
        self.merchant = merchant
        self.date = date
        self.amount = amount
        self.currency = currency
        self.confidence = confidence
        self.raw = raw or {}

    def as_dict(self) -> dict:
        return {
            "extracted_merchant": self.merchant,
            "extracted_date": self.date,
            "extracted_amount": self.amount,
            "extracted_currency": self.currency,
            "confidence": self.confidence,
            "raw_extraction": self.raw,
        }


class OCRProvider:
    """Interface for receipt OCR. Implement ``extract`` and point the
    ``OCR_PROVIDER`` setting at your class to swap providers."""

    name = "base"

    def extract(self, receipt, text_hint: str = "") -> OCRResult:  # pragma: no cover - abstract
        raise NotImplementedError


class LocalSimOCRProvider(OCRProvider):
    """Deterministic local simulator used in dev/CI. Pulls an amount from an
    optional text hint; low-confidence results go to review."""

    name = "local-sim"

    def extract(self, receipt, text_hint: str = "") -> OCRResult:
        match = _AMOUNT_RE.search(text_hint or "")
        if match:
            return OCRResult(
                amount=Decimal(match.group(1).replace(",", ".")),
                confidence=Decimal("0.85"),
                raw={"text_hint": (text_hint or "")[:2000]},
            )
        return OCRResult(confidence=Decimal("0.20"), raw={"text_hint": (text_hint or "")[:2000]})


def get_ocr_provider() -> OCRProvider:
    dotted = getattr(settings, "OCR_PROVIDER", "apps.core.services.ocr.LocalSimOCRProvider")
    return import_string(dotted)()
