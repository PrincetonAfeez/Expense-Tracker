# Load & Capacity Testing

The core read/write path has a repeatable load test at
[tests/load/k6_core.js](../tests/load/k6_core.js) using [k6](https://k6.io/).

## Running

```bash
# Issue an API key first (once): POST /api/v1/api-tokens/
k6 run -e BASE_URL=http://localhost:8000 -e API_KEY=<key> tests/load/k6_core.js
```

The script encodes the SLO targets (docs/slo.md) as k6 `thresholds`, so a run
**exits non-zero** if p95 latency or the error rate regress — suitable for a
nightly/pre-release CI job (not run in unit CI to keep it fast and hermetic).

## Profile

- **Steady state:** 20 VUs for 2 min (baseline RPS).
- **Spike:** ramp to 100 VUs for ~2 min (cohort-onboarding surge).

## When to run

- Before onboarding a customer cohort that materially raises steady-state RPS.
- After changes to hot query paths, pagination, or the outbox worker.
- Quarterly, to catch drift.

## Interpreting results

- `http_req_duration{kind:read}` p95 must stay < 300 ms; `{kind:write}` < 600 ms.
- `http_req_failed` rate < 1%.
- If thresholds breach, profile with `DB_SLOW_QUERY_LOG=True` and check for N+1s
  (the suite has query-count tests) and connection-pool saturation (`CONN_MAX_AGE`,
  pgbouncer).
