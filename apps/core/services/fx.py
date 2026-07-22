"""Foreign-exchange rate and conversion services."""

from __future__ import annotations

from decimal import Decimal

from django.utils import timezone

from apps.core.models import FxRate
from apps.core.services.money import quantize_money


class RateUnavailable(ValueError):
    """Raised when no FX rate (direct, inverse, or triangulated) can be found."""


def _direct_or_inverse(source: str, target: str, rate_date, provider: str) -> Decimal | None:
    """Return the full-precision source->target rate, falling back to the most
    recent rate on or before ``rate_date`` (handles weekends/holidays with no
    same-day quote). The inverse is computed from the canonical rate at full
    precision; quantization happens only on the final money amount (ADR-0019)."""
    direct = (
        FxRate.objects.filter(provider=provider, base_currency=source, quote_currency=target, rate_date__lte=rate_date)
        .order_by("-rate_date")
        .first()
    )
    if direct:
        return direct.units_quote_per_base
    inverse = (
        FxRate.objects.filter(provider=provider, base_currency=target, quote_currency=source, rate_date__lte=rate_date)
        .order_by("-rate_date")
        .first()
    )
    if inverse and inverse.units_quote_per_base != 0:
        return Decimal("1") / inverse.units_quote_per_base
    return None


def capture_rate(
    source_currency: str, target_currency: str, transaction_date=None, provider: str = "manual"
) -> Decimal:
    """Resolve a source->target rate at full internal precision.

    Order: identity -> direct/inverse (most recent on/before the date) ->
    triangulation through any available pivot currency.
    """
    source_currency = source_currency.upper()
    target_currency = target_currency.upper()
    if source_currency == target_currency:
        return Decimal("1")
    rate_date = transaction_date or timezone.localdate()

    direct = _direct_or_inverse(source_currency, target_currency, rate_date, provider)
    if direct is not None:
        return direct

    # Triangulate through any currency reachable from both legs (e.g. the
    # provider base such as USD or EUR): source -> pivot -> target.
    available = FxRate.objects.filter(provider=provider, rate_date__lte=rate_date)
    pivots: set[str] = set()
    for base, quote in available.values_list("base_currency", "quote_currency"):
        pivots.update({base, quote})
    pivots.discard(source_currency)
    pivots.discard(target_currency)
    for pivot in sorted(pivots):
        leg1 = _direct_or_inverse(source_currency, pivot, rate_date, provider)
        leg2 = _direct_or_inverse(pivot, target_currency, rate_date, provider)
        if leg1 is not None and leg2 is not None:
            return leg1 * leg2

    raise RateUnavailable(f"No FX rate for {source_currency}->{target_currency} on or before {rate_date}.")


def convert(
    amount: Decimal, source_currency: str, target_currency: str, transaction_date=None, provider: str = "manual"
) -> tuple[Decimal, Decimal]:
    """Return (converted_amount, rate). The rate is full precision; the amount
    is quantized exactly once, at the end, at the target currency's precision."""
    rate = capture_rate(source_currency, target_currency, transaction_date=transaction_date, provider=provider)
    return quantize_money(amount * rate, target_currency), rate
