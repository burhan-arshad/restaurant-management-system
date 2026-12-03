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

## Tests
`pytest -q` — covers ordering, server-side prices, roles, availability and tenant checks.

## Deploy (free first, paid later — same code)
1. Push to GitHub. 2. Create a free Postgres (Neon or Supabase) and copy its connection string.
3. Create a Render *Web Service* from the repo (Docker). Environment variables: `ENV=production`, `SECRET_KEY` (long random), `DATABASE_URL` (Postgres string), `OWNER_PASSWORD`, `KITCHEN_PASSWORD`. Free tiers sleep when idle: fine for demos, not for real restaurants.
4. **Going to production:** same Docker image on a paid plan or VPS, `pg_dump` / restore the DB, change env vars only. Use a real domain + HTTPS.

## Security notes
Prices are always taken from the database; staff endpoints need a JWT and a matching restaurant; passwords use scrypt; inputs are length/pattern validated; basic rate limit on orders and login (in memory; behind a proxy read `X-Forwarded-For`).

## Before real production
Alembic migrations (now `create_all`), WebSocket instead of polling, Redis-backed rate limit, backups, modifiers/combos, receipts/printing, online payments (Stripe/Redsys), Verifactu review for fiscal tickets, GDPR privacy page.
