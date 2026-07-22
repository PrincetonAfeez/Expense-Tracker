# ADR-0015: Append-Only Ledger

Accepted.

`LedgerEntry` is the money source of truth. Expenses, splits, settlements, and reimbursements are documents that cause ledger entries. Balances are folds over ledger rows. Reversals append compensating entries and never mutate posted entries.
