# ADR-0002: Decimal Money Only

Accepted.

Money and FX helpers reject floats and operate on `Decimal`. Display money is quantized with `ROUND_HALF_UP`; FX rates keep higher internal precision and are captured on the expense at creation time.
