import io, os, re, json, unicodedata, hmac, hashlib, secrets, time, collections
from datetime import datetime, timedelta
from pathlib import Path
import jwt, segno
from alembic import command
from alembic.config import Config
from fastapi import FastAPI, Depends, HTTPException, Request, BackgroundTasks, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from fpdf import FPDF
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select, func
from .db import engine
from .models import Restaurant, User, Category, Item, Order, OrderLine, OptionGroup, Option, DiningTable, now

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
def make_token(r, role): return jwt.encode({"rid": r.id, "role": role, "exp": datetime.utcnow() + timedelta(hours=12)}, SECRET, algorithm="HS256")
def verify(token, r):
    try: p = jwt.decode(token, SECRET, algorithms=["HS256"])
    except Exception: return None
    return p if p.get("rid") == r.id else None
def staff(*roles):
    def dep(request: Request, r=Depends(rest)):
        p = verify(request.headers.get("authorization", "")[7:], r)
        if not p: raise HTTPException(401, "auth")
        if p.get("role") not in roles: raise HTTPException(403, "forbidden")
        return r
    return dep
anyStaff, owner = staff("owner", "kitchen"), staff("owner")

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
class LoginIn(BaseModel): username: str = Field(max_length=40); password: str = Field(max_length=100)
class ItemIn(BaseModel):
    category_id: int; name: str = Field(min_length=1, max_length=80); description: str = Field("", max_length=300)
    price_cents: int = Field(ge=0, le=100000); available: bool = True
    name_en: str | None = Field(None, max_length=80); description_en: str | None = Field(None, max_length=300)
    model: str | None = Field(None, pattern="^[a-z0-9_-]{1,80}$"); size_cm: int | None = Field(None, ge=1, le=100); allergens: str = Field("", max_length=80)
class ItemPatch(BaseModel):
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
    username: str = Field(min_length=3, max_length=60, pattern=r"^[A-Za-z0-9_.@-]+$"); password: str = Field(min_length=6, max_length=100); role: str = Field(pattern="^(owner|kitchen)$")
class PwIn(BaseModel): password: str = Field(min_length=6, max_length=100)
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
    r = Restaurant(slug="star-kebab", name="Star Kebab"); db.add(r); db.commit(); db.refresh(r)
    db.add(User(restaurant_id=r.id, username="owner", password_hash=hp(os.getenv("OWNER_PASSWORD", "admin123")), role="owner"))
    db.add(User(restaurant_id=r.id, username="cocina", password_hash=hp(os.getenv("KITCHEN_PASSWORD", "cocina123")), role="kitchen"))
    for n in range(1, 11): db.add(DiningTable(restaurant_id=r.id, number=n))
    def cat(n, en, s): c = Category(restaurant_id=r.id, name=n, name_en=en, sort=s); db.add(c); db.commit(); db.refresh(c); return c
    def item(c, **k): i = Item(restaurant_id=r.id, category_id=c.id, **k); db.add(i); db.commit(); db.refresh(i); return i
    salsa = [("Yogur", 0, "Yogurt"), ("Picante", 0, "Spicy"), ("Mixta", 0, "Mixed")]; extras = [("Queso extra", .8, "Extra cheese"), ("Patatas dentro", 1, "Fries inside")]
    c = cat("Menús", "Combos", -1)
    m = item(c, name="Menú Kebap", name_en="Kebab combo", description="Kebap + acompañamiento + bebida.", description_en="Kebab + side + drink.", price_cents=950, allergens="gluten,lacteos")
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
            i = item(c, name=f"{pre} {k}", name_en=pre_en.format(ME[k]), description=desc, description_en=desc_en, price_cents=round(p * 100), model=f"{mod}-{k}", size_cm=cm, allergens="gluten,lacteos")
            add_group(db, r, i, "Salsa", salsa, required=True, name_en="Sauce"); add_group(db, r, i, "Extras", extras, multi=True, name_en="Extras")
    c = cat("Lahmacun", "Lahmacun", 3)
    for nm, en, p in (("Lahmacun", "Lahmacun", 5.5), ("Lahmacun con kebap", "Lahmacun with kebab", 7.5)): item(c, name=nm, name_en=en, price_cents=round(p * 100), model="lahmacun", size_cm=30, allergens="gluten")
    c = cat("Hamburguesas", "Burgers", 4)
    for nm, en, p, mod in (("Hamburguesa de ternera", "Beef burger", 6.5, "hamburguesa-ternera"), ("Hamburguesa de pollo", "Chicken burger", 6, "hamburguesa-pollo")):
        i = item(c, name=nm, name_en=en, price_cents=round(p * 100), model=mod, size_cm=11, allergens="gluten"); add_group(db, r, i, "Extras", [("Queso extra", .8, "Extra cheese"), ("Doble carne", 2.5, "Double meat")], multi=True, name_en="Extras")

