import csv, io, math, smtplib, os, types, re, json, unicodedata, hmac, hashlib, secrets, time, collections
from datetime import datetime, timedelta
from pathlib import Path
import jwt, segno
from email.message import EmailMessage
from alembic import command
from alembic.config import Config
from fastapi import FastAPI, Depends, HTTPException, Request, BackgroundTasks, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from fpdf import FPDF
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select, func
from .db import engine
from . import fiscal, twofa, billing, backup as bk
from .models import Restaurant, User, Category, Item, Order, OrderLine, OptionGroup, Option, DiningTable, BusinessDay, Expense, TableAlert, Invoice, Plan, SubPayment, PlatformLog, WeeklyMenuItem, now

SECRET = os.getenv("SECRET_KEY", "dev-only-change-me")
if os.getenv("ENV") == "production" and SECRET == "dev-only-change-me": raise RuntimeError("Define SECRET_KEY en produccion")
ROOT = Path(__file__).resolve().parent.parent

def hp(pw, salt=None):
    salt = salt or secrets.token_hex(8)
    return f"{salt}${hashlib.scrypt(pw.encode(), salt=salt.encode(), n=2**14, r=8, p=1).hex()}"
def vp(pw, stored): return hmac.compare_digest(hp(pw, stored.split("$")[0]), stored)
def get_db():
    with Session(engine) as s: yield s

HITS = collections.defaultdict(list)
def limit(req: Request, key, n=10, per=60):  # en memoria; con TRUST_PROXY=1 usa X-Forwarded-For (Render, etc.)
    ip = (req.headers.get("x-forwarded-for", "").split(",")[0].strip() if os.getenv("TRUST_PROXY") else "") or (req.client.host if req.client else "?")
    k = (key, ip); t = time.time(); HITS[k] = [x for x in HITS[k] if t - x < per]
    if len(HITS[k]) >= n: raise HTTPException(429, "Demasiadas peticiones")
    HITS[k].append(t)

def rest(slug: str, db=Depends(get_db)):
    r = db.exec(select(Restaurant).where(Restaurant.slug == slug)).first()
    if not r: raise HTTPException(404, "Restaurante no encontrado")
    return r
def pw_mark(u): return hashlib.sha256(u.password_hash.encode()).hexdigest()[:16]  # cambia al cambiar la contrasena
def make_token(r, u): return jwt.encode({"rid": r.id, "role": u.role, "uid": u.id, "pv": pw_mark(u), "exp": datetime.utcnow() + timedelta(hours=12)}, SECRET, algorithm="HS256")
def token_user(token, r, db):  # el token no basta: el usuario debe seguir existiendo EN ESTE restaurante, con el mismo rol y contrasena
    try: p = jwt.decode(token, SECRET, algorithms=["HS256"])
    except Exception: return None
    if p.get("rid") != r.id: return None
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
    channel: str = Field(pattern="^(table|takeaway)$"); table_no: str = Field("", max_length=10)
    customer_name: str = Field(min_length=1, max_length=40); note: str = Field("", max_length=200); tip_cents: int = Field(0, ge=0, le=20000)
    payment_method: str = Field("cash", pattern="^(cash|card_counter)$")
    lines: list[LineIn] = Field(min_length=1, max_length=30)
class LoginIn(BaseModel): username: str = Field(max_length=40); password: str = Field(max_length=100); code: str = Field("", max_length=20)
class ItemIn(BaseModel):
    category_id: int; name: str = Field(min_length=1, max_length=80); description: str = Field("", max_length=300)
    price_cents: int = Field(ge=0, le=100000); available: bool = True
    name_en: str | None = Field(None, max_length=80); description_en: str | None = Field(None, max_length=300); prep_minutes: int = Field(8, ge=1, le=120)
    model: str | None = Field(None, pattern="^[a-z0-9_-]{1,80}$"); size_cm: int | None = Field(None, ge=1, le=100); allergens: str = Field("", max_length=80)
class ItemPatch(BaseModel):
    prep_minutes: int | None = Field(None, ge=1, le=120)
    name_en: str | None = Field(None, max_length=80); description_en: str | None = Field(None, max_length=300)
    name: str | None = Field(None, min_length=1, max_length=80); description: str | None = Field(None, max_length=300)
    price_cents: int | None = Field(None, ge=0, le=100000); available: bool | None = None
class CatIn(BaseModel): name: str = Field(min_length=1, max_length=60); name_en: str | None = Field(None, max_length=60); sort: int = 0
class CatPatch(BaseModel): name: str | None = Field(None, min_length=1, max_length=60); name_en: str | None = Field(None, max_length=60)
class OptIn(BaseModel): name: str = Field(min_length=1, max_length=40); name_en: str | None = Field(None, max_length=40); price_cents: int = Field(0, ge=0, le=10000)
class GroupIn(BaseModel): name: str = Field(min_length=1, max_length=40); name_en: str | None = Field(None, max_length=40); required: bool = False; multi: bool = False; options: list[OptIn] = Field(min_length=1, max_length=20)
class SignupIn(BaseModel):
    restaurant_name: str = Field(min_length=2, max_length=60); email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=120)
    password: str = Field(min_length=8, max_length=100); tables: int = Field(10, ge=0, le=50)
class StaffIn(BaseModel):
    username: str = Field(min_length=3, max_length=60, pattern=r"^[A-Za-z0-9_.-]+$"); password: str = Field(min_length=6, max_length=100); role: str = Field(pattern="^(cashier|waiter|kitchen)$")
class PwIn(BaseModel): password: str = Field(min_length=6, max_length=100)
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
class PlatPatch(BaseModel):
    plan: str | None = Field(None, max_length=20); status: str | None = Field(None, pattern="^(trial|active|suspended|cancelled)$"); valid_until: str | None = Field(None, pattern=r"^(\d{4}-\d{2}-\d{2})?$")
    max_tables: int | None = Field(None, ge=0, le=500); max_staff: int | None = Field(None, ge=0, le=100)
