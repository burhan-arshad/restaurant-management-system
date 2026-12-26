# StarOps — Restaurant Management SaaS (MVP)

FastAPI + SQLModel + vanilla JS (no build step). Multi-tenant ready (`/r/<slug>`), mobile-first, offline payments (cash / card at the counter).

## Screens
| URL | Who | What |
|---|---|---|
| `/` | Everyone | Home page: what the app does, pricing and the **single sign-in** for all roles |
| `/r/star-kebab` | Customers | Digital menu, AR view, cart, order, live order tracking. QR per table: `/r/star-kebab?t=5` |
| `/r/star-kebab/kitchen` | Kitchen / cashier | Live tickets (polls every 4 s), status buttons, mark as paid, beep on new order |
| `/r/star-kebab/admin` | Owner | Today's sales, add/edit/hide dishes and categories |

Dev logins on `/` (change them!): `owner@star-kebab / admin123` and `cocina@star-kebab / cocina123`. Interactive API docs: `/docs`.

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

## v0.5 — English / Spanish everywhere
- Every screen (customer menu, kitchen, admin, sign-up, login, printed ticket) has an **ES | EN** switch; the choice is remembered in the browser.
- **Menu content is bilingual:** categories, dishes, descriptions, option groups and options have an optional English name; if it is empty the Spanish text is shown. The admin panel has English fields when adding dishes/options/categories and an **EN** button on every existing dish and category.
- Orders keep a snapshot of both names, so the kitchen and the customer's tracking page show the right language even if the menu changes later.
- Migration `0003` adds the new columns automatically; existing menus keep working in Spanish until the owner fills in the English names.
- Not translated: server error messages in API responses (the apps show their own translated messages).

## v0.6 — payments in admin, tabs, receipts, tips, thumbnails
- **Payments are collected only in the admin panel.** Kitchen staff no longer see or change payment (the API rejects it). Admin → *Live* → **Collect**: choose cash/card, adjust the tip, confirm.
- **Admin tabs:** Overview (KPIs, top dishes, first steps) · Live (floor map of tables with status and amount due, orders per table) · Orders (today, filters: all/unpaid/paid/cancelled) · Menu · Tables & QR · Team. Everything updates in real time.
- **Receipts:** each order has a receipt page (`/r/<slug>/receipt/<code>`) with **Print**, **PDF download** (`.pdf?dl=1`) and **WhatsApp share** (message + link). The PDF is 80 mm wide. The code in the link is random, so only people who get the link can open it. *It is an informational receipt, not a fiscal invoice (Verifactu not included).*
- **Customer name is required**; **tips** (none / 5 % / 10 % / custom) are added at checkout and shown on the tracking page, receipts and reports (the kitchen does not see them).
- **Kitchen screen** redesigned: big colored tickets, timers that turn red when late, option chips, and tabs on phones.
- **Customer menu:** search, allergen filters ("No gluten", "No dairy"…), thumbnails and a nicer card layout. Thumbnails are generated automatically in the customer's browser from your `.glb` models and cached (first visit takes a few seconds); dishes without a model show their initial.
- Migration `0004` adds the tip column automatically.

