# Expense Tracker: Personal / Splitting / Business (Enterprise-Grade v3)

**Type:** Standalone full-product build. No dependencies on, and no reuse by, any other project. Scoped as a complete go-to-market product, not a reduced prototype.

**One-line:** A production-ready Django expense platform built on **one unified expense core** that lives inside personal ledgers, shared splitting groups, and business reimbursement workspaces — with multi-currency money correctness, an immutable double-entry-style ledger, policy enforcement, approvals, settlements, reporting, exports, notifications, API access, and enterprise-grade auditability.

**Product promise:** Capture, split, approve, reimburse, settle, report, and audit expenses across personal, social, and business contexts without duplicating money logic or weakening authorization.

**The real subjects:**
1. **Unified polymorphic core** — `Expense` is written once. Personal, group-splitting, and business reimbursement are context overlays, not separate expense apps.
2. **Money correctness** — `Decimal` everywhere, explicit rounding, exact split reconciliation, captured FX rates, immutable historical conversions, and server-authoritative totals.
3. **Immutable ledger** — all money movement posts to an append-only signed-entry ledger; balances are a fold over the ledger, reversals are compensating entries, and realized FX differences post to an FX-difference account.
4. **Debt-settlement math** — net group balances, mixed-currency conversion into group base currency, settlement recording, reversals, and debt simplification.
5. **Business expense operations** — approval workflow with segregation of duties, policy engine, duplicate detection, receipt compliance, reimbursement lifecycle, exports, and auditability.
6. **Context-varying authorization** — owner-only personal data, group-member shared data, employee/approver business data, organization/workspace administration, and support-safe access.
7. **Enterprise system architecture** — service-layer use cases, domain events, transactional outbox, audit log, API contract, HTMX web workflows, observability, CI, deployment, backups, and support tooling.

**Register:** Mastery of Python + system architecture. Enterprise-grade, production-ready, go-to-market-grade.

**Stack constraint:** Entire app in the Python ecosystem. Web layer is Django + HTMX. API is first-class with Django REST Framework. PostgreSQL is the database. No Channels/WebSockets required.

> **Changes in v3 (financial-systems pass).** Scope is *not* reduced. v2 was the strongest financial draft in the series — the money fundamentals are right and untouched — so this revision adds the ledger abstraction and the financial-controls depth v2 left implicit.
> - **Added — immutable `LedgerEntry` (source of truth):** every money movement posts append-only signed entries; balances are `SUM` over the ledger, reversals are negating entries, immutability becomes structural (§4.4, §19, ADR-0015).
> - **Added — realized FX gain/loss:** when settlement/reimbursement rates differ from the debt's captured rate, the residual posts to an FX-difference account so balances actually clear to zero (§5.6, §8.5, §9.4, ADR-0016).
> - **Added — segregation of duties + delegation:** approver ≠ submitter, reimburser ≠ approver, with approver delegation for out-of-office (§9.2, §9.5, ADR-0017).
> - **Locked — convert-then-split ordering:** one conversion at one captured rate, splits allocated over the converted base total (§5.4, ADR-0018).
> - **Added — FX triangulation, rate direction, transaction-date rule:** canonical rate direction, triangulation at full internal precision, transaction-date rate selection (§5.3, ADR-0019).
> - **Added:** idempotent outbox effects (§13.3); org-isolation as a queryset-level invariant for the business side (§20.2); budget/report period boundaries computed in the configured timezone (§7.2).

---

## 1. Locked Decisions

Settled during scoping. Not re-litigated inside the build.