class PwResetIn(BaseModel): password: str = Field(min_length=8, max_length=100)
class TablesIn(BaseModel): count: int = Field(ge=0, le=200)
class StatusIn(BaseModel): status: str = Field(pattern="^(new|preparing|ready|done|cancelled)$")
class OwnerOrderIn(BaseModel):
    status: str | None = Field(None, pattern="^(new|preparing|ready|done|cancelled)$"); paid: bool | None = None
    tip_cents: int | None = Field(None, ge=0, le=20000); payment_method: str | None = Field(None, pattern="^(cash|card_counter)$")

app = FastAPI(title="StarOps")

def add_group(db, r, item, name, opts, required=False, multi=False, name_en=None):
    g = OptionGroup(restaurant_id=r.id, item_id=item.id, name=name, name_en=name_en, required=required, multi=multi); db.add(g); db.commit(); db.refresh(g)
    for o in opts: db.add(Option(group_id=g.id, name=o[0], price_cents=round(o[1] * 100), name_en=o[2] if len(o) > 2 else None))
    db.commit()

def seed(db):
    r = Restaurant(slug="star-kebab", name="Star Kebab", plan="demo", created_at=now()); db.add(r); db.commit(); db.refresh(r)
    db.add(User(restaurant_id=r.id, username="owner", password_hash=hp(os.getenv("OWNER_PASSWORD", "admin123")), role="owner"))
    db.add(User(restaurant_id=r.id, username="cocina", password_hash=hp(os.getenv("KITCHEN_PASSWORD", "cocina123")), role="kitchen"))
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
        if not db.exec(select(Restaurant)).first(): seed(db)
    bk.start_scheduler(after_backup); billing.start_scheduler(send_mail)

@app.get("/healthz")
def healthz(): return {"ok": True}

def weekly_days(db, r):
    days = [[] for _ in range(7)]
    for w in db.exec(select(WeeklyMenuItem).where(WeeklyMenuItem.restaurant_id == r.id).order_by(WeeklyMenuItem.weekday, WeeklyMenuItem.sort, WeeklyMenuItem.id)).all(): days[w.weekday].append(w.item_id)
    return days
def weekly_state(db, r):  # "hoy" segun la hora del restaurante (Europa/Madrid por defecto), no la del movil del cliente
    if not r.weekly_menu or not billing.features(db, r)["weekly_menu"]: return {"enabled": False}
    return {"enabled": True, "today": datetime.now(fiscal.ZoneInfo(os.getenv("RESTAURANT_TZ", "Europe/Madrid"))).weekday(), "days": weekly_days(db, r)}
class WeeklyIn(BaseModel): enabled: bool; days: list[list[int]] = Field(min_length=7, max_length=7)
@app.get("/api/r/{slug}/menu")
def menu(r=Depends(rest), db=Depends(get_db)):
    cats = db.exec(select(Category).where(Category.restaurant_id == r.id).order_by(Category.sort, Category.id)).all()
    items = db.exec(select(Item).where(Item.restaurant_id == r.id).order_by(Item.id)).all()
    gs = db.exec(select(OptionGroup).where(OptionGroup.restaurant_id == r.id).order_by(OptionGroup.sort, OptionGroup.id)).all()
    os_ = db.exec(select(Option).where(Option.group_id.in_([g.id for g in gs]))).all() if gs else []
    grp = lambda i: [{"id": g.id, "name": g.name, "name_en": g.name_en, "required": g.required, "multi": g.multi, "options": [o.model_dump(exclude={"group_id"}) for o in os_ if o.group_id == g.id]} for g in gs if g.item_id == i.id]
    return {"restaurant": {"name": r.name, "slug": r.slug, "extra_item_pct": r.extra_item_pct, "open": is_active(r), "features": billing.features(db, r)}, "weekly": weekly_state(db, r), "categories": [{"id": c.id, "name": c.name, "name_en": c.name_en, "items": [{**i.model_dump(), "groups": grp(i)} for i in items if i.category_id == c.id]} for c in cats]}

def eta_minutes(units, pct):  # el plato mas lento + un % del resto (se cocinan en paralelo)
    if not units: return 0
    m = max(units); return min(90, math.ceil(m + (sum(units) - m) * pct / 100))
def current_day(db, r): return db.exec(select(BusinessDay).where(BusinessDay.restaurant_id == r.id, BusinessDay.closed_at == None).order_by(BusinessDay.id.desc())).first()  # noqa: E711
def ensure_day(db, r):
    d = current_day(db, r)
    if not d: d = BusinessDay(restaurant_id=r.id, share_code=secrets.token_urlsafe(12)); db.add(d); db.commit(); db.refresh(d)
    return d
def since(db, r):  # sin dia abierto, "hoy" empieza al cerrar el ultimo dia (asi tras cerrar todo queda en cero)
    d = current_day(db, r)
    if d: return d, d.opened_at
    last = db.exec(select(BusinessDay).where(BusinessDay.restaurant_id == r.id).order_by(BusinessDay.id.desc())).first()
    return None, (last.closed_at if last and last.closed_at else now().replace(hour=0, minute=0, second=0, microsecond=0))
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
    limit(request, "order", 8); need_active(r)
    if not body.customer_name.strip(): raise HTTPException(422, "Nombre obligatorio")
    nums = {t.number for t in db.exec(select(DiningTable).where(DiningTable.restaurant_id == r.id))}
    if body.channel == "table" and (not body.table_no.strip().isdigit() or int(body.table_no) not in nums): raise HTTPException(422, "Mesa no valida")
    lines, subtotal = build_lines(db, r, body.lines)
    if body.tip_cents > subtotal: raise HTTPException(422, "Propina no valida")
    ensure_day(db, r); day = now().strftime("%Y-%m-%d"); eta = etaof(lines, r)
    for _ in range(5):  # numero de pedido: unico por restaurante y dia, reintento si hay colision
        n = (db.exec(select(func.max(Order.number)).where(Order.restaurant_id == r.id, Order.day == day)).one() or 0) + 1
        o = Order(restaurant_id=r.id, day=day, number=n, track_code=secrets.token_urlsafe(6), channel=body.channel, table_no=body.table_no.strip(), customer_name=body.customer_name.strip(),
                  note=body.note.strip(), payment_method=body.payment_method, tip_cents=body.tip_cents, eta_minutes=eta, total_cents=subtotal)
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
    o.total_cents = sub; o.tip_cents = min(o.tip_cents, sub); o.eta_minutes = etaof(lines, r); o.revision += 1; o.modified_at = now()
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

