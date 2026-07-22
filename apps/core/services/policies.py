"""Expense policy evaluation services."""

from __future__ import annotations

from apps.core.models import BusinessUnit, Expense, PolicyEvaluation, PolicySet


class PolicyBlocked(ValueError):
    """Raised when policy evaluation produces a hard block for a submission."""

    def __init__(self, message: str, evaluations=None):
        super().__init__(message)
        self.evaluations = evaluations or []


def evaluate_policy(expense: Expense, policy_set: PolicySet) -> list[PolicyEvaluation]:
    evaluations: list[PolicyEvaluation] = []

    def add(severity: str, code: str, message: str):
        evaluations.append(
            PolicyEvaluation.objects.create(
                expense=expense,
                policy_set=policy_set,
                severity=severity,
                code=code,
                message=message,
                snapshot={
                    "receipt_threshold": str(policy_set.receipt_threshold),
                    "require_memo_over": str(policy_set.require_memo_over),
                    "category_limit": str(policy_set.category_limit),
                    "hard_block_missing_receipt": policy_set.hard_block_missing_receipt,
                },
            )
        )

    if expense.converted_amount >= policy_set.receipt_threshold and not expense.receipt_id:
        add(
            (
                PolicyEvaluation.Severity.BLOCK
                if policy_set.hard_block_missing_receipt
                else PolicyEvaluation.Severity.WARNING
            ),
            "receipt_required",
            "Receipt is required for this amount.",
        )
    if expense.converted_amount >= policy_set.require_memo_over and not expense.memo.strip():
        add(PolicyEvaluation.Severity.WARNING, "memo_required", "Memo is required for this amount.")
    if expense.converted_amount >= policy_set.category_limit:
        add(PolicyEvaluation.Severity.WARNING, "category_limit", "Expense exceeds the configured category limit.")
    if not evaluations:
        add(PolicyEvaluation.Severity.PASS, "policy_passed", "No policy issues detected.")
    return evaluations


def evaluate_submission_policy(expense: Expense) -> list[PolicyEvaluation]:
    """Evaluate policy for a business expense at submission time and hard-block
    if any rule returns BLOCK. No-op for non-business contexts or when no
    policy set is configured."""
    business_unit = BusinessUnit.objects.filter(context=expense.context).select_related("policy_set").first()
    if business_unit is None or business_unit.policy_set is None:
        return []
    evaluations = evaluate_policy(expense, business_unit.policy_set)
    blocks = [e for e in evaluations if e.severity == PolicyEvaluation.Severity.BLOCK]
    if blocks:
        raise PolicyBlocked(blocks[0].message, evaluations=blocks)
    return evaluations
