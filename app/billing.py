"""Suscripciones: planes, estado efectivo, pagos (manual / enlace / Stripe), avisos de vencimiento."""
import hashlib, hmac, json, os, threading, time
from calendar import monthrange
from datetime import datetime, timedelta
import httpx
from sqlmodel import Session, select
from .db import engine
from .models import Plan, Restaurant, SubPayment, PlatformLog, PlatformAccount, User, Setting, now
GRACE_DAYS = int(os.getenv("GRACE_DAYS", "3"))
FEATURES = ["invoices", "team_roles", "table_alerts", "cash_close", "weekly_menu", "ar_3d", "delivery", "reservations", "reviews", "branches", "menu_import"]
PRO_ONLY = ("team_roles", "table_alerts", "weekly_menu", "ar_3d", "delivery", "reservations", "reviews", "branches", "menu_import")
ALL = {f: True for f in FEATURES}
DEFAULT_PLANS = [
    dict(code="trial", name="Trial", description="30 dias para probarlo todo", trial_days=30, max_tables=20, max_staff=5, features=ALL, public=1, sort=0),
    dict(code="basic", name="Basic", description="Carta, pedidos y cocina", price_month_cents=1900, price_year_cents=19000, max_tables=15, max_staff=4, features={f: f not in PRO_ONLY for f in FEATURES}, sort=1),
    dict(code="pro", name="Pro", description="Todo incluido", price_month_cents=3900, price_year_cents=39000, max_tables=40, max_staff=15, features=ALL, sort=2),
    dict(code="branch", name="Extra branch", description="Additional branch of an existing restaurant", price_month_cents=900, price_year_cents=9000, max_tables=40, max_staff=15, features=ALL, public=0, sort=8),
    dict(code="demo", name="Demo (interno)", description="Sin limites, solo para demos", max_tables=500, max_staff=100, features=ALL, public=0, sort=9)]
def sync_plan_features(db):
    """Instalaciones anteriores: anade las funciones nuevas a cada plan (sin tocar lo que el admin ya haya cambiado)."""
    for p in db.exec(select(Plan)).all():
        d = json.loads(p.features_json or "{}"); base = next((x for x in DEFAULT_PLANS if x["code"] == p.code), None)
        miss = [f for f in FEATURES if f not in d]
        if miss:
            for f in miss: d[f] = bool(base["features"].get(f, True)) if base else True
            p.features_json = json.dumps(d); db.add(p)
    db.commit()
def seed_plans(db):
    if db.exec(select(Plan)).first():
        sync_plan_features(db)  # instalaciones anteriores: anadir el plan de sede adicional
        if not db.exec(select(Plan).where(Plan.code == "branch")).first():
            p = next(x for x in DEFAULT_PLANS if x["code"] == "branch"); d = dict(p); f = d.pop("features"); db.add(Plan(features_json=json.dumps(f), **d)); db.commit()
        return
    for p in DEFAULT_PLANS:
        d = dict(p); f = d.pop("features"); db.add(Plan(features_json=json.dumps(f), **d))
    db.commit()
def add_months(d, n):
    y, mo = d.year + (d.month - 1 + n) // 12, (d.month - 1 + n) % 12 + 1
    return d.replace(year=y, month=mo, day=min(d.day, monthrange(y, mo)[1]))
def effective_status(r):
    if r.status in ("suspended", "cancelled", "pending", "blocked") or r.valid_until is None: return r.status
    n = now()
    if n <= r.valid_until: return r.status
    return "past_due" if n <= r.valid_until + timedelta(days=GRACE_DAYS) else "expired"
LOCKED = ("pending", "blocked")  # sin aprobacion del admin del software nadie entra
def is_active(r): return effective_status(r) in ("trial", "active", "past_due")
def plan_of(db, code): return db.exec(select(Plan).where(Plan.code == code)).first()
def features(db, r):
    p = plan_of(db, r.plan)
    if not p: return dict(ALL)
    d = json.loads(p.features_json or "{}"); return {f: bool(d.get(f, True)) for f in FEATURES}