def pack(o, lines): return {**o.model_dump(exclude={"restaurant_id"}), "lines": [{"name": l.name, "name_en": l.name_en, "item_id": l.item_id, "option_ids": [x.get("id") for x in json.loads(l.options or "[]")], "qty": l.qty, "price_cents": l.price_cents, "options": [x["name"] for x in json.loads(l.options or "[]")], "options_en": [x.get("name_en") for x in json.loads(l.options or "[]")]} for l in lines if l.order_id == o.id]}
@app.get("/api/r/{slug}/track/{code}")
def track(code: str, r=Depends(rest), db=Depends(get_db)):
    o = db.exec(select(Order).where(Order.restaurant_id == r.id, Order.track_code == code)).first()
    if not o: raise HTTPException(404, "Pedido no encontrado")
    d = pack(o, db.exec(select(OrderLine).where(OrderLine.order_id == o.id)).all()); d.pop("id"); return d

def use_recovery(u, code):
    hs = json.loads(u.recovery_hashes or "[]"); h = twofa.hash_code(code)
    if h in hs: hs.remove(h); u.recovery_hashes = json.dumps(hs); return True
    return False
ROLE_PAGE = {"owner": "admin", "cashier": "admin", "waiter": "waiter", "kitchen": "kitchen"}
def finish_login(db, r, u, code):  # comun a los dos logins; la contrasena ya esta comprobada
    if u.role != "owner" and not is_active(r): raise HTTPException(403, "Suscripcion inactiva")
    if u.totp_enabled:
        if not code.strip(): raise HTTPException(401, "2fa_required")
        if not (twofa.totp_ok(u, code) or use_recovery(u, code)): raise HTTPException(401, "2fa_invalid")
        db.add(u); db.commit()
    return {"token": make_token(r, u), "role": u.role, "slug": r.slug, "restaurant": r.name, "url": f"/r/{r.slug}/{ROLE_PAGE[u.role]}"}
@app.post("/api/r/{slug}/login")
def login(body: LoginIn, request: Request, r=Depends(rest), db=Depends(get_db)):
    limit(request, "login", 10)
    u = db.exec(select(User).where(User.restaurant_id == r.id, User.username == body.username)).first()
    if not u or not vp(body.password, u.password_hash): raise HTTPException(401, "Usuario o contrasena incorrectos")
    return finish_login(db, r, u, body.code)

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
    limit(request, "login", 10)
    ok = [(u, r) for u, r in find_accounts(db, body.username, body.restaurant) if vp(body.password, u.password_hash)]
    if not ok: raise HTTPException(401, "Usuario o contrasena incorrectos")
    if len(ok) > 1: raise HTTPException(409, "need_code")  # p. ej. copia restaurada: usar email@codigo
    u, r = ok[0]
    return finish_login(db, r, u, body.code)

@app.post("/api/signup", status_code=201)
def signup(b: SignupIn, request: Request, db=Depends(get_db)):
    limit(request, "signup", 5, 3600); email = b.email.lower()
    if db.exec(select(User).where(User.username == email)).first(): raise HTTPException(409, "Este email ya tiene una cuenta")
    base_ = re.sub(r"[^a-z0-9]+", "-", unicodedata.normalize("NFKD", b.restaurant_name.lower()).encode("ascii", "ignore").decode()).strip("-")[:30] or "restaurante"
    slug, n = base_, 1
    while db.exec(select(Restaurant).where(Restaurant.slug == slug)).first(): n += 1; slug = f"{base_}-{n}"
    tp = billing.plan_of(db, "trial"); r = Restaurant(slug=slug, name=b.restaurant_name.strip(), plan="trial", status="trial", valid_until=now() + timedelta(days=tp.trial_days if tp else 30), created_at=now())
    if tp: billing.apply_plan(r, tp)
    db.add(r); db.commit(); db.refresh(r)
    ow = User(restaurant_id=r.id, username=email, password_hash=hp(b.password), role="owner"); db.add(ow)
    for t in range(1, min(b.tables, r.max_tables) + 1): db.add(DiningTable(restaurant_id=r.id, number=t))
    db.commit(); db.refresh(ow); return {"slug": slug, "token": make_token(r, ow)}

@app.post("/api/r/{slug}/track/{code}/cancel")
def cancel_order(code: str, bg: BackgroundTasks, r=Depends(rest), db=Depends(get_db)):
    o = db.exec(select(Order).where(Order.restaurant_id == r.id, Order.track_code == code)).first()
    if not o: raise HTTPException(404)
    if o.status != "new": raise HTTPException(409, "El pedido ya esta en preparacion")
    o.status = "cancelled"; db.add(o); db.commit(); bg.add_task(hub.pub, f"k:{r.id}"); bg.add_task(hub.pub, f"t:{o.track_code}"); return {"ok": True}

@app.get("/api/r/{slug}/staff/orders")
def staff_orders(r=Depends(anyStaff), db=Depends(get_db)):
    os_ = db.exec(select(Order).where(Order.restaurant_id == r.id, Order.status.in_(["new", "preparing", "ready"])).order_by(Order.id)).all()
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
    set_status(o, body.status)
    db.add(o); db.commit(); bg.add_task(hub.pub, f"k:{r.id}"); bg.add_task(hub.pub, f"t:{o.track_code}"); return {"ok": True}

