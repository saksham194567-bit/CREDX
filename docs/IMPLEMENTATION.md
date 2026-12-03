# Implementation notes

## Included

- One-owner password sign-in with an HTTP-only signed session cookie.
- Customer records, mobile number checks, search, edit, archive API, and individual Khata history.
- Decimal-backed give/receive records, idempotency keys, overpayment confirmation, linked reversal entries, and audit records.
- Dashboard, pending-balance age groups, in-app transaction notes, weekly and monthly calculations, CSV and PDF ledgers.
- Editable SMS templates with registered number confirmation, preview, copy, character and segment estimates, SMS composer handoff, and reminder status logs.

## Current limits

- Configure `OWNER_PASSWORD` and a random `SESSION_SECRET` in `backend/.env` before use. The app intentionally refuses owner sign-in when either is missing.
- Authentication is a single local password, without password reset or second factor. Add deployment-grade rate limiting, HTTPS, key rotation, and account recovery before hosting publicly.
- The interface supports one owner's SIM through a `sms:` link. Desktop browsers may not have a compatible SMS app. Opening the composer does not establish delivery.
- Weekly custom dates are available through the API. The screen currently offers this week and last week. Previous-week comparison, configurable notification preferences, PDF report layouts beyond the ledger, and monthly report screens remain to be added.
- Automated owner notification records currently represent new transactions; pending balances are calculated live in the reminder view. No scheduled notifications or push delivery are configured.
- Customer archive is supported by the API; the screen currently focuses on customer Khatas and does not expose an archive control.
- SQLite is the default. Back up `backend/data/santosh.db` while the application is stopped; automated backup/restore tooling and production deployment are not configured.
- No paid messaging API, automatic SMS sender, or AI service is used.

## Local development

Set up `backend/.env` from `.env.example`, then run the backend and frontend using the commands in the root README. Keep database files and environment secrets out of Git. For public deployment, set `COOKIE_SECURE=true`, serve over HTTPS, and configure an appropriate trusted origin and PostgreSQL database.