def apply_plan(r, p): r.plan = p.code; r.max_tables = p.max_tables; r.max_staff = p.max_staff
def price_cents(r, p, cycle=None):
    base = p.price_year_cents if (cycle or r.billing_cycle) == "year" else p.price_month_cents
    return round(base * (100 - r.discount_pct) / 100)
def mrr_cents(db, r):
    p = plan_of(db, r.plan)
    if not p or effective_status(r) not in ("active", "past_due"): return 0
    return round((p.price_year_cents / 12 if r.billing_cycle == "year" else p.price_month_cents) * (100 - r.discount_pct) / 100)
def log(db, action, rid=None, detail=""):
    db.add(PlatformLog(action=action, restaurant_id=rid, detail=detail)); db.commit()
def record_payment(db, r, amount, method, months, plan_code="", reference="", note=""):
    base = max(now(), r.valid_until or now()); new = add_months(base, months) if months else r.valid_until
    if months: r.valid_until = new
    if r.status not in LOCKED: r.status = "active"  # un pago nunca sustituye a la aprobacion
    if months >= 12: r.billing_cycle = "year"
    elif months >= 1: r.billing_cycle = "month"
    agent = db.get(PlatformAccount, r.agent_id) if r.agent_id else None
    cur = db.get(Setting, "billing_currency"); p = SubPayment(restaurant_id=r.id, currency=cur.value if cur else os.getenv("BILLING_CURRENCY", "USD"), amount_cents=amount, method=method, plan_code=plan_code or r.plan, months=months, reference=reference, note=note, period_end=new,
                   agent_id=agent.id if agent else None, commission_cents=round(amount * agent.commission_pct / 100) if agent else 0)
    db.add(r); db.add(p); db.commit(); db.refresh(p)
    log(db, "payment", r.id, f"{amount} {method} +{months}m"); return p
# ---------------- Stripe (opcional) ----------------
def stripe_on(): return bool(os.getenv("STRIPE_SECRET_KEY"))
def stripe_post(path, data):
    x = httpx.post(f"https://api.stripe.com/v1/{path}", data=data, auth=(os.getenv("STRIPE_SECRET_KEY", ""), ""), timeout=20); x.raise_for_status(); return x.json()
def stripe_checkout(r, p, cycle, base):
    d = {"mode": "subscription", "success_url": f"{base}/r/{r.slug}/admin#set", "cancel_url": f"{base}/r/{r.slug}/admin#set", "client_reference_id": str(r.id), "line_items[0][quantity]": "1",
         "line_items[0][price_data][currency]": "eur", "line_items[0][price_data][unit_amount]": str(price_cents(r, p, cycle)), "line_items[0][price_data][recurring][interval]": "year" if cycle == "year" else "month",
         "line_items[0][price_data][product_data][name]": f"StarOps {p.name} (BM Technologies)", "metadata[restaurant_id]": str(r.id), "metadata[plan]": p.code, "metadata[cycle]": cycle,
         "subscription_data[metadata][restaurant_id]": str(r.id), "subscription_data[metadata][plan]": p.code, "subscription_data[metadata][cycle]": cycle}
    if r.stripe_customer_id: d["customer"] = r.stripe_customer_id
    elif r.billing_email: d["customer_email"] = r.billing_email
    return stripe_post("checkout/sessions", d)["url"]
def stripe_portal(r, base): return stripe_post("billing_portal/sessions", {"customer": r.stripe_customer_id, "return_url": f"{base}/r/{r.slug}/admin#set"})["url"]
def stripe_cancel(r, flag): stripe_post(f"subscriptions/{r.stripe_subscription_id}", {"cancel_at_period_end": "true" if flag else "false"})
def verify_stripe(payload, header, secret, tol=300):
    try:
        parts = dict(p.split("=", 1) for p in header.split(",")); t = parts["t"]
        if abs(time.time() - int(t)) > tol: return False
        return any(hmac.compare_digest(hmac.new(secret.encode(), f"{t}.".encode() + payload, hashlib.sha256).hexdigest(), v) for k, v in [x.split("=", 1) for x in header.split(",")] if k == "v1")
    except Exception: return False