@app.get("/api/r/{slug}/tables")
def tables(r=Depends(rest), db=Depends(get_db)):
    return {"tables": sorted(t.number for t in db.exec(select(DiningTable).where(DiningTable.restaurant_id == r.id)))}
@app.get("/api/r/{slug}/owner/tables")
def owner_tables(r=Depends(owner), db=Depends(get_db)): return {**tables(r, db), "max": r.max_tables}
@app.put("/api/r/{slug}/owner/tables")
def set_tables(b: TablesIn, r=Depends(owner), db=Depends(get_db)):
    if b.count > r.max_tables: raise HTTPException(422, f"Tu plan permite hasta {r.max_tables} mesas")
    cur = {t.number: t for t in db.exec(select(DiningTable).where(DiningTable.restaurant_id == r.id))}
    for n in range(1, b.count + 1):
        if n not in cur: db.add(DiningTable(restaurant_id=r.id, number=n))
    for n, t in cur.items():
        if n > b.count: db.delete(t)
    db.commit(); return {"tables": list(range(1, b.count + 1)), "max": r.max_tables}

@app.get("/api/r/{slug}/owner/staff")
def staff_list(r=Depends(owner), db=Depends(get_db)):
    return [{"id": u.id, "username": u.username, "role": u.role} for u in db.exec(select(User).where(User.restaurant_id == r.id).order_by(User.id))]
