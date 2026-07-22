# ADR-0019: FX rate direction, triangulation, and transaction-date selection

Accepted.

Rates are stored in a canonical direction (`units_quote_per_base`). Conversion
uses the rate for the expense's transaction date. Inverse rates are computed
from the canonical rate at full precision rather than by inverting a rounded
value, and cross-rates are triangulated through any available pivot currency
(e.g. the provider base such as USD or EUR) at full internal precision.
Quantization to the money minor unit happens exactly once, on the final base
amount — never on intermediate rates.

See `apps/core/services/fx.py`.
