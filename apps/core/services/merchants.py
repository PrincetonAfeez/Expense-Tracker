"""Merchant normalization and lookup services."""

from __future__ import annotations

import re

from apps.core.models import Context, Merchant, MerchantAlias, VendorNormalizationRule


def normalize_text(raw: str) -> str:
    """Collapse whitespace, strip common card-processor noise, uppercase."""
    text = raw.strip().upper()
    text = re.sub(r"\bSQ \*", "", text)  # Square prefix
    text = re.sub(r"\bTST\* ", "", text)  # Toast prefix
    text = re.sub(r"HELP\.[A-Z0-9.\-]+", "", text)  # trailing help URLs
    text = re.sub(r"[^A-Z0-9 ]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _rule_match(raw: str, context: Context) -> str | None:
    for rule in VendorNormalizationRule.objects.filter(context=context).order_by("priority", "id"):
        if rule.is_regex:
            if re.search(rule.pattern, raw, flags=re.IGNORECASE):
                return rule.merchant_name
        elif rule.pattern.upper() in raw.upper():
            return rule.merchant_name
    for rule in VendorNormalizationRule.objects.filter(context__isnull=True).order_by("priority", "id"):
        if rule.is_regex:
            if re.search(rule.pattern, raw, flags=re.IGNORECASE):
                return rule.merchant_name
        elif rule.pattern.upper() in raw.upper():
            return rule.merchant_name
    return None


def normalize_merchant(context: Context, raw_text: str, source: str = "manual") -> Merchant:
    """Resolve raw merchant text to a canonical Merchant for the context.

    Order: existing alias -> vendor normalization rule -> normalized-name match
    -> create. Every raw string seen is recorded as a MerchantAlias so future
    lookups short-circuit and reporting/duplicate detection improve.
    """
    normalized = normalize_text(raw_text)
    if not normalized:
        normalized = raw_text.strip().upper() or "UNKNOWN"

    alias = MerchantAlias.objects.filter(context=context, normalized=normalized).select_related("merchant").first()
    if alias:
        return alias.merchant

    canonical_name = _rule_match(raw_text, context) or normalized
    canonical_normalized = normalize_text(canonical_name) or canonical_name.upper()

    merchant, _ = Merchant.objects.get_or_create(
        context=context,
        normalized_name=canonical_normalized,
        defaults={"raw_name": raw_text[:180]},
    )

    MerchantAlias.objects.get_or_create(
        context=context,
        normalized=normalized,
        defaults={"merchant": merchant, "raw_text": raw_text[:180], "source": source},
    )
    # The cross-tenant vendor directory is a best-effort side asset — a failure
    # writing it must never break merchant resolution / receipt ingest.
    from apps.core.services.growth import learn_vendor

    try:
        learn_vendor(merchant)
    except Exception:  # pragma: no cover - defensive; directory is non-critical
        import logging

        logging.getLogger(__name__).warning("learn_vendor failed for merchant %s", merchant.pk, exc_info=True)
    return merchant
