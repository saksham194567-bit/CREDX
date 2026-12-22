# Implementation notes

## Phone-only offline flow

- Customer records, transactions, reminders, notifications, and the local password verifier are saved in IndexedDB on the current phone/browser profile.
- The frontend uses a local API adapter and does not request the FastAPI service for Khata operations.
- The password is derived with PBKDF2 and only its salt and verifier are stored locally. The login stays open for 20 minutes after the last app operation and refreshes while the owner uses the app. This protects the app screen; it does not encrypt the IndexedDB database itself.
- Settings can export and restore a JSON backup. Keep that file private; it contains financial records and the password verifier.
- The app also keeps up to 14 daily snapshots in a separate IndexedDB store. It refreshes today's snapshot on app open and after data changes, and Settings can restore the latest snapshot. These on-phone snapshots are removed if the browser's site data is cleared, so keep the downloadable backup too.
- The service worker caches the app shell and same-origin JavaScript/CSS assets, but never caches `/api/` responses. Install once from HTTPS, then reopen offline.
- The daily SMS queue uses customers with positive outstanding balances, opens one SMS draft at a time, and only advances after the owner confirms sending. It does not send automatically or confirm carrier delivery.

## Limits and setup

- The app needs a one-time static HTTPS host before Android Chrome can install it as a PWA. No static host is configured by this repository yet. Once installed, everyday Khata use does not depend on the host or development computer.
- The browser cannot guarantee a scheduled alert while the app is closed or offline. Open Pending reminders at the chosen time to start the SMS queue.
- Local records belong to one browser profile on one phone. They do not sync with the desktop SQLite database or another phone. Existing desktop records need a separate migration before use.
- Clearing site data or uninstalling can erase phone records. Download backups regularly and verify they are kept safely.
- The backup restore operation replaces the current local data with the selected backup.
- PDF export opens the browser print flow. CSV export is generated locally.

## Desktop backend

The FastAPI and SQLite backend remain for the earlier desktop flow. Phone-only mode does not require `backend/.env`, Uvicorn, or a cloud database. Keep backend secrets and its SQLite file private if continuing to use the desktop backend.

## Database migrations

The backend now uses Alembic for schema rollout. From the `backend` directory, install `requirements.txt`, then run `python -m alembic upgrade head` before starting the API. The initial revision adds missing mapped tables with `checkfirst` and leaves existing tables and financial rows in place. Downgrades intentionally do not drop data; future schema changes must use explicit reviewed revisions.

## Optional cloud account status

- Set `VITE_API_URL` in the frontend deployment and host the FastAPI backend to enable account registration and the admin users page. Without it, CREDX stays phone-only and no user names or activity are sent to a server.
- The cloud service stores username, display name, role, enabled/disabled state, and last-seen time. It does not receive customer or transaction records from the offline app.
- The admin account is bootstrapped from `ADMIN_USERNAME`, `ADMIN_NAME`, and `ADMIN_PASSWORD` in `backend/.env`. Set a long random `SESSION_SECRET`; identity sessions use HttpOnly cookies. For separate production frontend/backend domains, use HTTPS and configure `COOKIE_SECURE=true`, `COOKIE_SAMESITE=none`, and `FRONTEND_ORIGIN` to the exact frontend origin.
- “Active” means a user has contacted the service in the past 5 minutes. The status can only update while the app is open and online.
- The `user_accounts` table is additive. It does not migrate, upload, or delete phone ledger data or existing customer/transaction tables.
- The separate admin portal is built at `/admin.html`. It is not linked from the customer-facing menu, and the backend only returns the user list to an authenticated account with the admin role.
- The shop workspace supports product and category management, variety additions and archival, price and stock updates, shop logos, tax and discount percentages, QR billing, payment review, customer records, credit history and date-range/month/category sales reports.
- Customer product prices come from the server. Bill records preserve item names, category, prices, tax rate, discount rate and calculated adjustment values. Removed catalog varieties are archived so past bill references remain valid.
- Shop notification delivery currently polls the API every 15 seconds while the owner workspace is open. Transaction and notification records are persisted independently of browser delivery. WebSocket and push delivery are not implemented.
- UPI payments remain pending until owner verification. No payment processor or webhook is configured. Do not use the UPI flow as automated payment confirmation.
