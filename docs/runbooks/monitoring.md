# Runbook — Monitoring & Alerting

## Signals the app already emits

| Signal | Source | Use |
|--------|--------|-----|
| Liveness | `GET /healthz/` | Process is up. |
| Readiness | `GET /readyz/` (503 when DB unreachable) | Gate load-balancer traffic; page on sustained 503. |
| Structured logs (JSON) | stdout, `LOGGING` in settings.py | Ship to a log aggregator; correlate by `X-Request-ID`. |
| Errors | Sentry when `SENTRY_DSN` set (`send_default_pii=False`) | Exception alerting. |
| Outbox dead-letter | log line `outbox.dead_letter` (ERROR) in `process_outbox` | Alert: a job exhausted retries. |
| Outbox retry | log line `outbox.retry` (WARNING) | Trend: rising retries → downstream trouble. |

## Alerts to configure (external — not shippable in-repo)

Point your monitor (Grafana/CloudWatch/Datadog/UptimeRobot) at:

1. **Uptime**: `/readyz/` from ≥2 regions; page on 2 consecutive failures.
2. **Error rate**: Sentry issue spike or 5xx rate > 1% over 5 min → page.
3. **Outbox dead-letter**: any `outbox.dead_letter` log OR
   `OutboxEvent.objects.filter(status="failed")` count rising → page on-call.
4. **Queue backlog**: pending outbox age (oldest `next_attempt_at`) > 15 min → warn.
5. **Latency SLO burn**: see docs/slo.md.
6. **DB**: connection saturation, replication lag, disk > 80%.

## In-repo alert source: `ops_alert`

The app ships a runnable health evaluator so the paging signal doesn't depend on a
bespoke external script. It checks DB reachability, dead-letter count, and outbox
backlog age, prints one JSON line, and **exits non-zero when unhealthy**:

```bash
python manage.py ops_alert --max-dead-letters 0 --max-backlog-minutes 15
# healthy → exit 0, {"healthy": true, ...}
# unhealthy → exit 1, {"healthy": false, "problems": [...]}
```

Wire it to your monitor/cron and page on non-zero exit:

```cron
*/2 * * * * cd /app && python manage.py ops_alert || /usr/local/bin/page-oncall
```

or as a Kubernetes CronJob whose failure triggers an Alertmanager rule. This makes
the alert *evaluation* a tested, versioned artifact (tests/test_prod_hardening.py
::test_ops_alert_healthy_and_unhealthy); the *delivery* (who gets paged) remains
your ops platform's job.

## Backlog query (ad hoc)

```python
from apps.core.models import OutboxEvent
pending = OutboxEvent.objects.filter(status=OutboxEvent.Status.PENDING).count()
dead    = OutboxEvent.objects.filter(status=OutboxEvent.Status.FAILED).count()
```

Escalation and who-gets-paged: docs/runbooks/incident-response.md.
