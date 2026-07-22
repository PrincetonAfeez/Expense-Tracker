# ADR-0017: Segregation of duties is a hard invariant in transition services

Accepted.

Approver ≠ submitter and reimburser ≠ approver are enforced in the workflow
transition services (`apps/core/services/workflows.py`), not in the UI. Each
transition also verifies active context membership and an allowed role
(`APPROVER`/`FINANCE`/`ADMIN`/`OWNER` for approval; `FINANCE`/`ADMIN`/`OWNER`
for reimbursement) and locks the expense row (`select_for_update`) so state
checks and writes are serialized. Single-level approver delegation is a future
extension; multi-step approval chains remain out of scope.
