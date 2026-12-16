# CredX 2.0 System Design

## Scope and compatibility

CredX 2.0 adds an online, shop-scoped QR billing service beside the existing phone-only Khata. Existing IndexedDB customers, transactions, backups, and offline routes remain unchanged. QR browsing, bill submission, owner decisions, and payment verification require network access. Do not queue these financial operations for offline replay.

The existing FastAPI service and SQLAlchemy database are the system of record for the new workflow. An authenticated `UserAccount` owns one or more shops. The existing local Khata password is not shop authorization. Shop management APIs must require the signed cloud identity cookie and bind every query and mutation to its shop owner. Public customer routes use only a high-entropy, revocable shop public identifier and return only active public shop/catalog data.

## Data model (additive)

- `shops`: owner account FK, unique public slug/token, name, optional logo/address, active status, QR enabled flag, UPI ID and optional payment QR configuration, created/updated timestamps.
- `product_categories`: shop FK, name, sort order, active flag; unique name per shop.
- `products`: shop FK, category FK, name, description/image, availability, stock tracking fields, archived timestamp.
- `product_varieties`: product FK, unique public ID, label, integer price in paise, unit, availability, stock quantity, updated timestamp.
- `bills`: shop FK, public bill UUID, optional customer details, status and revision, idempotency key unique per shop, submitted/updated timestamps, approved snapshot totals, rejection/modification notes.
- `bill_items`: bill FK, product and variety references when available plus immutable product/variety name, unit, quantity, and price-in-paise snapshots; computed line total.
- Future additive entities: payment attempts and verification events; customer accounts; append-only credit ledger and repayments; notifications; audit events. Financial facts are never deleted or inferred from dashboard fields.

Money uses integer minor units (paise). Server code resolves current product/variety records and calculates totals. Client-provided prices and totals are ignored. Database constraints and transactions enforce shop scope, idempotency, and valid state transitions.

## Initial APIs

Public:
- `GET /api/public/shops/{shop_token}` — active shop profile and available catalog only.
- `POST /api/public/shops/{shop_token}/bills` — validated product IDs, quantities, optional customer contact, and idempotency key; creates `PENDING_OWNER_APPROVAL`.
- `GET /api/public/bills/{bill_uuid}` — only the random bill capability and limited status/payment next-step data; do not expose another bill by sequential IDs.

Owner (cloud identity required):
- `GET/POST /api/shops` — list/create the signed-in owner's shops.
- `GET/PATCH /api/shops/{shop_id}` — owner-scoped settings and QR enabled/rotation controls.
- `GET/POST/PATCH /api/shops/{shop_id}/products...` — owner-scoped catalog editing.
- `GET /api/shops/{shop_id}/bills` and `POST /api/shops/{shop_id}/bills/{bill_id}/decision` — review queue and approve/reject/request-changes transitions.

Notifications must be persisted in the same transaction as bill submission. Polling can be the first transport; real-time delivery may be layered on without making persistence depend on it.

## State and security rules

- QR tokens are generated using a cryptographically secure random source, stored with a uniqueness constraint, and can be revoked or rotated. QR destinations only reveal public shop data.
- A shop must be active and QR-enabled for customer catalog or bill operations.
- All owner reads and writes include the authenticated account's shop ownership predicate. Never trust a shop ID supplied by the browser by itself.
- Bill submission is idempotent. A decision applies only to the expected bill revision and pending state. Approved lines and totals are immutable snapshots. A requested modification creates a new pending revision; customers cannot edit an approved revision.
- Customer cart values, product labels, availability, and prices are untrusted. Re-read and validate them on the server in a database transaction.
- Public bill status access uses a random unguessable bill capability; customer contact and other customers' ledgers are never exposed through public lookup.
- UPI remains pending until a configured gateway webhook or owner verification. A screenshot or UPI deep link is not payment confirmation.
- Cash and credit are distinct transaction records; partial receipts and reversals are recorded as append-only events.

## Migration and rollout

The current app calls SQLAlchemy `create_all` at startup and has no versioned migration system. Before adding production tables or changing existing columns, introduce Alembic and generate an additive baseline/migration strategy appropriate to the deployed database. Preserve existing SQLite/Postgres data. Do not attempt automatic migration of phone IndexedDB data in this phase; that requires an explicit, validated import/export path and owner consent.

Roll out in order: migration foundation and shop schema; shop setup and public QR catalog; bill submission and owner approval; payment records; credit ledger; analytics; then any explicitly designed cloud/offline synchronization. Feature gates/configuration must keep current Khata routes available if the new shop features are not configured.

## First delivery slice

The first code slice should establish safe shop ownership and the public catalog/bill boundary. It should not claim gateway payments, cross-device Khata sync, or complete analytics. Automated checks should cover shop isolation, inactive/disabled QR behavior, server-side price calculation, duplicate submissions, and bill revision transitions before those paths are treated as production-ready.

## Seven security layers

Apply these controls together; no single layer is treated as sufficient.

### 1. Identity, sessions, and cookies