## v0.7 — daily closing, roles, cooking times, table alerts
- **Day open / close (Admin → Cash):** open the day with the opening cash (or it opens by itself with the first order), add expenses, then close it with the counted cash. The closing report shows orders, sales, tips, cash vs card, expenses, result, expected cash, counted cash and difference, pending payments and top dishes. Each closed day has a page (`/r/<slug>/day/<code>`) with **Print**, **PDF**, **WhatsApp** and **Email**. The code in the link is random; the report contains financial data, so share it carefully. It is an internal document, not an invoice.
- **Email:** set `SMTP_HOST`, `SMTP_PORT` (587), `SMTP_USER`, `SMTP_PASS`, `SMTP_FROM` to send the PDF from the server. Without them the Email button opens the owner's own mail app with the summary and link.
- **Optional roles:** `cashier` (collects payments from *Live* and *Orders*, nothing else), `waiter` (`/r/<slug>/waiter`: table alerts, floor map, mark ready orders as delivered), plus `kitchen` and `owner`. Owners can do everything a cashier does. Create them in Admin → Team; a restaurant that doesn't need them just doesn't create them.
- **Cooking time:** each dish has minutes (Admin → Menu, button on every dish). With several dishes the time is *not* added up: the slowest dish plus a % of the rest (default 30 %, adjustable in Admin → Menu). The clock starts when the kitchen presses *Start*; customers see "Ready in ~N min"; kitchen tickets show elapsed / target and turn red when late.
- **Call waiter:** customers at a table QR have a *Call a waiter* button (help / pay / other). The alert appears with a sound and a pulsing table in Admin, Cashier and Waiter screens until someone marks it attended.
- Migration `0005` adds the new tables/columns automatically.

## v0.8 — legal invoices, 2FA, backups, subscription, order changes
**Account model.** The *admin* (owner) is the main account that is subscribed. Everything else lives inside it: at most **one cashier** (optional), any number of waiters/kitchen users (up to the plan limit). The owner can do everything a cashier does, so a restaurant where the owner takes the money needs no cashier account. Payment is approved by the cashier/owner in *Live → Collect*; the order becomes **Paid** and the invoice is issued at that moment.

**Invoices (Spain).** Set tax details in *Settings* (legal name, NIF/CIF, address, VAT %). From then on, every payment issues a *factura simplificada*: consecutive numbering per yearly series (`S2026-000001`), issuer data, VAT breakdown (prices include VAT), and a SHA-256 fingerprint chained to the previous invoice, built exactly like the AEAT technical specification (checked against its published example). Invoices can't be deleted or "un-paid": a mistake is fixed with a *factura rectificativa* (R5), and the order goes back to unpaid. *Invoices tab*: list, receipt/PDF, month CSV for your accountant, integrity check. Voluntary tips are shown outside the invoice.
**Not included (important):** submission to the AEAT (VERI*FACTU), the registration XML/electronic signature, the tax QR code, the software producer's responsible declaration, TicketBAI (Basque Country/Navarre), complete invoices with customer tax data, several VAT rates per product. As the vendor of billing software you are responsible for these obligations: confirm with a tax adviser before selling it for fiscal use.

**2FA.** Time-based one-time codes (RFC 6238; Google Authenticator, Authy…), 8 one-time recovery codes, replay protection. Enable it in *Settings → 2FA*. The owner can reset a team member's 2FA; if the owner loses the phone and the codes, reset it from the platform console. (Team members can enable it through the API; screens for them come later.)

**Backups.** *Settings → Backups*: download a full export of your restaurant (JSON.gz) any time, create one on the server, and optionally email the automatic ones. The server also makes an automatic backup every 24 h (`BACKUP_HOURS`, keeps the last `BACKUP_KEEP`) of every restaurant **plus a full database copy** (SQLite file; PostgreSQL via `pg_dump`, installed in the Docker image — the `pg_dump` path is untested). Folder: `BACKUP_DIR`. Free hosting often has a temporary disk: download backups or use the email option. **Restore** a restaurant from an export (as a new restaurant): `python -m app.restore backups/<slug>-YYYYMMDD-HHMM.json.gz [--slug new-slug]`. Backups contain customer names: keep them private.

**Subscription / platform console.** Set `PLATFORM_KEY` and open `/platform`: list every restaurant, set plan, status (trial/active/suspended/cancelled), valid-until date (3 days of grace), table and team limits, and reset an owner's password. A blocked restaurant shows "not available" to customers, rejects orders and blocks its team logins; the owner can still log in. Sign-ups start with a 30-day trial. (Automatic card billing is not included yet.)

