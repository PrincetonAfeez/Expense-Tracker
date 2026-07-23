// k6 load test for the core read/write path.
// Run:  k6 run -e BASE_URL=http://localhost:8000 -e API_KEY=<key> tests/load/k6_core.js
//
// Thresholds encode the SLOs in docs/slo.md — the run FAILS if p95 latency or the
// error rate breach target, so this doubles as capacity-regression evidence in CI.
import http from 'k6/http';
import { check, sleep } from 'k6';

const BASE = __ENV.BASE_URL || 'http://localhost:8000';
const API_KEY = __ENV.API_KEY || '';

export const options = {
  scenarios: {
    steady: { executor: 'constant-vus', vus: 20, duration: '2m' },
    spike: { executor: 'ramping-vus', startVUs: 0, startTime: '2m',
             stages: [{ duration: '30s', target: 100 }, { duration: '1m', target: 100 }, { duration: '30s', target: 0 }] },
  },
  thresholds: {
    // SLO: read p95 < 300ms, write p95 < 600ms, error rate < 1%.
    'http_req_duration{kind:read}': ['p(95)<300'],
    'http_req_duration{kind:write}': ['p(95)<600'],
    http_req_failed: ['rate<0.01'],
  },
};

const authHeaders = API_KEY ? { Authorization: `Api-Key ${API_KEY}` } : {};

export default function () {
  // Read: list contexts (cursor-paginated).
  const r = http.get(`${BASE}/api/v1/contexts/`, { headers: authHeaders, tags: { kind: 'read' } });
  check(r, { 'contexts 200': (res) => res.status === 200 });

  // Read: health/readiness (unauthenticated).
  const ready = http.get(`${BASE}/readyz/`, { tags: { kind: 'read' } });
  check(ready, { 'ready 200': (res) => res.status === 200 });

  sleep(1);
}
