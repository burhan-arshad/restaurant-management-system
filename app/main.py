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
    customer_name: str = Field("", max_length=40); note: str = Field("", max_length=200)
    payment_method: str = Field("cash", pattern="^(cash|card_counter)$")
    lines: list[LineIn] = Field(min_length=1, max_length=30)
class LoginIn(BaseModel): username: str = Field(max_length=40); password: str = Field(max_length=100)
class ItemIn(BaseModel):
    category_id: int; name: str = Field(min_length=1, max_length=80); description: str = Field("", max_length=300)
    price_cents: int = Field(ge=0, le=100000); available: bool = True
    model: str | None = Field(None, pattern="^[a-z0-9_-]{1,80}$"); size_cm: int | None = Field(None, ge=1, le=100); allergens: str = Field("", max_length=80)
class ItemPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=80); description: str | None = Field(None, max_length=300)
    price_cents: int | None = Field(None, ge=0, le=100000); available: bool | None = None
class CatIn(BaseModel): name: str = Field(min_length=1, max_length=60); sort: int = 0
class OptIn(BaseModel): name: str = Field(min_length=1, max_length=40); price_cents: int = Field(0, ge=0, le=10000)
class GroupIn(BaseModel): name: str = Field(min_length=1, max_length=40); required: bool = False; multi: bool = False; options: list[OptIn] = Field(min_length=1, max_length=20)
class SignupIn(BaseModel):
    restaurant_name: str = Field(min_length=2, max_length=60); email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=120)
    password: str = Field(min_length=8, max_length=100); tables: int = Field(10, ge=0, le=50)
class StaffIn(BaseModel):
    username: str = Field(min_length=3, max_length=60, pattern=r"^[A-Za-z0-9_.@-]+$"); password: str = Field(min_length=6, max_length=100); role: str = Field(pattern="^(owner|kitchen)$")
class PwIn(BaseModel): password: str = Field(min_length=6, max_length=100)
class TablesIn(BaseModel): count: int = Field(ge=0, le=200)
class StatusIn(BaseModel):
    status: str | None = Field(None, pattern="^(new|preparing|ready|done|cancelled)$"); paid: bool | None = None

app = FastAPI(title="StarOps")

def add_group(db, r, item, name, opts, required=False, multi=False):
    g = OptionGroup(restaurant_id=r.id, item_id=item.id, name=name, required=required, multi=multi); db.add(g); db.commit(); db.refresh(g)
    for n, p in opts: db.add(Option(group_id=g.id, name=n, price_cents=round(p * 100)))
    db.commit()

def seed(db):
    r = Restaurant(slug="star-kebab", name="Star Kebab"); db.add(r); db.commit(); db.refresh(r)
    db.add(User(restaurant_id=r.id, username="owner", password_hash=hp(os.getenv("OWNER_PASSWORD", "admin123")), role="owner"))
    db.add(User(restaurant_id=r.id, username="cocina", password_hash=hp(os.getenv("KITCHEN_PASSWORD", "cocina123")), role="kitchen"))
    for n in range(1, 11): db.add(DiningTable(restaurant_id=r.id, number=n))
    def cat(n, s): c = Category(restaurant_id=r.id, name=n, sort=s); db.add(c); db.commit(); db.refresh(c); return c
    def item(c, **k): i = Item(restaurant_id=r.id, category_id=c.id, **k); db.add(i); db.commit(); db.refresh(i); return i
    salsa = [("Yogur", 0), ("Picante", 0), ("Mixta", 0)]; extras = [("Queso extra", .8), ("Patatas dentro", 1)]
    c = cat("Menús", -1)
    m = item(c, name="Menú Kebap", description="Kebap + acompañamiento + bebida.", price_cents=950, allergens="gluten,lacteos")
    add_group(db, r, m, "Kebap", [("Kebap de ternera", 0), ("Kebap de pollo", 0), ("Kebap mixto", 0)], required=True)
    add_group(db, r, m, "Acompañamiento", [("Patatas", 0), ("Ensalada", 0)], required=True)
    add_group(db, r, m, "Bebida", [("Cola", 0), ("Naranja", 0), ("Agua", 0), ("Ayran", .3)], required=True)
    for n, (cn, mod, pre, cm, prices, desc) in enumerate([("Döner Kebaps", "kebap", "Kebap de", 22, (6.5, 6, 6.5), "Pan de pita, ensalada y salsa."),
            ("Rollos", "rollo", "Rollo de", 23, (6, 5.5, 6), "Pan fino, ensalada y salsa."), ("Rollos XXL", "rollo-xxl", "Rollo XXL de", 33, (8.5, 8, 8.5), "Ración doble.")]):
        c = cat(cn, n)
        for k, p in zip(("ternera", "pollo", "mixto"), prices):
            i = item(c, name=f"{pre} {k}", description=desc, price_cents=round(p * 100), model=f"{mod}-{k}", size_cm=cm, allergens="gluten,lacteos")
            add_group(db, r, i, "Salsa", salsa, required=True); add_group(db, r, i, "Extras", extras, multi=True)
    c = cat("Lahmacun", 3)
    for nm, p in (("Lahmacun", 5.5), ("Lahmacun con kebap", 7.5)): item(c, name=nm, price_cents=round(p * 100), model="lahmacun", size_cm=30, allergens="gluten")
    c = cat("Hamburguesas", 4)
    for nm, p, mod in (("Hamburguesa de ternera", 6.5, "hamburguesa-ternera"), ("Hamburguesa de pollo", 6, "hamburguesa-pollo")):
        i = item(c, name=nm, price_cents=round(p * 100), model=mod, size_cm=11, allergens="gluten"); add_group(db, r, i, "Extras", [("Queso extra", .8), ("Doble carne", 2.5)], multi=True)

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
    grp = lambda i: [{"id": g.id, "name": g.name, "required": g.required, "multi": g.multi, "options": [o.model_dump(exclude={"group_id"}) for o in os_ if o.group_id == g.id]} for g in gs if g.item_id == i.id]
    return {"restaurant": {"name": r.name, "slug": r.slug}, "categories": [{"id": c.id, "name": c.name, "items": [{**i.model_dump(), "groups": grp(i)} for i in items if i.category_id == c.id]} for c in cats]}

