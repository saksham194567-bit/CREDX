# Deploying the CredX frontend to Netlify

Netlify hosts the static React frontend. The FastAPI API and its database must run on a separate HTTPS-capable backend host; this repository does not package FastAPI as a Netlify Function. `backend/Dockerfile` provides a container for a separate container host.

## Netlify site configuration

The root `netlify.toml` sets the frontend base directory, production build, `dist` publish directory, `/shop/*` route fallback, and browser security headers.

Set this Netlify build environment variable:

- `VITE_API_URL` — the HTTPS origin of the deployed FastAPI backend, for example `https://api.example.com` (no trailing slash).

This value is public frontend configuration, not a secret. Never put backend credentials or `SESSION_SECRET` in Netlify's `VITE_` variables.

## Backend configuration

Configure these on the backend host:

- `ENVIRONMENT=production` so the API refuses to start without production cookie and origin settings.
- `FRONTEND_ORIGIN` — the exact deployed Netlify site origin, such as `https://your-site.netlify.app`.
- `COOKIE_SECURE=true`
- `COOKIE_SAMESITE=none` because the Netlify frontend and API usually have different origins.
- `SESSION_SECRET` — a cryptographically random secret of at least 32 characters.
- `DATABASE_URL` — a persistent SQLite volume for a single-instance setup or a managed PostgreSQL database for a multi-instance setup.
- `PRODUCT_IMAGE_DIR` — persistent storage for product and shop images; local ephemeral disks will lose uploads when the backend restarts/redeploys.

For a single backend instance, build the container with `backend` as the Docker build context. The container runs `alembic upgrade head` before Uvicorn starts. For multiple replicas, configure the migration as a one-off release command and use `uvicorn app.main:app --host 0.0.0.0 --port $PORT` as the replica start command so replicas do not race to migrate. Attach persistent storage for `PRODUCT_IMAGE_DIR`, or replace it with managed object storage before using multiple API replicas.

Install `backend/requirements.txt`, then run `python -m alembic upgrade head` from `backend` before starting Uvicorn. Back up any existing database before applying migrations. Configure the backend's allowed CORS origin to the exact Netlify origin and serve it only over HTTPS.

## Verify after deployment

1. Register/sign in with a cloud identity and confirm the shop workspace loads.
2. Create a shop, add an item, and open its `/shop/{token}` link in a private browser session.
3. Submit a bill and confirm it appears in the owner's approval queue.
4. Approve a bill and confirm the customer can choose payment; UPI remains unverified until the owner or a configured gateway verifies it.
5. Upload an image, restart/redeploy the backend, and confirm it remains available.
6. Confirm the API sets `HttpOnly`, `Secure`, `SameSite=None` identity cookies and that the browser accepts them over HTTPS.
7. Confirm the production health endpoint, signup/login/logout, owner isolation, tax/discount totals, variety archival, and customer ledger work from real browser sessions.
8. Restore a database backup into a separate staging database and verify shop, bill, payment and customer rows before upgrading an existing production database.

Netlify can publish the frontend independently, but QR billing is not functional until the API origin, persistent database, CORS, cookies, migrations, and image storage are configured on the backend host. A Netlify deploy by itself only publishes the static frontend.