**Changing an order.** The customer can modify it while the kitchen has not started it (*Modify order* on the tracking page). Owner/cashier can modify it until it is paid (*Modify* on the order card; extra dishes without required options). The kitchen sees a **MODIFIED** badge, hears a beep and (with auto-print) gets a new ticket. Total and cooking time are recalculated.

## v0.9 — subscriptions (full system) and the platform console
**Lifecycle.** Sign-up → *trial* (30 days, all features) → *active* (paid) → *past due* (3 days of grace, service keeps working, reminders go out) → *expired* (customers can't order, team logins blocked, the owner can still log in and renew). The platform owner can also *suspend* or *cancel* a restaurant. The status is computed from the valid-until date, so no job has to run for the blocking to work.
**Plans** (editable in the console): price per month/year, trial days, table limit, team limit, 4 feature switches (`invoices`, `team_roles` = cashier+waiters, `table_alerts`, `cash_close`), optional payment links, visible/hidden, active. Sample plans (Trial, Basic 19 €, Pro 39 €, Demo) are created on the first start: **change the prices**. Public pricing page: `/pricing`.
**Owner side** (Settings → Subscription): current plan, status, days left, usage meters, plan cards with monthly/yearly buttons, payment history, cancel at period end / resume, card portal (Stripe). Without Stripe, pressing a plan shows your payment link or your `PAYMENT_INSTRUCTIONS` (e.g. IBAN) and files a *plan request* for you.
**Platform console** (`/platform`, you only): set `PLATFORM_KEY` (long random) and optionally `PLATFORM_TOTP_SECRET` (2FA for the console). Tabs: *Dashboard* (counts per status, MRR, revenue, expiring/overdue lists, plan requests), *Restaurants* (search/filter; change plan, cycle, status, valid-until, limits, discount, billing email, private notes; **record a payment** — extends the subscription —, give extra days, suspend/reactivate, reset owner password, **open as owner** for support, **export a restaurant's data**), *Plans* (create/edit/delete, apply limits to existing restaurants), *Payments* (month filter + CSV), *Log* (audit trail), *Settings* (what is configured, webhook URL, send reminders now).
**Taking money.** Three ways, mix them: (1) *manual*: bank transfer/Bizum/cash, you press *Record a payment*; (2) *payment link* per plan (e.g. a Paddle/PayPal link) + you record the payment; (3) *Stripe*: `STRIPE_SECRET_KEY` + `STRIPE_WEBHOOK_SECRET`, webhook `POST /api/stripe/webhook` (events: `checkout.session.completed`, `invoice.paid`, `customer.subscription.updated|deleted`, `invoice.payment_failed`). Stripe is **not available to businesses registered in Pakistan** (it is for the Stripe-supported countries); a merchant-of-record such as Paddle supports Pakistani sellers — use its payment links today, an automatic Paddle webhook can be added later.
**Reminders:** at 7, 3, 1 and 0 days before and 1 and 3 days after expiry (needs SMTP; once per date). Env: `GRACE_DAYS`, `BILLING_AUTO`.
Generate secrets: `python -c "import secrets;print(secrets.token_urlsafe(32))"` (PLATFORM_KEY) and `python -c "from app.twofa import new_secret;print(new_secret())"` (add it to an authenticator app as a manual "setup key").

## v1.0 — weekly menu (optional)
Off by default. In *Admin → Menu → Weekly menu (optional)* the owner switches it on and, for each day of the week, picks the dishes of that day (from the existing menu; one day can be copied to all). Customers who scan a QR code get **"Today's menu"** at the top (and as the first chip), then the **full menu** exactly as before, plus a collapsible *"See the whole week's menu"* list (today highlighted; tapping a dish opens it). Switching it off hides it but keeps the data. "Today" is the restaurant's day (`RESTAURANT_TZ`, default `Europe/Madrid`), not the customer's phone clock. It is a plan feature (`weekly_menu`; Basic sample plan has it off) and is included in backups/restores. The weekly menu only *highlights* dishes: it does not hide or block the rest of the menu and does not change prices.

## v1.1 — home page and single sign-in
**One door.** Everyone signs in at `https://your-domain/`. The server finds the account, then opens the screen for its role: owner/cashier → `/r/<slug>/admin`, waiter → `/r/<slug>/waiter`, kitchen → `/r/<slug>/kitchen`. A role page opened without a session sends the visitor to `/?r=<slug>`, where the plain username is enough.
**Login IDs.** Owners use their email. Team members use `username@restaurant-code` (e.g. `cocina@star-kebab`), so two restaurants can both have a `cocina` without any mix-up. The owner sees every ID in *Admin → Team*. New team usernames cannot contain `@`; an older account that has one signs in as `username@restaurant-code` too.
**Isolation.** Each account belongs to one restaurant. On every request the server checks in the database that the user still exists in that restaurant, with the same role and password: deleting a team member or resetting the password ends their session at once. Team members of an inactive subscription are blocked even with an open session.
**Upgrading:** no database migration. Everyone has to sign in once again (old session tokens are no longer accepted). The old `/api/r/<slug>/login` endpoint still works.
One owner email = one restaurant (as before).

## v1.2 — software admin, agents, approval, uploads, hardening
**Software admin** (`/platform`, or sign in on `/`): created on first start for `ADMIN_EMAIL` (default `burhanarshad707@gmail.com`) with a temporary password that must be changed at first sign-in. It replaces `PLATFORM_KEY` / `PLATFORM_TOTP_SECRET`, which are no longer used (older sections above that mention them are obsolete). Lost access: `python -m app.admin_reset`.
**Approval.** Every new restaurant (sign-up, agent or admin) is *pending* until the admin approves it; nobody can sign in before. A payment alone never approves.
**Agents** (`/agent`): register clients, upload receipts for their own clients, see their commission (a % of every payment of their clients).
**Offline payments:** owners, agents and the admin upload receipts (PDF/JPG/PNG/WEBP, 5 MB); the admin accepts or rejects them.
**3D models:** owners upload `.glb` files (15 MB each, `MODEL_QUOTA_MB` = 300 per restaurant) in *Admin → Menu*. Files live in `DATA_DIR` (default `userdata/`).
**Hardening:** account lockout, request size limits, security headers/CSP, upload content checks, CSV formula protection, a per-install secret key, API docs and demo data off in production, and a fix for script injection through dish allergens.
**Deploy:** see `DEPLOY.md` (replaces the free-hosting steps below).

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

## v1.3 — new features

- **Language per restaurant** (like the currency): chosen at signup, changed in Settings. Customers, kitchen, waiter, admin and receipts of that restaurant all use it; there is no ES/EN switch any more. Home, pricing and sign-up follow the visitor's browser language. Available: English (default) and Spanish. Adding a language = one new block in `static/common.js` (`I18N`) and `static/menu-extra.js` (`TXX`) + its code in `LANGUAGES` (`app/console.py`) and `LANGS` (`static/common.js`).
- **Currency + time zone** are required at signup and editable in Settings. Reports, PDFs, receipts and tickets use the restaurant's currency; day numbering and "today" use its time zone. Payment methods are generic (bank / cash / card / wallet / online / other) so they work in any country.
- **Logo and dish photos** (PNG/JPG/WEBP, 1 MB each, `IMAGE_QUOTA_MB` per restaurant). Set the 3D model as before.
- **Several branches**: Owner > Branches. Each extra branch is a separate restaurant (own menu, tables, staff, reports) with the same owner login, a switcher in the header and a combined report. The extra-branch fee is the `branch` plan (default 9.00/month, 90.00/year; edit it in Platform admin > Plans). It is paid only when a branch is added: upload the receipt, the admin approves the branch.
- **Delivery** (fee, minimum order, phone + address), **table reservations** (owner confirms/cancels, customer gets an email), **star ratings per dish** (only dishes in the customer's own order, only once the order is ready), **bulk menu import** (one line per dish: `Category; Name; Price; Description`).
- **Emails**: set `BREVO_API_KEY` or `RESEND_API_KEY` (HTTPS APIs, work on hosts that block SMTP) or the SMTP_* variables, plus `MAIL_FROM`. Test it in Platform admin > System > Email test.
- **Offline**: the app is a PWA (service worker). Menu and pages open without network; customer orders made offline are queued on the phone and sent automatically when the connection returns (duplicates are prevented with a `request_id`); kitchen/waiter actions are queued too. It cannot receive orders while the *server itself* is down.
- **Kitchen printer**: tickets in 58 mm or 80 mm (Settings). Auto-print checkbox in the kitchen screen. For no-dialog printing start Chrome with `--kiosk-printing` and set the thermal printer as default.
- **Waiter alerts**: sound-unlock banner, repeating beep until attended, vibration, 10 s refresh.
- `TRUST_PROXY` is now the number of trusted proxy hops (Render/Cloudflare: 1 or 2). Platform admin > System shows "your IP" to verify it.

## Security notes (v1.3.2)

Tested: auth on every route, role matrix, tenant isolation (IDOR), JWT forgery, injection payloads, path traversal, uploads, brute force, websocket auth, headers, XSS review of every page, `bandit` (0 high / 0 medium) and `pip-audit` (no known vulnerabilities). See `SECURITY-AUDIT-BRIEF.md` (give it to an external auditor) and `static/SECURITY.md` (public disclosure policy, linked from `/.well-known/security.txt`).

Hardening done: strict CSP (per-request nonce, no inline scripts or handlers); service-worker cache isolated per session; lock-out cannot be wiped by flooding; login timing equalised; public code guessing throttled; websocket token sent as first message (never in the URL); staff passwords 8+ and not common; owner passwords not common; deeply nested JSON gives 400; mail throttled per recipient; demo accounts get random passwords in production; price limits fit large currencies.

Known and accepted: `style-src` still allows inline styles; tokens live in `localStorage` (no server-side revocation except password change); single-process rate limits (one instance); no third-party audit yet (use the brief).

Production checklist: `ENV=production`, `SECRET_KEY` (32+ chars), `PUBLIC_URL`, `TRUST_PROXY=<hops>`, do not set `SEED_DEMO` (or set `OWNER_PASSWORD`/`KITCHEN_PASSWORD`), 2-step verification for the software admin, HTTPS only, `pip install -r requirements.lock` for reproducible builds.

## v1.5 - more languages + automatic translation

* **Dishes are written once.** The owner types the name/description in the restaurant's own language (Settings). The menu is translated automatically for every customer language, in the background, saved in the database (`translation` table) and re-translated only when the text is edited. Customers see the menu in their browser language when it is available, otherwise in the restaurant's language. The old "name in English" / "description in English" boxes are gone (old data keeps working: the previous English text is still used for `lang=en`).
* **Many languages.** English and Spanish are built in. The platform admin (System tab -> Languages) generates any of 15 more (French, German, Italian, Portuguese, Dutch, Turkish, Russian, Arabic, Urdu, Hindi, Bengali, Indonesian, Chinese, Japanese, Korean) with one click: the interface texts are translated once and stored in the database (`uitext`), so they work without the provider afterwards. Arabic and Urdu switch the page to right-to-left. Only ready languages appear in signup/Settings.
* **Provider**: set `GEMINI_API_KEY` (free, from aistudio.google.com/apikey) or `ANTHROPIC_API_KEY` (or `DEEPL_API_KEY`, `GOOGLE_TRANSLATE_API_KEY`, `LIBRETRANSLATE_URL`). Without one, nothing breaks: original text is shown and Generate is disabled with an explanation.
* Not covered: PDF receipts / day-report PDFs are only Spanish or English (PDF font limits); the invoice module stays Spain-specific.
* Machine translation is good, not perfect: owners can re-word the original and it is translated again.

### v1.5.1 - Gemini key pool (platform admin -> System -> Automatic translation)
Add several Gemini keys (stored encrypted), pick the model + a backup model, set a daily limit per key. Requests go to the least-used key; a key that hits 429 pauses by itself (70 s, or until Google's daily reset) and the next takes over; a bad key (400/401/403) pauses 6 h. Owners do nothing. New dependency: `cryptography`. Changing `SECRET_KEY` makes stored keys unreadable (add them again).

### v1.5.2 - CSV / ZIP menu import + mobile fixes
Admin -> Menu tab -> "Import menu from a file": download the template (or your current menu), fill it in Excel/Google Sheets, upload the .csv. Columns: `category, name, description, price, prep_minutes, available, allergens, size_cm, image, options`. `image` = direct link (http/https; public addresses only) or a file name inside a .zip that also contains menu.csv. `options` = `Group (required, multi): Option:price; Option:price | Next group: ...`. Existing dishes (same category + name) are updated. A check step shows errors before anything is saved; rows with errors are skipped, bad pictures only produce a warning. Limits: 500 dishes, CSV 2 MB, upload 15 MB, pictures 1 MB each. Mobile: rows/tables no longer overflow the screen (audited at 390 px on every admin tab).

### v1.5.3 - any CSV + pictures + weekly-menu QR
* **Any CSV layout**: if the columns are not our template's, Gemini reads only the header and a few sample rows (never the whole file) and says which column is name / price / category / picture...; the check screen shows what it detected before anything is saved. Needs a Gemini key (Platform admin -> System). Limit: 15 AI-read imports per day per owner. Without a key the template format still works.
* **Pictures**: link column (auto-detected), ZIP (CSV + photos; photos are matched to dishes by file name even when the CSV has no image column), or the "Add pictures" button: pick many photos, they are shrunk on the phone and assigned to dishes by file name (chicken-karahi.jpg -> Chicken karahi). Note: chatbot-made CSVs usually contain invented picture links; use the ZIP / Add pictures route for real photos.
* The old manual "bulk add" box at the bottom of the Menu tab was removed (the API endpoint is still there).
* **Weekly menu QR** (Menu tab -> Weekly menu): `/r/<slug>/weekly` shows only the weekly menu, day by day (today first); QR at `/r/<slug>/qr/weekly.svg`.

### v1.5.5 - Excel (.xlsx) import with the pictures inside the sheet
Upload the .xlsx itself (a CSV cannot contain pictures; "Save as CSV" drops them). Supported: pictures set to "Place in cell", floating pictures (matched to the dish by row), `=IMAGE("url")`, hyperlinks to pictures; photos > 1 MB are shrunk automatically (max 1280 px). Header row can be anywhere in the first 12 rows; headers are matched loosely ("Item Name", "Price (Rs)", "Photo"...). Messy values are accepted: "Rs. 1,250/-", "15 mins", "Out of stock"; too-long names/descriptions are shortened (warning); repeated dishes are skipped (warning); only rows without a name or price are errors. New dependencies: openpyxl, pillow, defusedxml.

## v1.5.6 — Excel menus with sections
Files like "title rows + one table per section (Pizzas, Kebab...) with its own header" now import fully: section titles become categories, repeated headers are skipped, several price columns ("Normal / Doble", "Mediana 32 cm / Familiar 50 cm") become a required "Size" option group, and floating or in-cell pictures are attached to their row. Upload the .xlsx itself (a CSV export drops the pictures).

## v1.5.7 — Basic vs Pro
New plan features (each can be switched per plan by the platform admin): 3D/AR, delivery, reservations, dish star ratings, multiple branches, Excel/CSV import. Basic = menu, orders, kitchen, cash closing, invoices. Pro = everything. Enforced on the server and hidden from customers; existing databases get the new ticks automatically at startup (Basic: Pro-only features off). `/pricing` now has a full comparison table.

### v1.5.8
- Pricing page, home page and the owner's subscription block show the full A-to-Z feature table per plan (`planCompare()` in common.js).
- Platform admin can force-delete a restaurant that has invoices/payments (extra confirmation, logged). Without it the delete is still refused.
- Platform admin > Plans: all 11 features have a toggle per plan (changes apply at once to every restaurant on that plan).

### v1.6.0 — optional WiFi QR
Settings > WiFi: name, password, security, hidden. When enabled, every card in Tables shows two QR codes: "1 · Join WiFi" and "2 · Open the menu". The WiFi QR is created only for the owner (`/api/r/{slug}/owner/wifi-qr.svg`, needs login) and the password is never in a public page. A single QR cannot both join WiFi and open a website; for auto-opening the menu after joining, set a captive portal / redirect on the router.
Migration 0014 adds the columns.

## v1.7.0 — Delivery riders, live tracking, online payment

- **New role `rider`** (Team tab → Rider). Pro plan only (needs the `delivery` feature). A rider sees only the orders assigned to him at `/r/<slug>/rider`.
- **Customer** (delivery order from the restaurant's QR/link): name, phone, address, optional **GPS pin** ("Share my location"), pay **cash on delivery** or **online (card, Stripe)**.
- **Owner / cashier** → new **Delivery** tab: all delivery orders, assign / unassign a rider, mark delivered by hand, map with riders and customers. Online-paid orders can only be assigned once paid, and the kitchen does not see them until they are paid.
- **Rider page**: Call, Navigate (opens Google Maps), sets his own travel time, "Picked up" (only when the kitchen marked it ready), "Delivered". His phone shares its live position (only while he has active orders and the page is open).
- **Customer tracking**: kitchen time + rider time (his own estimate, or 15 min by default), live map (customer, restaurant, rider) once the rider picked it up, then "Did you receive your order?" (Yes / There is a problem). A reported problem shows in red in the Delivery tab. COD orders are marked paid when the rider presses Delivered. Reviews open as before.
- **Stripe**: each restaurant pastes its own secret key in Delivery → Delivery settings (stored encrypted with `SECRET`, like the Gemini keys). Checkout page by Stripe; the server verifies the payment and the amount before marking the order paid. No webhook needed. Unpaid online orders are cancelled after 45 min.
- **Maps**: Leaflet (bundled in `static/vendor/leaflet`) + OpenStreetMap tiles. No API key. CSP `img-src` allows `https://*.tile.openstreetmap.org`; `Permissions-Policy` allows geolocation for the site.
- Migration `0015_riders`. New files: `app/delivery.py`, `static/rider.html`, `static/delivery.js`, `static/delivery-admin.js`. Service worker cache `starops-v7`. Tests: 26 (SQLite and PostgreSQL).
- Limits: a web page cannot track in the background — the rider must keep the page open (screen on). A native app would be needed for real background tracking. OpenStreetMap's public tile server is for light use; for many restaurants switch to a paid tile provider.
- v1.7.1: map tiles now send the site as Referer (`referrerPolicy: "origin"`), which OpenStreetMap requires (the global `Referrer-Policy: same-origin` header made it answer 403 "Access blocked"); rider "Picked up" button text colour fixed (CSS class clash with `.big`); service worker cache `starops-v8`.

- v1.7.2: branding. The company behind the system is **BM Technologies**: shown in the home page header and footer, pricing and sign-up footers, a small "Powered by BM Technologies" line on the customer menu and on the owner, kitchen, waiter and rider panels, the e-mail sender name (`MAIL_FROM_NAME`, default "StarOps by BM Technologies") and the Stripe plan name. Restaurant invoices and receipts do not carry it.
- v1.7.2 fixes: the kitchen shows the rider's name instead of a "Delivered" button on a delivery order that has a rider; the waiter's "Ready to serve" list no longer includes delivery orders.
- Team list showed "undefined" as role for riders; now shows Rider (delivery). Service worker cache bumped to v11.
