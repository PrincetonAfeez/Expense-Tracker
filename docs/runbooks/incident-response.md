# Runbook — Incident Response

## Roles

- **On-call engineer** — first responder; acknowledges the page, triages, drives
  resolution. Primary/secondary rotation (weekly) tracked in the on-call schedule
  (PagerDuty/Opsgenie or a shared calendar).
- **Incident commander (IC)** — for Sev-1/Sev-2, coordinates, owns comms, decides
  rollback/DR. May be the on-call engineer for smaller incidents.
- **Comms** — updates the status page and stakeholders.

## Severities

| Sev | Definition | Response |
|-----|------------|----------|
| Sev-1 | Data exposure/loss, cross-tenant access, auth bypass, full outage | Page immediately; IC assigned; all-hands. |
| Sev-2 | Core workflow broken (can't create/approve/settle), partial outage | Page on-call; IC if > 30 min. |
| Sev-3 | Degraded (elevated errors/latency, backlog) | On-call handles in business hours. |

## Flow

1. **Detect** — alert (monitoring.md), user report, or Sentry.
2. **Acknowledge** — on-call ack within 5 min (Sev-1/2).
3. **Assess** — assign severity; open an incident channel; start a timeline.
4. **Communicate** — Sev-1/2: post to the status page and notify stakeholders;
   update every 30 min.
5. **Mitigate** — prefer fast mitigation over root cause:
   - Bad deploy → roll back image tag; reverse migration if needed.
   - DB loss/corruption → docs/runbooks/disaster-recovery.md.
   - Abuse/brute-force → tighten `LOGIN_RATELIMIT_*`, block source.
   - Dead-letter storm → inspect `OutboxEvent` `last_error`, fix handler, requeue.
6. **Resolve** — confirm `/readyz/` healthy, error rate normal, backlog draining.
7. **Review** — blameless post-incident review within 3 business days: timeline,
   root cause, action items with owners.

## Contacts

Maintain the current on-call rotation, escalation ladder (on-call → IC → eng
lead), and status-page location in your ops tool. This repo documents the
*process*; the live roster lives in the paging system.
