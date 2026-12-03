import os, hmac, hashlib, secrets, time, collections
from datetime import datetime, timedelta
from pathlib import Path
import jwt
from fastapi import FastAPI, Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlmodel import SQLModel, Session, create_engine, select, func
from .models import Restaurant, User, Category, Item, Order, OrderLine, now

DB = os.getenv("DATABASE_URL", "sqlite:///./data.db")
for a in ("postgres://", "postgresql://"):
    if DB.startswith(a): DB = DB.replace(a, "postgresql+psycopg://", 1)
engine = create_engine(DB, connect_args={"check_same_thread": False} if DB.startswith("sqlite") else {}, pool_pre_ping=True)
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
def limit(req: Request, key, n=10, per=60):  # basico, en memoria; detras de proxy usa X-Forwarded-For
    k = (key, req.client.host if req.client else "?"); t = time.time()
    HITS[k] = [x for x in HITS[k] if t - x < per]
    if len(HITS[k]) >= n: raise HTTPException(429, "Demasiadas peticiones")
    HITS[k].append(t)

def rest(slug: str, db=Depends(get_db)):
    r = db.exec(select(Restaurant).where(Restaurant.slug == slug)).first()
    if not r: raise HTTPException(404, "Restaurante no encontrado")
    return r
def staff(*roles):
    def dep(request: Request, r=Depends(rest)):
        try: p = jwt.decode(request.headers.get("authorization", "")[7:], SECRET, algorithms=["HS256"])
        except Exception: raise HTTPException(401, "auth")
        if p.get("rid") != r.id or p.get("role") not in roles: raise HTTPException(403, "forbidden")
        return r
    return dep
anyStaff, owner = staff("owner", "kitchen"), staff("owner")

class LineIn(BaseModel): item_id: int; qty: int = Field(ge=1, le=20)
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
class StatusIn(BaseModel):
    status: str | None = Field(None, pattern="^(new|preparing|ready|done|cancelled)$"); paid: bool | None = None

app = FastAPI(title="StarOps")

@app.on_event("startup")
def startup():
    SQLModel.metadata.create_all(engine)  # TODO: sustituir por Alembic antes de produccion
    with Session(engine) as db:
        if db.exec(select(Restaurant)).first(): return
        r = Restaurant(slug="star-kebab", name="Star Kebab"); db.add(r); db.commit(); db.refresh(r)
        db.add(User(restaurant_id=r.id, username="owner", password_hash=hp(os.getenv("OWNER_PASSWORD", "admin123")), role="owner"))
        db.add(User(restaurant_id=r.id, username="cocina", password_hash=hp(os.getenv("KITCHEN_PASSWORD", "cocina123")), role="kitchen"))
        meats = ("ternera", "pollo", "mixto")
        groups = [("Döner Kebaps", "kebap", "Kebap de", 22, (6.5, 6, 6.5), "Pan de pita, ensalada y salsa."),
                  ("Rollos", "rollo", "Rollo de", 23, (6, 5.5, 6), "Pan fino, ensalada y salsa."),
                  ("Rollos XXL", "rollo-xxl", "Rollo XXL de", 33, (8.5, 8, 8.5), "Ración doble.")]
        for n, (cat, mod, pre, cm, prices, desc) in enumerate(groups):
            c = Category(restaurant_id=r.id, name=cat, sort=n); db.add(c); db.commit(); db.refresh(c)
            for k, p in zip(meats, prices):
                db.add(Item(restaurant_id=r.id, category_id=c.id, name=f"{pre} {k}", description=desc, price_cents=round(p * 100), model=f"{mod}-{k}", size_cm=cm, allergens="gluten,lacteos"))
        for n, (cat, its) in enumerate([("Lahmacun", [("Lahmacun", 5.5, "lahmacun", 30), ("Lahmacun con kebap", 7.5, "lahmacun", 30)]),
                                        ("Hamburguesas", [("Hamburguesa de ternera", 6.5, "hamburguesa-ternera", 11), ("Hamburguesa de pollo", 6, "hamburguesa-pollo", 11)])], start=3):
            c = Category(restaurant_id=r.id, name=cat, sort=n); db.add(c); db.commit(); db.refresh(c)
            for nm, p, mod, cm in its: db.add(Item(restaurant_id=r.id, category_id=c.id, name=nm, price_cents=round(p * 100), model=mod, size_cm=cm, allergens="gluten"))
        db.commit()

@app.get("/healthz")
def healthz(): return {"ok": True}

