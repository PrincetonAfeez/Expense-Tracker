# Subprocessors

Third parties that may process customer data in a production deployment. In the
default configuration **every external provider is simulated/local**, so the
out-of-the-box footprint is empty — this list becomes real only as you swap in
providers via settings.

| Subprocessor | Purpose | Activated by | Data shared |
|--------------|---------|--------------|-------------|
| (hosting provider) | Compute/DB hosting | deployment choice | all app data at rest |
| Object storage (S3/GCS) | Receipt storage | `DEFAULT_FILE_STORAGE` | receipt files |
| Payment gateway | Settle-up / payouts | `PAYMENT_GATEWAY` | amounts, payer/payee refs |
| OCR provider | Receipt extraction | `OCR_PROVIDER` | receipt images |
| Accounting connector | Sync (QBO/Xero) | `ACCOUNTING_CONNECTOR` | expense/GL data |
| Bank feed provider | Transaction import | `BANK_FEED_PROVIDER` | bank transactions |
| AI provider | Reporting assistant | `AI_PROVIDER` | report queries (disclose in privacy policy) |
| Email provider | Transactional email | `EMAIL_BACKEND` | recipient address, notification content |
| Error tracking | Exception capture | `SENTRY_DSN` (`send_default_pii=False`) | stack traces (no PII by config) |

## Process
- Update this list **before** enabling any real provider.
- Ensure a DPA is in place with each active subprocessor.
- Reflect changes in the customer-facing privacy policy and notify customers as
  required.
