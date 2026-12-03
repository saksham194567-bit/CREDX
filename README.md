# SANTOSH SaaS

A private, single-owner digital Khata built with React, TypeScript, Tailwind CSS, FastAPI, SQLAlchemy, and SQLite.

## Local setup

1. Copy `.env.example` to `backend/.env` and set a unique `OWNER_PASSWORD` and `SESSION_SECRET`.
2. In `backend`, create a virtual environment, install `requirements.txt`, then run `uvicorn app.main:app --reload`.
3. In `frontend`, run `npm install` and `npm run dev`.

SQLite data is stored at `backend/data/santosh.db`. Keep the database and its backups private. SMS reminders open the device composer and are sent manually by the owner; delivery is never assumed.

See `docs/IMPLEMENTATION.md` for scope and limitations.