@app.post("/api/r/{slug}/owner/staff", status_code=201)
def staff_add(b: StaffIn, r=Depends(owner), db=Depends(get_db)):
    if db.exec(select(User).where(User.restaurant_id == r.id, func.lower(User.username) == b.username.lower())).first(): raise HTTPException(409, "Ese usuario ya existe")
    team = db.exec(select(User).where(User.restaurant_id == r.id, User.role != "owner")).all()
    if b.role in ("cashier", "waiter"): need_feat(db, r, "team_roles")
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
    u = own_user(db, r, uid); u.password_hash = hp(b.password); db.add(u); db.commit(); return {"ok": True}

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
    return {"restaurant": {"name": r.name}, "opened_at": day.opened_at.isoformat(), "closed_at": end.isoformat(), "opening_cash_cents": day.opening_cash_cents, "expected_cash_cents": expected,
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
    L = lambda s_: str(s_ or "").encode("latin-1", "replace").decode("latin-1"); T = DT[lang]; E = lambda c: "-" if c is None else f"{c / 100:.2f}".replace(".", ",") + " EUR"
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
def page_day(slug: str, code: str): return FileResponse(ROOT / "static/dayreport.html")
def send_mail(to, subject, body, pdf, fname, subtype="pdf"):
    host = os.getenv("SMTP_HOST")
    if not host: raise HTTPException(503, "Correo no configurado")
    msg = EmailMessage(); msg["From"] = os.getenv("SMTP_FROM", os.getenv("SMTP_USER", "")); msg["To"] = to; msg["Subject"] = subject; msg.set_content(body)
    if pdf is not None: msg.add_attachment(pdf, maintype="application", subtype=subtype, filename=fname)
    try:
        with smtplib.SMTP(host, int(os.getenv("SMTP_PORT", "587")), timeout=20) as s:
            s.starttls()
            if os.getenv("SMTP_USER"): s.login(os.getenv("SMTP_USER"), os.getenv("SMTP_PASS", ""))
            s.send_message(msg)
    except Exception: raise HTTPException(502, "No se pudo enviar el correo")
@app.post("/api/r/{slug}/owner/days/{did}/email")
def day_email(did: int, b: EmailIn, request: Request, r=Depends(owner), db=Depends(get_db)):
    limit(request, "mail", 10, 3600); d = db.get(BusinessDay, did)
    if not d or d.restaurant_id != r.id or not d.closed_at: raise HTTPException(404)
    j = json.loads(d.report_json); E = lambda c: f"{c / 100:.2f} EUR"
    body = f"{r.name} - {DT[b.lang]['t']}\n{DT[b.lang]['sal']}: {E(j['sales_cents'])}\n{DT[b.lang]['col']}: {E(j['collected_cents'])}\n{DT[b.lang]['exp']}: {E(j['expenses_cents'])}\n{DT[b.lang]['net']}: {E(j['net_cents'])}"
    send_mail(b.to, f"{r.name} - {DT[b.lang]['t']} {j['closed_at'][:10]}", body, day_pdf(j, b.lang), f"cierre-{j['closed_at'][:10]}.pdf"); return {"ok": True}

@app.post("/api/r/{slug}/alerts", status_code=201)
def alert_create(b: AlertIn, request: Request, bg: BackgroundTasks, r=Depends(rest), db=Depends(get_db)):
    limit(request, "alert", 6); need_active(r); need_feat(db, r, "table_alerts")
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
    d = pack(o, db.exec(select(OrderLine).where(OrderLine.order_id == o.id)).all()); d.pop("id"); d["restaurant"] = {"name": r.name, "legal_name": r.legal_name, "nif": r.nif, "address": r.address}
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
    L = lambda s_: (s_ or "").encode("latin-1", "replace").decode("latin-1"); T = RC[lang]; eur_ = lambda c: f"{c / 100:.2f}".replace(".", ",") + " EUR"; inv = d.get("invoice"); R = d["restaurant"]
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
def page_receipt(slug: str, code: str): return FileResponse(ROOT / "static/receipt.html")
@app.post("/api/r/{slug}/owner/categories", status_code=201)
def add_cat(b: CatIn, r=Depends(owner), db=Depends(get_db)):
    c = Category(restaurant_id=r.id, **b.model_dump()); db.add(c); db.commit(); return {"id": c.id}
@app.patch("/api/r/{slug}/owner/categories/{cid}")
def patch_cat(cid: int, b: CatPatch, r=Depends(owner), db=Depends(get_db)):
    c = db.get(Category, cid)
    if not c or c.restaurant_id != r.id: raise HTTPException(404)
    for k, v in b.model_dump(exclude_unset=True).items(): setattr(c, k, v)
    db.add(c); db.commit(); return {"ok": True}
def own_item(db, r, iid):
    i = db.get(Item, iid)
    if not i or i.restaurant_id != r.id: raise HTTPException(404)
    return i
@app.post("/api/r/{slug}/owner/items", status_code=201)
def add_item(b: ItemIn, r=Depends(owner), db=Depends(get_db)):
    c = db.get(Category, b.category_id)
    if not c or c.restaurant_id != r.id: raise HTTPException(422, "Categoria invalida")
    i = Item(restaurant_id=r.id, **b.model_dump()); db.add(i); db.commit(); return {"id": i.id}
@app.patch("/api/r/{slug}/owner/items/{iid}")
def patch_item(iid: int, b: ItemPatch, r=Depends(owner), db=Depends(get_db)):
    i = own_item(db, r, iid)
    for k, v in b.model_dump(exclude_unset=True).items(): setattr(i, k, v)
    db.add(i); db.commit(); return {"ok": True}
@app.delete("/api/r/{slug}/owner/items/{iid}")
def del_item(iid: int, r=Depends(owner), db=Depends(get_db)):
    i = own_item(db, r, iid)
    for g in db.exec(select(OptionGroup).where(OptionGroup.item_id == i.id)).all():
        for o in db.exec(select(Option).where(Option.group_id == g.id)).all(): db.delete(o)
        db.delete(g)
    db.delete(i); db.commit(); return {"ok": True}
@app.post("/api/r/{slug}/owner/items/{iid}/groups", status_code=201)
def add_grp(iid: int, b: GroupIn, r=Depends(owner), db=Depends(get_db)):
    i = own_item(db, r, iid); add_group(db, r, i, b.name, [(o.name, o.price_cents / 100, o.name_en) for o in b.options], b.required, b.multi, b.name_en); return {"ok": True}
@app.delete("/api/r/{slug}/owner/groups/{gid}")
def del_grp(gid: int, r=Depends(owner), db=Depends(get_db)):
    g = db.get(OptionGroup, gid)
    if not g or g.restaurant_id != r.id: raise HTTPException(404)
    for o in db.exec(select(Option).where(Option.group_id == g.id)).all(): db.delete(o)
    db.delete(g); db.commit(); return {"ok": True}

async def ws_loop(ws, key):
    await ws.accept(); hub.t[key].add(ws)
    try:
        while True: await ws.receive_text()
    except (WebSocketDisconnect, RuntimeError): pass
    finally: hub.t[key].discard(ws)
@app.websocket("/ws/r/{slug}/kitchen")
async def ws_kitchen(ws: WebSocket, slug: str, token: str = ""):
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
    b = io.BytesIO(); segno.make(url, error="q").save(b, kind="svg", scale=10, border=2, dark="#170f2b", xmldecl=False)
    return Response(b.getvalue(), media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=300"})
@app.get("/r/{slug}/qr/menu.svg")
def qr_menu(slug: str, request: Request, r=Depends(rest)): return qr_svg(f"{base(request)}/r/{r.slug}")
@app.get("/r/{slug}/qr/table/{n:int}.svg")
def qr_table(n: int, request: Request, r=Depends(rest), db=Depends(get_db)):
    if not db.exec(select(DiningTable).where(DiningTable.restaurant_id == r.id, DiningTable.number == n)).first(): raise HTTPException(404)
    return qr_svg(f"{base(request)}/r/{r.slug}/t/{n}")
@app.get("/r/{slug}/t/{n:int}")
def page_table(slug: str, n: int): return FileResponse(ROOT / "static/index.html")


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
    for i in db.exec(inv_query(r, month).order_by(Invoice.id)).all(): w.writerow([i.full_number, i.fecha_exp, i.kind, i.customer_name, c(i.base_cents), i.vat_pct, c(i.vat_cents), c(i.total_cents), c(i.tip_cents), i.payment_method, ids.get(i.rectifies_id, ""), i.hash])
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
    u.totp_secret = twofa.new_secret(); db.add(u); db.commit(); link = twofa.uri(u.totp_secret, f"{u.username}@{r.slug}"); b = io.BytesIO(); segno.make(link, error="m").save(b, kind="svg", scale=5, border=2, xmldecl=False)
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
class PlanIn(BaseModel):
    code: str = Field(pattern=r"^[a-z0-9_-]{2,20}$"); name: str = Field(min_length=2, max_length=40); description: str = Field("", max_length=200)
    price_month_cents: int = Field(0, ge=0, le=1_000_000); price_year_cents: int = Field(0, ge=0, le=10_000_000); trial_days: int = Field(0, ge=0, le=365)
    max_tables: int = Field(20, ge=0, le=500); max_staff: int = Field(5, ge=0, le=200); features: dict[str, bool] = Field(default_factory=dict)
    active: bool = True; public: bool = True; sort: int = 0; pay_link_month: str = Field("", pattern=r"^(https://.{3,290})?$"); pay_link_year: str = Field("", pattern=r"^(https://.{3,290})?$")
class PayIn(BaseModel):
    amount_cents: int = Field(ge=0, le=100_000_000); method: str = Field("bank", pattern="^(bank|cash|bizum|card|paypal|other)$"); months: int = Field(1, ge=0, le=36)
    plan: str | None = Field(None, max_length=20); reference: str = Field("", max_length=100); note: str = Field("", max_length=200)
class ExtendIn(BaseModel): days: int = Field(ge=1, le=365); reason: str = Field("", max_length=200)
class PlatLogin(BaseModel): key: str = Field(max_length=200); code: str = Field("", max_length=10)
PLAT_STEP = [0]
def plan_dict(p, full=False):
    d = {"code": p.code, "name": p.name, "description": p.description, "price_month_cents": p.price_month_cents, "price_year_cents": p.price_year_cents, "trial_days": p.trial_days, "max_tables": p.max_tables, "max_staff": p.max_staff,
         "features": {f: bool(json.loads(p.features_json or "{}").get(f, True)) for f in billing.FEATURES}}
    if full: d.update({"active": bool(p.active), "public": bool(p.public), "sort": p.sort, "pay_link_month": p.pay_link_month, "pay_link_year": p.pay_link_year})
    return d
@app.get("/api/plans")
def public_plans(db=Depends(get_db)): return [plan_dict(p) for p in db.exec(select(Plan).where(Plan.active == 1, Plan.public == 1).order_by(Plan.sort, Plan.id)).all()]
@app.get("/pricing")
def page_pricing(): return FileResponse(ROOT / "static/pricing.html")

@app.get("/api/r/{slug}/owner/subscription")
def subscription(r=Depends(owner), db=Depends(get_db)):
    p = billing.plan_of(db, r.plan); days = (r.valid_until.date() - now().date()).days if r.valid_until else None
    pays = db.exec(select(SubPayment).where(SubPayment.restaurant_id == r.id).order_by(SubPayment.id.desc()).limit(10)).all()
    return {"plan": r.plan, "plan_name": p.name if p else r.plan, "status": r.status, "effective": billing.effective_status(r), "valid_until": r.valid_until.isoformat() if r.valid_until else None, "days_left": days, "active": is_active(r),
            "cycle": r.billing_cycle, "discount_pct": r.discount_pct, "cancel_at_period_end": bool(r.cancel_at_period_end), "price_month_cents": p.price_month_cents if p else 0, "price_year_cents": p.price_year_cents if p else 0,
            "max_tables": r.max_tables, "max_staff": r.max_staff, "staff_count": len(db.exec(select(User).where(User.restaurant_id == r.id, User.role != "owner")).all()),
            "tables_used": len(db.exec(select(DiningTable).where(DiningTable.restaurant_id == r.id)).all()), "features": billing.features(db, r), "stripe": billing.stripe_on(), "can_portal": billing.stripe_on() and bool(r.stripe_customer_id),
            "instructions": os.getenv("PAYMENT_INSTRUCTIONS", ""), "payments": [{"at": x.created_at.isoformat(), "amount_cents": x.amount_cents, "method": x.method, "plan": x.plan_code, "months": x.months, "reference": x.reference} for x in pays],
            "plans": [plan_dict(x) for x in db.exec(select(Plan).where(Plan.active == 1, Plan.public == 1).order_by(Plan.sort, Plan.id)).all() if x.code != "trial"]}
@app.post("/api/r/{slug}/owner/subscription/checkout")
def sub_checkout(b: CheckoutIn, request: Request, r=Depends(owner), db=Depends(get_db)):
    p = billing.plan_of(db, b.plan)
    if not p or not p.active or not p.public or p.code == "trial": raise HTTPException(422, "Plan no disponible")
    amount = billing.price_cents(r, p, b.cycle)
    if billing.stripe_on():
        try: return {"mode": "stripe", "url": billing.stripe_checkout(r, p, b.cycle, base(request))}
        except Exception: raise HTTPException(502, "No se pudo iniciar el pago")
    billing.log(db, "plan_request", r.id, json.dumps({"plan": p.code, "cycle": b.cycle, "amount_cents": amount, "restaurant": r.name}))
    link = p.pay_link_year if b.cycle == "year" else p.pay_link_month
    return {"mode": "link", "url": link, "amount_cents": amount} if link else {"mode": "manual", "amount_cents": amount, "instructions": os.getenv("PAYMENT_INSTRUCTIONS", "")}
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

def plat_token(): return jwt.encode({"plat": 1, "exp": datetime.utcnow() + timedelta(hours=8)}, SECRET, algorithm="HS256")
def platform_auth(request: Request):
    key = os.getenv("PLATFORM_KEY")
    if not key: raise HTTPException(404)
    limit(request, "platform", 240); a = request.headers.get("authorization", "")
    if a.startswith("Bearer "):
        try:
            if jwt.decode(a[7:], SECRET, algorithms=["HS256"]).get("plat"): return
        except Exception: pass
    if not os.getenv("PLATFORM_TOTP_SECRET") and hmac.compare_digest(request.headers.get("x-platform-key", ""), key): return
    raise HTTPException(401, "auth")
@app.post("/api/platform/login")
def plat_login(b: PlatLogin, request: Request):
    key = os.getenv("PLATFORM_KEY")
    if not key: raise HTTPException(404)
    limit(request, "platlogin", 10)
    if not hmac.compare_digest(b.key, key): raise HTTPException(401, "auth")
    sec = os.getenv("PLATFORM_TOTP_SECRET")
    if sec:
        u = types.SimpleNamespace(totp_secret=sec, totp_last_step=PLAT_STEP[0])
        if not twofa.totp_ok(u, b.code): raise HTTPException(401, "2fa")
        PLAT_STEP[0] = u.totp_last_step
    return {"token": plat_token()}
def plat_row(db, r):
    ow = db.exec(select(User).where(User.restaurant_id == r.id, User.role == "owner")).first(); p = billing.plan_of(db, r.plan)
    return {"id": r.id, "slug": r.slug, "name": r.name, "plan": r.plan, "plan_name": p.name if p else r.plan, "status": r.status, "effective": billing.effective_status(r), "valid_until": r.valid_until.date().isoformat() if r.valid_until else "",
            "days_left": (r.valid_until.date() - now().date()).days if r.valid_until else None, "cycle": r.billing_cycle, "discount_pct": r.discount_pct, "max_tables": r.max_tables, "max_staff": r.max_staff, "billing_email": r.billing_email, "notes": r.notes,
            "owner": ow.username if ow else "", "orders": db.exec(select(func.count(Order.id)).where(Order.restaurant_id == r.id)).one(), "active": is_active(r), "mrr_cents": billing.mrr_cents(db, r), "cancel": bool(r.cancel_at_period_end),
            "tables": db.exec(select(func.count(DiningTable.id)).where(DiningTable.restaurant_id == r.id)).one(), "staff": len(db.exec(select(User).where(User.restaurant_id == r.id, User.role != "owner")).all()), "created": r.created_at.isoformat() if r.created_at else ""}
@app.get("/api/platform/restaurants", dependencies=[Depends(platform_auth)])
def plat_list(db=Depends(get_db)): return [plat_row(db, r) for r in db.exec(select(Restaurant).order_by(Restaurant.id)).all()]
class PlatPatch(BaseModel):
    plan: str | None = Field(None, max_length=20); status: str | None = Field(None, pattern="^(trial|active|suspended|cancelled)$"); valid_until: str | None = Field(None, pattern=r"^(\d{4}-\d{2}-\d{2})?$")
    max_tables: int | None = Field(None, ge=0, le=500); max_staff: int | None = Field(None, ge=0, le=200); billing_cycle: str | None = Field(None, pattern="^(month|year)$")
    discount_pct: int | None = Field(None, ge=0, le=100); notes: str | None = Field(None, max_length=500); billing_email: str | None = Field(None, pattern=r"^$|^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=120)
@app.patch("/api/platform/restaurants/{rid}", dependencies=[Depends(platform_auth)])
def plat_patch(rid: int, b: PlatPatch, db=Depends(get_db)):
    r = db.get(Restaurant, rid)
    if not r: raise HTTPException(404)
    d = b.model_dump(exclude_unset=True)
    if d.get("plan"):
        p = billing.plan_of(db, d.pop("plan"))
        if not p: raise HTTPException(422, "Plan desconocido")
        billing.apply_plan(r, p)
    for k, v in d.items():
        if v is None: continue
        if k == "valid_until": r.valid_until = datetime.strptime(v, "%Y-%m-%d") + timedelta(hours=23, minutes=59) if v else None
        else: setattr(r, k, v)
    db.add(r); db.commit(); billing.log(db, "update", r.id, json.dumps(b.model_dump(exclude_unset=True))); return {"ok": True}
@app.post("/api/platform/restaurants/{rid}/payments", status_code=201, dependencies=[Depends(platform_auth)])
def plat_payment(rid: int, b: PayIn, db=Depends(get_db)):
    r = db.get(Restaurant, rid)
    if not r: raise HTTPException(404)
    if b.plan:
        p = billing.plan_of(db, b.plan)
        if not p: raise HTTPException(422, "Plan desconocido")
        billing.apply_plan(r, p)
    r.cancel_at_period_end = 0; billing.record_payment(db, r, b.amount_cents, b.method, b.months, b.plan or "", b.reference, b.note)
    return {"valid_until": r.valid_until.isoformat() if r.valid_until else None}
@app.post("/api/platform/restaurants/{rid}/extend", dependencies=[Depends(platform_auth)])
def plat_extend(rid: int, b: ExtendIn, db=Depends(get_db)):
    r = db.get(Restaurant, rid)
    if not r: raise HTTPException(404)
    r.valid_until = max(now(), r.valid_until or now()) + timedelta(days=b.days); db.add(r); db.commit(); billing.log(db, "extend", r.id, f"+{b.days}d {b.reason}"); return {"valid_until": r.valid_until.isoformat()}
@app.post("/api/platform/restaurants/{rid}/impersonate", dependencies=[Depends(platform_auth)])
def plat_impersonate(rid: int, db=Depends(get_db)):
    r = db.get(Restaurant, rid); u = db.exec(select(User).where(User.restaurant_id == rid, User.role == "owner")).first() if r else None
    if not r or not u: raise HTTPException(404)
    billing.log(db, "impersonate", r.id, u.username); t = make_token(r, u); return {"token": t, "url": f"/r/{r.slug}/admin#imp={t}"}
@app.get("/api/platform/restaurants/{rid}/export", dependencies=[Depends(platform_auth)])
def plat_export(rid: int, db=Depends(get_db)):
    r = db.get(Restaurant, rid)
    if not r: raise HTTPException(404)
    billing.log(db, "export", r.id, ""); return Response(bk.to_gz(bk.export_restaurant(db, r)), media_type="application/gzip", headers={"Content-Disposition": f'attachment; filename="{r.slug}-export.json.gz"'})
@app.post("/api/platform/restaurants/{rid}/reset-owner-password", dependencies=[Depends(platform_auth)])
def plat_reset(rid: int, b: PwResetIn, db=Depends(get_db)):
    u = db.exec(select(User).where(User.restaurant_id == rid, User.role == "owner")).first()
    if not u: raise HTTPException(404)
    u.password_hash = hp(b.password); u.totp_enabled = 0; u.totp_secret = ""; u.recovery_hashes = ""; db.add(u); db.commit(); billing.log(db, "reset_password", rid, u.username); return {"ok": True}
@app.get("/api/platform/dashboard", dependencies=[Depends(platform_auth)])
def plat_dashboard(db=Depends(get_db)):
    rows = [plat_row(db, r) for r in db.exec(select(Restaurant)).all()]; counts = collections.Counter(x["effective"] for x in rows); m0 = now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    pays = db.exec(select(SubPayment)).all(); reqs = db.exec(select(PlatformLog).where(PlatformLog.action == "plan_request").order_by(PlatformLog.id.desc()).limit(15)).all()
    return {"total": len(rows), "counts": dict(counts), "mrr_cents": sum(x["mrr_cents"] for x in rows), "revenue_month_cents": sum(p.amount_cents for p in pays if p.created_at >= m0), "revenue_total_cents": sum(p.amount_cents for p in pays),
            "expiring": [x for x in rows if x["effective"] in ("trial", "active") and x["days_left"] is not None and 0 <= x["days_left"] <= 7], "overdue": [x for x in rows if x["effective"] in ("past_due", "expired")],
            "requests": [{"at": q_.at.isoformat(), "restaurant_id": q_.restaurant_id, **json.loads(q_.detail or "{}")} for q_ in reqs]}
def pay_rows(db, month):
    q_ = select(SubPayment).order_by(SubPayment.id.desc())
    if re.fullmatch(r"\d{4}-\d{2}", month or ""): y, m = int(month[:4]), int(month[5:]); q_ = q_.where(SubPayment.created_at >= datetime(y, m, 1), SubPayment.created_at < (datetime(y + (m == 12), m % 12 + 1, 1)))
    names = {r.id: r.name for r in db.exec(select(Restaurant)).all()}
    return [{"id": p.id, "at": p.created_at.isoformat(), "restaurant_id": p.restaurant_id, "restaurant": names.get(p.restaurant_id, "?"), "amount_cents": p.amount_cents, "method": p.method, "plan": p.plan_code, "months": p.months, "reference": p.reference, "note": p.note} for p in db.exec(q_).all()]
@app.get("/api/platform/payments", dependencies=[Depends(platform_auth)])
def plat_payments(month: str = "", db=Depends(get_db)): return pay_rows(db, month)
@app.get("/api/platform/payments.csv", dependencies=[Depends(platform_auth)])
def plat_payments_csv(month: str = "", db=Depends(get_db)):
    buf = io.StringIO(); w = csv.writer(buf, delimiter=";"); w.writerow(["Fecha", "Restaurante", "Importe EUR", "Metodo", "Plan", "Meses", "Referencia", "Nota"])
    for p in pay_rows(db, month): w.writerow([p["at"][:16], p["restaurant"], f"{p['amount_cents'] / 100:.2f}".replace(".", ","), p["method"], p["plan"], p["months"], p["reference"], p["note"]])
    return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="pagos-{month or "todos"}.csv"'})
@app.get("/api/platform/log", dependencies=[Depends(platform_auth)])
def plat_log(limit_: int = 200, db=Depends(get_db)):
    return [{"at": x.at.isoformat(), "action": x.action, "restaurant_id": x.restaurant_id, "detail": x.detail} for x in db.exec(select(PlatformLog).order_by(PlatformLog.id.desc()).limit(min(max(limit_, 1), 500))).all()]
@app.get("/api/platform/plans", dependencies=[Depends(platform_auth)])
def plat_plans(db=Depends(get_db)):
    used = collections.Counter(r.plan for r in db.exec(select(Restaurant)).all())
    return [{**plan_dict(p, True), "restaurants": used.get(p.code, 0)} for p in db.exec(select(Plan).order_by(Plan.sort, Plan.id)).all()]
@app.post("/api/platform/plans", status_code=201, dependencies=[Depends(platform_auth)])
def plat_plan_add(b: PlanIn, db=Depends(get_db)):
    if billing.plan_of(db, b.code): raise HTTPException(409, "Ya existe ese plan")
    d = b.model_dump(); f = d.pop("features"); d["active"], d["public"] = int(d["active"]), int(d["public"]); db.add(Plan(features_json=json.dumps({k: bool(f.get(k, True)) for k in billing.FEATURES}), **d)); db.commit(); billing.log(db, "plan_add", None, b.code); return {"ok": True}
@app.patch("/api/platform/plans/{code}", dependencies=[Depends(platform_auth)])
def plat_plan_edit(code: str, b: PlanIn, apply: int = 0, db=Depends(get_db)):
    p = billing.plan_of(db, code)
    if not p: raise HTTPException(404)
    d = b.model_dump(); d.pop("code"); f = d.pop("features"); d["active"], d["public"] = int(d["active"]), int(d["public"])
    for k, v in d.items(): setattr(p, k, v)
    p.features_json = json.dumps({k: bool(f.get(k, True)) for k in billing.FEATURES}); db.add(p); db.commit()
    if apply:
        for r in db.exec(select(Restaurant).where(Restaurant.plan == code)).all(): billing.apply_plan(r, p); db.add(r)
        db.commit()
    billing.log(db, "plan_edit", None, f"{code} apply={apply}"); return {"ok": True}
@app.delete("/api/platform/plans/{code}", dependencies=[Depends(platform_auth)])
def plat_plan_del(code: str, db=Depends(get_db)):
    p = billing.plan_of(db, code)
    if not p: raise HTTPException(404)
    if db.exec(select(Restaurant).where(Restaurant.plan == code)).first(): raise HTTPException(409, "Hay restaurantes en este plan: desactivalo en su lugar")
    db.delete(p); db.commit(); billing.log(db, "plan_delete", None, code); return {"ok": True}
@app.get("/api/platform/settings", dependencies=[Depends(platform_auth)])
def plat_settings(): return {"stripe": billing.stripe_on(), "stripe_webhook": bool(os.getenv("STRIPE_WEBHOOK_SECRET")), "smtp": bool(os.getenv("SMTP_HOST")), "totp": bool(os.getenv("PLATFORM_TOTP_SECRET")), "grace_days": billing.GRACE_DAYS, "public_url": os.getenv("PUBLIC_URL", ""), "instructions": bool(os.getenv("PAYMENT_INSTRUCTIONS")), "reminders": os.getenv("BILLING_AUTO", "1") == "1"}
@app.post("/api/platform/reminders/run", dependencies=[Depends(platform_auth)])
def plat_reminders(db=Depends(get_db)): return {"sent": billing.run_reminders(db, send_mail), "smtp": bool(os.getenv("SMTP_HOST"))}
@app.get("/platform")
def page_platform(): return FileResponse(ROOT / "static/platform.html")

@app.get("/")
def home(): return FileResponse(ROOT / "static/home.html")
@app.get("/r/{slug}")
def page_menu(slug: str): return FileResponse(ROOT / "static/index.html")
@app.get("/r/{slug}/kitchen")
def page_kitchen(slug: str): return FileResponse(ROOT / "static/kitchen.html")
@app.get("/r/{slug}/admin")
def page_admin(slug: str): return FileResponse(ROOT / "static/admin.html")
@app.get("/signup")
def page_signup(): return FileResponse(ROOT / "static/signup.html")
@app.get("/r/{slug}/waiter")
def page_waiter(slug: str): return FileResponse(ROOT / "static/waiter.html")
@app.get("/r/{slug}/ticket")
def page_ticket(slug: str): return FileResponse(ROOT / "static/ticket.html")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
