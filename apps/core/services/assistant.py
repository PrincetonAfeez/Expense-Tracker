"""Assistant / AI helper services."""

from __future__ import annotations

import re
from decimal import Decimal

from django.db.models import Sum

from apps.core.models import Context, Expense
from apps.core.selectors import POSTED_STATUSES
from apps.core.services.money import quantize_db_amount


class AIProvider:
    """Interface for the reporting assistant. The local heuristic provider maps
    a natural-language question to a scoped query; swap for an LLM by pointing
    the ``AI_PROVIDER`` setting at a real implementation."""

    name = "base"

    def answer(self, contexts, question: str) -> dict:  # pragma: no cover - abstract
        raise NotImplementedError


class HeuristicAIProvider(AIProvider):
    name = "local-heuristic"

    def answer(self, contexts, question: str) -> dict:
        q = (question or "").lower()
        qs = Expense.objects.filter(context__in=contexts, status__in=POSTED_STATUSES)

        filters = []
        m = re.search(r"(?:over|above|more than)\s*\$?\s*(\d+(?:\.\d+)?)", q)
        if m:
            qs = qs.filter(converted_amount__gt=Decimal(m.group(1)))
            filters.append(f"amount > {m.group(1)}")
        if "without receipt" in q or "missing receipt" in q or "no receipt" in q:
            qs = qs.filter(receipt__isnull=True)
            filters.append("no receipt")
        if "this month" in q:
            from apps.core.services.budgets import current_month

            first = current_month("UTC")
            qs = qs.filter(date__gte=first)
            filters.append("this month")

        if "by category" in q or "per category" in q:
            rows = list(qs.values("category__name").annotate(total=Sum("converted_amount")).order_by("-total"))
            for r in rows:
                r["total"] = quantize_db_amount(r["total"])
            return {"intent": "group_by_category", "filters": filters, "results": rows}
        if "by merchant" in q or "top vendor" in q or "by vendor" in q:
            rows = list(
                qs.values("merchant__normalized_name").annotate(total=Sum("converted_amount")).order_by("-total")[:20]
            )
            for r in rows:
                r["total"] = quantize_db_amount(r["total"])
            return {"intent": "group_by_merchant", "filters": filters, "results": rows}

        total = quantize_db_amount(qs.aggregate(total=Sum("converted_amount"))["total"])
        return {
            "intent": "list",
            "filters": filters,
            "count": qs.count(),
            "total": str(total),
            "results": list(qs.values("id", "description", "converted_amount", "date")[:50]),
        }


def get_provider() -> AIProvider:
    from django.conf import settings
    from django.utils.module_loading import import_string

    dotted = getattr(settings, "AI_PROVIDER", "apps.core.services.assistant.HeuristicAIProvider")
    return import_string(dotted)()


def ask(user, question: str) -> dict:
    from django.conf import settings

    contexts = Context.objects.visible_to(user)
    provider = get_provider()
    used_fallback = False
    try:
        result = provider.answer(contexts, question)
    except Exception:
        if isinstance(provider, HeuristicAIProvider):
            raise
        result = HeuristicAIProvider().answer(contexts, question)
        provider = HeuristicAIProvider()
        used_fallback = True
    result = _cap_ai_response(result, getattr(settings, "AI_MAX_OUTPUT_TOKENS", 1024))
    ai_generated = provider.name != HeuristicAIProvider.name
    return {
        **result,
        "provider": provider.name,
        "ai_generated": ai_generated,
        "disclosure": (
            "AI-generated summary; verify amounts against source records before acting."
            if ai_generated
            else "Deterministic database aggregates from your visible contexts; not financial advice."
        ),
        "fallback": used_fallback,
    }


def _cap_ai_response(result: dict, max_tokens: int) -> dict:
    """Bound response size for real LLM providers; heuristic rows map to token budget."""
    if max_tokens <= 0:
        return result
    rows = result.get("results")
    if isinstance(rows, list):
        max_rows = max(1, min(len(rows), max_tokens // 20))
        if len(rows) > max_rows:
            result = {**result, "results": rows[:max_rows], "truncated": True}
    text = str(result)
    if len(text.split()) > max_tokens:
        result = {**result, "truncated": True, "note": f"Response capped at ~{max_tokens} tokens."}
    return result