def handle_stripe_event(db, ev):
    eid, t, o = ev.get("id", ""), ev.get("type", ""), (ev.get("data") or {}).get("object") or {}
    if eid and db.exec(select(PlatformLog).where(PlatformLog.action == "stripe:" + eid)).first(): return "duplicate"
    md = o.get("metadata") or (o.get("subscription_details") or {}).get("metadata") or {}; rid = md.get("restaurant_id") or o.get("client_reference_id"); r = db.get(Restaurant, int(rid)) if rid else None
    if not r and o.get("subscription"): r = db.exec(select(Restaurant).where(Restaurant.stripe_subscription_id == o["subscription"])).first()
    if not r and o.get("customer"): r = db.exec(select(Restaurant).where(Restaurant.stripe_customer_id == o["customer"])).first()
    res = "ignored"
    if r:
        if t == "checkout.session.completed":
            r.stripe_customer_id = o.get("customer") or r.stripe_customer_id; r.stripe_subscription_id = o.get("subscription") or r.stripe_subscription_id
            p = plan_of(db, md.get("plan", ""))
            if p: apply_plan(r, p)
            if md.get("cycle") in ("month", "year"): r.billing_cycle = md["cycle"]
            db.add(r); db.commit(); res = "linked"
        elif t == "invoice.paid" and (o.get("amount_paid") or 0) > 0:
            interval = (((o.get("lines") or {}).get("data") or [{}])[0].get("price") or {}).get("recurring", {}).get("interval") or ("year" if r.billing_cycle == "year" else "month")
            if not db.exec(select(SubPayment).where(SubPayment.reference == o.get("id", ""))).first():
                record_payment(db, r, o["amount_paid"], "stripe", 12 if interval == "year" else 1, md.get("plan", ""), o.get("id", ""), "invoice.paid"); res = "paid"
        elif t == "customer.subscription.deleted" and r.status not in LOCKED: r.status = "cancelled"; db.add(r); db.commit(); res = "cancelled"
        elif t == "customer.subscription.updated": r.cancel_at_period_end = 1 if o.get("cancel_at_period_end") else 0; db.add(r); db.commit(); res = "updated"
        elif t == "invoice.payment_failed": res = "payment_failed"
    log(db, "stripe:" + eid if eid else "stripe", r.id if r else None, f"{t} -> {res}"); return res
# ---------------- avisos ----------------
def run_reminders(db, send):
    sent = 0
    for r in db.exec(select(Restaurant)).all():
        if r.status not in ("trial", "active") or not r.valid_until: continue
        days = (r.valid_until.date() - now().date()).days
        if days not in (7, 3, 1, 0, -1, -3): continue
        key = f"{days}@{r.valid_until.date()}"
        if r.reminder_key == key: continue
        to = r.billing_email or next((u.username for u in db.exec(select(User).where(User.restaurant_id == r.id, User.role == "owner")).all() if "@" in u.username), "")
        if not to: continue
        when = r.valid_until.date().isoformat(); late = days < 0
        subj = f"{r.name}: " + ("tu suscripcion ha vencido / your subscription expired" if late else f"tu suscripcion vence el {when} / your subscription ends {when}")
        body = f"Hola,\nTu suscripcion de {r.name} " + (f"vencio el {when}." if late else f"vence el {when} (en {days} dias).") + "\nPuedes renovarla en Ajustes > Suscripcion.\n\nHello,\nYour subscription for " + r.name + (f" expired on {when}." if late else f" ends on {when} ({days} days left).") + "\nRenew it in Settings > Subscription."
        try: send(to, subj, body, None, ""); r.reminder_key = key; db.add(r); db.commit(); sent += 1
        except Exception: db.rollback()
    return sent
def start_scheduler(send):
    if os.getenv("BILLING_AUTO", "1") != "1": return
    def loop():
        while True:
            try:
                with Session(engine) as db: run_reminders(db, send)
            except Exception: pass
            time.sleep(6 * 3600)
    threading.Thread(target=loop, daemon=True).start()
