# Security Policy

## Reporting a vulnerability

Please report security issues privately — do **not** open a public issue.

- Email: **security@expense.example** (replace with your real intake before launch)
- Include: affected endpoint/component, reproduction steps, impact, and any PoC.
- We acknowledge within **2 business days** and aim to trage/triage severity within **5 business days**.
- Please allow coordinated disclosure: we will agree a disclosure timeline (default 90 days) and credit reporters who wish to be named.

Do not run automated scanning against a shared/production instance without prior
authorization. A local `docker compose up` instance is the right place to test.

## Supported versions

The `main` branch is supported. Security fixes are released as new tagged images;
roll forward to the latest tag.

## Automated controls in CI

- **Dependency CVE scanning** — `pip-audit -r requirements.lock --strict` runs in
  the `security-scan` CI job on every push/PR (see `.github/workflows/ci.yml`).
- **Deploy-config check** — `manage.py check --deploy`.
- **Lint/format** — ruff + black.
- Runtime image ships only runtime dependencies (`requirements.txt`); dev/test
  tooling (`requirements-dev.txt`) is excluded from the production surface.

## Scope & posture

See [docs/security/threat-model.md](docs/security/threat-model.md) and
[docs/security/security-review.md](docs/security/security-review.md). An external
penetration test is recommended before serving regulated/enterprise customers.