@app.get("/api/r/{slug}/menu")
def menu(r=Depends(rest), db=Depends(get_db)):
    cats = db.exec(select(Category).where(Category.restaurant_id == r.id).order_by(Category.sort)).all()
    items = db.exec(select(Item).where(Item.restaurant_id == r.id).order_by(Item.id)).all()
    return {"restaurant": {"name": r.name, "slug": r.slug}, "categories": [{"id": c.id, "name": c.name, "items": [i.model_dump() for i in items if i.category_id == c.id]} for c in cats]}

@app.post("/api/r/{slug}/orders", status_code=201)
def create_order(body: OrderIn, request: Request, r=Depends(rest), db=Depends(get_db)):
    limit(request, "order", 8)
    ids = {l.item_id for l in body.lines}
    items = {i.id: i for i in db.exec(select(Item).where(Item.restaurant_id == r.id, Item.id.in_(ids)))}
    if len(items) != len(ids) or any(not i.available for i in items.values()): raise HTTPException(422, "Algun producto no esta disponible")
    start = now().replace(hour=0, minute=0, second=0, microsecond=0)
    number = (db.exec(select(func.count(Order.id)).where(Order.restaurant_id == r.id, Order.created_at >= start)).one() or 0) + 1
    o = Order(restaurant_id=r.id, number=number, track_code=secrets.token_urlsafe(6), channel=body.channel, table_no=body.table_no.strip(),
              customer_name=body.customer_name.strip(), note=body.note.strip(), payment_method=body.payment_method,
              total_cents=sum(items[l.item_id].price_cents * l.qty for l in body.lines))  # precio SIEMPRE desde la base de datos
    db.add(o); db.commit(); db.refresh(o)
    for l in body.lines: db.add(OrderLine(order_id=o.id, item_id=l.item_id, name=items[l.item_id].name, qty=l.qty, price_cents=items[l.item_id].price_cents))
    db.commit()
    return {"number": o.number, "track_code": o.track_code, "total_cents": o.total_cents}

def pack(o, lines): return {**o.model_dump(exclude={"restaurant_id"}), "lines": [{"name": l.name, "qty": l.qty} for l in lines if l.order_id == o.id]}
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
    return {"token": jwt.encode({"rid": r.id, "role": u.role, "exp": datetime.utcnow() + timedelta(hours=12)}, SECRET, algorithm="HS256"), "role": u.role}

@app.get("/api/r/{slug}/staff/orders")
def staff_orders(r=Depends(anyStaff), db=Depends(get_db)):
    os_ = db.exec(select(Order).where(Order.restaurant_id == r.id, Order.status.in_(["new", "preparing", "ready"])).order_by(Order.id)).all()
    ls = db.exec(select(OrderLine).where(OrderLine.order_id.in_([o.id for o in os_]))).all() if os_ else []
    return [pack(o, ls) for o in os_]
@app.patch("/api/r/{slug}/staff/orders/{oid}")
def staff_update(oid: int, body: StatusIn, r=Depends(anyStaff), db=Depends(get_db)):
    o = db.get(Order, oid)
    if not o or o.restaurant_id != r.id: raise HTTPException(404)
    if body.status: o.status = body.status
    if body.paid is not None: o.paid = body.paid
    db.add(o); db.commit(); return {"ok": True}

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
@app.post("/api/r/{slug}/owner/items", status_code=201)
def add_item(b: ItemIn, r=Depends(owner), db=Depends(get_db)):
    c = db.get(Category, b.category_id)
    if not c or c.restaurant_id != r.id: raise HTTPException(422, "Categoria invalida")
    i = Item(restaurant_id=r.id, **b.model_dump()); db.add(i); db.commit(); return {"id": i.id}
@app.patch("/api/r/{slug}/owner/items/{iid}")
def patch_item(iid: int, b: ItemPatch, r=Depends(owner), db=Depends(get_db)):
    i = db.get(Item, iid)
    if not i or i.restaurant_id != r.id: raise HTTPException(404)
    for k, v in b.model_dump(exclude_unset=True).items(): setattr(i, k, v)
    db.add(i); db.commit(); return {"ok": True}
@app.delete("/api/r/{slug}/owner/items/{iid}")
def del_item(iid: int, r=Depends(owner), db=Depends(get_db)):
    i = db.get(Item, iid)
    if not i or i.restaurant_id != r.id: raise HTTPException(404)
    db.delete(i); db.commit(); return {"ok": True}

@app.get("/")
def home(): return RedirectResponse("/r/star-kebab")
@app.get("/r/{slug}")
def page_menu(slug: str): return FileResponse(ROOT / "static/index.html")
@app.get("/r/{slug}/kitchen")
def page_kitchen(slug: str): return FileResponse(ROOT / "static/kitchen.html")
@app.get("/r/{slug}/admin")
def page_admin(slug: str): return FileResponse(ROOT / "static/admin.html")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
