# CredX 2.0 QA report

Updated: 2026-12-16

## Checks run

- Backend: `python -m pytest tests -q` — **15 passed**.
- Frontend: `npm run build` — TypeScript check and Vite production build passed.
- Database: `python -m alembic upgrade head` — revisions 0001 through 0007 applied to in-memory SQLite.

## Covered behaviors

- Existing Khata finance totals, reversal, archive, and outstanding-balance behavior.
- Server-side catalog price calculation; client price values are ignored.
- Duplicate bill submissions and modified-bill resubmissions are idempotent.
- Customers can cancel bills while awaiting approval; approved/decided bills reject cancellation.
- Owner-requested bill revision returns to pending approval; approved bills reject further customer edits.
- QR SVG generation and shop-token links.
- UPI stays pending verification; cash stays pending owner confirmation; Udhar consent, ledger charges, and partial repayments.
- Rejected payments require an owner reason, which is returned to the customer's bill status view.
- Payment attempts reuse an existing pending bill payment; partial cash lowers the remaining due and prevents a second payment method from being selected concurrently.
- Tracked stock is checked at submission and deducted at approval.
- Identity cookie is HttpOnly and the server-side session can be revoked.
- Identity sessions expire after 30 minutes idle and after the 12-hour absolute limit.
- Security middleware rejects mutation requests without the configured Origin and enforces the login request threshold.
- Product image decoding and sanitized re-encoding.
- Shop notification isolation between owners.
- Customer credit profile purchase history linked by normalized phone number; malformed optional phones are rejected.
- HTTP API journey from account registration through shop creation, catalog, approval, cash confirmation, and analytics.
- Shop analytics calculations for approval counts, pending UPI, and credit outstanding.

## Issues found and fixed

- Repayment over the outstanding amount was accepted without explicit credit confirmation in the legacy Khata backend; it now returns a conflict unless credit is allowed.
- Modified bills did not have a customer resubmission path; revisions can now be submitted again for owner approval.
- Bill payment attempts could be created at the full amount after partial cash; payment requests now calculate the remaining amount due and reuse a pending attempt.
- Upload handling originally relied on MIME and file signatures alone; it now decodes and re-encodes JPEG, PNG, and WebP with size, frame, and pixel-count limits.

## Known gaps and deployment requirements

- The suite includes an HTTP API journey but not a full browser-driven owner-to-customer journey. QR scanning across real devices and deployment-level CORS/cookie behavior need staging verification.
- No payment gateway is configured. UPI remains pending until manual merchant-side owner verification; no screenshot is treated as success.
- Owner notifications use polling in the workspace; WebSocket and push delivery are not implemented.
- Offline Khata data remains device-local and does not synchronize with shop billing or other devices.
- Database upgrade was smoke-tested on SQLite memory, not on a copy of a production SQLite/PostgreSQL database. Back up production data and review the migration plan before deployment.
- Production must set a strong `SESSION_SECRET`, `COOKIE_SECURE=true`, exact `FRONTEND_ORIGIN`, and appropriate cross-site cookie settings when frontend and backend are on separate sites. Deploy behind HTTPS.
- Image malware scanning, managed encryption-at-rest keys, MFA, and full data-retention automation are not implemented.
- Inventory reservations are applied at approval, not while a bill is pending; owners may need to reject a bill if stock changes before approval.
- Product variety removal, shop logo management, taxes/discounts, and advanced monthly/category analytics remain incomplete.

## Scope statement

These checks show that the covered code paths pass; they do not establish that the full CredX 2.0 brief is complete or production-ready.
