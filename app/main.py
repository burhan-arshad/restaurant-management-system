import asyncio, csv, io, math, smtplib, os, types, re, json, unicodedata, hmac, hashlib, secrets, time, collections
from datetime import datetime, timedelta
from pathlib import Path
import jwt, segno
from email.message import EmailMessage
from alembic import command
from alembic.config import Config
from starlette.websockets import WebSocketState
from fastapi import FastAPI, Depends, HTTPException, Request, BackgroundTasks, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from fpdf import FPDF
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select, func
from .db import engine, get_db
from . import fiscal, twofa, billing, storage, console, mailer, langs, translate, backup as bk
from .security import SECRET, HITS, hp, vp, fake_vp, weak_password, temp_password, pw_mark, make_token, limit, check_lock, failed, csv_safe, Guard
from .console import plan_dict, use_recovery
from .models import Restaurant, User, Category, Item, Order, OrderLine, OptionGroup, Option, DiningTable, BusinessDay, Expense, TableAlert, Invoice, Plan, SubPayment, WeeklyMenuItem, PaymentProof, Review, Reservation, Org, now

ROOT = Path(__file__).resolve().parent.parent

_PAGES = {}
def page(request: Request, name: str, slug: str = ""):
    """HTML con el nonce de esta peticion en cada <script>: sin 'unsafe-inline' en la CSP, un XSS no puede ejecutar codigo."""
    f = ROOT / "static" / name; m = f.stat().st_mtime
    if _PAGES.get(name, (0,))[0] != m: _PAGES[name] = (m, f.read_text(encoding="utf-8"))
    html = re.sub(r"<script(?=[\s>])", '<script nonce="' + request.scope.get("csp_nonce", "") + '"', _PAGES[name][1])
    code = langs.pick(request)  # sin restaurante (inicio, registro, precios): idioma del navegador
    if slug:  # el personal usa el idioma del restaurante; el cliente que mira la carta, el de su navegador si esta disponible
        with Session(engine) as db: r = db.exec(select(Restaurant).where(Restaurant.slug == slug)).first()
        code = (langs.pick(request, r.language) if name == "index.html" else r.language) if r else "en"
    tags = langs.lang_tags(code).replace("<script ", '<script nonce="' + request.scope.get("csp_nonce", "") + '" ')
    html = html.replace("<head>", "<head>" + tags, 1)
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

def rest(slug: str, db=Depends(get_db)):
    r = db.exec(select(Restaurant).where(Restaurant.slug == slug)).first()
    if not r: raise HTTPException(404, "Restaurante no encontrado")
    return r
def token_user(token, r, db):  # el token no basta: el usuario debe seguir existiendo EN ESTE restaurante, con el mismo rol y contrasena
    try: p = jwt.decode(token, SECRET, algorithms=["HS256"])
    except Exception: return None
    if p.get("rid") != r.id or r.status in billing.LOCKED: return None
    u = db.get(User, p.get("uid") or 0)
    if not u or u.restaurant_id != r.id or u.role != p.get("role") or p.get("pv") != pw_mark(u): return None
    return u
def staff(*roles):
    def dep(request: Request, r=Depends(rest), db=Depends(get_db)):
        u = token_user(request.headers.get("authorization", "")[7:], r, db)
        if not u: raise HTTPException(401, "auth")
        if u.role not in roles: raise HTTPException(403, "forbidden")
        if u.role != "owner" and not billing.is_active(r): raise HTTPException(403, "Suscripcion inactiva")
        return r
    return dep
def me_dep(request: Request, r=Depends(rest), db=Depends(get_db)):
    u = token_user(request.headers.get("authorization", "")[7:], r, db)
    if not u: raise HTTPException(401, "auth")
    return r, u
anyStaff, owner, ops, floor_ = staff("owner", "kitchen", "waiter", "cashier"), staff("owner"), staff("owner", "cashier"), staff("owner", "cashier", "waiter")

class Hub:  # websockets en memoria (1 instancia). Para varias instancias: Redis pub/sub
    def __init__(s): s.t = collections.defaultdict(set)
    async def pub(s, key):
        for ws in list(s.t[key]):
            try: await ws.send_text("1")
            except Exception: s.t[key].discard(ws)
hub = Hub()

class LineIn(BaseModel): item_id: int; qty: int = Field(ge=1, le=20); options: list[int] = Field(default_factory=list, max_length=20)
class OrderIn(BaseModel):
    channel: str = Field(pattern="^(table|takeaway|delivery)$"); table_no: str = Field("", max_length=10)
    phone: str = Field("", max_length=30); address: str = Field("", max_length=250); request_id: str = Field("", pattern=r"^[A-Za-z0-9_-]{0,40}$")
    customer_name: str = Field(min_length=1, max_length=40); note: str = Field("", max_length=200); tip_cents: int = Field(0, ge=0, le=100_000_000)
    payment_method: str = Field("cash", pattern="^(cash|card_counter|online)$"); lat: float | None = Field(None, ge=-90, le=90); lng: float | None = Field(None, ge=-180, le=180)
    lines: list[LineIn] = Field(min_length=1, max_length=30)
class LoginIn(BaseModel): username: str = Field(max_length=40); password: str = Field(max_length=100); code: str = Field("", max_length=20)
class ItemIn(BaseModel):
    category_id: int; name: str = Field(min_length=1, max_length=80); description: str = Field("", max_length=300)
    price_cents: int = Field(ge=0, le=100_000_000); available: bool = True
    name_en: str | None = Field(None, max_length=80); description_en: str | None = Field(None, max_length=300); prep_minutes: int = Field(8, ge=1, le=120)
    model: str | None = Field(None, pattern="^[a-z0-9_-]{1,80}$"); size_cm: int | None = Field(None, ge=1, le=100); allergens: str = Field("", max_length=80, pattern=r"^[^<>\"'&`]*$")
class ItemPatch(BaseModel):
    prep_minutes: int | None = Field(None, ge=1, le=120)
    name_en: str | None = Field(None, max_length=80); description_en: str | None = Field(None, max_length=300)
    name: str | None = Field(None, min_length=1, max_length=80); description: str | None = Field(None, max_length=300)
    price_cents: int | None = Field(None, ge=0, le=100_000_000); available: bool | None = None
class CatIn(BaseModel): name: str = Field(min_length=1, max_length=60); name_en: str | None = Field(None, max_length=60); sort: int = 0
class CatPatch(BaseModel): name: str | None = Field(None, min_length=1, max_length=60); name_en: str | None = Field(None, max_length=60)
class OptIn(BaseModel): name: str = Field(min_length=1, max_length=40); name_en: str | None = Field(None, max_length=40); price_cents: int = Field(0, ge=0, le=10_000_000)
class GroupIn(BaseModel): name: str = Field(min_length=1, max_length=40); name_en: str | None = Field(None, max_length=40); required: bool = False; multi: bool = False; options: list[OptIn] = Field(min_length=1, max_length=20)
class SignupIn(BaseModel):
    restaurant_name: str = Field(min_length=2, max_length=60); email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=120)
    password: str = Field(min_length=8, max_length=100); tables: int = Field(10, ge=0, le=50)
    currency: str = Field(pattern="^[A-Z]{3}$"); timezone: str = Field("UTC", max_length=60); language: str = Field("en", pattern="^[a-z]{2}$")
    contact_name: str = Field("", max_length=60); phone: str = Field("", max_length=30); city: str = Field("", max_length=60); agent_code: str = Field("", max_length=20)
class StaffIn(BaseModel):
    username: str = Field(min_length=3, max_length=60, pattern=r"^[A-Za-z0-9_.-]+$"); password: str = Field(min_length=8, max_length=100); role: str = Field(pattern="^(cashier|waiter|kitchen|rider)$")