- Use the existing cloud identity only as the account identity for online shop management; require an active account and reject disabled accounts on every request.
- Production cookies must be `HttpOnly`, `Secure`, and `SameSite=Lax` (or `Strict` where cross-site deployment allows). Set a narrow path, explicit expiry, and rotate session identifiers on login and privilege changes. Never store session tokens in localStorage or expose them to JavaScript.
- Cloud identity now uses server-managed revocable sessions (random opaque token, hash stored server-side, 12-hour expiry, logout revocation, and account-disable revocation). Idle timeout/rotation policies remain to be completed. Keep development-only insecure cookie settings from being usable in production.
- Separate public customer bill capabilities from owner sessions. Customer URLs must not authenticate owners or reveal owner cookies.

### 2. Request integrity and browser protections

- State-changing API requests now require the configured exact Origin. CSRF tokens and strict Host validation remain to be completed; `SameSite` and the existing `X-CREDX-Request` header are supplemental controls, not sole CSRF protection.
- Configure exact CORS origins; never combine wildcard origins with credentials. Use HTTPS-only deployment and HSTS.
- Add Content Security Policy, `X-Content-Type-Options: nosniff`, frame restrictions, a restrictive referrer policy, and Permissions Policy. Avoid unsafe inline scripts and render user-supplied content as text.
- Validate request content types, payload sizes, and schemas; reject unexpected fields and malformed encodings.

### 3. Authentication and abuse resistance

- Use a modern password hash (Argon2id where available, otherwise a suitably configured PBKDF2/bcrypt implementation) with per-account salt; never compare or retain plaintext passwords beyond verification.
- Rate-limit login, registration, public bill creation/status lookups, QR regeneration, and payment proof uploads. Add progressive delay/temporary lockout for repeated authentication failures, while avoiding permanent account lockout abuse.
- Require strong session secrets from environment configuration, fail closed when missing or weak, and keep secrets out of source control, responses, and logs. Add safe account recovery and session revocation handling.

### 4. Authorization and tenant isolation

- Deny by default. Each owner API resolves the authenticated account, then scopes every read and write to a shop owned by that account in the same database query/transaction. Return non-enumerating 404 responses for foreign shop and bill IDs.
- Public API responses expose only approved shop profile/catalog fields. Never return owner identifiers, customer records, internal database IDs, audit details, or another customer's bill/ledger.
- Use unguessable public shop and bill capabilities; store only token hashes when feasible, compare safely, rate-limit lookups, and support immediate revocation/rotation. Use separate tokens for shop QR and individual customer bill access.
- Ensure foreign keys and uniqueness constraints include the correct shop scope; test cross-shop access attempts for every resource type.

### 5. Input, output, and application data protection

- Treat all browser values as untrusted, especially prices, totals, status, shop IDs, file uploads, and product availability. Recompute financial values from database records using integer paise and validate state transitions server-side.
- Normalize and bound text inputs; validate phone numbers; escape output; allowlist image types and sizes; store uploads outside executable paths and serve with safe content headers.
- Minimize personal data collection. Obtain and record customer consent for credit account creation and required notifications. Mask phone numbers in broad dashboard/list views, avoid placing personal information in URLs, and redact sensitive fields from logs and telemetry.
- Encrypt network traffic with TLS. Encrypt database, backups, and uploaded payment evidence at rest using managed keys where deployment supports it; restrict key access and define backup retention/deletion rules. Keep payment proof private and access-controlled.

### 6. Financial transaction integrity

- Use database transactions and idempotency constraints for bill submission, owner decisions, payment events, credit posting, and repayments. Validate the expected bill state/revision during each transition.
- Preserve immutable approved bill snapshots and append-only payment/credit events. Correct errors using linked reversal/adjustment events, never by silently rewriting historical totals.
- UPI remains `PENDING_VERIFICATION` until a verified gateway webhook or explicitly recorded merchant-side confirmation. Customer screenshots and UPI app return URLs are evidence only, never proof of payment.
- Verify gateway webhook signatures, timestamp/replay window, amount, currency, shop, and bill reference. Make webhook processing idempotent and persist the raw event reference with sensitive payload fields redacted/encrypted.

### 7. Monitoring, audit, and operational privacy

- Record security-relevant actions in append-only audit events: sign-in/out, failed sign-ins (without passwords), shop/QR changes, catalog price edits, bill decisions, payment verification, credit changes, exports, and admin actions. Include actor, shop, timestamp, action, and request correlation ID; do not log secrets, full payment credentials, or unnecessary customer data.
- Alert on unusual authentication failures, public bill lookup bursts, QR rotations, repeated payment verification failures, and cross-tenant authorization denials. Rate limits and alerts must not be the only protection.
- Restrict admin access, require MFA before production administration, periodically review account and key access, and document incident response and backup restoration procedures.
- Define retention and deletion policies for customer personal data, payment proofs, audit records, and backups; honor applicable legal requirements after they are checked for the deployment jurisdiction.

## Security acceptance checks

Before production release, verify: secure cookie flags and revocation; CSRF rejection; exact CORS behavior; security headers; login and public-route rate limits; shop-owner isolation for every endpoint; QR and bill token revocation; server-side repricing; idempotent requests/webhooks; rejected and replayed state transitions; private payment proof access; PII-free logs; and backup access controls. Run dependency and secret scanning in CI and record any unresolved deployment-specific controls.
