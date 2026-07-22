# ADR-0016: Realized FX gain/loss posts to an FX-difference account

Accepted.

When a settlement's converted cash value differs from the base-currency debt it
clears, the residual is posted as an `fx_difference` `LedgerEntry` to the
`system:fx-difference` account in the same transaction as the settlement. The
three settlement legs (payer, payee, FX-difference) always sum to zero, so the
settling member's balance clears exactly and the difference is explicit,
reportable, and auditable rather than silently rounded away.

See `apps/core/services/ledger.py::post_settlement_ledger` and
`apps/core/services/settlements.py::record_settlement`.