class PwIn(BaseModel): password: str = Field(min_length=8, max_length=100)
class DayOpenIn(BaseModel): opening_cash_cents: int = Field(0, ge=0, le=10_000_000)
class DayCloseIn(BaseModel): counted_cash_cents: int = Field(ge=0, le=10_000_000); notes: str = Field("", max_length=300); force: bool = False
class ExpenseIn(BaseModel): description: str = Field(min_length=1, max_length=80); amount_cents: int = Field(gt=0, le=10_000_000); method: str = Field("cash", pattern="^(cash|other)$")
class EmailIn(BaseModel): to: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=120); lang: str = Field("es", pattern="^(es|en)$")
class AlertIn(BaseModel): table_no: str = Field(max_length=10); reason: str = Field("help", pattern="^(help|bill|other)$")
class SettingsIn(BaseModel): extra_item_pct: int = Field(ge=0, le=100)
class FiscalIn(BaseModel): legal_name: str = Field(min_length=2, max_length=120); nif: str = Field(max_length=15); address: str = Field(min_length=5, max_length=200); vat_pct: int = Field(10, ge=0, le=21)
class CodeIn(BaseModel): code: str = Field(max_length=20)
class DisableIn(BaseModel): password: str = Field(max_length=100); code: str = Field(max_length=20)
class RectifyIn(BaseModel): reason: str = Field(min_length=3, max_length=200)
class LinesIn(BaseModel): lines: list[LineIn] = Field(min_length=1, max_length=30)
class BackupMailIn(BaseModel): email: str = Field("", pattern=r"^$|^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=120)
class TablesIn(BaseModel): count: int = Field(ge=0, le=200)
class StatusIn(BaseModel): status: str = Field(pattern="^(new|preparing|ready|done|cancelled)$")
class OwnerOrderIn(BaseModel):
    status: str | None = Field(None, pattern="^(new|preparing|ready|done|cancelled)$"); paid: bool | None = None
    tip_cents: int | None = Field(None, ge=0, le=100_000_000); payment_method: str | None = Field(None, pattern="^(cash|card_counter)$")

PROD = os.getenv("ENV") == "production"
app = FastAPI(title="StarOps", docs_url=None if PROD else "/docs", redoc_url=None, openapi_url=None if PROD else "/openapi.json")
@app.exception_handler(RecursionError)
async def _too_deep(request, exc): return JSONResponse({"detail": "bad_request"}, status_code=400)  # JSON absurdamente anidado: error limpio, no 500
@app.exception_handler(json.JSONDecodeError)
async def _bad_json(request, exc): return JSONResponse({"detail": "bad_request"}, status_code=400)
app.add_middleware(Guard)

def add_group(db, r, item, name, opts, required=False, multi=False, name_en=None):
    g = OptionGroup(restaurant_id=r.id, item_id=item.id, name=name, name_en=name_en, required=required, multi=multi); db.add(g); db.commit(); db.refresh(g)
    for o in opts: db.add(Option(group_id=g.id, name=o[0], price_cents=round(o[1] * 100), name_en=o[2] if len(o) > 2 else None))
    db.commit()

def seed(db):
    r = Restaurant(slug="star-kebab", name="Star Kebab", plan="demo", language="es", currency="EUR", timezone="Europe/Madrid", created_at=now()); db.add(r); db.commit(); db.refresh(r)
    opw, kpw = os.getenv("OWNER_PASSWORD"), os.getenv("KITCHEN_PASSWORD")
    if PROD:  # en produccion jamas una clave publica conocida (admin123 / cocina123): o la defines tu, o se genera una al azar
        opw, kpw = opw or temp_password(), kpw or temp_password()
        print(f"[seed] demo restaurant star-kebab -> owner: {opw}  cocina: {kpw}  (guardalas ahora; no se vuelven a mostrar)", flush=True)
    db.add(User(restaurant_id=r.id, username="owner", password_hash=hp(opw or "admin123"), role="owner"))
    db.add(User(restaurant_id=r.id, username="cocina", password_hash=hp(kpw or "cocina123"), role="kitchen"))
    for n in range(1, 11): db.add(DiningTable(restaurant_id=r.id, number=n))
    def cat(n, en, s): c = Category(restaurant_id=r.id, name=n, name_en=en, sort=s); db.add(c); db.commit(); db.refresh(c); return c
    def item(c, **k): i = Item(restaurant_id=r.id, category_id=c.id, **k); db.add(i); db.commit(); db.refresh(i); return i
    salsa = [("Yogur", 0, "Yogurt"), ("Picante", 0, "Spicy"), ("Mixta", 0, "Mixed")]; extras = [("Queso extra", .8, "Extra cheese"), ("Patatas dentro", 1, "Fries inside")]
    c = cat("Menús", "Combos", -1)
    m = item(c, name="Menú Kebap", name_en="Kebab combo", description="Kebap + acompañamiento + bebida.", description_en="Kebab + side + drink.", price_cents=950, prep_minutes=12, allergens="gluten,lacteos")
    add_group(db, r, m, "Kebap", [("Kebap de ternera", 0, "Beef kebab"), ("Kebap de pollo", 0, "Chicken kebab"), ("Kebap mixto", 0, "Mixed kebab")], required=True, name_en="Kebab")
    add_group(db, r, m, "Acompañamiento", [("Patatas", 0, "Fries"), ("Ensalada", 0, "Salad")], required=True, name_en="Side")
    add_group(db, r, m, "Bebida", [("Cola", 0, "Cola"), ("Naranja", 0, "Orange"), ("Agua", 0, "Water"), ("Ayran", .3, "Ayran")], required=True, name_en="Drink")
    ME = {"ternera": "Beef", "pollo": "Chicken", "mixto": "Mixed"}
    for n, (cn, cen, mod, pre, pre_en, cm, prices, desc, desc_en) in enumerate([
            ("Döner Kebaps", "Doner Kebabs", "kebap", "Kebap de", "{} kebab", 22, (6.5, 6, 6.5), "Pan de pita, ensalada y salsa.", "Pita bread, salad and sauce."),
            ("Rollos", "Wraps", "rollo", "Rollo de", "{} wrap", 23, (6, 5.5, 6), "Pan fino, ensalada y salsa.", "Thin flatbread, salad and sauce."),
            ("Rollos XXL", "XXL Wraps", "rollo-xxl", "Rollo XXL de", "XXL {} wrap", 33, (8.5, 8, 8.5), "Ración doble.", "Double portion.")]):
        c = cat(cn, cen, n)
        for k, p in zip(ME, prices):
            i = item(c, name=f"{pre} {k}", name_en=pre_en.format(ME[k]), description=desc, description_en=desc_en, price_cents=round(p * 100), prep_minutes={"kebap": 8, "rollo": 7, "rollo-xxl": 10}[mod], model=f"{mod}-{k}", size_cm=cm, allergens="gluten,lacteos")
            add_group(db, r, i, "Salsa", salsa, required=True, name_en="Sauce"); add_group(db, r, i, "Extras", extras, multi=True, name_en="Extras")
    c = cat("Lahmacun", "Lahmacun", 3)
    for nm, en, p in (("Lahmacun", "Lahmacun", 5.5), ("Lahmacun con kebap", "Lahmacun with kebab", 7.5)): item(c, name=nm, name_en=en, price_cents=round(p * 100), prep_minutes=9, model="lahmacun", size_cm=30, allergens="gluten")
    c = cat("Hamburguesas", "Burgers", 4)
    for nm, en, p, mod in (("Hamburguesa de ternera", "Beef burger", 6.5, "hamburguesa-ternera"), ("Hamburguesa de pollo", "Chicken burger", 6, "hamburguesa-pollo")):
        i = item(c, name=nm, name_en=en, price_cents=round(p * 100), prep_minutes=10, model=mod, size_cm=11, allergens="gluten"); add_group(db, r, i, "Extras", [("Queso extra", .8, "Extra cheese"), ("Doble carne", 2.5, "Double meat")], multi=True, name_en="Extras")

def after_backup(files):  # envia la copia al email configurado por cada restaurante (si hay SMTP)
    with Session(engine) as db:
        for r in db.exec(select(Restaurant).where(Restaurant.backup_email != "")).all():
            name = next((f for f in files if re.fullmatch(re.escape(r.slug) + r"-\d{8}-\d{4}\.json\.gz", f)), None)
            try:
                if name: send_mail(r.backup_email, f"Backup {r.name}", "Copia de seguridad adjunta.", (bk.bdir() / name).read_bytes(), name, "gzip")
            except Exception: pass
@app.on_event("startup")
def startup():
    cfg = Config(str(ROOT / "alembic.ini")); cfg.set_main_option("script_location", str(ROOT / "migrations")); command.upgrade(cfg, "head")
    with Session(engine) as db:
        billing.seed_plans(db)
        console.ensure_admin(db)
        # el restaurante de ejemplo tiene contrasenas conocidas: nunca en produccion salvo que se pida
        if (not PROD or os.getenv("SEED_DEMO") == "1") and not db.exec(select(Restaurant)).first(): seed(db)
    bk.start_scheduler(after_backup); billing.start_scheduler(send_mail)

@app.get("/healthz")
def healthz(): return {"ok": True}

def weekly_days(db, r):
    days = [[] for _ in range(7)]
    for w in db.exec(select(WeeklyMenuItem).where(WeeklyMenuItem.restaurant_id == r.id).order_by(WeeklyMenuItem.weekday, WeeklyMenuItem.sort, WeeklyMenuItem.id)).all(): days[w.weekday].append(w.item_id)
    return days
def weekly_state(db, r):  # "hoy" segun la hora del restaurante (Europa/Madrid por defecto), no la del movil del cliente
    if not r.weekly_menu or not billing.features(db, r)["weekly_menu"]: return {"enabled": False}
    return {"enabled": True, "today": datetime.now(tz_of(r)).weekday(), "days": weekly_days(db, r)}
class WeeklyIn(BaseModel): enabled: bool; days: list[list[int]] = Field(min_length=7, max_length=7)
@app.get("/api/r/{slug}/menu")
def menu(lang: str = "", r=Depends(rest), db=Depends(get_db)):
    cats = db.exec(select(Category).where(Category.restaurant_id == r.id).order_by(Category.sort, Category.id)).all()
    items = db.exec(select(Item).where(Item.restaurant_id == r.id).order_by(Item.id)).all()
    gs = db.exec(select(OptionGroup).where(OptionGroup.restaurant_id == r.id).order_by(OptionGroup.sort, OptionGroup.id)).all()
    os_ = db.exec(select(Option).where(Option.group_id.in_([g.id for g in gs]))).all() if gs else []
    grp = lambda i: [{"id": g.id, "name": g.name, "name_en": g.name_en, "required": g.required, "multi": g.multi, "options": [o.model_dump(exclude={"group_id"}) for o in os_ if o.group_id == g.id]} for g in gs if g.item_id == i.id]
    rt = {x[0]: (round(float(x[1]), 1), x[2]) for x in db.exec(select(Review.item_id, func.avg(Review.rating), func.count(Review.id)).where(Review.restaurant_id == r.id).group_by(Review.item_id)).all()}
    fx = billing.features(db, r)
    info = {"name": r.name, "slug": r.slug, "extra_item_pct": r.extra_item_pct, "open": is_active(r), "features": fx, "currency": r.currency, "language": r.language, "logo": r.logo, "timezone": r.timezone,
            "delivery": {"on": bool(r.delivery_on) and fx["delivery"], "fee_cents": r.delivery_fee_cents, "min_cents": r.delivery_min_cents, "online": bool(r.stripe_on and r.stripe_key)}, "reservations": bool(r.reservations_on) and fx["reservations"], "paper_mm": r.paper_mm}
    return langs.localize(db, r, lang[:2].lower(), {"restaurant": info, "weekly": weekly_state(db, r), "categories": [{"id": c.id, "name": c.name, "name_en": c.name_en, "items": [{**i.model_dump(**({} if fx["ar_3d"] else {"exclude": {"model"}})), "rating": rt.get(i.id, (0, 0))[0] if fx["reviews"] else 0, "rating_n": rt.get(i.id, (0, 0))[1] if fx["reviews"] else 0, "groups": grp(i)} for i in items if i.category_id == c.id]} for c in cats]})

def eta_minutes(units, pct):  # el plato mas lento + un % del resto (se cocinan en paralelo)
    if not units: return 0
    m = max(units); return min(90, math.ceil(m + (sum(units) - m) * pct / 100))
def tz_of(r):
    try: return fiscal.ZoneInfo(r.timezone or "UTC")
    except Exception: return fiscal.ZoneInfo("UTC")
def local_today(r): return datetime.now(tz_of(r)).strftime("%Y-%m-%d")
def local_midnight(r):  # medianoche local del restaurante, como hora UTC sin zona (asi se guardan las fechas)
    n = datetime.now(tz_of(r)).replace(hour=0, minute=0, second=0, microsecond=0)
    return n.astimezone(fiscal.ZoneInfo("UTC")).replace(tzinfo=None)
def current_day(db, r): return db.exec(select(BusinessDay).where(BusinessDay.restaurant_id == r.id, BusinessDay.closed_at == None).order_by(BusinessDay.id.desc())).first()  # noqa: E711
def ensure_day(db, r):
    d = current_day(db, r)
    if not d: d = BusinessDay(restaurant_id=r.id, share_code=secrets.token_urlsafe(12)); db.add(d); db.commit(); db.refresh(d)
    return d
def since(db, r):  # sin dia abierto, "hoy" empieza al cerrar el ultimo dia (asi tras cerrar todo queda en cero)
    d = current_day(db, r)
    if d: return d, d.opened_at
    last = db.exec(select(BusinessDay).where(BusinessDay.restaurant_id == r.id).order_by(BusinessDay.id.desc())).first()
    return None, (last.closed_at if last and last.closed_at else local_midnight(r))
def set_status(o, status):
    o.status = status
    if status == "preparing" and not o.started_at: o.started_at = now()

is_active = billing.is_active
def need_active(r):
    if not is_active(r): raise HTTPException(402, "Restaurante no disponible")
def need_feat(db, r, name):
    if not billing.features(db, r).get(name, True): raise HTTPException(402, f"Tu plan no incluye esta funcion ({name})")
def build_lines(db, r, lines_in):
    ids = {l.item_id for l in lines_in}
    items = {i.id: i for i in db.exec(select(Item).where(Item.restaurant_id == r.id, Item.id.in_(ids)))}
    if len(items) != len(ids) or any(not i.available for i in items.values()): raise HTTPException(422, "Algun producto no esta disponible")
    gs = db.exec(select(OptionGroup).where(OptionGroup.item_id.in_(ids))).all()
    ob = {o.id: o for o in db.exec(select(Option).where(Option.group_id.in_([g.id for g in gs]))).all()} if gs else {}
    gb = {g.id: g for g in gs}; lines = []
    for l in lines_in:
        it = items[l.item_id]; chosen = [ob.get(i) for i in set(l.options)]; per = collections.Counter()
        if any(o is None or gb[o.group_id].item_id != it.id for o in chosen): raise HTTPException(422, "Opcion invalida")
        for o in chosen: per[o.group_id] += 1
        for g in gs:
            if g.item_id == it.id and ((g.required and not per[g.id]) or (not g.multi and per[g.id] > 1)): raise HTTPException(422, f"Elige una opcion en: {g.name}")
        lines.append((it, l.qty, it.price_cents + sum(o.price_cents for o in chosen), [{"id": o.id, "name": o.name, "name_en": o.name_en, "price_cents": o.price_cents} for o in chosen]))  # precios SIEMPRE desde la base de datos
    return lines, sum(u * q_ for _, q_, u, _ in lines)
def etaof(lines, r): return eta_minutes([it.prep_minutes for it, q_, _, _ in lines for _i in range(q_)], r.extra_item_pct)

@app.post("/api/r/{slug}/orders", status_code=201)
def create_order(body: OrderIn, request: Request, bg: BackgroundTasks, r=Depends(rest), db=Depends(get_db)):
    limit(request, f"order:{r.slug}", 20); need_active(r)
    if body.request_id:  # el mismo pedido reenviado (p. ej. tras perder la conexion) no se duplica
        dup = db.exec(select(Order).where(Order.restaurant_id == r.id, Order.request_id == body.request_id)).first()
        if dup: return {"number": dup.number, "track_code": dup.track_code, "total_cents": dup.total_cents, "eta_minutes": dup.eta_minutes}
    if not body.customer_name.strip(): raise HTTPException(422, "Nombre obligatorio")
    nums = {t.number for t in db.exec(select(DiningTable).where(DiningTable.restaurant_id == r.id))}
    if body.channel == "table" and (not body.table_no.strip().isdigit() or int(body.table_no) not in nums): raise HTTPException(422, "Mesa no valida")
    lines, subtotal = build_lines(db, r, body.lines)
    if body.tip_cents > subtotal: raise HTTPException(422, "Propina no valida")
    fee = 0
    if body.channel == "delivery":
        if not r.delivery_on or not billing.features(db, r)["delivery"]: raise HTTPException(422, "delivery_off")
        if len(body.phone.strip()) < 6 or len(body.address.strip()) < 5: raise HTTPException(422, "delivery_data")
        if subtotal < r.delivery_min_cents: raise HTTPException(422, "delivery_min")
        fee = r.delivery_fee_cents
    if body.payment_method == "online" and not (body.channel == "delivery" and r.stripe_on and r.stripe_key): raise HTTPException(422, "online_off")
    ensure_day(db, r); day = local_today(r); eta = etaof(lines, r)
    for _ in range(5):  # numero de pedido: unico por restaurante y dia, reintento si hay colision
        n = (db.exec(select(func.max(Order.number)).where(Order.restaurant_id == r.id, Order.day == day)).one() or 0) + 1
        o = Order(restaurant_id=r.id, day=day, number=n, track_code=secrets.token_urlsafe(6), channel=body.channel, table_no=body.table_no.strip(), customer_name=body.customer_name.strip(),
                  note=body.note.strip(), payment_method=body.payment_method, tip_cents=body.tip_cents, eta_minutes=eta, total_cents=subtotal + fee,
                  phone=body.phone.strip(), address=body.address.strip(), delivery_fee_cents=fee, request_id=body.request_id or None,
                  cust_lat=body.lat if body.channel == "delivery" else None, cust_lng=body.lng if body.channel == "delivery" else None)
        try: db.add(o); db.commit(); break
        except IntegrityError: db.rollback()
    else: raise HTTPException(503, "Intentalo de nuevo")
    db.refresh(o)
    for it, q_, u, op in lines: db.add(OrderLine(order_id=o.id, item_id=it.id, name=it.name, name_en=it.name_en, qty=q_, price_cents=u, options=json.dumps(op)))
    db.commit(); bg.add_task(hub.pub, f"k:{r.id}")
    return {"number": o.number, "track_code": o.track_code, "total_cents": o.total_cents, "eta_minutes": eta}

def replace_lines(db, r, o, lines_in, bg):
    lines, sub = build_lines(db, r, lines_in)
    for l in db.exec(select(OrderLine).where(OrderLine.order_id == o.id)).all(): db.delete(l)
    for it, q_, u, op in lines: db.add(OrderLine(order_id=o.id, item_id=it.id, name=it.name, name_en=it.name_en, qty=q_, price_cents=u, options=json.dumps(op)))
    o.total_cents = sub + o.delivery_fee_cents; o.tip_cents = min(o.tip_cents, sub); o.eta_minutes = etaof(lines, r); o.revision += 1; o.modified_at = now()
    db.add(o); db.commit(); bg.add_task(hub.pub, f"k:{r.id}"); bg.add_task(hub.pub, f"t:{o.track_code}")
@app.put("/api/r/{slug}/track/{code}/items")
def customer_modify(code: str, b: LinesIn, request: Request, bg: BackgroundTasks, r=Depends(rest), db=Depends(get_db)):
    limit(request, "modify", 12); need_active(r)
    o = db.exec(select(Order).where(Order.restaurant_id == r.id, Order.track_code == code)).first()
    if not o: raise HTTPException(404)
    if o.status != "new" or o.paid: raise HTTPException(409, "El pedido ya esta en preparacion")
    replace_lines(db, r, o, b.lines, bg); return {"ok": True, "eta_minutes": o.eta_minutes, "total_cents": o.total_cents}
@app.put("/api/r/{slug}/staff/orders/{oid}/items")
def staff_modify(oid: int, b: LinesIn, bg: BackgroundTasks, r=Depends(floor_), db=Depends(get_db)):
    o = db.get(Order, oid)
    if not o or o.restaurant_id != r.id: raise HTTPException(404)
    if o.paid or o.status in ("done", "cancelled"): raise HTTPException(409, "El pedido ya no se puede modificar")
    replace_lines(db, r, o, b.lines, bg); return {"ok": True, "eta_minutes": o.eta_minutes, "total_cents": o.total_cents}

def pack(o, lines): return {**o.model_dump(exclude={"restaurant_id", "stripe_session"}), "lines": [{"name": l.name, "name_en": l.name_en, "item_id": l.item_id, "option_ids": [x.get("id") for x in json.loads(l.options or "[]")], "qty": l.qty, "price_cents": l.price_cents, "options": [x["name"] for x in json.loads(l.options or "[]")], "options_en": [x.get("name_en") for x in json.loads(l.options or "[]")]} for l in lines if l.order_id == o.id]}
@app.get("/api/r/{slug}/track/{code}")
def track(code: str, r=Depends(rest), db=Depends(get_db)):
    o = db.exec(select(Order).where(Order.restaurant_id == r.id, Order.track_code == code)).first()
    if not o: raise HTTPException(404, "Pedido no encontrado")
    d = pack(o, db.exec(select(OrderLine).where(OrderLine.order_id == o.id)).all()); d.pop("id"); d.pop("request_id", None)
    d["reviews"] = {str(x.item_id): x.rating for x in db.exec(select(Review).where(Review.order_id == o.id)).all()}; d["can_review"] = o.status in ("ready", "done"); d["currency"] = r.currency
    from .delivery import track_extra
    return track_extra(db, r, o, d)

ROLE_PAGE = {"owner": "admin", "cashier": "admin", "waiter": "waiter", "kitchen": "kitchen", "rider": "rider"}
def finish_login(db, request, r, u, code):  # comun a los dos logins; la contrasena ya esta comprobada
    if r.status in billing.LOCKED: raise HTTPException(403, "pending_approval" if r.status == "pending" else "blocked")
    if u.role != "owner" and not is_active(r): raise HTTPException(403, "Suscripcion inactiva")
    if u.totp_enabled:
        if not code.strip(): raise HTTPException(401, "2fa_required")
        if not (twofa.totp_ok(u, code) or use_recovery(u, code)): failed(request, f"u:{u.id}"); raise HTTPException(401, "2fa_invalid")
    u.last_login = now(); db.add(u); db.commit()
    return {"token": make_token(r, u), "role": u.role, "slug": r.slug, "restaurant": r.name, "url": f"/r/{r.slug}/{ROLE_PAGE[u.role]}"}
@app.post("/api/r/{slug}/login")
def login(body: LoginIn, request: Request, r=Depends(rest), db=Depends(get_db)):
    limit(request, "login", 20)
    u = db.exec(select(User).where(User.restaurant_id == r.id, User.username == body.username)).first()
    if u: check_lock(request, f"u:{u.id}")
    if not u: fake_vp(body.password)  # mismo tiempo exista o no el usuario
    if not u or not vp(body.password, u.password_hash):
        if u: failed(request, f"u:{u.id}")
        raise HTTPException(401, "Usuario o contrasena incorrectos")
    return finish_login(db, request, r, u, body.code)

def find_accounts(db, ident, slug):
    """Dueno: su email. Equipo: usuario@codigo-del-restaurante. Nunca se busca un usuario de equipo en todos los restaurantes."""
    ident, slug = ident.strip().lower(), slug.strip().lower()
    def q(*w): return db.exec(select(User, Restaurant).join(Restaurant, User.restaurant_id == Restaurant.id).where(*w)).all()
    if slug:  # llega desde el enlace de un restaurante
        found = q(Restaurant.slug == slug, func.lower(User.username) == ident)
        if found: return found
    if "@" not in ident: return []
    found = q(User.role == "owner", func.lower(User.username) == ident)
    if found: return found
    name, _, code = ident.rpartition("@")
    return q(Restaurant.slug == code, func.lower(User.username) == name)
class CentralLoginIn(LoginIn): username: str = Field(max_length=130); restaurant: str = Field("", max_length=60)
@app.post("/api/login")
def central_login(body: CentralLoginIn, request: Request, db=Depends(get_db)):
    limit(request, "login", 20)
    acc = console.find_account(db, body.username)  # admin del software o agente
    found = find_accounts(db, body.username, body.restaurant)
    if acc and (vp(body.password, acc.password_hash) or not found): return console.account_login(db, request, acc, body.password, body.code)
    for u, _ in found: check_lock(request, f"u:{u.id}")
    ok = [(u, r) for u, r in found if vp(body.password, u.password_hash)]
    if not found and not acc: fake_vp(body.password)
    if not ok:
        for u, _ in found: failed(request, f"u:{u.id}")
        raise HTTPException(401, "Usuario o contrasena incorrectos")
    if len(ok) > 1:
        orgs = {r.org_id for _, r in ok}
        if len(orgs) == 1 and None not in orgs and all(u.role == "owner" for u, _ in ok): ok = sorted(ok, key=lambda x: x[1].id)[:1]  # dueno de varias sedes: entra en la principal
        else: raise HTTPException(409, "need_code")  # p. ej. copia restaurada: usar email@codigo
    u, r = ok[0]
    return finish_login(db, request, r, u, body.code)

@app.post("/api/signup", status_code=201)
def signup(b: SignupIn, request: Request, db=Depends(get_db)):
    limit(request, "signup", 5, 3600)
    code = b.agent_code.strip().upper(); ag = None
    if code:
        ag = db.exec(select(console.PlatformAccount).where(console.PlatformAccount.code == code, console.PlatformAccount.role == "agent", console.PlatformAccount.active == 1)).first()
        if not ag: raise HTTPException(422, "agent_code")
    if b.currency not in console.CURRENCIES: raise HTTPException(422, "currency")
    if weak_password(b.password, b.email, b.restaurant_name): raise HTTPException(422, "weak_password")
    r = console.new_restaurant(db, b.restaurant_name, b.email, hp(b.password), b.tables, ag.id if ag else None, b.contact_name, b.phone, b.city, b.currency, b.timezone, b.language)
    mailer.notify(b.email.strip().lower(), "We received your request / Recibimos tu solicitud", f"Hello {b.contact_name or ''},\nWe received your request for {r.name}. We will check your details and email you as soon as your account is active.\n\nThank you.")
    mailer.notify(os.getenv("ADMIN_EMAIL", console.DEFAULT_ADMIN), f"New restaurant request: {r.name}", f"{r.name}\n{b.email}\n{b.contact_name} {b.phone} {b.city}\nCurrency {b.currency}, time zone {b.timezone}\nApprove it in the software admin panel.")
    return {"slug": r.slug, "status": r.status}  # sin sesion: primero lo aprueba el admin del software

@app.post("/api/r/{slug}/track/{code}/cancel")
def cancel_order(code: str, bg: BackgroundTasks, r=Depends(rest), db=Depends(get_db)):
    o = db.exec(select(Order).where(Order.restaurant_id == r.id, Order.track_code == code)).first()
    if not o: raise HTTPException(404)
    if o.status != "new": raise HTTPException(409, "El pedido ya esta en preparacion")
    o.status = "cancelled"; db.add(o); db.commit(); bg.add_task(hub.pub, f"k:{r.id}"); bg.add_task(hub.pub, f"t:{o.track_code}"); return {"ok": True}

@app.get("/api/r/{slug}/staff/orders")
def staff_orders(r=Depends(anyStaff), db=Depends(get_db)):
    os_ = [o for o in db.exec(select(Order).where(Order.restaurant_id == r.id, Order.status.in_(["new", "preparing", "ready"])).order_by(Order.id)).all() if o.paid or o.payment_method != "online"]  # pago online pendiente: la cocina no cocina hasta que se cobre
    ls = db.exec(select(OrderLine).where(OrderLine.order_id.in_([o.id for o in os_]))).all() if os_ else []
    return [pack(o, ls) for o in os_]
@app.get("/api/r/{slug}/staff/orders/{oid}")
def staff_order(oid: int, r=Depends(anyStaff), db=Depends(get_db)):
    o = db.get(Order, oid)
    if not o or o.restaurant_id != r.id: raise HTTPException(404)
    return pack(o, db.exec(select(OrderLine).where(OrderLine.order_id == o.id)).all())
@app.patch("/api/r/{slug}/staff/orders/{oid}")
def staff_update(oid: int, body: StatusIn, bg: BackgroundTasks, r=Depends(anyStaff), db=Depends(get_db)):
    o = db.get(Order, oid)
    if not o or o.restaurant_id != r.id: raise HTTPException(404)
    if body.status == "done" and o.channel == "delivery" and o.rider_id and o.dstatus != "delivered": raise HTTPException(409, "rider_delivers")  # lo cierra el repartidor (o el cajero)
    set_status(o, body.status)
    db.add(o); db.commit(); bg.add_task(hub.pub, f"k:{r.id}"); bg.add_task(hub.pub, f"t:{o.track_code}"); return {"ok": True}

@app.get("/api/r/{slug}/tables")
def tables(r=Depends(rest), db=Depends(get_db)):
    return {"tables": sorted(t.number for t in db.exec(select(DiningTable).where(DiningTable.restaurant_id == r.id)))}
@app.get("/api/r/{slug}/owner/tables")
def owner_tables(r=Depends(owner), db=Depends(get_db)): return {**tables(r, db), "max": r.max_tables, "wifi": {"on": bool(r.wifi_on), "ssid": r.wifi_ssid}}
@app.put("/api/r/{slug}/owner/tables")
def set_tables(b: TablesIn, r=Depends(owner), db=Depends(get_db)):
    if b.count > r.max_tables: raise HTTPException(422, f"Tu plan permite hasta {r.max_tables} mesas")
    cur = {t.number: t for t in db.exec(select(DiningTable).where(DiningTable.restaurant_id == r.id))}
    for n in range(1, b.count + 1):
        if n not in cur: db.add(DiningTable(restaurant_id=r.id, number=n))
    for n, t in cur.items():
        if n > b.count: db.delete(t)
    db.commit(); return {"tables": list(range(1, b.count + 1)), "max": r.max_tables, "wifi": {"on": bool(r.wifi_on), "ssid": r.wifi_ssid}}

@app.get("/api/r/{slug}/owner/staff")
def staff_list(r=Depends(owner), db=Depends(get_db)):
    return [{"id": u.id, "username": u.username, "role": u.role} for u in db.exec(select(User).where(User.restaurant_id == r.id).order_by(User.id))]
@app.post("/api/r/{slug}/owner/staff", status_code=201)
def staff_add(b: StaffIn, r=Depends(owner), db=Depends(get_db)):
    if weak_password(b.password, b.username): raise HTTPException(422, "weak_password")
    if db.exec(select(User).where(User.restaurant_id == r.id, func.lower(User.username) == b.username.lower())).first(): raise HTTPException(409, "Ese usuario ya existe")
    team = db.exec(select(User).where(User.restaurant_id == r.id, User.role != "owner")).all()
    if b.role in ("cashier", "waiter"): need_feat(db, r, "team_roles")
    if b.role == "rider": need_feat(db, r, "delivery")
    if b.role == "cashier" and any(u.role == "cashier" for u in team): raise HTTPException(409, "Ya existe un cajero")
    if len(team) >= r.max_staff: raise HTTPException(422, f"Tu plan permite hasta {r.max_staff} cuentas de equipo")
    db.add(User(restaurant_id=r.id, username=b.username, password_hash=hp(b.password), role=b.role)); db.commit(); return {"ok": True}
def own_user(db, r, uid):
    u = db.get(User, uid)
    if not u or u.restaurant_id != r.id: raise HTTPException(404)
    return u
@app.delete("/api/r/{slug}/owner/staff/{uid}")
def staff_del(uid: int, r=Depends(owner), db=Depends(get_db)):
    u = own_user(db, r, uid)
    if u.role == "owner" and len(db.exec(select(User).where(User.restaurant_id == r.id, User.role == "owner")).all()) < 2: raise HTTPException(400, "Debe quedar un propietario")
    db.delete(u); db.commit(); return {"ok": True}
@app.post("/api/r/{slug}/owner/staff/{uid}/password")
def staff_pw(uid: int, b: PwIn, r=Depends(owner), db=Depends(get_db)):
    u = own_user(db, r, uid)
    if weak_password(b.password, u.username): raise HTTPException(422, "weak_password")
    u.password_hash = hp(b.password); db.add(u); db.commit(); return {"ok": True}

def day_report(db, r, start, end=None):
    end = end or now()
    os_ = db.exec(select(Order).where(Order.restaurant_id == r.id, Order.created_at >= start, Order.created_at <= end)).all(); live = [o for o in os_ if o.status != "cancelled"]
    ls = db.exec(select(OrderLine).where(OrderLine.order_id.in_([o.id for o in live]))).all() if live else []; top = collections.Counter()
    for l in ls: top[l.name] += l.qty
    paid = db.exec(select(Order).where(Order.restaurant_id == r.id, Order.paid == True, Order.paid_at >= start, Order.paid_at <= end)).all()  # noqa: E712
    cash = sum(o.total_cents + o.tip_cents for o in paid if o.payment_method == "cash"); card = sum(o.total_cents + o.tip_cents for o in paid if o.payment_method != "cash")
    ex = db.exec(select(Expense).where(Expense.restaurant_id == r.id, Expense.created_at >= start, Expense.created_at <= end).order_by(Expense.id)).all()
    unpaid = [o for o in live if not o.paid]
    return {"orders": len(live), "cancelled": len(os_) - len(live), "sales_cents": sum(o.total_cents for o in live), "tips_cents": sum(o.tip_cents for o in paid),
            "cash_cents": cash, "card_cents": card, "collected_cents": cash + card, "unpaid_cents": sum(o.total_cents + o.tip_cents for o in unpaid),
            "unpaid": [{"number": o.number, "where": f"T{o.table_no}" if o.channel == "table" else "TK", "name": o.customer_name, "amount_cents": o.total_cents + o.tip_cents} for o in unpaid],
            "expenses": [{"id": e.id, "description": e.description, "amount_cents": e.amount_cents, "method": e.method, "created_at": e.created_at.isoformat()} for e in ex],
            "expenses_cents": sum(e.amount_cents for e in ex), "expenses_cash_cents": sum(e.amount_cents for e in ex if e.method == "cash"), "net_cents": cash + card - sum(e.amount_cents for e in ex), "top": top.most_common(5)}
def day_snapshot(db, r, day, end=None):
    end = end or day.closed_at or now(); rep = day_report(db, r, day.opened_at, end); expected = day.opening_cash_cents + rep["cash_cents"] - rep["expenses_cash_cents"]
    return {"restaurant": {"name": r.name}, "currency": r.currency, "language": r.language, "opened_at": day.opened_at.isoformat(), "closed_at": end.isoformat(), "opening_cash_cents": day.opening_cash_cents, "expected_cash_cents": expected,
            "counted_cash_cents": day.counted_cash_cents, "difference_cents": None if day.counted_cash_cents is None else day.counted_cash_cents - expected, "notes": day.notes, **rep}
@app.get("/api/r/{slug}/owner/report")
def report(r=Depends(owner), db=Depends(get_db)):
    rep = day_report(db, r, since(db, r)[1])
    return {"orders": rep["orders"], "total_cents": rep["sales_cents"], "tips_cents": rep["tips_cents"], "paid_cents": rep["collected_cents"], "unpaid_cents": rep["unpaid_cents"], "top": rep["top"]}
@app.get("/api/r/{slug}/owner/day")
def day_state(r=Depends(owner), db=Depends(get_db)):
    d, start = since(db, r); cur = d or BusinessDay(restaurant_id=r.id, opened_at=start); return {"open": bool(d), **day_snapshot(db, r, cur, now())}
@app.post("/api/r/{slug}/owner/day/open", status_code=201)
def day_open(b: DayOpenIn, r=Depends(owner), db=Depends(get_db)):
    need_feat(db, r, "cash_close")
    if current_day(db, r): raise HTTPException(409, "Ya hay un dia abierto")
    d = BusinessDay(restaurant_id=r.id, opening_cash_cents=b.opening_cash_cents, share_code=secrets.token_urlsafe(12)); db.add(d); db.commit(); return {"id": d.id}
@app.post("/api/r/{slug}/owner/day/close")
def day_close(b: DayCloseIn, r=Depends(owner), db=Depends(get_db)):
    need_feat(db, r, "cash_close")
    d = current_day(db, r)
    if not d: raise HTTPException(409, "No hay un dia abierto")
    end = now(); rep = day_report(db, r, d.opened_at, end)
    if rep["unpaid"] and not b.force: raise HTTPException(409, f"unpaid:{len(rep['unpaid'])}")
    d.closed_at, d.counted_cash_cents, d.notes = end, b.counted_cash_cents, b.notes.strip(); db.add(d); db.commit()
    d.report_json = json.dumps(day_snapshot(db, r, d, end)); db.add(d); db.commit(); return {"id": d.id, "share_code": d.share_code}
@app.get("/api/r/{slug}/owner/days")
def days(r=Depends(owner), db=Depends(get_db)):
    out = []
    for d in db.exec(select(BusinessDay).where(BusinessDay.restaurant_id == r.id, BusinessDay.closed_at != None).order_by(BusinessDay.id.desc()).limit(30)).all():  # noqa: E711
        j = json.loads(d.report_json or "{}"); out.append({"id": d.id, "opened_at": j.get("opened_at"), "closed_at": j.get("closed_at"), "share_code": d.share_code, "sales_cents": j.get("sales_cents", 0), "collected_cents": j.get("collected_cents", 0), "expenses_cents": j.get("expenses_cents", 0), "difference_cents": j.get("difference_cents")})
    return out
@app.post("/api/r/{slug}/owner/expenses", status_code=201)
def expense_add(b: ExpenseIn, r=Depends(owner), db=Depends(get_db)):
    need_feat(db, r, "cash_close")
    ensure_day(db, r); e = Expense(restaurant_id=r.id, **b.model_dump()); db.add(e); db.commit(); return {"id": e.id}
@app.delete("/api/r/{slug}/owner/expenses/{eid}")
def expense_del(eid: int, r=Depends(owner), db=Depends(get_db)):
    e = db.get(Expense, eid)
    if not e or e.restaurant_id != r.id: raise HTTPException(404)
    db.delete(e); db.commit(); return {"ok": True}
@app.patch("/api/r/{slug}/owner/settings")
def settings(b: SettingsIn, r=Depends(owner), db=Depends(get_db)):
    r.extra_item_pct = b.extra_item_pct; db.add(r); db.commit(); return {"ok": True}

def day_by_code(r, code, db):
    d = db.exec(select(BusinessDay).where(BusinessDay.restaurant_id == r.id, BusinessDay.share_code == code, BusinessDay.closed_at != None)).first()  # noqa: E711
    if not d: raise HTTPException(404, "Informe no encontrado")
    return d, json.loads(d.report_json)
@app.get("/api/r/{slug}/day-report/{code}")
def day_report_json(code: str, r=Depends(rest), db=Depends(get_db)): return day_by_code(r, code, db)[1]
DT = {"es": {"t": "CIERRE DE CAJA", "per": "Periodo", "ord": "Pedidos", "can": "Cancelados", "sal": "Ventas", "tip": "Propinas", "cash": "Cobrado en efectivo", "card": "Cobrado con tarjeta", "col": "Total cobrado", "exp": "Gastos", "net": "Resultado (cobrado - gastos)", "op": "Efectivo inicial", "ex": "Efectivo esperado en caja", "co": "Efectivo contado", "df": "Diferencia", "unp": "Pendiente de cobro", "top": "Mas vendidos", "nt": "Notas", "doc": "Documento interno, no es una factura."},
      "en": {"t": "DAILY CLOSING", "per": "Period", "ord": "Orders", "can": "Cancelled", "sal": "Sales", "tip": "Tips", "cash": "Collected in cash", "card": "Collected by card", "col": "Total collected", "exp": "Expenses", "net": "Result (collected - expenses)", "op": "Opening cash", "ex": "Expected cash in drawer", "co": "Counted cash", "df": "Difference", "unp": "Pending payment", "top": "Top sellers", "nt": "Notes", "doc": "Internal document, not an invoice."}}
def day_pdf(d, lang):
    L = lambda s_: str(s_ or "").encode("latin-1", "replace").decode("latin-1"); T = DT[lang]; E = lambda c: "-" if c is None else f"{c / 100:.2f}" + " " + d.get("currency", "EUR")
    pdf = FPDF(); pdf.set_margins(15, 15, 15); pdf.add_page()
    def line(txt, size=10, style="", align="L", h=6): pdf.set_font("Helvetica", style, size); pdf.cell(0, h, L(txt), align=align, new_x="LMARGIN", new_y="NEXT")
    def row(a, b, bold=False): pdf.set_font("Helvetica", "B" if bold else "", 10); pdf.cell(120, 6, L(a)); pdf.cell(0, 6, L(b), align="R", new_x="LMARGIN", new_y="NEXT")
    line(d["restaurant"]["name"], 16, "B", "C", 9); line(T["t"], 13, "B", "C", 8); line(f"{T['per']}: {d['opened_at'][:16].replace('T', ' ')}  ->  {d['closed_at'][:16].replace('T', ' ')} (UTC)", 9, "", "C", 6); pdf.ln(3)
    for a, b, bd in ((T["ord"], d["orders"], 0), (T["can"], d["cancelled"], 0), (T["sal"], E(d["sales_cents"]), 0), (T["tip"], E(d["tips_cents"]), 0), (T["cash"], E(d["cash_cents"]), 0), (T["card"], E(d["card_cents"]), 0), (T["col"], E(d["collected_cents"]), 1), (T["exp"], E(d["expenses_cents"]), 0), (T["net"], E(d["net_cents"]), 1)): row(a, b, bd)
    pdf.ln(3); row(T["op"], E(d["opening_cash_cents"])); row(T["ex"], E(d["expected_cash_cents"])); row(T["co"], E(d["counted_cash_cents"])); row(T["df"], E(d["difference_cents"]), True)
    if d["expenses"]:
        pdf.ln(3); line(T["exp"], 11, "B")
        for e in d["expenses"]: row("  " + e["description"], E(e["amount_cents"]))
    if d["unpaid"]:
        pdf.ln(3); line(T["unp"], 11, "B")
        for u in d["unpaid"]: row(f"  #{u['number']} {u['where']} {u['name']}", E(u["amount_cents"]))
    if d["top"]:
        pdf.ln(3); line(T["top"], 11, "B")
        for n, q_ in d["top"]: row("  " + n, f"{q_}x")
    if d["notes"]: pdf.ln(3); line(T["nt"] + ": " + d["notes"], 9)
    pdf.ln(4); line(T["doc"], 8, "", "C", 5); return bytes(pdf.output())
@app.get("/r/{slug}/day/{code}.pdf")
def day_pdf_route(code: str, lang: str = "es", dl: int = 0, r=Depends(rest), db=Depends(get_db)):
    d, j = day_by_code(r, code, db); return Response(day_pdf(j, "en" if lang == "en" else "es"), media_type="application/pdf", headers={"Content-Disposition": f'{"attachment" if dl else "inline"}; filename="cierre-{j["closed_at"][:10]}.pdf"'})
@app.get("/r/{slug}/day/{code}")
def page_day(request: Request, slug: str, code: str): return page(request, "dayreport.html", slug)
def send_mail(to, subject, body, pdf, fname, subtype="pdf"):
    if not mailer.configured(): raise HTTPException(503, "Correo no configurado")
    try: mailer.send(to, subject, body, pdf, fname, subtype)
    except Exception: raise HTTPException(502, "No se pudo enviar el correo")
@app.post("/api/r/{slug}/owner/days/{did}/email")
def day_email(did: int, b: EmailIn, request: Request, r=Depends(owner), db=Depends(get_db)):
    limit(request, "mail", 10, 3600); d = db.get(BusinessDay, did)
    if not d or d.restaurant_id != r.id or not d.closed_at: raise HTTPException(404)
    j = json.loads(d.report_json); E = lambda c: f"{c / 100:.2f} {r.currency}"
    body = f"{r.name} - {DT[b.lang]['t']}\n{DT[b.lang]['sal']}: {E(j['sales_cents'])}\n{DT[b.lang]['col']}: {E(j['collected_cents'])}\n{DT[b.lang]['exp']}: {E(j['expenses_cents'])}\n{DT[b.lang]['net']}: {E(j['net_cents'])}"
    send_mail(b.to, f"{r.name} - {DT[b.lang]['t']} {j['closed_at'][:10]}", body, day_pdf(j, b.lang), f"cierre-{j['closed_at'][:10]}.pdf"); return {"ok": True}

@app.post("/api/r/{slug}/alerts", status_code=201)
def alert_create(b: AlertIn, request: Request, bg: BackgroundTasks, r=Depends(rest), db=Depends(get_db)):
    limit(request, f"alert:{r.slug}", 15); need_active(r); need_feat(db, r, "table_alerts")
    if not b.table_no.isdigit() or not db.exec(select(DiningTable).where(DiningTable.restaurant_id == r.id, DiningTable.number == int(b.table_no))).first(): raise HTTPException(422, "Mesa no valida")
    a = db.exec(select(TableAlert).where(TableAlert.restaurant_id == r.id, TableAlert.table_no == b.table_no, TableAlert.resolved_at == None)).first()  # noqa: E711
    if not a: a = TableAlert(restaurant_id=r.id, table_no=b.table_no, reason=b.reason); db.add(a); db.commit(); db.refresh(a); bg.add_task(hub.pub, f"k:{r.id}")
    return {"id": a.id}
@app.get("/api/r/{slug}/staff/alerts")
def alerts(r=Depends(floor_), db=Depends(get_db)):
    return [a.model_dump(exclude={"restaurant_id"}) for a in db.exec(select(TableAlert).where(TableAlert.restaurant_id == r.id, TableAlert.resolved_at == None).order_by(TableAlert.id)).all()]  # noqa: E711
@app.post("/api/r/{slug}/staff/alerts/{aid}/resolve")
def alert_resolve(aid: int, bg: BackgroundTasks, r=Depends(floor_), db=Depends(get_db)):
    a = db.get(TableAlert, aid)
    if not a or a.restaurant_id != r.id: raise HTTPException(404)
    a.resolved_at = now(); db.add(a); db.commit(); bg.add_task(hub.pub, f"k:{r.id}"); return {"ok": True}

@app.get("/api/r/{slug}/owner/orders")
def owner_orders(scope: str = "live", r=Depends(ops), db=Depends(get_db)):
    q_ = select(Order).where(Order.restaurant_id == r.id)
    if scope == "today": q_ = q_.where(Order.created_at >= since(db, r)[1]).order_by(Order.id.desc())
    else: q_ = q_.where(Order.status != "cancelled", or_(Order.status.in_(["new", "preparing", "ready"]), Order.paid == False), Order.created_at >= now() - timedelta(days=2)).order_by(Order.id)  # noqa: E712
    os_ = db.exec(q_).all(); ls = db.exec(select(OrderLine).where(OrderLine.order_id.in_([o.id for o in os_]))).all() if os_ else []
    return [pack(o, ls) for o in os_]
@app.patch("/api/r/{slug}/owner/orders/{oid}")
def owner_order_update(oid: int, b: OwnerOrderIn, bg: BackgroundTasks, r=Depends(ops), db=Depends(get_db)):
    o = db.get(Order, oid)
    if not o or o.restaurant_id != r.id: raise HTTPException(404)
    was_paid = o.paid
    for k, v in b.model_dump(exclude_unset=True).items():
        if v is None: continue
        if k == "status": set_status(o, v)
        elif k == "paid":
            if v is False and o.paid and db.exec(select(Invoice).where(Invoice.order_id == o.id, Invoice.kind == "F2")).first(): raise HTTPException(409, "Ya tiene factura: usa una factura rectificativa")
            o.paid = v; o.paid_at = now() if v and not o.paid_at else (o.paid_at if v else None)
        else: setattr(o, k, v)
    db.add(o); db.commit()
    if o.paid and not was_paid and billing.features(db, r)["invoices"]: fiscal.issue_invoice(db, r, o)
    bg.add_task(hub.pub, f"k:{r.id}"); bg.add_task(hub.pub, f"t:{o.track_code}"); return {"ok": True}

def receipt_data(r, code, db):
    o = db.exec(select(Order).where(Order.restaurant_id == r.id, Order.track_code == code)).first()
    if not o: raise HTTPException(404, "Recibo no encontrado")
    d = pack(o, db.exec(select(OrderLine).where(OrderLine.order_id == o.id)).all()); d.pop("id"); d["restaurant"] = {"name": r.name, "legal_name": r.legal_name, "nif": r.nif, "address": r.address, "currency": r.currency, "language": r.language, "logo": r.logo}; d.pop("request_id", None)
    inv = db.exec(select(Invoice).where(Invoice.restaurant_id == r.id, Invoice.order_id == o.id, Invoice.kind == "F2").order_by(Invoice.id.desc())).first()
    if inv:
        rc = db.exec(select(Invoice).where(Invoice.rectifies_id == inv.id)).first()
        d["invoice"] = {"full_number": inv.full_number, "fecha": inv.fecha_exp, "base_cents": inv.base_cents, "vat_cents": inv.vat_cents, "vat_pct": inv.vat_pct, "total_cents": inv.total_cents, "hash": inv.hash[:12], "rectified": rc.full_number if rc else None}
    else: d["invoice"] = None
    return d
@app.get("/api/r/{slug}/receipt/{code}")
def receipt_json(code: str, r=Depends(rest), db=Depends(get_db)): return receipt_data(r, code, db)
RC = {"es": {"fs": "FACTURA SIMPLIFICADA", "pre": "PRE-CUENTA (no es una factura)", "tb": "Mesa", "tk": "Para llevar", "tot": "TOTAL", "tip": "Propina voluntaria (fuera de la factura)", "base": "Base imponible", "vat": "IVA", "paid": "PAGADO", "unp": "PENDIENTE DE PAGO", "cash": "Efectivo", "card": "Tarjeta", "thx": "Gracias por su visita", "rect": "ANULADA (factura rectificativa)", "hash": "Huella"},
      "en": {"fs": "SIMPLIFIED INVOICE", "pre": "BILL (not an invoice)", "tb": "Table", "tk": "Takeaway", "tot": "TOTAL", "tip": "Voluntary tip (outside the invoice)", "base": "Taxable base", "vat": "VAT", "paid": "PAID", "unp": "PAYMENT PENDING", "cash": "Cash", "card": "Card", "thx": "Thank you for your visit", "rect": "CANCELLED (corrective invoice)", "hash": "Fingerprint"}}
def receipt_pdf(d, lang):
    L = lambda s_: (s_ or "").encode("latin-1", "replace").decode("latin-1"); T = RC[lang]; eur_ = lambda c: f"{c / 100:.2f} " + d["restaurant"].get("currency", "EUR"); inv = d.get("invoice"); R = d["restaurant"]
    nm = lambda l: (l["name_en"] if lang == "en" and l.get("name_en") else l["name"]); ops = lambda l: [(x or l["options"][i]) for i, x in enumerate(l["options_en"])] if lang == "en" else l["options"]
    rows = sum(1 + (1 if l["options"] else 0) for l in d["lines"]); pdf = FPDF(format=(80, 135 + rows * 6)); pdf.set_margins(5, 5, 5); pdf.set_auto_page_break(False); pdf.add_page()
    def line(txt, size=9, style="", align="L", h=5): pdf.set_font("Helvetica", style, size); pdf.cell(0, h, L(txt), align=align, new_x="LMARGIN", new_y="NEXT")
    def sep(): line("-" * 44, 8, h=4)
    line(R["legal_name"] or R["name"], 13, "B", "C", 7)
    if inv: line("NIF " + R["nif"], 8, "", "C", 4); line(R["address"], 7, "", "C", 4)
    pdf.ln(1); line(T["fs"] if inv else T["pre"], 10, "B", "C", 6)
    if inv: line(f"N. {inv['full_number']}  |  {inv['fecha']}", 9, "B", "C", 5)
    line(f"#{d['number']}  |  " + (f"{T['tb']} {d['table_no']}" if d["channel"] == "table" else T["tk"]) + "  |  " + str(d["customer_name"]), 8, "", "C", 4); sep()
    for l in d["lines"]:
        pdf.set_font("Helvetica", "", 9); n = L(f"{l['qty']}x {nm(l)}")
        while pdf.get_string_width(n) > 50 and len(n) > 4: n = n[:-2]
        pdf.cell(52, 5, n); pdf.cell(0, 5, eur_(l["price_cents"] * l["qty"]), align="R", new_x="LMARGIN", new_y="NEXT")
        if l["options"]: line("   + " + ", ".join(ops(l)), 7, "", "L", 4)
    sep()
    if inv: line(f"{T['base']}: {eur_(inv['base_cents'])}", 9, "", "R"); line(f"{T['vat']} {inv['vat_pct']}%: {eur_(inv['vat_cents'])}", 9, "", "R")
    line(f"{T['tot']}: {eur_(d['total_cents'])}", 12, "B", "R", 7)
    if d["tip_cents"]: line(f"{T['tip']}: {eur_(d['tip_cents'])}", 7, "", "R", 4)
    line(T["cash"] if d["payment_method"] == "cash" else T["card"], 8, "", "R", 4); line(T["paid"] if d["paid"] else T["unp"], 9, "B", "C", 6)
    if inv and inv["rectified"]: line(T["rect"] + " " + inv["rectified"], 8, "B", "C", 5)
    sep(); line(T["thx"], 8, "", "C", 4)
    if inv: line(f"{T['hash']}: {inv['hash']}", 6, "", "C", 4)
    return bytes(pdf.output())
@app.get("/r/{slug}/receipt/{code}.pdf")
def receipt_pdf_route(code: str, lang: str = "es", dl: int = 0, r=Depends(rest), db=Depends(get_db)):
    d = receipt_data(r, code, db); h = {"Content-Disposition": f'{"attachment" if dl else "inline"}; filename="recibo-{d["number"]}.pdf"'}
    return Response(receipt_pdf(d, "en" if lang == "en" else "es"), media_type="application/pdf", headers=h)
@app.get("/r/{slug}/receipt/{code}")
def page_receipt(request: Request, slug: str, code: str): return page(request, "receipt.html", slug)
@app.post("/api/r/{slug}/owner/categories", status_code=201)
def add_cat(b: CatIn, r=Depends(owner), db=Depends(get_db)):
    c = Category(restaurant_id=r.id, **b.model_dump()); db.add(c); db.commit(); langs.retranslate(r.id); return {"id": c.id}
@app.patch("/api/r/{slug}/owner/categories/{cid}")
def patch_cat(cid: int, b: CatPatch, r=Depends(owner), db=Depends(get_db)):
    c = db.get(Category, cid)
    if not c or c.restaurant_id != r.id: raise HTTPException(404)
    ch = b.model_dump(exclude_unset=True)
    for k, v in ch.items(): setattr(c, k, v)
    db.add(c); db.commit()
    if "name" in ch: langs.touch(r.id, "category", c.id, ["name"]); langs.retranslate(r.id)
    return {"ok": True}
def own_item(db, r, iid):
    i = db.get(Item, iid)
    if not i or i.restaurant_id != r.id: raise HTTPException(404)
    return i
@app.post("/api/r/{slug}/owner/items", status_code=201)
def add_item(b: ItemIn, r=Depends(owner), db=Depends(get_db)):
    c = db.get(Category, b.category_id)
    if not c or c.restaurant_id != r.id: raise HTTPException(422, "Categoria invalida")
    i = Item(restaurant_id=r.id, **b.model_dump()); db.add(i); db.commit(); langs.retranslate(r.id); return {"id": i.id}
@app.patch("/api/r/{slug}/owner/items/{iid}")
def patch_item(iid: int, b: ItemPatch, r=Depends(owner), db=Depends(get_db)):
    i = own_item(db, r, iid)
    ch = b.model_dump(exclude_unset=True)
    for k, v in ch.items(): setattr(i, k, v)
    db.add(i); db.commit()
    if {"name", "description"} & set(ch): langs.touch(r.id, "item", i.id, [f for f in ("name", "description") if f in ch]); langs.retranslate(r.id)
    return {"ok": True}
@app.delete("/api/r/{slug}/owner/items/{iid}")
def del_item(iid: int, r=Depends(owner), db=Depends(get_db)):
    i = own_item(db, r, iid)
    for g in db.exec(select(OptionGroup).where(OptionGroup.item_id == i.id)).all():
        for o in db.exec(select(Option).where(Option.group_id == g.id)).all(): db.delete(o)
        db.delete(g)
    old = i.model; db.delete(i); db.commit(); storage.delete_model(r.id, old); return {"ok": True}
@app.post("/api/r/{slug}/owner/items/{iid}/groups", status_code=201)
def add_grp(iid: int, b: GroupIn, r=Depends(owner), db=Depends(get_db)):
    i = own_item(db, r, iid); add_group(db, r, i, b.name, [(o.name, o.price_cents / 100, o.name_en) for o in b.options], b.required, b.multi, b.name_en); langs.retranslate(r.id); return {"ok": True}
@app.delete("/api/r/{slug}/owner/groups/{gid}")
def del_grp(gid: int, r=Depends(owner), db=Depends(get_db)):
    g = db.get(OptionGroup, gid)
    if not g or g.restaurant_id != r.id: raise HTTPException(404)
    for o in db.exec(select(Option).where(Option.group_id == g.id)).all(): db.delete(o)
    db.delete(g); db.commit(); return {"ok": True}

# ---------------- modelos 3D, contrasena propia y comprobantes de pago ----------------
@app.get("/r/{slug}/models/{name}.glb")
@app.head("/r/{slug}/models/{name}.glb")
def model_file(name: str, r=Depends(rest)):
    if not re.fullmatch(r"[a-z0-9_-]{1,80}", name): raise HTTPException(404)
    for f in (storage.uploads_dir() / str(r.id) / "models" / f"{name}.glb", ROOT / "static/models" / f"{name}.glb"):
        if f.is_file(): return FileResponse(f, media_type="model/gltf-binary", headers={"Cache-Control": "public, max-age=3600"})
    raise HTTPException(404)
@app.post("/api/r/{slug}/owner/items/{iid}/model", status_code=201)
def model_upload(iid: int, request: Request, r=Depends(owner), data: bytes = Depends(console.body_bytes), db=Depends(get_db)):
    limit(request, "model", 60, 3600); need_feat(db, r, "ar_3d"); i = own_item(db, r, iid); old = i.model
    i.model = storage.save_model(r.id, data); db.add(i); db.commit(); storage.delete_model(r.id, old); return {"model": i.model}
@app.delete("/api/r/{slug}/owner/items/{iid}/model")
def model_remove(iid: int, r=Depends(owner), db=Depends(get_db)):
    i = own_item(db, r, iid); old = i.model; i.model = None; db.add(i); db.commit(); storage.delete_model(r.id, old); return {"ok": True}
class MyPwIn(BaseModel): password: str = Field(max_length=100); new: str = Field(min_length=8, max_length=100)
@app.post("/api/r/{slug}/me/password")
def my_password(b: MyPwIn, request: Request, ru=Depends(me_dep), db=Depends(get_db)):
    r, u = ru; check_lock(request, f"u:{u.id}")
    if not vp(b.password, u.password_hash): failed(request, f"u:{u.id}"); raise HTTPException(422, "Contrasena actual incorrecta")
    if u.role == "owner" and weak_password(b.new, u.username): raise HTTPException(422, "weak_password")
    u.password_hash = hp(b.new); db.add(u); db.commit(); db.refresh(u); console.sync_owner(db, u); return {"token": make_token(r, u)}
@app.get("/api/r/{slug}/owner/proofs")
def proofs_list(r=Depends(owner), db=Depends(get_db)):
    return [console.proof_dict(p) for p in db.exec(select(PaymentProof).where(PaymentProof.restaurant_id == r.id).order_by(PaymentProof.id.desc()).limit(20))]
@app.post("/api/r/{slug}/owner/proofs", status_code=201)
def proofs_add(request: Request, r=Depends(owner), data: bytes = Depends(console.body_bytes), m: console.ProofMeta = Depends(), db=Depends(get_db)):
    limit(request, "proof", 20, 3600); ow = console.owner_of(db, r.id)
    return console.proof_dict(console.add_proof(db, r, data, m, ow.username if ow else r.slug, "owner"))

async def ws_loop(ws, key):
    if len(hub.t.get(key, ())) >= 200: return await ws.close(code=1013)
    if ws.application_state != WebSocketState.CONNECTED: await ws.accept()  # (el de cocina ya se acepto para leer el token)
    hub.t[key].add(ws)
    try:
        while True: await ws.receive_text()
    except (WebSocketDisconnect, RuntimeError): pass
    finally: hub.t[key].discard(ws)
@app.websocket("/ws/r/{slug}/kitchen")
async def ws_kitchen(ws: WebSocket, slug: str):
    await ws.accept()
    try: token = await asyncio.wait_for(ws.receive_text(), 8)  # primer mensaje = token
    except Exception: return await ws.close(code=1008)
    if len(token) > 2000: return await ws.close(code=1008)
    with Session(engine) as db:
        r = db.exec(select(Restaurant).where(Restaurant.slug == slug)).first()
        u = token_user(token, r, db) if r else None
        ok = bool(u) and (u.role == "owner" or is_active(r))
    if not ok: return await ws.close(code=1008)
    await ws_loop(ws, f"k:{r.id}")
@app.websocket("/ws/r/{slug}/track/{code}")
async def ws_track(ws: WebSocket, slug: str, code: str): await ws_loop(ws, f"t:{code}")

def base(req: Request):
    if os.getenv("PUBLIC_URL"): return os.getenv("PUBLIC_URL").rstrip("/")
    if os.getenv("TRUST_PROXY"): return f'{req.headers.get("x-forwarded-proto", req.url.scheme)}://{req.headers.get("x-forwarded-host", req.headers.get("host"))}'
    return str(req.base_url).rstrip("/")
def qr_svg(url):
    b = io.BytesIO(); segno.make(url, error="q").save(b, kind="svg", scale=10, border=2, dark="#170f2b", light="#ffffff", xmldecl=False)
    return Response(b.getvalue(), media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=300"})
@app.get("/r/{slug}/qr/menu.svg")
def qr_menu(slug: str, request: Request, r=Depends(rest)): return qr_svg(f"{base(request)}/r/{r.slug}")
@app.get("/r/{slug}/qr/table/{n:int}.svg")
def qr_table(n: int, request: Request, r=Depends(rest), db=Depends(get_db)):
    if not db.exec(select(DiningTable).where(DiningTable.restaurant_id == r.id, DiningTable.number == n)).first(): raise HTTPException(404)
    return qr_svg(f"{base(request)}/r/{r.slug}/t/{n}")
@app.get("/r/{slug}/qr/weekly.svg")
def qr_weekly(slug: str, request: Request, r=Depends(rest)): return qr_svg(f"{base(request)}/r/{r.slug}/weekly")
@app.get("/r/{slug}/weekly")
def page_weekly(request: Request, slug: str): return page(request, "index.html", slug)   # solo el menu semanal (la pagina decide por la URL)
@app.get("/r/{slug}/t/{n:int}")
def page_table(request: Request, slug: str, n: int): return page(request, "index.html", slug)


# ---------------- facturacion ----------------
def inv_dict(i, code=None):
    return {"id": i.id, "full_number": i.full_number, "kind": i.kind, "fecha": i.fecha_exp, "issued_at": i.issued_at.isoformat(), "total_cents": i.total_cents, "base_cents": i.base_cents, "vat_cents": i.vat_cents, "vat_pct": i.vat_pct,
            "tip_cents": i.tip_cents, "payment_method": i.payment_method, "customer_name": i.customer_name, "order_id": i.order_id, "rectifies_id": i.rectifies_id, "reason": i.reason, "hash": i.hash, "code": code}
@app.get("/api/r/{slug}/owner/weekly")
def weekly_get(r=Depends(owner), db=Depends(get_db)): return {"enabled": bool(r.weekly_menu), "days": weekly_days(db, r), "available": billing.features(db, r)["weekly_menu"]}
@app.put("/api/r/{slug}/owner/weekly")
def weekly_put(b: WeeklyIn, r=Depends(owner), db=Depends(get_db)):
    need_feat(db, r, "weekly_menu"); ids = {i for d in b.days for i in d}
    mine = {i.id for i in db.exec(select(Item).where(Item.restaurant_id == r.id, Item.id.in_(ids or {0})))}
    if ids - mine or any(len(d) > 60 for d in b.days): raise HTTPException(422, "Plato no valido")
    for w in db.exec(select(WeeklyMenuItem).where(WeeklyMenuItem.restaurant_id == r.id)).all(): db.delete(w)
    db.commit()
    for wd, d in enumerate(b.days):
        for n, iid in enumerate(dict.fromkeys(d)): db.add(WeeklyMenuItem(restaurant_id=r.id, weekday=wd, item_id=iid, sort=n))
    r.weekly_menu = int(b.enabled); db.add(r); db.commit(); return {"ok": True}
@app.get("/api/r/{slug}/owner/fiscal")
def fiscal_get(r=Depends(owner)): return {"legal_name": r.legal_name, "nif": r.nif, "address": r.address, "vat_pct": r.vat_pct, "backup_email": r.backup_email, "ready": bool(r.legal_name and r.nif and r.address)}
@app.put("/api/r/{slug}/owner/fiscal")
def fiscal_set(b: FiscalIn, r=Depends(owner), db=Depends(get_db)):
    nif = b.nif.upper().strip()
    if not fiscal.valid_nif(nif): raise HTTPException(422, "NIF/CIF no valido")
    if r.nif and nif != r.nif and db.exec(select(Invoice).where(Invoice.restaurant_id == r.id)).first(): raise HTTPException(409, "No se puede cambiar el NIF con facturas emitidas")
    r.legal_name, r.nif, r.address, r.vat_pct = b.legal_name.strip(), nif, b.address.strip(), b.vat_pct; db.add(r); db.commit(); return {"ok": True}
def inv_query(r, month):
    q_ = select(Invoice).where(Invoice.restaurant_id == r.id)
    if re.fullmatch(r"\d{4}-\d{2}", month or ""): q_ = q_.where(Invoice.fecha_exp.like(f"%-{month[5:]}-{month[:4]}"))
    return q_
@app.get("/api/r/{slug}/owner/invoices")
def invoices(month: str = "", r=Depends(owner), db=Depends(get_db)):
    rows = db.exec(inv_query(r, month).order_by(Invoice.id.desc()).limit(300)).all()
    codes = {o.id: o.track_code for o in db.exec(select(Order).where(Order.id.in_([i.order_id for i in rows if i.order_id] or [0])))}
    return [inv_dict(i, codes.get(i.order_id)) for i in rows]
@app.get("/api/r/{slug}/owner/invoices.csv")
def invoices_csv(month: str = "", r=Depends(owner), db=Depends(get_db)):
    buf = io.StringIO(); w = csv.writer(buf, delimiter=";"); c = lambda v: f"{v / 100:.2f}".replace(".", ",")
    w.writerow(["Numero", "Fecha", "Tipo", "Cliente", "Base imponible", "Tipo IVA %", "Cuota IVA", "Total", "Propina (fuera de factura)", "Pago", "Rectifica a", "Huella"])
    ids = {i.id: i.full_number for i in db.exec(select(Invoice).where(Invoice.restaurant_id == r.id))}
    for i in db.exec(inv_query(r, month).order_by(Invoice.id)).all(): w.writerow([i.full_number, i.fecha_exp, i.kind, csv_safe(i.customer_name), c(i.base_cents), i.vat_pct, c(i.vat_cents), c(i.total_cents), c(i.tip_cents), i.payment_method, ids.get(i.rectifies_id, ""), i.hash])
    return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="facturas-{month or "todas"}.csv"'})
@app.get("/api/r/{slug}/owner/invoices/verify")
def invoices_verify(r=Depends(owner), db=Depends(get_db)): return fiscal.verify_chain(db, r)
@app.post("/api/r/{slug}/owner/invoices/{iid}/rectify", status_code=201)
def invoice_rectify(iid: int, b: RectifyIn, bg: BackgroundTasks, r=Depends(owner), db=Depends(get_db)):
    i = db.get(Invoice, iid)
    if not i or i.restaurant_id != r.id: raise HTTPException(404)
    if i.kind != "F2" or db.exec(select(Invoice).where(Invoice.rectifies_id == i.id)).first(): raise HTTPException(409, "Esta factura no se puede rectificar")
    rc = fiscal.rectify(db, r, i, b.reason.strip()); o = db.get(Order, i.order_id) if i.order_id else None
    if o: o.paid = False; o.paid_at = None; db.add(o); db.commit(); bg.add_task(hub.pub, f"k:{r.id}"); bg.add_task(hub.pub, f"t:{o.track_code}")
    return inv_dict(rc)

# ---------------- 2FA ----------------
@app.get("/api/r/{slug}/me")
def me(ru=Depends(me_dep)): r, u = ru; return {"username": u.username, "role": u.role, "totp_enabled": bool(u.totp_enabled)}
@app.post("/api/r/{slug}/me/2fa/setup")
def twofa_setup(ru=Depends(me_dep), db=Depends(get_db)):
    r, u = ru
    if u.totp_enabled: raise HTTPException(409, "Ya activado")
    u.totp_secret = twofa.new_secret(); db.add(u); db.commit(); link = twofa.uri(u.totp_secret, f"{u.username}@{r.slug}"); b = io.BytesIO(); segno.make(link, error="m").save(b, kind="svg", scale=6, border=4, xmldecl=False, dark="#000000", light="#ffffff")
    return {"secret": u.totp_secret, "uri": link, "qr_svg": b.getvalue().decode()}
@app.post("/api/r/{slug}/me/2fa/enable")
def twofa_enable(b: CodeIn, ru=Depends(me_dep), db=Depends(get_db)):
    r, u = ru
    if u.totp_enabled or not u.totp_secret: raise HTTPException(409, "Primero genera el codigo QR")
    if not twofa.totp_ok(u, b.code): raise HTTPException(422, "Codigo incorrecto")
    codes = twofa.new_recovery(); u.totp_enabled = 1; u.recovery_hashes = json.dumps([twofa.hash_code(c) for c in codes]); db.add(u); db.commit(); return {"recovery_codes": codes}
@app.post("/api/r/{slug}/me/2fa/disable")
def twofa_disable(b: DisableIn, request: Request, ru=Depends(me_dep), db=Depends(get_db)):
    limit(request, "login", 10); r, u = ru
    if not u.totp_enabled: raise HTTPException(409, "No esta activado")
    if not vp(b.password, u.password_hash) or not (twofa.totp_ok(u, b.code) or use_recovery(u, b.code)): raise HTTPException(401, "Datos incorrectos")
    u.totp_enabled = 0; u.totp_secret = ""; u.recovery_hashes = ""; db.add(u); db.commit(); return {"ok": True}
@app.post("/api/r/{slug}/owner/staff/{uid}/reset-2fa")
def staff_reset_2fa(uid: int, r=Depends(owner), db=Depends(get_db)):
    u = own_user(db, r, uid); u.totp_enabled = 0; u.totp_secret = ""; u.recovery_hashes = ""; db.add(u); db.commit(); return {"ok": True}

# ---------------- copias de seguridad ----------------
def backup_name_ok(r, name): return bool(re.fullmatch(re.escape(r.slug) + r"-\d{8}-\d{4}\.json\.gz", name))
@app.get("/api/r/{slug}/owner/backup")
def backup_download(r=Depends(owner), db=Depends(get_db)):
    return Response(bk.to_gz(bk.export_restaurant(db, r)), media_type="application/gzip", headers={"Content-Disposition": f'attachment; filename="{r.slug}-{datetime.now().strftime("%Y%m%d-%H%M")}.json.gz"'})
@app.get("/api/r/{slug}/owner/backups")
def backups(r=Depends(owner)):
    return [{"name": f.name, "size": f.stat().st_size, "modified": datetime.utcfromtimestamp(f.stat().st_mtime).isoformat()} for f in sorted(bk.bdir().iterdir(), key=lambda x: x.name, reverse=True) if backup_name_ok(r, f.name)]
@app.post("/api/r/{slug}/owner/backups/run", status_code=201)
def backup_run(request: Request, r=Depends(owner)): limit(request, "backup", 6, 3600); return {"files": bk.run_backup(only_slug=r.slug)}
@app.get("/api/r/{slug}/owner/backups/{name}")
def backup_get(name: str, r=Depends(owner)):
    f = bk.bdir() / name
    if not backup_name_ok(r, name) or not f.is_file(): raise HTTPException(404)
    return Response(f.read_bytes(), media_type="application/gzip", headers={"Content-Disposition": f'attachment; filename="{name}"'})
@app.put("/api/r/{slug}/owner/backup-email")
def backup_email(b: BackupMailIn, r=Depends(owner), db=Depends(get_db)): r.backup_email = b.email; db.add(r); db.commit(); return {"ok": True}

# ---------------- suscripcion: duenos y consola de plataforma ----------------
class CheckoutIn(BaseModel): plan: str = Field(max_length=20); cycle: str = Field("month", pattern="^(month|year)$")
@app.get("/api/plans")
def public_plans(db=Depends(get_db)):
    cur = console.billing_currency(db)
    return [{**plan_dict(p), "currency": cur} for p in db.exec(select(Plan).where(Plan.active == 1, Plan.public == 1).order_by(Plan.sort, Plan.id)).all()]
@app.get("/pricing")
def page_pricing(request: Request): return page(request, "pricing.html")

@app.get("/api/r/{slug}/owner/subscription")
def subscription(r=Depends(owner), db=Depends(get_db)):
    p = billing.plan_of(db, r.plan); days = (r.valid_until.date() - now().date()).days if r.valid_until else None
    pays = db.exec(select(SubPayment).where(SubPayment.restaurant_id == r.id).order_by(SubPayment.id.desc()).limit(10)).all()
    return {"plan": r.plan, "plan_name": p.name if p else r.plan, "status": r.status, "effective": billing.effective_status(r), "valid_until": r.valid_until.isoformat() if r.valid_until else None, "days_left": days, "active": is_active(r),
            "cycle": r.billing_cycle, "discount_pct": r.discount_pct, "cancel_at_period_end": bool(r.cancel_at_period_end), "price_month_cents": p.price_month_cents if p else 0, "price_year_cents": p.price_year_cents if p else 0,
            "max_tables": r.max_tables, "max_staff": r.max_staff, "staff_count": len(db.exec(select(User).where(User.restaurant_id == r.id, User.role != "owner")).all()),
            "tables_used": len(db.exec(select(DiningTable).where(DiningTable.restaurant_id == r.id)).all()), "features": billing.features(db, r), "stripe": billing.stripe_on(), "can_portal": billing.stripe_on() and bool(r.stripe_customer_id),
            "instructions": console.payment_instructions(db), "currency": console.billing_currency(db), "branch": bool(r.branch_of), "payments": [{"at": x.created_at.isoformat(), "amount_cents": x.amount_cents, "method": x.method, "plan": x.plan_code, "months": x.months, "reference": x.reference} for x in pays],
            "plans": [plan_dict(x) for x in db.exec(select(Plan).where(Plan.active == 1, Plan.public == 1).order_by(Plan.sort, Plan.id)).all() if x.code != "trial"] if not r.branch_of else [plan_dict(x) for x in db.exec(select(Plan).where(Plan.code == "branch")).all()]}
@app.post("/api/r/{slug}/owner/subscription/checkout")
def sub_checkout(b: CheckoutIn, request: Request, r=Depends(owner), db=Depends(get_db)):
    p = billing.plan_of(db, b.plan)
    if not p or not p.active or p.code == "trial" or (r.branch_of and p.code != "branch") or (not r.branch_of and not p.public): raise HTTPException(422, "Plan no disponible")
    amount = billing.price_cents(r, p, b.cycle)
    if billing.stripe_on():
        try: return {"mode": "stripe", "url": billing.stripe_checkout(r, p, b.cycle, base(request))}
        except Exception: raise HTTPException(502, "No se pudo iniciar el pago")
    billing.log(db, "plan_request", r.id, json.dumps({"plan": p.code, "cycle": b.cycle, "amount_cents": amount, "restaurant": r.name}))
    link = p.pay_link_year if b.cycle == "year" else p.pay_link_month
    return {"mode": "link", "url": link, "amount_cents": amount} if link else {"mode": "manual", "amount_cents": amount, "instructions": console.payment_instructions(db)}
@app.post("/api/r/{slug}/owner/subscription/portal")
def sub_portal(request: Request, r=Depends(owner)):
    if not (billing.stripe_on() and r.stripe_customer_id): raise HTTPException(409, "No disponible")
    try: return {"url": billing.stripe_portal(r, base(request))}
    except Exception: raise HTTPException(502, "No se pudo abrir el portal")
@app.post("/api/r/{slug}/owner/subscription/cancel")
def sub_cancel(r=Depends(owner), db=Depends(get_db)):
    if r.stripe_subscription_id and billing.stripe_on():
        try: billing.stripe_cancel(r, True)
        except Exception: raise HTTPException(502, "No se pudo cancelar")
    r.cancel_at_period_end = 1; db.add(r); db.commit(); billing.log(db, "cancel_request", r.id, "cancel at period end"); return {"ok": True}
@app.post("/api/r/{slug}/owner/subscription/resume")
def sub_resume(r=Depends(owner), db=Depends(get_db)):
    if r.stripe_subscription_id and billing.stripe_on():
        try: billing.stripe_cancel(r, False)
        except Exception: raise HTTPException(502, "No se pudo reanudar")
    r.cancel_at_period_end = 0; db.add(r); db.commit(); return {"ok": True}
@app.post("/api/stripe/webhook")
async def stripe_webhook(request: Request, db=Depends(get_db)):
    secret = os.getenv("STRIPE_WEBHOOK_SECRET")
    if not secret: raise HTTPException(404)
    payload = await request.body()
    if not billing.verify_stripe(payload, request.headers.get("stripe-signature", ""), secret): raise HTTPException(400, "firma invalida")
    return {"ok": True, "result": billing.handle_stripe_event(db, json.loads(payload))}

@app.get("/.well-known/security.txt")
def security_txt(request: Request):
    return Response(f"Contact: mailto:{os.getenv('ADMIN_EMAIL', console.DEFAULT_ADMIN)}\nPreferred-Languages: en, es, ur\nPolicy: {base(request)}/static/SECURITY.md\nExpires: {(datetime.utcnow() + timedelta(days=365)).strftime('%Y-%m-%dT00:00:00Z')}\n", media_type="text/plain")
@app.get("/sw.js")
def service_worker(): return FileResponse(ROOT / "static/sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})
@app.get("/platform")
def page_platform(request: Request): return page(request, "platform.html")
@app.get("/agent")
def page_agent(request: Request): return page(request, "agent.html")

@app.get("/")
def home(request: Request): return page(request, "home.html")
@app.get("/r/{slug}")
def page_menu(request: Request, slug: str): return page(request, "index.html", slug)
@app.get("/r/{slug}/kitchen")
def page_kitchen(request: Request, slug: str): return page(request, "kitchen.html", slug)
@app.get("/r/{slug}/rider")
def page_rider(request: Request, slug: str): return page(request, "rider.html", slug)
@app.get("/r/{slug}/admin")
def page_admin(request: Request, slug: str): return page(request, "admin.html", slug)
@app.get("/signup")
def page_signup(request: Request): return page(request, "signup.html")
@app.get("/r/{slug}/waiter")
def page_waiter(request: Request, slug: str): return page(request, "waiter.html", slug)
@app.get("/r/{slug}/ticket")
def page_ticket(request: Request, slug: str): return page(request, "ticket.html", slug)
console.send_mail = lambda *a: send_mail(*a)
app.include_router(console.router)
from . import extras  # noqa: E402  (usa las dependencias definidas arriba)
app.include_router(extras.router)
from . import delivery  # noqa: E402
app.include_router(delivery.router)
app.include_router(langs.router)
from . import menuimport
app.include_router(menuimport.router)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