@app.on_event("startup")
def startup():
    cfg = Config(str(ROOT / "alembic.ini")); cfg.set_main_option("script_location", str(ROOT / "migrations")); command.upgrade(cfg, "head")
    with Session(engine) as db:
        if not db.exec(select(Restaurant)).first(): seed(db)

@app.get("/healthz")
def healthz(): return {"ok": True}

@app.get("/api/r/{slug}/menu")
def menu(r=Depends(rest), db=Depends(get_db)):
    cats = db.exec(select(Category).where(Category.restaurant_id == r.id).order_by(Category.sort, Category.id)).all()
    items = db.exec(select(Item).where(Item.restaurant_id == r.id).order_by(Item.id)).all()
    gs = db.exec(select(OptionGroup).where(OptionGroup.restaurant_id == r.id).order_by(OptionGroup.sort, OptionGroup.id)).all()
    os_ = db.exec(select(Option).where(Option.group_id.in_([g.id for g in gs]))).all() if gs else []
    grp = lambda i: [{"id": g.id, "name": g.name, "name_en": g.name_en, "required": g.required, "multi": g.multi, "options": [o.model_dump(exclude={"group_id"}) for o in os_ if o.group_id == g.id]} for g in gs if g.item_id == i.id]
    return {"restaurant": {"name": r.name, "slug": r.slug}, "categories": [{"id": c.id, "name": c.name, "name_en": c.name_en, "items": [{**i.model_dump(), "groups": grp(i)} for i in items if i.category_id == c.id]} for c in cats]}

@app.post("/api/r/{slug}/orders", status_code=201)
def create_order(body: OrderIn, request: Request, bg: BackgroundTasks, r=Depends(rest), db=Depends(get_db)):
    limit(request, "order", 8)
    ids = {l.item_id for l in body.lines}
    items = {i.id: i for i in db.exec(select(Item).where(Item.restaurant_id == r.id, Item.id.in_(ids)))}
    if not body.customer_name.strip(): raise HTTPException(422, "Nombre obligatorio")
    if len(items) != len(ids) or any(not i.available for i in items.values()): raise HTTPException(422, "Algun producto no esta disponible")
    nums = {t.number for t in db.exec(select(DiningTable).where(DiningTable.restaurant_id == r.id))}
    if body.channel == "table" and (not body.table_no.strip().isdigit() or int(body.table_no) not in nums): raise HTTPException(422, "Mesa no valida")
    gs = db.exec(select(OptionGroup).where(OptionGroup.item_id.in_(ids))).all()
    ob = {o.id: o for o in db.exec(select(Option).where(Option.group_id.in_([g.id for g in gs]))).all()} if gs else {}
    gb = {g.id: g for g in gs}; lines = []
    for l in body.lines:
        it = items[l.item_id]; chosen = [ob.get(i) for i in set(l.options)]; per = collections.Counter()
        if any(o is None or gb[o.group_id].item_id != it.id for o in chosen): raise HTTPException(422, "Opcion invalida")
        for o in chosen: per[o.group_id] += 1
        for g in gs:
            if g.item_id == it.id and ((g.required and not per[g.id]) or (not g.multi and per[g.id] > 1)): raise HTTPException(422, f"Elige una opcion en: {g.name}")
        lines.append((it, l.qty, it.price_cents + sum(o.price_cents for o in chosen), [{"name": o.name, "name_en": o.name_en, "price_cents": o.price_cents} for o in chosen]))  # precios SIEMPRE desde la base de datos
    subtotal = sum(u * q_ for _, q_, u, _ in lines)
    if body.tip_cents > subtotal: raise HTTPException(422, "Propina no valida")
    day = now().strftime("%Y-%m-%d")
    for _ in range(5):  # numero de pedido: unico por restaurante y dia, reintento si hay colision
        n = (db.exec(select(func.max(Order.number)).where(Order.restaurant_id == r.id, Order.day == day)).one() or 0) + 1
        o = Order(restaurant_id=r.id, day=day, number=n, track_code=secrets.token_urlsafe(6), channel=body.channel, table_no=body.table_no.strip(), customer_name=body.customer_name.strip(),
                  note=body.note.strip(), payment_method=body.payment_method, tip_cents=body.tip_cents, total_cents=subtotal)
        try: db.add(o); db.commit(); break
        except IntegrityError: db.rollback()
    else: raise HTTPException(503, "Intentalo de nuevo")
    db.refresh(o)
    for it, q, u, op in lines: db.add(OrderLine(order_id=o.id, item_id=it.id, name=it.name, name_en=it.name_en, qty=q, price_cents=u, options=json.dumps(op)))
    db.commit(); bg.add_task(hub.pub, f"k:{r.id}")
    return {"number": o.number, "track_code": o.track_code, "total_cents": o.total_cents}