@app.post("/api/r/{slug}/orders", status_code=201)
def create_order(body: OrderIn, request: Request, bg: BackgroundTasks, r=Depends(rest), db=Depends(get_db)):
    limit(request, "order", 8)
    ids = {l.item_id for l in body.lines}
    items = {i.id: i for i in db.exec(select(Item).where(Item.restaurant_id == r.id, Item.id.in_(ids)))}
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
        lines.append((it, l.qty, it.price_cents + sum(o.price_cents for o in chosen), [{"name": o.name, "price_cents": o.price_cents} for o in chosen]))  # precios SIEMPRE desde la base de datos
    day = now().strftime("%Y-%m-%d")
    for _ in range(5):  # numero de pedido: unico por restaurante y dia, reintento si hay colision
        n = (db.exec(select(func.max(Order.number)).where(Order.restaurant_id == r.id, Order.day == day)).one() or 0) + 1
        o = Order(restaurant_id=r.id, day=day, number=n, track_code=secrets.token_urlsafe(6), channel=body.channel, table_no=body.table_no.strip(), customer_name=body.customer_name.strip(),
                  note=body.note.strip(), payment_method=body.payment_method, total_cents=sum(u * q for _, q, u, _ in lines))
        try: db.add(o); db.commit(); break
        except IntegrityError: db.rollback()
    else: raise HTTPException(503, "Intentalo de nuevo")
    db.refresh(o)
    for it, q, u, op in lines: db.add(OrderLine(order_id=o.id, item_id=it.id, name=it.name, qty=q, price_cents=u, options=json.dumps(op)))
    db.commit(); bg.add_task(hub.pub, f"k:{r.id}")
    return {"number": o.number, "track_code": o.track_code, "total_cents": o.total_cents}

def pack(o, lines): return {**o.model_dump(exclude={"restaurant_id"}), "lines": [{"name": l.name, "qty": l.qty, "options": [x["name"] for x in json.loads(l.options or "[]")]} for l in lines if l.order_id == o.id]}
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
    if body.status: o.status = body.status
    if body.paid is not None: o.paid = body.paid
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
    return {"orders": len(os_), "total_cents": sum(o.total_cents for o in os_), "paid_cents": sum(o.total_cents for o in os_ if o.paid), "top": top.most_common(5)}
@app.post("/api/r/{slug}/owner/categories", status_code=201)
def add_cat(b: CatIn, r=Depends(owner), db=Depends(get_db)):
    c = Category(restaurant_id=r.id, **b.model_dump()); db.add(c); db.commit(); return {"id": c.id}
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
    i = own_item(db, r, iid); add_group(db, r, i, b.name, [(o.name, o.price_cents / 100) for o in b.options], b.required, b.multi); return {"ok": True}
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