| # | Area | Decision |
|---|------|----------|
| 1 | Architecture | **Unified expense core with context overlays** — not three bolted-together apps. |
| 2 | Product shape | Fully built product spanning personal, shared-group, and business expense workflows. No reduced build tier. |
| 3 | Context coexistence | One user may simultaneously hold a personal ledger, belong to splitting groups, and participate in business workspaces. |
| 4 | Organization layer | Enterprise business usage includes `Organization` / `Workspace` administration above contexts. |
| 5 | Money type | **`Decimal` only**, defined precision, explicit rounding, `ROUND_HALF_UP`; never float. |
| 6 | Multi-currency | In scope, with **FX rate captured and stored at entry time**; historical converted amounts never drift. |
| 7 | Splitting methods | Equal / exact amount / shares; splits reconcile to the exact cent via largest-remainder allocation. |
| 8 | Balances | Net balances in group base currency, mixed-currency conversion using captured rates, debt simplification, and recorded settlements. |
| 9 | Business workflow | Draft → submitted → approved / rejected-with-reason → reimbursed, plus void/reversal flows; audited. |
| 10 | Business policy | Extensible policy engine: receipt threshold, category limits, memo requirements, duplicate warnings, hard blocks vs. soft warnings. |
| 11 | Personal | Private ledger, categories, tags, merchants, monthly budgets, budget-vs-actual, spend reports. |
| 12 | API | DRF locked in: `/api/v1/`, serializers, permission classes, throttling, token auth, OpenAPI, idempotency. |
| 13 | Data model | First-class `Context` table with type-specific one-to-one extension tables. No loose `GenericForeignKey` for core expense ownership. |
| 14 | Application boundary | Web views, HTMX endpoints, DRF endpoints, and background jobs call the same service/use-case layer. |
| 15 | Consistency | Money-affecting writes use transactions, row locks where needed, idempotency protection, and audit/domain events. |
| 16 | Lifecycle | Submitted/approved/reimbursed expenses and settlements are immutable except through explicit void/reversal/adjustment flows. |
| 17 | Receipts | Receipt upload is in scope; OCR pipeline is production-shaped and included as a structured capture/review workflow. |
| 18 | Notifications | Email/in-app notification system is in scope for approvals, reimbursements, settlements, budgets, and receipt issues. |
| 19 | Export | CSV/PDF/receipt-bundle/audit exports are in scope for personal, group, business, accountant, and admin workflows. |
| 20 | Extensions documented, not hidden | Bank import, recurring expenses, complex card feeds, payroll/bill-pay execution, and multi-step enterprise approval chains may be future extensions unless explicitly implemented. |
| 21 | Ledger | An append-only, immutable `LedgerEntry` table is the money source of truth. Balances are `SUM` folds over the ledger; reversals/corrections are compensating entries; `Expense`/`Split`/`Settlement` are documents that generate entries. |
| 22 | FX difference | Realized FX gain/loss (settlement or reimbursement rate differing from the debt's captured rate) posts to a dedicated FX-difference account so balances clear exactly to zero. |
| 23 | Conversion ordering | Convert-then-split: one conversion at one captured rate to the context base currency, then largest-remainder allocation over the converted total. Never split-then-convert. |
| 24 | Segregation of duties | Approver ≠ submitter; reimburser ≠ approver (configurable but on by default). Approver delegation is supported for out-of-office coverage. |
| 25 | FX mechanics | Rates stored in a canonical direction; cross-rates triangulated through the provider base at full internal precision; conversion uses the transaction-date rate; quantize only at the final base amount. |
| 26 | Idempotent effects | Outbox handlers (notifications, exports, OCR) are idempotent on redelivery, in addition to request-level `Idempotency-Key` protection. |
| 27 | Business isolation | Organization/workspace data uses queryset-level, deny-by-default scoping with a generated cross-org isolation test; contextual per-view checks are not the sole guard. |
| 28 | Period boundaries | Budget and report period boundaries are computed in the configured (user/org) timezone, not a server-global clock. |

---

## 2. Product Thesis

Most expense trackers fail by becoming either too small or too fragmented:

- personal spending apps ignore splitting and business reimbursement;
- splitting apps ignore serious money correctness, history, reporting, and approvals;
- business reimbursement systems ignore individual usability and group settlement math;
- many apps duplicate expense logic across product surfaces.

This system intentionally treats **expense capture** as one financial primitive and then layers context-specific behavior over it. The technical point is not merely that users can enter expenses. The point is that the same expense core can power:

1. a private personal ledger,
2. a shared group balance and settlement ledger,
3. a business approval and reimbursement workflow,
4. a reporting and export layer,
5. a secure API,
6. and an audited operational system.

The discipline: **do not fork money logic by context**. Contexts may change authorization, workflow, policy, reporting, and settlement behavior. They do not get to reinvent amount conversion, receipt handling, category assignment, or core expense persistence.

---

## 3. Actors, Organizations, Workspaces & Contexts

### 3.1 Actors

| Actor | Capabilities |
|---|---|
| Personal User | Owns a private ledger, budgets, reports, receipts, merchants, tags. |
| Shared Group Member | Adds group expenses, participates in splits, views group balances, records settlements if permitted. |
| Group Admin | Manages group members, base currency, settlement permissions, removed-member handling. |
| Employee | Creates draft business expenses, submits for approval, views own workflow status and reimbursement state. |
| Approver / Manager | Reviews assigned employees' submissions, approves, rejects with reason, requests receipt/memo fixes. |
| Finance / Org Admin | Manages organization/workspace settings, reimbursement batches, exports, policy configuration, business reports. |
| Support User | Internal product-support user with limited, audited support-console access; no silent mutation of customer financial data. |

### 3.2 Organization layer

Enterprise business usage needs a layer above individual contexts.

**Organization**
- name, slug, status, base currency default, timezone default, created_at, updated_at.
- owns one or more Workspaces.
- has organization-level roles: owner, admin, finance, support-readonly.
- stores enterprise policy defaults and export settings.

**Workspace**
- belongs to Organization.
- represents a department, team, client account, subsidiary, or operational area.
- owns one or more business contexts.
- can hold local settings such as reimbursement currency, receipt policy threshold, categories enabled, cost centers, and approver assignment rules.

**Context**
- the polymorphic anchor for expense behavior.
- types: `personal_ledger`, `shared_group`, `business_unit`.
- contains base currency, status, ownership/workspace reference where applicable, timestamps, and visibility rules.

### 3.3 Personal and group coexistence

A user may have:
- one private personal ledger;
- several shared groups;
- several business memberships across organizations/workspaces;
- support or finance access to multiple business contexts if explicitly granted.

Membership state is explicit: invited, active, suspended, removed, inactive. Removed users retain historical identity for audit/reporting but lose future access unless policy says otherwise.

---

## 4. The Unified Expense Core

### 4.1 Expense primitive

`Expense` is written once and used by all contexts.

Required fields:
- `id`
- `context_id`
- `payer_id`
- `date`
- `merchant_id` nullable
- `category_id` nullable
- `project_id` nullable
- `cost_center_id` nullable
- `description`
- `memo`
- `original_amount`
- `original_currency`
- `fx_rate`
- `converted_amount`
- `context_base_currency`
- `receipt_id` nullable
- `status`
- `source`
- `created_by`
- `created_at`
- `updated_at`
- `voided_at` nullable
- `void_reason` nullable

Money fields are immutable after submission/approval except through explicit correction flows. Draft personal or group expenses may be editable according to context policy; business submitted/approved expenses require workflow transitions or adjustments.

### 4.2 Context extensions

**PersonalLedger**
- one-to-one with Context.
- owner user.
- budget settings, default category rules, privacy settings.

**SharedGroup**
- one-to-one with Context.
- group name, base currency, settlement policy, member visibility rules.
- members and roles stored separately.

**BusinessUnit**
- one-to-one with Context.
- organization/workspace reference.
- approver assignment policy.
- reimbursement settings.
- policy set reference.

### 4.3 Context-specific models reference the same expense

- `Split` references `Expense`.
- `Settlement` references a context and optionally related expenses.
- `Budget` references personal context, category, month.
- `BusinessExpenseState` references `Expense`.
- `ApprovalTransition` references `Expense`.
- `PolicyEvaluation` references `Expense`.
- `DuplicateExpenseCandidate` references `Expense`.
- `ReceiptCapture` references receipt and optionally expense.

No context re-creates expense amount, currency, payer, category, or receipt logic.

### 4.4 The ledger is the money source of truth

Balances, debts, and reimbursement state are **not** stored counters and are **not** ad-hoc sums across `Expense` + `Split` + `Settlement`. All money movement posts to an append-only, immutable **`LedgerEntry`** table, and every balance is a fold over it.

**LedgerEntry**
- `id`
- `context_id`
- `account_ref` — the party/bucket the entry affects (member, payer, FX-difference account, reimbursement clearing, etc.)
- `amount` — signed `Decimal` in the context base currency
- `entry_type` — expense_share, payment, settlement, reversal, adjustment, fx_difference, reimbursement, …
- `source_type` / `source_id` — the document that generated it (Expense, Split, Settlement, ReimbursementBatch)
- `related_entry_id` — nullable, for reversals pointing at the entry they negate
- `created_at`, `created_by`
- immutable after write

Rules:
- Documents (`Expense`, `Split`, `Settlement`, reimbursements) are the *causes*; `LedgerEntry` rows are the *effects*. A money-affecting service posts entries in the same transaction as the document change.
- **Balances are derived:** `balance(member) = SUM(amount) WHERE account_ref = member`. No mutable balance column is authoritative.
- **Reversal = negation, never mutation.** Void/reverse/correct appends compensating entries linked by `related_entry_id`; posted entries are never updated or deleted.
- **Immutability is structural.** Because the ledger has no update path, financial immutability no longer depends on the service layer or admin restraint — it is a property of the table (append-only, enforced by the absence of an update code path and a DB-level guard against updating posted entries).
- Every new money concept (adjustments, disputes, write-offs) is just another `entry_type`; balances keep working without touching the fold.

This makes the "balances come from the ledger, not counters" promise literally true, and it is the backbone the settlement, reversal, and FX-difference sections build on.

---

## 5. Money Correctness

### 5.1 Decimal only

- All monetary calculations use Python `Decimal`.
- No `float` allowed for money, FX, split percentages, or rates.
- Explicit quantization for display currencies.
- Internal FX precision may use more decimal places than final money display.
- Rounding mode: `ROUND_HALF_UP`, unless a currency-specific rule is configured.
- Minor-unit support must handle zero-decimal and non-two-decimal currencies through currency metadata.

### 5.2 FX capture

Each expense stores:
- original amount and original currency;
- FX rate used at entry;
- converted amount in context base currency;
- rate source: provider, manual override, cached daily rate;
- rate timestamp/date;
- whether the rate was manually overridden;
- audit reason for manual override.

Historical converted amounts are never recalculated from current rates.

### 5.3 Rate provider

- Pluggable FX provider interface.
- Daily rate cache.
- Scheduled refresh job.
- Manual override with mandatory reason.
- Provider failures surface gracefully; stale-rate state is visible.
- Tests prove converted amount immutability.
- **Canonical rate direction.** Rates are stored in one consistent direction (e.g. units-of-quote-per-base); inverting a rounded rate is avoided because it introduces error. Conversions that need the inverse compute from the canonical rate at full precision.
- **Triangulation.** When the provider quotes against a base currency (commonly USD or EUR), a cross-rate like EUR→GBP is computed by triangulating through the provider base (EUR→USD→GBP) at full internal precision, quantizing only the final base-currency amount.
- **Transaction-date rate.** Conversion uses the rate for the expense's **transaction date**, not the (possibly later) entry timestamp, since a receipt may be entered days after it was incurred. The captured rate records both the transaction date and the entry timestamp.

### 5.4 Split reconciliation

Split methods:
- equal split;
- exact amount split;
- shares split;
- optional percentage display derived from shares.

Rules:
- **Convert-then-split (locked).** The expense is converted once to the context base currency at one captured rate, and splits are allocated over that single converted total. Splitting the original-currency amount and converting each share (split-then-convert) is prohibited: it captures multiple rates and rounds multiple times, producing totals that fail to reconcile.
- Split totals must reconcile exactly to the converted expense total in context base currency.
- Equal and shares methods use largest-remainder allocation to allocate leftover minor units deterministically.
- Exact split requires exact total equality.
- Split rows store participant, allocated amount, currency/base amount, method metadata, and allocation rank where relevant.
- Split builder displays any remainder allocation transparently.

### 5.5 Property-based invariants

Tests must prove:
- split allocations always sum exactly to the total;
- no lost or extra pennies;
- awkward totals and participant counts work;
- mixed-currency group balances net correctly;
- settlement recording reduces balances correctly;
- reversal restores balance effects correctly.

### 5.6 Realized FX gain/loss

Because debts are captured at the transaction-date rate but settlements and reimbursements happen later at different rates, the amounts will not always cancel — and the residual must go somewhere or balances silently fail to reach zero.

- A member incurs a €100 debt captured at 1.10 → posts $110 to the group base ledger. They later settle €100 recorded at 1.05 → $105. The $5 residual is a **realized FX gain/loss**.
- The residual posts to a dedicated **FX-difference account** as a `fx_difference` `LedgerEntry` in the same transaction as the settlement, so the member's balance clears **exactly to zero** and the difference is explicit, reportable, and auditable — never swept under a rounding rug.
- The same rule applies to reimbursement (an employee incurs multi-currency expenses and is paid in one currency at a payment-time rate): decide whether the reimbursement rate is captured at approval or at payment, and post the difference to the FX-difference account.
- FX-difference entries appear in business FX-exposure reporting.

---

## 6. Merchants, Categories, Tags, Projects & Cost Centers

### 6.1 Categories

- Shared taxonomy usable across personal, group, and business contexts.
- Contexts may enable/disable categories.
- Business policies can target categories.
- Reporting is per-context and organization-scoped where applicable.

### 6.2 Merchants and normalization

**Merchant**
- canonical display name.
- website/domain optional.
- default category optional.
- normalized search name.

**MerchantAlias**
- raw merchant text.
- normalized merchant.
- confidence/source.
- created_by/system rule.

**VendorNormalizationRule**
- pattern matching for imported/OCR receipt merchants.
- examples: `UBER TRIP HELP.UBER.COM` → Uber, `SQ *BLUE BOTTLE` → Blue Bottle.

Merchant normalization improves reporting, duplicate detection, policy, budgets, and search.

### 6.3 Tags, projects, clients, cost centers

Optional dimensions:
- tags for flexible labeling;
- projects for business/client allocation;
- clients for reimbursable/accounting reporting;
- cost centers/departments for organization reporting;
- category + project + cost center can be required by policy.

---

## 7. Personal Ledger

### 7.1 Core behavior

- Owner-private ledger.
- Expense CRUD with receipts, merchants, tags, categories, projects where enabled.
- Monthly budget by category.
- Budget-vs-actual tracking.
- Reports by month, category, merchant, tag, project, currency.
- Budget threshold notifications.

### 7.2 Budget rules

- Budgets are monthly, category-scoped, context-base-currency amounts.
- Actual spend uses converted amount in the personal ledger base currency.
- **Month boundaries are computed in the configured (user) timezone**, not a server-global clock, so an expense near midnight on the last day of the month lands in the correct period. Report period boundaries follow the same rule.
- Budget changes are audited.
- Over-budget events generate domain events and optional notifications.

### 7.3 Privacy

- No other normal user can access another user's personal ledger.
- Support access, if allowed, is audited and preferably read-only by default.
- Personal ledger exports are user-initiated.

---

## 8. Shared Splitting Context

### 8.1 Group model

**SharedGroup**
- base currency;
- name;
- members;
- group admins;
- settlement settings;
- removed-member behavior;
- visibility rules.

### 8.2 Group expenses

Group expense creation:
1. actor must be active group member;
2. payer must be active or historically valid according to policy;
3. expense amount converted into group base currency using captured FX rate;
4. split rows created and validated;
5. audit and domain events emitted;
6. group balance summary updates from ledger, not mutable manual counters.

### 8.3 Balances

The system provides:
- raw pairwise debts;
- net balances by member;
- balances by currency/original amount where useful;
- simplified settlement suggestions;
- settlement history;
- reversal flow.

### 8.4 Debt simplification

From net balances:
- debtors and creditors are matched greedily or with equivalent deterministic algorithm;
- transactions are minimized;
- suggestions are deterministic;
- rounding is exact to the group's base currency minor unit;
- tests cover 2-person, 3-person, many-person, zero-balance, mixed-currency, and awkward-cent scenarios.

### 8.5 Settlements

**Settlement**
- context;
- payer;
- recipient;
- amount;
- currency;
- fx_rate if settlement currency differs from group base;
- converted amount;
- date;
- status: recorded, reversed;
- reversal reason/actor/date;
- idempotency key for API writes.

Settlement recording is audited and emits events. Settlements post `LedgerEntry` rows (payment + any `fx_difference`) so the payer/recipient balances clear exactly; settlements are reversed with compensating entries, not silently edited after posting.

---

## 9. Business Expense Context

### 9.1 BusinessUnit

A BusinessUnit belongs to an Organization/Workspace and contains:
- base currency;
- employees;
- approvers/managers;
- finance/admin users;
- reimbursement policy;
- policy set;
- export settings;
- notification settings.

### 9.2 Workflow

Business expense lifecycle:

```text
draft → submitted → approved → reimbursed
                 ↘ rejected
```

Additional lifecycle states:
- voided;
- reversal_requested;
- reversed;
- needs_info;
- policy_blocked.

Transitions are server-enforced:
- only employee/submitter can submit own draft;
- approver can approve/reject assigned employee submissions;
- finance/admin can mark approved expenses reimbursed;
- **segregation of duties (on by default): the approver cannot be the submitter, and the reimburser cannot be the approver** — enforced as a hard invariant in the transition services, not a UI nicety; a deliberate self-approval-below-threshold allowance, if desired, is explicit policy rather than an omission;
- submitted/approved/reimbursed expenses cannot be silently edited;
- rejection requires reason;
- reimbursement is audited and may be batch-associated.

### 9.3 Approval transitions

**ApprovalTransition** stores:
- expense;
- from_state;
- to_state;
- actor;
- reason;
- policy summary;
- timestamp;
- request id;
- before/after metadata.

### 9.4 Reimbursement batches

**ReimbursementBatch**
- organization/workspace/business unit;
- created_by;
- created_at;
- status: draft, approved_for_payment, marked_paid, voided;
- total amount;
- currency;
- included expense IDs;
- export file reference optional;
- audit trail.

Marking an expense reimbursed can occur individually or via batch. Payment execution is not required; the system tracks reimbursement state and produces export evidence. When the reimbursement currency differs from the expense base amounts, the reimbursement rate is captured (at approval or at payment, per policy) and any difference posts to the FX-difference account (§5.6).

### 9.5 Approver delegation

Approvers go on leave, so approval must not stall:

- An approver may delegate approval authority to another eligible approver for a bounded window, with a reason, recorded and audited.
- Delegated approvals record both the acting approver and the delegating approver in the `ApprovalTransition`.
- Delegation never bypasses segregation of duties: a delegate still cannot approve their own submission.
- Multi-step approval *chains* remain out of scope (locked decision #20); single-level delegation is not a chain.

---

## 10. Business Policy Engine

### 10.1 PolicySet

A BusinessUnit has an active PolicySet. The PolicySet may include:
- receipt required above threshold;
- memo required above threshold;
- category spend limit;
- per-day limit by category;
- merchant allow/block list;
- duplicate warning rule;
- required project/cost center;
- allowed currencies;
- manual FX override permission;
- out-of-policy action: warn, block, require approver note.

### 10.2 Policy evaluation

Every business expense submission evaluates policy rules and stores a snapshot:

**PolicyEvaluation**
- expense;
- policy_set_id;
- policy_version;
- result: pass, warning, blocked;
- violations JSON;
- evaluated_at;
- evaluator version;
- actor;
- override reason if allowed.

Policy version is captured at submission so later policy changes do not rewrite history.

### 10.3 Duplicate detection

Duplicate checks use:
- same submitter;
- same amount;
- same currency;
- same merchant;
- same or nearby date;
- same receipt hash;
- same context;
- similar memo/description.

**DuplicateExpenseCandidate**
- expense;
- possible_duplicate_expense;
- confidence;
- reason codes;
- status: open, dismissed, confirmed_duplicate;
- actor/resolution.

Duplicate detection generates warnings and may block if policy requires.

---

## 11. Receipts, OCR & Capture Pipeline

### 11.1 Receipt storage

**Receipt**
- uploader;
- context;
- original filename;
- storage key;
- content type;
- file size;
- checksum/hash;
- upload source;
- created_at;
- deleted/retained status.

Requirements:
- content type validated;
- extension validated;
- size limit enforced;
- filenames sanitized;
- storage keys scoped;
- no executable uploads;
- access checks on retrieval;
- PII redaction in logs.

### 11.2 OCR capture

**ReceiptCapture**
- receipt;
- extraction provider;
- extracted merchant;
- extracted date;
- extracted amount;
- extracted currency;
- extracted tax/tip optional;
- confidence scores;
- review_status: pending, accepted, corrected, rejected;
- raw extraction reference;
- created_at.

The capture pipeline supports:
- upload receipt first, then create expense from extracted fields;
- attach receipt to existing expense;
- low-confidence review;
- merchant normalization;
- duplicate detection based on receipt hash/extracted fields.

OCR provider can be simulated/local in development and swappable later.

---

## 12. Notifications

### 12.1 Notification events

Notifications are generated for:
- expense submitted;
- expense approved;
- expense rejected;
- expense needs information;
- expense reimbursed;
- settlement requested/suggested;
- settlement recorded;
- settlement reversed;
- budget threshold reached;
- budget exceeded;
- receipt missing reminder;
- duplicate expense warning;
- policy violation;
- API token created/revoked;
- membership invitation;
- export ready.

### 12.2 Notification architecture

Models:
- `NotificationPreference`
- `NotificationTemplate`
- `NotificationDelivery`
- `NotificationOutbox`

Rules:
- domain events create notification intents;
- notification sending occurs after transaction commit through outbox processing;
- delivery attempts are logged;
- failed deliveries are retryable;
- users can configure channel preferences where appropriate;
- email is the required channel; in-app notifications are recommended.

---

## 13. Domain Events, Audit Log & Transactional Outbox

### 13.1 Domain events

Domain events represent business facts:

- `ExpenseCreated`
- `ExpenseUpdated`
- `ExpenseSubmitted`
- `ExpenseApproved`
- `ExpenseRejected`
- `ExpenseNeedsInfo`
- `ExpenseReimbursed`
- `ExpenseVoided`
- `ExpenseReversed`
- `ReceiptAttached`
- `ReceiptExtracted`
- `FXRateCaptured`
- `FXRateOverridden`
- `SplitAllocated`
- `SettlementRecorded`
- `SettlementReversed`
- `BudgetExceeded`
- `PolicyViolationDetected`
- `DuplicateExpenseDetected`
- `MerchantNormalized`
- `MembershipChanged`
- `APITokenCreated`
- `APITokenRevoked`
- `ExportRequested`
- `ExportReady`

### 13.2 Audit log

`AuditEvent` is append-only and stores:
- actor;
- organization/workspace/context;
- action;
- target type/id;
- before/after metadata;
- reason;
- request id;
- IP/user-agent when available;
- timestamp.

Audited actions include:
- expense create/update/void/reverse;
- receipt attach/remove/OCR correction;
- FX capture/manual override;
- split changes;
- settlement record/reversal;
- workflow transitions;
- reimbursement;
- membership changes;
- policy changes;
- budget changes;
- merchant normalization changes;
- API token creation/revocation;
- support access.

### 13.3 Transactional outbox

`OutboxEvent` stores:
- event type;
- aggregate type/id;
- payload;
- status: pending, processing, processed, failed;
- attempts;
- next attempt at;
- last error;
- created_at;
- processed_at.

Side effects are emitted through outbox after database commit:
- notifications;
- exports;
- OCR jobs;
- report generation;
- integrations later;
- support/admin alerts.

The audit log records what happened. The outbox handles what should happen next.

**Idempotent handlers.** Outbox delivery is at-least-once, so every handler is idempotent on redelivery — a re-run notification does not double-send, a re-run export returns the existing artifact (keyed on source + parameters), a re-run OCR job reuses the prior extraction. This is in addition to request-level `Idempotency-Key` protection: idempotency keys prevent duplicate *requests*; idempotent handlers survive duplicate *effect execution*.

---

## 14. Reporting & Analytics

### 14.1 Personal reports

- monthly spend;
- budget-vs-actual;
- category trends;
- merchant trends;
- tag/project trends;
- currency breakdown;
- receipt compliance where relevant.

### 14.2 Shared group reports

- current balances;
- simplified settlement suggestions;
- raw pairwise debts;
- settlement history;
- spending by member;
- spending by category;
- spending by trip/event/project tag;
- unresolved balances aging.

### 14.3 Business reports

- pending approvals;
- approved but not reimbursed;
- reimbursement batches;
- spend by employee;
- spend by category;
- spend by merchant;
- spend by project/cost center/client;
- policy violations;
- duplicate warnings;
- receipt compliance;
- FX exposure by currency;
- export history.

### 14.4 Reporting architecture

- Query-heavy reports use selectors/query services.
- Reports are scoped by authorization.
- Large exports are generated through outbox/background processing if needed.
- Report filters use HTMX for interactive updates and DRF for API access where appropriate.

---

## 15. Exports & Accountant Workflows

### 15.1 Export types

Required exports:
- CSV expense export;
- PDF expense report;
- receipt bundle ZIP;
- monthly personal report;
- shared group settlement report;
- business reimbursement report;
- reimbursement batch export;
- policy violation report;
- audit export;
- accountant/bookkeeper export.

### 15.2 Export model

**ExportJob**
- requested_by;
- organization/workspace/context;
- export type;
- filters;
- status: queued, processing, ready, failed, expired;
- file reference;
- created_at;
- completed_at;
- expires_at.

Exports must respect authorization and data privacy. Support users cannot export personal/business financial data unless explicitly permitted and audited.

### 15.3 Accounting integration posture

Direct accounting integrations are documented as extensions, but the data model must not block them.

Future connectors:
- QuickBooks;
- Xero;
- NetSuite;
- payroll reimbursement provider;
- card/bank import provider.

The export format should be clean enough to support accountant workflows before direct sync is built.

---

## 16. API Layer

### 16.1 API standards

- Base path: `/api/v1/`.
- DRF serializers/viewsets/views.
- Session auth for app frontend.
- Token auth for programmatic clients.
- Tokens are hashed at rest and shown only once.
- Cursor pagination for list endpoints.
- Stable JSON error envelope.
- `Idempotency-Key` for side-effect writes.
- `X-Request-ID` returned and logged.
- Throttling on auth, upload, write, and report endpoints.
- OpenAPI schema generated and checked in CI.
- Web and API call the same service layer.

### 16.2 Suggested endpoint contract

```text
/api/v1/organizations/
/api/v1/workspaces/
/api/v1/contexts/
/api/v1/contexts/{id}/memberships/

/api/v1/expenses/
/api/v1/expenses/{id}/
/api/v1/expenses/{id}/void/
/api/v1/expenses/{id}/reverse/
/api/v1/expenses/{id}/submit/
/api/v1/expenses/{id}/approve/
/api/v1/expenses/{id}/reject/
/api/v1/expenses/{id}/needs-info/
/api/v1/expenses/{id}/reimburse/

/api/v1/groups/{id}/balances/
/api/v1/groups/{id}/pairwise-debts/
/api/v1/groups/{id}/settlement-suggestions/
/api/v1/settlements/
/api/v1/settlements/{id}/reverse/

/api/v1/budgets/
/api/v1/reports/monthly-spend/
/api/v1/reports/business-summary/
/api/v1/reports/policy-violations/

/api/v1/receipts/
/api/v1/receipts/{id}/
/api/v1/receipt-captures/{id}/accept/
/api/v1/receipt-captures/{id}/correct/

/api/v1/merchants/
/api/v1/categories/
/api/v1/tags/
/api/v1/projects/
/api/v1/cost-centers/

/api/v1/policies/
/api/v1/policies/{id}/evaluate/
/api/v1/duplicates/
/api/v1/duplicates/{id}/resolve/

/api/v1/exports/
/api/v1/exports/{id}/download/
/api/v1/api-tokens/
/api/v1/api-tokens/{id}/revoke/
```

### 16.3 Error envelope

All API errors use a consistent shape:

```json
{
  "code": "policy_violation",
  "message": "Receipt is required for this expense.",
  "fields": {},
  "request_id": "..."
}
```

Use `409 Conflict` for stale transitions, duplicate idempotency conflicts, settlement conflicts, or state-machine violations.

---

## 17. Web Layer — Django + HTMX

### 17.1 Product surfaces

**Dashboard**
- recent expenses;
- quick-create action;
- budget cards;
- group balances;
- pending approvals;
- reimbursements pending;
- missing receipts;
- policy warnings;
- export status.

**Expense workflow**
- create/edit expense;
- merchant/category/tag/project/cost center fields;
- receipt upload;
- OCR extraction review;
- currency/rate display;
- duplicate warning;
- policy warning/blocking;
- HTMX inline validation.

**Split builder**
- equal/exact/shares editor;
- participant rows;
- live reconciliation status;
- deterministic penny allocation display;
- server-side validation result;
- pairwise balance preview.

**Group view**
- expense list;
- balances;
- settlement suggestions;
- recorded settlements;
- settlement reversal;
- member management.

**Business view**
- submit expense;
- approval inbox;
- policy evaluation;
- duplicate candidates;
- rejection reason;
- needs-info flow;
- reimbursement queue;
- reimbursement batches;
- audit timeline.

**Personal view**
- budgets;
- spend reports;
- merchant/category trends;
- receipt archive;
- export actions.

**Settings**
- organizations/workspaces;
- contexts;
- memberships;
- policies;
- API tokens;
- notification preferences;
- merchant aliases;
- categories/tags/projects/cost centers.

### 17.2 HTMX quality rules

- Every HTMX mutation has a full-page fallback.
- Partial responses include validation state and preserve user input.
- Server recomputes all money totals.
- Split builder never trusts client-side totals.
- Out-of-policy warnings update inline.
- Duplicate warnings update inline.
- Budget cards update via out-of-band swaps after expense changes.
- Approval queue updates without full reload.
- Upload errors render inline.
- API and HTMX flows share services.
- HTMX endpoints enforce the same authorization as full-page views.

---

## 18. Application Architecture

### 18.1 Django app boundaries

Recommended apps:

- `accounts` — auth, profile, API tokens, notification preferences.
- `organizations` — organizations, workspaces, org roles, membership administration.
- `contexts` — Context anchor, PersonalLedger, SharedGroup, BusinessUnit, membership/role rules.
- `expenses` — Expense core, categories, tags, merchants, projects, cost centers, receipts.
- `money` — Decimal helpers, currency metadata, FX provider interface, rate cache, quantization.
- `splitting` — splits, group balances, debt simplification, settlements.
- `business` — approval workflow, policies, reimbursements, duplicate detection.
- `budgets` — personal budgets and budget reporting.
- `reports` — reporting selectors, export jobs, generated files.
- `notifications` — templates, preferences, delivery log, notification outbox.
- `audit` — AuditEvent, domain event persistence, admin audit views.
- `outbox` — transactional outbox processing.
- `api` — DRF serializers, permissions, throttles, schema, versioned endpoints.
- `web` — Django template views, HTMX partials, forms.
- `support` — internal support console and diagnostics.
- `ops` — health checks, management commands, deployment/runtime tools.

### 18.2 Service-layer rule

Views, forms, serializers, admin actions, and background jobs do not directly implement financial workflows.

Core services:
- `create_expense`
- `update_expense`
- `void_expense`
- `reverse_expense`
- `capture_fx_rate`
- `attach_receipt`
- `create_group_expense_with_splits`
- `calculate_group_balances`
- `suggest_settlements`
- `record_settlement`
- `reverse_settlement`
- `submit_expense`
- `approve_expense`
- `reject_expense`
- `request_more_info`
- `mark_reimbursed`
- `evaluate_policy`
- `detect_duplicates`
- `create_reimbursement_batch`
- `generate_export`

Services own:
- permission checks;
- transaction boundaries;
- row locks;
- invariant validation;
- audit event creation;
- domain event creation;
- idempotency handling;
- domain errors.

### 18.3 Selector/query rule

Dashboards, reports, balances, policy queues, and export queries live in selector modules, not templates or views.

Selectors are reused by web and API where possible.

---

## 19. Database Model Highlights

Required models include:

- `Organization`
- `Workspace`
- `Context`
- `PersonalLedger`
- `SharedGroup`
- `BusinessUnit`
- `Membership`
- `Expense`
- `LedgerEntry`
- `ApproverDelegation`
- `Category`
- `Merchant`
- `MerchantAlias`
- `Tag`
- `Project`
- `CostCenter`
- `Receipt`
- `ReceiptCapture`
- `FXRate`
- `Split`
- `Settlement`
- `Budget`
- `BusinessExpenseState`
- `ApprovalTransition`
- `PolicySet`
- `PolicyRule`
- `PolicyEvaluation`
- `DuplicateExpenseCandidate`
- `ReimbursementBatch`
- `ExportJob`
- `NotificationPreference`
- `NotificationTemplate`
- `NotificationDelivery`
- `AuditEvent`
- `DomainEvent`
- `OutboxEvent`
- `IdempotencyRecord`
- `APIToken`

Database constraints:
- valid currency codes;
- positive amounts where appropriate;
- split amount nonnegative;
- split totals reconcile through service validation;
- one personal ledger per user;
- unique active API token identifier/hash;
- idempotency keys unique per actor/route/fingerprint;
- state-machine transitions enforced in service layer and tested;
- immutable posted records protected by service layer and admin restrictions;
- `LedgerEntry` is append-only: no update/delete path for posted entries (reversals are new negating rows); enforced structurally and by a DB-level guard;
- balances are derived from `LedgerEntry` sums, never from a mutable counter column;
- segregation of duties enforced in transition services (approver ≠ submitter, reimburser ≠ approver) and covered by tests;
- receipt checksum indexed for duplicate detection;
- context membership indexes for authorization hot paths.

---

## 20. Security, Privacy & Compliance Readiness

### 20.1 Security baseline

- `DEBUG=False` in production.
- Real `ALLOWED_HOSTS`.
- Secrets from environment/secret manager, never committed.
- HTTPS only.
- Secure session and CSRF cookies.
- HSTS enabled.
- CSRF on all web forms and session-authenticated API writes.
- Rate limiting on auth, uploads, token-auth API, write endpoints, and export endpoints.
- API tokens hashed at rest, scoped, revocable, shown only once.
- Staff/support accounts should use MFA where host/provider supports it.
- Upload validation for receipts.
- CORS locked down.
- CSP configured for HTMX/web surface.

### 20.2 Authorization

Object-level authorization tests cover:
- personal owner-only access;
- group member-only access;
- removed-member denial;
- employee self-access;
- approver direct-report access;
- finance/admin reimbursement access;
- unrelated user denial;
- support-console restrictions;
- API token scope restrictions.

**Organization isolation as an invariant.** Tenancy is heterogeneous — business data is organization/workspace-scoped while personal and group data are user/group-scoped. For the business side, org isolation is enforced at the **queryset layer, deny-by-default**, via scoped managers, and proven by a generated cross-org isolation test across every org-scoped surface (a finance admin of org A must never see org B). Contextual per-view checks are defense-in-depth, not the sole guard.

### 20.3 Privacy

Expenses and receipts are sensitive.

Requirements:
- PII redaction in logs;
- receipt access logging;
- personal ledger protection;
- organization offboarding procedure;
- user data export procedure;
- user deletion/deactivation procedure;
- receipt retention policy;
- audit retention policy;
- object-storage lifecycle policy;
- support access logging;
- support impersonation requires reason, time limit, and audit record if implemented.

---

## 21. Support & Admin Console

Internal support tooling must be safe and audited.

Support console includes:
- user lookup;
- organization/workspace lookup;
- context lookup;
- expense audit timeline;
- receipt access inspection;
- FX rate inspection;
- idempotency-key replay inspection;
- failed notification log;
- API token status;
- policy violation review;
- duplicate detection review;
- reimbursement batch inspection;
- export job inspection;
- outbox event inspection;
- safe reversal/void workflows where allowed.

Support users cannot silently mutate customer financial data. Any correction creates an audited adjustment/reversal event.

---

## 22. Observability & Operational Readiness

### 22.1 Logging

Structured logs include:
- request id;
- actor id;
- organization/workspace/context id where applicable;
- service/action name;
- route;
- status;
- latency;
- error code;
- idempotency key hash where relevant;
- outbox event id where relevant.

Do not log raw receipt contents, sensitive descriptions, full tokens, or PII-heavy payloads.

### 22.2 Metrics

Track:
- expense create/update/submit/approve/reimburse counts;
- policy violation counts;
- duplicate candidate counts;
- receipt upload failures;
- OCR extraction success/failure;
- FX provider failures/stale-rate events;
- group balance calculation latency;
- settlement suggestion latency;
- export job success/failure;
- notification delivery success/failure;
- API error rates;
- idempotency replay counts;
- reimbursement batch volume;
- budget exceeded events.

### 22.3 Health checks

- `/healthz` liveness.
- Readiness checks database connectivity.
- Optional readiness includes object storage and FX provider status as degraded, not hard down.

### 22.4 Runbooks

Required runbooks:
- FX provider outage;
- object storage outage;
- failed notification delivery;
- failed export job;
- stuck outbox event;
- duplicate submission/idempotency issue;
- bad FX rate correction;
- receipt access issue;
- restore from backup;
- support correction with audit evidence.

---

## 23. Production Scaffolding

- **Database:** PostgreSQL for dev and production. No SQLite.
- **File storage:** local volume in development; object storage in production for receipts, exports, generated PDFs, OCR artifacts.
- **Background work:** scheduled FX refresh, notification sending, outbox processing, OCR processing, large export generation.
- **Queue:** Celery/RQ/Dramatiq or equivalent; exact worker tool can be selected during implementation, but background processing is in scope.
- **Containerization:** Dockerfile with slim base, non-root user, collected static, Gunicorn; docker-compose for web, worker, scheduler, Postgres, Redis if used.
- **Settings:** env-driven config; `.env.example` committed; real `.env` ignored.
- **Static:** WhiteNoise or host-native.
- **CI:** lint, format, type check where practical, tests against PostgreSQL, migration checks, OpenAPI schema generation, dependency/security checks, Docker build.
- **Release:** migrations reviewed, static collected, health checks run, rollback documented.
- **Backups:** Postgres and object storage backup/restore documented and tested.
- **Host:** container/PaaS host with managed Postgres, object storage, TLS, domain, worker support.

---

## 24. Tech Stack

- Python 3.x, Django latest stable.
- Django templates + HTMX; no SPA framework required.
- Django REST Framework for API.
- PostgreSQL.
- Python `decimal.Decimal` for money.
- Pluggable FX provider and cached rates.
- Object storage via `django-storages` or equivalent.
- Celery/RQ/Dramatiq or equivalent background worker for outbox/OCR/exports/notifications.
- Redis or equivalent broker/cache where selected.
- OpenAPI tooling such as `drf-spectacular`.
- `django-environ` for config.
- Rate limiting / DRF throttling.
- CSP/CORS hardening.
- Sentry or equivalent error tracking.
- pytest, pytest-django, factory_boy/model_bakery.
- Hypothesis for property-based money/split tests.
- Ruff/Black/isort; mypy or pyright with django-stubs where practical.
- Gunicorn + WhiteNoise.
- Docker + docker-compose.

---

## 25. Testing & Quality Strategy

### 25.1 Money tests

- Decimal quantization.
- Rounding rules.
- FX capture.
- Manual FX override audit.
- Converted amount immutability.
- Largest-remainder allocation.
- Exact split validation.
- Shares split validation.
- Mixed-currency group netting.
- Settlement reversal.
- Ledger folds: balances equal the sum of `LedgerEntry` rows; no mutable-counter drift.
- Append-only ledger: posted entries cannot be updated or deleted; reversal appends a negating entry.
- Realized FX gain/loss posts to the FX-difference account and balances clear exactly to zero.
- Convert-then-split ordering produces reconciling totals; split-then-convert is rejected/absent.

### 25.2 Property-based tests

Use property-based tests for:
- split reconciliation across participant counts and awkward totals;
- shares with arbitrary weights;
- settlement simplification preserving net zero;
- debt simplification producing deterministic valid settlements;
- no lost pennies across repeated calculations.

### 25.3 Service tests

Every service must test:
- success path;
- permission denial;
- invariant failure;
- audit event emission;
- domain event/outbox emission;
- transaction rollback behavior;
- idempotency behavior where applicable.

### 25.4 Authorization tests

Matrix tests for:
- personal owner;
- unrelated user;
- active group member;
- removed group member;
- group admin;
- employee;
- approver;
- finance/admin;
- support user;
- API token scopes;
- cross-organization isolation (finance admin of org A cannot see org B);
- segregation of duties (approver ≠ submitter, reimburser ≠ approver) and delegation.

### 25.5 API tests

- stable error envelope;
- token auth;
- session auth;
- cursor pagination;
- filters;
- idempotency;
- OpenAPI generation;
- 409 conflict states;
- authorization parity with web;
- file upload constraints.

### 25.6 HTMX tests

- partial rendering;
- validation errors;
- full-page fallback;
- split-builder reconciliation;
- policy warnings;
- duplicate warnings;
- budget card out-of-band updates;
- approval queue updates;
- upload failure handling.

### 25.7 Storage tests

- receipt content type;
- file size;
- checksum;
- path traversal rejection;
- access scoping;
- retention behavior;
- export file access.

### 25.8 Performance tests

At minimum:
- group balance calculation on 1,000 expenses;
- debt simplification on 100 members;
- expense list with filters;
- dashboard query count;
- report selectors;
- API cursor list pagination;
- export queue behavior.

---

## 26. Performance Targets

Targets for seeded production-like data:

| Surface | Target |
|---|---|
| Dashboard p95 server response | < 300ms |
| Expense list p95 with filters | < 300ms |
| Expense create/update HTMX response | < 250ms excluding upload latency |
| Split-builder save p95 | < 250ms |
| Group balance calculation p95 | < 500ms for 1,000 expenses |
| Debt simplification p95 | < 300ms for 100 members |
| Approval action p95 | < 250ms |
| Policy evaluation p95 | < 200ms |
| Duplicate detection p95 | < 300ms for indexed candidate set |
| API list endpoints | Cursor-paginated |
| Receipt upload accepted response | < 1s excluding object storage latency |
| Export request response | < 250ms to queue; file generation async for large exports |

Performance claims must be backed by query-count tests, selector tests, or documented profiling notes.

---

## 27. Architecture Decision Records

Required ADRs:

```text
ADR-0001: Unified Expense core with context overlays.
ADR-0002: Decimal money only; no floats.
ADR-0003: FX rates are captured at entry and historical conversions are immutable.
ADR-0004: Splits use largest-remainder allocation.
ADR-0005: Context-specific behavior lives in strategies/services, not duplicated models.
ADR-0006: Service layer owns money-affecting workflows.
ADR-0007: DRF API and HTMX web share the same use cases.
ADR-0008: Audit log records facts; transactional outbox drives side effects.
ADR-0009: Approved/reimbursed expenses use reversal flows, not mutation.
ADR-0010: API tokens are hashed, scoped, and revocable.
ADR-0011: Business policies are versioned and evaluated into immutable snapshots.
ADR-0012: Receipt OCR is modeled as a capture/review pipeline, not trusted raw automation.
ADR-0013: Support access is permission-gated and audited.
ADR-0014: Large exports run through export jobs, not blocking request/response cycles.
ADR-0015: An append-only LedgerEntry table is the money source of truth; balances are folds over it and reversals are compensating entries.
ADR-0016: Realized FX gain/loss posts to a dedicated FX-difference account so balances clear exactly to zero.
ADR-0017: Segregation of duties (approver ≠ submitter, reimburser ≠ approver) is a hard invariant; approver delegation covers out-of-office.
ADR-0018: Money is converted once to context base currency at one captured rate, then split (convert-then-split), never split-then-convert.
ADR-0019: FX rates are stored in a canonical direction, cross-rates triangulated at full internal precision, and conversion uses the transaction-date rate.
```

---

## 28. Data Lifecycle

### 28.1 Expense lifecycle

- Draft expenses may be deleted if no posted/audited workflow depends on them.
- Submitted/approved/reimbursed business expenses are voided/reversed, not hard-deleted.
- Group expenses affecting balances require reversal/correction flows.
- Settlements are reversed by compensating entry.
- Receipts follow parent expense retention rules.

### 28.2 User and organization lifecycle

- User deactivation preserves audit identity.
- Organization suspension blocks writes but may allow read/export depending on policy.
- Organization closure triggers export/offboarding procedure.
- API tokens revoked on user deactivation where appropriate.

### 28.3 Data export and deletion

- User export includes personal ledger data and receipts.
- Organization export includes business contexts, expenses, receipts, policy evaluations, audit logs, exports, and reimbursement batches.
- Deletion follows legal/audit constraints; financial/audit records may be retained as required and anonymized where appropriate.

---

## 29. Definition of Done

1. A single user can simultaneously use a private personal ledger, shared groups, and business expense workflows over one unified `Expense` core.
2. Money/currency logic is implemented once and reused by web, API, and background jobs.
3. All money uses `Decimal`; tests prove no float money path exists in core calculations.
4. Splits reconcile exactly to the cent for equal, exact, and shares methods using largest-remainder allocation, applied to the converted base total (convert-then-split).
5. Multi-currency expenses capture and store FX rate at entry using the transaction-date rate, canonical direction, and triangulation; historical converted values do not change when current rates change.
6. All money movement posts to an append-only `LedgerEntry`; group balances, debts, simplified settlements, settlement history, and reversals are folds over the ledger across mixed-currency expenses, and realized FX differences post to the FX-difference account so balances clear to zero.
7. Business expenses move through draft, submitted, approved/rejected/needs-info, reimbursed, void/reversal flows with server-enforced transitions and segregation of duties (approver ≠ submitter, reimburser ≠ approver), with approver delegation for out-of-office.
8. Business policy engine evaluates receipt threshold, memo/category/project/cost-center requirements, limits, duplicate detection, and warning/block rules.
9. Duplicate detection warns or blocks according to policy and records candidate resolution.
10. Merchant normalization improves reporting and duplicate detection.
11. Personal budgets and reports work by month/category/merchant/tag/project.
12. Notifications are generated and delivered for approvals, reimbursements, settlements, budgets, missing receipts, policy events, and exports.
13. Domain events, audit log, and transactional outbox exist and are used by core workflows; outbox handlers are idempotent on redelivery.
14. Receipt uploads are validated, access-scoped, stored safely, and optionally OCR-extracted through a reviewable capture pipeline.
15. CSV/PDF/receipt-bundle/audit exports work and respect authorization.
16. DRF API covers contexts, expenses, business workflow, groups, balances, settlements, reports, receipts, policies, exports, and API tokens under `/api/v1/`.
17. API writes that can be retried support idempotency keys and return stable results on replay.
18. Django + HTMX web app covers dashboard, expense entry, split builder, group balances, settlements, business approvals, budgets, reports, settings, exports, receipts, and token management.
19. Context-varying authorization holds on web, HTMX, API, exports, receipt access, reports, and support tooling.
20. Support console exists with audited, permission-gated inspection and correction tools.
21. Production posture is verifiable: PostgreSQL, object storage, HTTPS, secure cookies, CSRF, rate limits, hashed tokens, secrets in env, Sentry/errors, structured logs, health/readiness.
22. CI runs lint/format, tests against PostgreSQL, migration checks, OpenAPI generation, security/dependency checks, and Docker build.
23. Backups/restore are documented and tested for database and object storage.
24. Performance targets are measured against realistic seeded data.
25. `docker-compose up` runs the web app, database, worker, scheduler, and seed data locally with no committed secrets.
26. The ledger is append-only: posted entries are never updated or deleted, reversals are compensating entries, and immutability is enforced structurally (no update path) plus a DB-level guard.
27. Realized FX differences at settlement/reimbursement post to the FX-difference account so balances clear exactly to zero.
28. Segregation of duties and approver delegation are enforced and tested.
29. Organization/workspace isolation is enforced at the queryset layer (deny-by-default) and proven by a generated cross-org isolation test.
30. Budget and report period boundaries are computed in the configured timezone.

---

## 30. Suggested Build Order

This is an implementation sequence for the full product, not a reduced product definition.

1. Django + PostgreSQL + docker-compose; env-driven settings; CI skeleton; DRF and HTMX installed.
2. Create app boundaries, base settings, auth, API token model, audit model, domain event model, outbox model.
3. Build Organization, Workspace, Context, and Membership models with role/permission helpers.
4. Build the unified `Expense` core with `Decimal` money fields, categories, merchants, tags, projects, cost centers, the append-only `LedgerEntry` (money source of truth) and FX-difference account, and service-layer package layout.
5. Implement personal ledger end to end first as the simplest context overlay: expense CRUD, owner-only authorization, HTMX forms, API parity, audit events.
6. Add receipt upload, validation, scoped storage, checksum, and attachment workflow.
7. Add FX provider interface, rate cache, scheduled refresh, captured-rate persistence (transaction-date rate, canonical direction, triangulation), manual override with reason, and immutability tests.
8. Add merchant normalization and duplicate detection foundation.
9. Build budgets (timezone-correct period boundaries) and personal reports.
10. Build shared group context: memberships, group expense creation, split builder, convert-then-split methods, largest-remainder allocation, ledger posting, and split tests.
11. Add group balances as folds over the ledger, raw pairwise debts, debt simplification, settlement recording with FX-difference posting, and settlement reversal via compensating entries.
12. Build business organization/workspace surface: employees, approvers, finance roles, business units, policy sets, and policy evaluation.
13. Implement business workflow: draft, submit, approve, reject, needs-info, reimburse, reimbursement batches, void/reversal, with segregation of duties and approver delegation enforced in transition services.
14. Add policy engine details: receipt/memo/category/project/cost-center requirements, limits, duplicate policy, warnings vs. blocks.
15. Add notifications and transactional outbox processing for workflow, settlement, budget, receipt, policy, and export events.
16. Add OCR capture/review pipeline and receipt extraction workflow.
17. Add exports: CSV, PDF report, receipt bundle, reimbursement batch, audit export, accountant export.
18. Build reporting dashboards and selectors for personal, group, and business analytics.
19. Build full DRF API endpoint contract, OpenAPI schema, idempotency, throttling, cursor pagination, and API contract tests.
20. Harden HTMX workflows: full-page fallbacks, inline validation, split reconciliation, policy warnings, duplicate warnings, out-of-band dashboard updates.
21. Build support console with permission-gated, audited lookup/inspection/correction workflows.
22. Complete security/privacy pass: object-level permissions, token hashing/revocation, CSRF, rate limits, CSP/CORS, PII redaction, staff/support access logs.
23. Complete testing pass: money/property tests, service tests, permission matrix, API tests, HTMX tests, storage tests, migration tests, performance tests.
24. Complete observability: structured logs, metrics, Sentry, health/readiness, runbooks.
25. Deployment readiness: production Docker image, managed Postgres/object storage target, worker/scheduler, backups/restore, release process, full Definition of Done walkthrough.

---

**End of revised scope.**