def pack(o, lines): return {**o.model_dump(exclude={"restaurant_id"}), "lines": [{"name": l.name, "name_en": l.name_en, "qty": l.qty, "price_cents": l.price_cents, "options": [x["name"] for x in json.loads(l.options or "[]")], "options_en": [x.get("name_en") for x in json.loads(l.options or "[]")]} for l in lines if l.order_id == o.id]}
@app.get("/api/r/{slug}/track/{code}")
def track(code: str, r=Depends(rest), db=Depends(get_db)):
    o = db.exec(select(Order).where(Order.restaurant_id == r.id, Order.track_code == code)).first()
    if not o: raise HTTPException(404, "Pedido no encontrado")
    d = pack(o, db.exec(select(OrderLine).where(OrderLine.order_id == o.id)).all()); d.pop("id"); return d

@app.post("/api/r/{slug}/login")
def login(body: LoginIn, request: Request, r=Depends(rest), db=Depends(get_db)):
    limit(request, "login", 10)
    u = db.exec(select(User).where(User.restaurant_id == r.id, User.username == body.username)).first()
    if not u or not vp(body.password, u.password_hash): raise HTTPException(401, "Usuario o contrasena incorrectos")
    return {"token": make_token(r, u.role), "role": u.role}

@app.post("/api/signup", status_code=201)
def signup(b: SignupIn, request: Request, db=Depends(get_db)):
    limit(request, "signup", 5, 3600); email = b.email.lower()
    if db.exec(select(User).where(User.username == email)).first(): raise HTTPException(409, "Este email ya tiene una cuenta")
    base_ = re.sub(r"[^a-z0-9]+", "-", unicodedata.normalize("NFKD", b.restaurant_name.lower()).encode("ascii", "ignore").decode()).strip("-")[:30] or "restaurante"
    slug, n = base_, 1
    while db.exec(select(Restaurant).where(Restaurant.slug == slug)).first(): n += 1; slug = f"{base_}-{n}"
    r = Restaurant(slug=slug, name=b.restaurant_name.strip()); db.add(r); db.commit(); db.refresh(r)
    db.add(User(restaurant_id=r.id, username=email, password_hash=hp(b.password), role="owner"))
    for t in range(1, b.tables + 1): db.add(DiningTable(restaurant_id=r.id, number=t))
    db.commit(); return {"slug": slug, "token": make_token(r, "owner")}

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
    o.status = body.status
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
    if db.exec(select(User).where(User.restaurant_id == r.id, User.username == b.username)).first(): raise HTTPException(409, "Ese usuario ya existe")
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

@app.get("/api/r/{slug}/owner/report")
def report(r=Depends(owner), db=Depends(get_db)):
    start = now().replace(hour=0, minute=0, second=0, microsecond=0)
    os_ = db.exec(select(Order).where(Order.restaurant_id == r.id, Order.created_at >= start, Order.status != "cancelled")).all()
    ls = db.exec(select(OrderLine).where(OrderLine.order_id.in_([o.id for o in os_]))).all() if os_ else []
    top = collections.Counter()
    for l in ls: top[l.name] += l.qty
    return {"orders": len(os_), "total_cents": sum(o.total_cents for o in os_), "tips_cents": sum(o.tip_cents for o in os_ if o.paid),
            "paid_cents": sum(o.total_cents + o.tip_cents for o in os_ if o.paid), "unpaid_cents": sum(o.total_cents + o.tip_cents for o in os_ if not o.paid), "top": top.most_common(5)}
@app.get("/api/r/{slug}/owner/orders")
def owner_orders(scope: str = "live", r=Depends(owner), db=Depends(get_db)):
    q_ = select(Order).where(Order.restaurant_id == r.id)
    if scope == "today": q_ = q_.where(Order.created_at >= now().replace(hour=0, minute=0, second=0, microsecond=0)).order_by(Order.id.desc())
    else: q_ = q_.where(Order.status != "cancelled", or_(Order.status.in_(["new", "preparing", "ready"]), Order.paid == False), Order.created_at >= now() - timedelta(days=2)).order_by(Order.id)  # noqa: E712
    os_ = db.exec(q_).all(); ls = db.exec(select(OrderLine).where(OrderLine.order_id.in_([o.id for o in os_]))).all() if os_ else []
    return [pack(o, ls) for o in os_]
@app.patch("/api/r/{slug}/owner/orders/{oid}")
def owner_order_update(oid: int, b: OwnerOrderIn, bg: BackgroundTasks, r=Depends(owner), db=Depends(get_db)):
    o = db.get(Order, oid)
    if not o or o.restaurant_id != r.id: raise HTTPException(404)
    for k, v in b.model_dump(exclude_unset=True).items():
        if v is not None: setattr(o, k, v)
    db.add(o); db.commit(); bg.add_task(hub.pub, f"k:{r.id}"); bg.add_task(hub.pub, f"t:{o.track_code}"); return {"ok": True}

