"""Money arithmetic and currency helpers."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

# Minor-unit metadata by ISO-4217 code. Most currencies use 2 decimal places;
# these are the common exceptions. Unknown codes default to 2.
CURRENCY_DECIMALS = {
    "JPY": 0,
    "KRW": 0,
    "CLP": 0,
    "VND": 0,
    "XAF": 0,
    "XOF": 0,
    "ISK": 0,
    "BHD": 3,
    "KWD": 3,
    "OMR": 3,
    "TND": 3,
    "IQD": 3,
    "JOD": 3,
    "LYD": 3,
}
DEFAULT_DECIMALS = 2
FX_QUANT = Decimal("0.0000000001")


def decimals_for(currency: str | None) -> int:
    return CURRENCY_DECIMALS.get((currency or "USD").upper(), DEFAULT_DECIMALS)


def money_quant(currency: str | None = "USD") -> Decimal:
    return Decimal(1).scaleb(-decimals_for(currency))  # e.g. 2 -> 0.01, 0 -> 1, 3 -> 0.001


def as_decimal(value) -> Decimal:
    if isinstance(value, float):
        raise TypeError("Money and FX values must not be floats.")
    return Decimal(str(value))


def quantize_money(value, currency: str | None = "USD") -> Decimal:
    return as_decimal(value).quantize(money_quant(currency), rounding=ROUND_HALF_UP)


def quantize_fx(value) -> Decimal:
    return as_decimal(value).quantize(FX_QUANT, rounding=ROUND_HALF_UP)


def minor_units(value, currency: str | None = "USD") -> int:
    factor = Decimal(10) ** decimals_for(currency)
    return int((quantize_money(value, currency) * factor).to_integral_value(rounding=ROUND_HALF_UP))


def from_minor_units(value: int, currency: str | None = "USD") -> Decimal:
    factor = Decimal(10) ** decimals_for(currency)
    return quantize_money(Decimal(value) / factor, currency)


def quantize_db_amount(value, currency: str | None = "USD") -> Decimal:
    """Quantize an aggregate result to the currency's money precision.

    SQLite's ``SUM()`` over a DecimalField returns a *float* (no native decimal
    type), which introduces tiny residues (e.g. 7.1e-15). Converting via ``str``
    and quantizing yields the exact money value, matching PostgreSQL's exact
    numeric SUM. Accepts None/float/Decimal from the DB layer.
    """
    if value is None:
        return quantize_money(Decimal(0), currency)
    return Decimal(str(value)).quantize(money_quant(currency), rounding=ROUND_HALF_UP)
