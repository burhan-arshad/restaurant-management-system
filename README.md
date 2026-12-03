# StarOps — Restaurant Management SaaS (MVP)

FastAPI + SQLModel + vanilla JS (no build step). Multi-tenant ready (`/r/<slug>`), mobile-first, offline payments (cash / card at the counter).

## Screens
| URL | Who | What |
|---|---|---|
| `/r/star-kebab` | Customers | Digital menu, AR view, cart, order, live order tracking. QR per table: `/r/star-kebab?t=5` |
| `/r/star-kebab/kitchen` | Kitchen / cashier | Live tickets (polls every 4 s), status buttons, mark as paid, beep on new order |
| `/r/star-kebab/admin` | Owner | Today's sales, add/edit/hide dishes and categories |

Dev logins (change them!): `owner / admin123` and `cocina / cocina123`. Interactive API docs: `/docs`.

## Run locally (Windows)
```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```
Open http://127.0.0.1:8000. A SQLite file `data.db` and the Star Kebab demo data are created automatically (delete `data.db` to reset).
Copy your `.glb` models from the AR demo into `static/models/` (same names, e.g. `kebap-ternera.glb`).

## What's new (v0.2)
- **Options / combos:** option groups per dish (required or optional, single or multiple choice, extra price). `Menú Kebap` is a combo built from required groups (kebap + side + drink). Owner can add groups in the admin panel.
- **Realtime:** WebSockets for the kitchen board and customer tracking (30 s polling stays as a fallback). Single instance; use Redis pub/sub when you scale to several instances.
- **Kitchen tickets:** `Imprimir` button and an `Auto-imprimir` switch (80 mm layout at `/r/<slug>/ticket?id=`). For silent printing run Chrome with `--kiosk-printing` and set the thermal printer as default.
- **Alembic migrations** run automatically on startup (`migrations/`). After changing models: `alembic revision --autogenerate -m "msg"`.
- **Fixes:** order numbers are unique per restaurant/day with retry; `TRUST_PROXY=1` makes the rate limit use `X-Forwarded-For` (set it on Render).
- If you used v0.1, **delete `data.db`** once (schema changed).

## Tables and QR codes (v0.3)
In the admin panel the owner types how many tables he has and presses **Crear mesas**: every table gets its own QR (`/r/<slug>/t/<n>`) instantly, plus one general QR for the menu / takeaway. The customer never types the table number: the order is tied to the table in the QR. `Imprimir todos los QR` prints a ready sheet. The server rejects orders for tables that do not exist. The number of tables is capped by the plan limit (`restaurant.max_tables`, default 50).
QR codes contain your public address: set `PUBLIC_URL=https://your-domain` (recommended) or `TRUST_PROXY=1` in production, then reprint the QR codes only if the domain changes.

## v0.4 — automation features (no external AI)
- **Self sign-up** (`/signup`): a new restaurant creates its own account (email + password + number of tables). Its menu URL is generated from the name. Owners log in with their email.
- **Team accounts**: the owner adds/removes kitchen or owner users and resets passwords from the admin panel (the last owner cannot be deleted).
- **Order cancel**: customers can cancel while the order is still `new`; staff can cancel any time. **Ready alert**: banner + sound + vibration + notification (if allowed) when the order is ready.
- **First steps checklist** in the admin panel for new restaurants (tables, menu, kitchen user).
Limits: the ready alert works while the page is open; real push when the phone is locked needs Web Push or WhatsApp (planned).

## Tests
`pytest -q` — covers ordering, server-side prices, roles, availability and tenant checks.

## Deploy (free first, paid later — same code)
1. Push to GitHub. 2. Create a free Postgres (Neon or Supabase) and copy its connection string.
3. Create a Render *Web Service* (set `TRUST_PROXY=1`) from the repo (Docker). Environment variables: `ENV=production`, `SECRET_KEY` (long random), `DATABASE_URL` (Postgres string), `OWNER_PASSWORD`, `KITCHEN_PASSWORD`. Free tiers sleep when idle: fine for demos, not for real restaurants.
4. **Going to production:** same Docker image on a paid plan or VPS, `pg_dump` / restore the DB, change env vars only. Use a real domain + HTTPS.

## Security notes
Prices are always taken from the database; staff endpoints need a JWT and a matching restaurant; passwords use scrypt; inputs are length/pattern validated; basic rate limit on orders and login (in memory; behind a proxy read `X-Forwarded-For`).

## Before real production
Redis-backed rate limit and websockets for several instances, backups, direct ESC/POS printing (print agent), inventory, online payments (Stripe/Redsys), Verifactu review for fiscal tickets, GDPR privacy page.