def receipt_data(r, code, db):
    o = db.exec(select(Order).where(Order.restaurant_id == r.id, Order.track_code == code)).first()
    if not o: raise HTTPException(404, "Recibo no encontrado")
    d = pack(o, db.exec(select(OrderLine).where(OrderLine.order_id == o.id)).all()); d.pop("id"); d["restaurant"] = {"name": r.name}; return d
@app.get("/api/r/{slug}/receipt/{code}")
def receipt_json(code: str, r=Depends(rest), db=Depends(get_db)): return receipt_data(r, code, db)
RC = {"es": {"t": "RECIBO", "tb": "Mesa", "tk": "Para llevar", "tot": "TOTAL", "tip": "Propina", "sub": "Subtotal", "paid": "PAGADO", "unp": "PENDIENTE DE PAGO", "cash": "Efectivo", "card": "Tarjeta", "note": "Documento informativo, no es una factura.", "thx": "Gracias por su visita"},
      "en": {"t": "RECEIPT", "tb": "Table", "tk": "Takeaway", "tot": "TOTAL", "tip": "Tip", "sub": "Subtotal", "paid": "PAID", "unp": "PAYMENT PENDING", "cash": "Cash", "card": "Card", "note": "Informational receipt, not an invoice.", "thx": "Thank you for your visit"}}
def receipt_pdf(d, lang):
    L = lambda s: (s or "").encode("latin-1", "replace").decode("latin-1"); T = RC[lang]; eur_ = lambda c: f"{c / 100:.2f}".replace(".", ",") + " EUR"
    nm = lambda l: (l["name_en"] if lang == "en" and l.get("name_en") else l["name"]); ops = lambda l: [(x or l["options"][i]) for i, x in enumerate(l["options_en"])] if lang == "en" else l["options"]
    rows = sum(1 + (1 if l["options"] else 0) for l in d["lines"]); pdf = FPDF(format=(80, 100 + rows * 6)); pdf.set_margins(5, 5, 5); pdf.set_auto_page_break(False); pdf.add_page()
    def line(txt, size=9, style="", align="L", h=5): pdf.set_font("Helvetica", style, size); pdf.cell(0, h, L(txt), align=align, new_x="LMARGIN", new_y="NEXT")
    def sep(): line("-" * 44, 8, h=4)
    line(d["restaurant"]["name"], 14, "B", "C", 7); line(T["t"] + f" #{d['number']}", 11, "B", "C", 6)
    line(str(d["created_at"])[:16].replace("T", " ") + "  |  " + (f"{T['tb']} {d['table_no']}" if d["channel"] == "table" else T["tk"]), 8, "", "C", 4); line(d["customer_name"], 8, "", "C", 4); sep()
    for l in d["lines"]:
        pdf.set_font("Helvetica", "", 9); n = L(f"{l['qty']}x {nm(l)}")
        while pdf.get_string_width(n) > 50 and len(n) > 4: n = n[:-2]
        pdf.cell(52, 5, n); pdf.cell(0, 5, eur_(l["price_cents"] * l["qty"]), align="R", new_x="LMARGIN", new_y="NEXT")
        if l["options"]: line("   + " + ", ".join(ops(l)), 7, "", "L", 4)
    sep(); line(f"{T['sub']}: {eur_(d['total_cents'])}", 9, "", "R")
    if d["tip_cents"]: line(f"{T['tip']}: {eur_(d['tip_cents'])}", 9, "", "R")
    line(f"{T['tot']}: {eur_(d['total_cents'] + d['tip_cents'])}", 12, "B", "R", 7); line(T["cash"] if d["payment_method"] == "cash" else T["card"], 8, "", "R", 4); line(T["paid"] if d["paid"] else T["unp"], 9, "B", "C", 6); sep()
    line(T["thx"], 8, "", "C", 4); line(T["note"], 6, "", "C", 4)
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
    with Session(engine) as db: r = db.exec(select(Restaurant).where(Restaurant.slug == slug)).first()
    if not r or not verify(token, r): return await ws.close(code=1008)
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

@app.get("/")
def home(): return RedirectResponse("/r/star-kebab")
@app.get("/r/{slug}")
def page_menu(slug: str): return FileResponse(ROOT / "static/index.html")
@app.get("/r/{slug}/kitchen")
def page_kitchen(slug: str): return FileResponse(ROOT / "static/kitchen.html")
@app.get("/r/{slug}/admin")
def page_admin(slug: str): return FileResponse(ROOT / "static/admin.html")
@app.get("/signup")
def page_signup(): return FileResponse(ROOT / "static/signup.html")
@app.get("/r/{slug}/ticket")
def page_ticket(slug: str): return FileResponse(ROOT / "static/ticket.html")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
