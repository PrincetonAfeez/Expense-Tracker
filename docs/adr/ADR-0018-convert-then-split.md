# ADR-0018: Convert-then-split

Accepted.

An expense is converted once to the context base currency at one captured rate,
then splits are allocated over that single converted total using largest-
remainder allocation (`apps/core/services/splits.py`). Splitting the original-
currency amount and converting each share is prohibited: it would capture
multiple rates and round multiple times, producing totals that fail to
reconcile. Split allocations always sum exactly to the converted total.
