# Service Level Objectives (SLOs)

Targets for the core customer workflow. Measured over a rolling 28-day window.

| Service | SLI | SLO | Error budget |
|---------|-----|-----|--------------|
| API (read) `GET /api/v1/*` | Availability (non-5xx) | 99.9% | 43 min/month |
| API (read) latency | p95 server time | < 300 ms | — |
| API (write) `POST expenses/settlements` | Availability | 99.5% | 3.6 h/month |
| API (write) latency | p95 server time | < 600 ms | — |
| Web app (dashboard, expense entry) | Availability | 99.5% | 3.6 h/month |
| Outbox delivery | Freshness (event → delivered) | 95% < 60 s, 99% < 5 min | — |
| Auth (`/login/`) | Availability | 99.9% | 43 min/month |

## Measurement

- Latency/availability: request logs (JSON, `X-Request-ID`) or an APM; compute
  SLIs per endpoint class.
- Outbox freshness: `processed_at - created_at` on `OutboxEvent`.

## Error-budget policy

- Budget > 25% remaining: ship normally behind plan-gated flags.
- Budget exhausted: freeze non-critical releases; prioritize reliability work
  until the window recovers.

## Capacity

Baseline capacity evidence and the load profile are in
[docs/load-testing.md](load-testing.md). Re-run before onboarding a cohort that
would materially raise steady-state RPS.
