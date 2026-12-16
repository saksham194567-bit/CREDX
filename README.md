# CREDX — Personal Khata

An installable phone-first Khata for keeping customer, lending, and repayment records on the device.

## Phone use

- The frontend now saves customer and transaction data in this phone's browser storage. It does not send Khata records to the FastAPI backend.
- On first use, create a phone password. Use Settings to download and restore a private JSON backup.
- In Pending reminders, prepare a daily SMS draft queue. Review each number and message, open the phone's SMS app, send it yourself, then confirm before moving to the next customer.
- SMS drafts need cellular service to send. The browser cannot reliably alert at a fixed time when the app is closed or offline.
- Install the app from a secure HTTPS address using Android Chrome's **Add to Home screen**. The app shell is cached for later offline launches. This repository still needs a one-time static HTTPS host before phone installation; daily use will not need the computer or internet.
- Clearing browser storage or uninstalling the app can erase local data. Keep a backup somewhere private. A backup includes the local password verifier and financial records.

## Developer preview

Run `npm install` and `npm run dev` in `frontend` to preview the UI. This local preview is not the phone installation address. The FastAPI backend remains available for the existing desktop API, but is not needed for the phone-only data flow.

See `docs/IMPLEMENTATION.md` for implementation details and limits.
