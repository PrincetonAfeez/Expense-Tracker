# ADR-0001: Unified Expense Core With Context Overlays

Accepted.

`Expense` is the single money document for personal, shared-group, and business workflows. Context-specific behavior is represented through `Context` plus one-to-one overlay models, while money conversion, splitting, ledger posting, and audit side effects live in shared services.
