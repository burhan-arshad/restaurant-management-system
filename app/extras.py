"""Logo, fotos de platos, resenas, reservas, sedes (varias sucursales), restaurante: ajustes y carga rapida de platos."""
import json, re, secrets, shutil
from datetime import datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException, Request, BackgroundTasks
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlmodel import select, func
from zoneinfo import ZoneInfo
from . import billing, console, mailer, storage, langs
from .db import get_db
from .models import Restaurant, User, Category, Item, OptionGroup, Option, DiningTable, Order, OrderLine, Review, Reservation, Org, Translation, now
from .security import limit, make_token
from .main import rest, owner, ops, floor_, hub, need_active, need_feat, tz_of, local_midnight, own_item

router = APIRouter()
EMAIL = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"

# ---------------------------------------------------------------- ajustes del restaurante
class ProfileIn(BaseModel):
    name: str = Field(min_length=2, max_length=60); currency: str = Field(pattern="^[A-Z]{3}$"); timezone: str = Field(max_length=60); language: str = Field("en", pattern="^[a-z]{2}$")
    delivery_on: bool = False; delivery_fee_cents: int = Field(0, ge=0, le=10_000_000); delivery_min_cents: int = Field(0, ge=0, le=10_000_000)
    reservations_on: bool = False; paper_mm: int = 80
    wifi_on: bool = False; wifi_ssid: str = Field("", max_length=32, pattern=r"^[^\x00-\x1f]*$"); wifi_pass: str = Field("", max_length=63, pattern=r"^[^\x00-\x1f]*$")
    wifi_sec: str = Field("WPA", pattern="^(WPA|WEP|nopass)$"); wifi_hidden: bool = False
def profile_dict(r):
    return {"name": r.name, "slug": r.slug, "currency": r.currency, "timezone": r.timezone, "language": r.language, "logo": r.logo, "delivery_on": bool(r.delivery_on), "delivery_fee_cents": r.delivery_fee_cents,
            "delivery_min_cents": r.delivery_min_cents, "reservations_on": bool(r.reservations_on), "paper_mm": r.paper_mm, "is_branch": bool(r.branch_of),
            "wifi_on": bool(r.wifi_on), "wifi_ssid": r.wifi_ssid, "wifi_pass": r.wifi_pass, "wifi_sec": r.wifi_sec, "wifi_hidden": bool(r.wifi_hidden)}
@router.get("/api/r/{slug}/owner/profile")
def profile_get(r=Depends(owner)): return {**profile_dict(r), "currencies": console.CURRENCIES, "languages": langs.languages()}
@router.put("/api/r/{slug}/owner/profile")
def profile_put(b: ProfileIn, r=Depends(owner), db=Depends(get_db)):
    if b.currency not in console.CURRENCIES: raise HTTPException(422, "currency")
    try: ZoneInfo(b.timezone)
    except Exception: raise HTTPException(422, "timezone")
    if b.paper_mm not in (58, 80): raise HTTPException(422, "paper")
    if b.language not in langs.ready_codes(): raise HTTPException(422, "language")
    if b.language != r.language:  # el texto original cambia de idioma: las traducciones viejas ya no valen
        for t in db.exec(select(Translation).where(Translation.restaurant_id == r.id)).all(): db.delete(t)
    r.name = b.name.strip(); r.language = b.language; r.currency = b.currency; r.timezone = b.timezone; r.delivery_on = int(b.delivery_on); r.delivery_fee_cents = b.delivery_fee_cents; r.delivery_min_cents = b.delivery_min_cents
    if b.wifi_on:
        if not b.wifi_ssid.strip(): raise HTTPException(422, "wifi_name")
        if b.wifi_sec == "WPA" and not 8 <= len(b.wifi_pass) <= 63: raise HTTPException(422, "wifi_password")
        if b.wifi_sec == "WEP" and len(b.wifi_pass) < 5: raise HTTPException(422, "wifi_password")
    r.wifi_on = int(b.wifi_on); r.wifi_ssid = b.wifi_ssid.strip(); r.wifi_sec = b.wifi_sec; r.wifi_pass = "" if b.wifi_sec == "nopass" else b.wifi_pass; r.wifi_hidden = int(b.wifi_hidden)
    r.reservations_on = int(b.reservations_on); r.paper_mm = b.paper_mm; db.add(r); db.commit(); return profile_dict(r)

def wifi_payload(ssid, pw, sec, hidden):
    """Texto estandar de los QR de WiFi (lo leen las camaras de iPhone y Android): WIFI:T:WPA;S:red;P:clave;H:true;;"""
    def q(v):
        v = re.sub(r'([\\;,:"])', r"\\\1", v)
        return '"' + v + '"' if re.fullmatch(r"[0-9A-Fa-f]+", v) else v      # una clave solo con digitos/hex se entrecomilla
    return f"WIFI:T:{sec};S:{q(ssid)};" + (f"P:{q(pw)};" if sec != "nopass" else "") + ("H:true;" if hidden else "") + ";"
@router.get("/api/r/{slug}/owner/wifi-qr.svg")
def wifi_qr(r=Depends(owner)):
    """Solo para el propietario: la clave nunca se publica; el dueno imprime el QR desde su panel."""
    import io, segno
    from fastapi.responses import Response
    if not r.wifi_on: raise HTTPException(404, "wifi_off")
    b = io.BytesIO(); segno.make(wifi_payload(r.wifi_ssid, r.wifi_pass, r.wifi_sec, r.wifi_hidden), error="q").save(b, kind="svg", scale=10, border=2, dark="#170f2b", light="#ffffff", xmldecl=False)
    return Response(b.getvalue(), media_type="image/svg+xml", headers={"Cache-Control": "no-store"})

# ---------------------------------------------------------------- logo y fotos
MIME = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}
@router.get("/r/{slug}/img/{name}")
@router.head("/r/{slug}/img/{name}")
def image_file(name: str, r=Depends(rest)):
    m = re.fullmatch(r"i[0-9a-f]{20}\.(png|jpg|webp)", name)
    f = storage.folder(r.id, "img") / name if m else None
    if not f or not f.is_file(): raise HTTPException(404)
    return FileResponse(f, media_type=MIME[m.group(1)], headers={"Cache-Control": "public, max-age=604800, immutable", "X-Content-Type-Options": "nosniff"})
@router.post("/api/r/{slug}/owner/logo", status_code=201)
def logo_up(request: Request, r=Depends(owner), data: bytes = Depends(console.body_bytes), db=Depends(get_db)):
    limit(request, "logo", 30, 3600); old = r.logo; r.logo = storage.save_image(r.id, data); db.add(r); db.commit(); storage.delete_image(r.id, old); return {"logo": r.logo}
@router.delete("/api/r/{slug}/owner/logo")
def logo_del(r=Depends(owner), db=Depends(get_db)):
    old = r.logo; r.logo = ""; db.add(r); db.commit(); storage.delete_image(r.id, old); return {"ok": True}
@router.post("/api/r/{slug}/owner/items/{iid}/image", status_code=201)
def item_image_up(iid: int, request: Request, r=Depends(owner), data: bytes = Depends(console.body_bytes), db=Depends(get_db)):
    limit(request, "dishimg", 200, 3600); i = own_item(db, r, iid); old = i.image; i.image = storage.save_image(r.id, data); db.add(i); db.commit(); storage.delete_image(r.id, old); return {"image": i.image}
@router.delete("/api/r/{slug}/owner/items/{iid}/image")
def item_image_del(iid: int, r=Depends(owner), db=Depends(get_db)):
    i = own_item(db, r, iid); old = i.image; i.image = ""; db.add(i); db.commit(); storage.delete_image(r.id, old); return {"ok": True}

# ---------------------------------------------------------------- estrellas: solo de platos que el cliente pidio
class RevItem(BaseModel): item_id: int; rating: int = Field(ge=1, le=5); comment: str = Field("", max_length=300)
class RevIn(BaseModel): reviews: list[RevItem] = Field(min_length=1, max_length=30)
@router.post("/api/r/{slug}/track/{code}/reviews", status_code=201)
def review_add(code: str, b: RevIn, request: Request, r=Depends(rest), db=Depends(get_db)):
    limit(request, "review", 20, 3600); need_feat(db, r, "reviews")
    o = db.exec(select(Order).where(Order.restaurant_id == r.id, Order.track_code == code)).first()
    if not o: raise HTTPException(404)
    if o.status not in ("ready", "done"): raise HTTPException(409, "review_not_yet")
    ordered = {l.item_id for l in db.exec(select(OrderLine).where(OrderLine.order_id == o.id)).all()}
    if any(x.item_id not in ordered for x in b.reviews): raise HTTPException(422, "review_not_ordered")
    for x in b.reviews:
        ex = db.exec(select(Review).where(Review.order_id == o.id, Review.item_id == x.item_id)).first()
        if ex: ex.rating = x.rating; ex.comment = x.comment.strip(); db.add(ex)
        else: db.add(Review(restaurant_id=r.id, order_id=o.id, item_id=x.item_id, rating=x.rating, comment=x.comment.strip(), customer_name=o.customer_name[:40]))
    db.commit(); return {"ok": True, "count": len(b.reviews)}
@router.get("/api/r/{slug}/owner/reviews")
def reviews_owner(r=Depends(owner), db=Depends(get_db)):
    names = {i.id: i.name for i in db.exec(select(Item).where(Item.restaurant_id == r.id)).all()}
    agg = db.exec(select(Review.item_id, func.avg(Review.rating), func.count(Review.id)).where(Review.restaurant_id == r.id).group_by(Review.item_id)).all()
    last = db.exec(select(Review).where(Review.restaurant_id == r.id).order_by(Review.id.desc()).limit(50)).all()
    return {"items": sorted([{"item_id": a, "name": names.get(a, "(deleted)"), "avg": round(float(b), 1), "n": c} for a, b, c in agg], key=lambda x: (-x["avg"], -x["n"])),
            "latest": [{"item": names.get(x.item_id, ""), "rating": x.rating, "comment": x.comment, "name": x.customer_name, "at": x.created_at.isoformat()} for x in last]}

# ---------------------------------------------------------------- reservas de mesa
class ResIn(BaseModel):
    name: str = Field(min_length=1, max_length=60); phone: str = Field(min_length=6, max_length=30); email: str = Field("", pattern=r"^$|^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=120)
    guests: int = Field(ge=1, le=30); date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$"); time: str = Field(pattern=r"^\d{2}:\d{2}$"); note: str = Field("", max_length=200)
def res_dict(x): return {"id": x.id, "code": x.code, "name": x.name, "phone": x.phone, "email": x.email, "guests": x.guests, "at": x.at.isoformat(timespec="minutes"), "note": x.note, "status": x.status, "table_no": x.table_no}
@router.post("/api/r/{slug}/reservations", status_code=201)
def res_create(b: ResIn, request: Request, bg: BackgroundTasks, r=Depends(rest), db=Depends(get_db)):
    limit(request, "reserve", 5, 3600); need_active(r); need_feat(db, r, "reservations")
    if not r.reservations_on: raise HTTPException(422, "reservations_off")
    try: at = datetime.strptime(f"{b.date} {b.time}", "%Y-%m-%d %H:%M")
    except ValueError: raise HTTPException(422, "res_time")
    local = datetime.now(tz_of(r)).replace(tzinfo=None)
    if at < local + timedelta(minutes=30) or at > local + timedelta(days=90): raise HTTPException(422, "res_time")
    if db.exec(select(func.count(Reservation.id)).where(Reservation.restaurant_id == r.id, Reservation.status == "pending")).one() >= 200: raise HTTPException(429, "res_full")
    x = Reservation(restaurant_id=r.id, code=secrets.token_urlsafe(6), name=b.name.strip(), phone=b.phone.strip(), email=b.email.strip().lower(), guests=b.guests, at=at, note=b.note.strip())
    db.add(x); db.commit(); db.refresh(x); bg.add_task(hub.pub, f"k:{r.id}")
    ow = console.owner_of(db, r.id)
    if ow: mailer.notify(ow.username, f"New reservation: {x.name}, {x.guests} guests", f"{r.name}\n{x.name} ({x.phone})\n{x.guests} guests on {x.at:%Y-%m-%d %H:%M}\n{x.note}\nOpen your admin panel > Bookings to confirm.")
    return {"code": x.code, "status": x.status}
@router.get("/api/r/{slug}/reservations/{code}")
def res_status(code: str, r=Depends(rest), db=Depends(get_db)):
    x = db.exec(select(Reservation).where(Reservation.restaurant_id == r.id, Reservation.code == code)).first()
    if not x: raise HTTPException(404)
    d = res_dict(x); d.pop("phone"); d.pop("email"); return d
@router.post("/api/r/{slug}/reservations/{code}/cancel")
def res_cancel(code: str, bg: BackgroundTasks, r=Depends(rest), db=Depends(get_db)):
    x = db.exec(select(Reservation).where(Reservation.restaurant_id == r.id, Reservation.code == code)).first()
    if not x: raise HTTPException(404)
    if x.status in ("pending", "confirmed"): x.status = "cancelled"; db.add(x); db.commit(); bg.add_task(hub.pub, f"k:{r.id}")
    return {"status": x.status}
@router.get("/api/r/{slug}/owner/reservations")
def res_list(scope: str = "upcoming", r=Depends(ops), db=Depends(get_db)):
    q = select(Reservation).where(Reservation.restaurant_id == r.id)
    if scope == "upcoming": q = q.where(Reservation.at >= datetime.now(tz_of(r)).replace(tzinfo=None) - timedelta(hours=3), Reservation.status.in_(("pending", "confirmed"))).order_by(Reservation.at)
    else: q = q.order_by(Reservation.at.desc()).limit(200)
    return [res_dict(x) for x in db.exec(q).all()]
class ResPatch(BaseModel): status: str = Field(pattern="^(pending|confirmed|cancelled|seated|no_show)$"); table_no: str = Field("", max_length=10)
@router.patch("/api/r/{slug}/owner/reservations/{xid}")
def res_patch(xid: int, b: ResPatch, bg: BackgroundTasks, r=Depends(ops), db=Depends(get_db)):
    x = db.get(Reservation, xid)
    if not x or x.restaurant_id != r.id: raise HTTPException(404)
    was = x.status; x.status = b.status; x.table_no = b.table_no.strip(); db.add(x); db.commit(); bg.add_task(hub.pub, f"k:{r.id}")
    if x.email and was != b.status and b.status in ("confirmed", "cancelled"):
        word = "confirmed" if b.status == "confirmed" else "cancelled"
        mailer.notify(x.email, f"{r.name}: your reservation is {word}", f"Hello {x.name},\nYour reservation at {r.name} for {x.guests} on {x.at:%Y-%m-%d at %H:%M} is {word}.")
    return res_dict(x)

# ---------------------------------------------------------------- varias sedes (sucursales)
def org_branches(db, r):
    if not r.org_id: return [r]
    return db.exec(select(Restaurant).where(Restaurant.org_id == r.org_id).order_by(Restaurant.id)).all()
def branch_plan(db): return billing.plan_of(db, "branch")
def branch_dict(x, main_id):
    return {"slug": x.slug, "name": x.name, "status": x.status, "effective": billing.effective_status(x), "valid_until": x.valid_until.isoformat() if x.valid_until else None, "is_main": x.id == main_id, "city": x.city}
@router.get("/api/r/{slug}/owner/branches")
def branches_get(r=Depends(owner), db=Depends(get_db)):
    bs = org_branches(db, r); main = min(b.id for b in bs); p = branch_plan(db)
    return {"branches": [branch_dict(x, main) for x in bs], "fee_month_cents": p.price_month_cents if p else 0, "fee_year_cents": p.price_year_cents if p else 0, "currency": console.billing_currency(db),
            "instructions": console.payment_instructions(db), "current": r.slug}
class BranchIn(BaseModel): name: str = Field(min_length=2, max_length=60); city: str = Field("", max_length=60); tables: int = Field(10, ge=0, le=50); copy_menu: bool = True
def copy_files(old, new):
    for kind in ("models", "img"):
        src = storage.uploads_dir() / str(old) / kind
        if src.is_dir(): shutil.copytree(src, storage.uploads_dir() / str(new) / kind, dirs_exist_ok=True)
def clone_menu(db, src, dst):
    cmap = {}
    for c in db.exec(select(Category).where(Category.restaurant_id == src.id)).all():
        n = Category(restaurant_id=dst.id, name=c.name, name_en=c.name_en, sort=c.sort); db.add(n); db.commit(); db.refresh(n); cmap[c.id] = n.id
    snap = [(i.id, i.category_id, i.model_dump(exclude={"id", "restaurant_id", "category_id"})) for i in db.exec(select(Item).where(Item.restaurant_id == src.id)).all()]
    for iid, icat, d in snap:
        n = Item(restaurant_id=dst.id, category_id=cmap[icat], **d); db.add(n); db.commit(); db.refresh(n)
        for g in db.exec(select(OptionGroup).where(OptionGroup.item_id == iid)).all():
            ng = OptionGroup(restaurant_id=dst.id, item_id=n.id, name=g.name, name_en=g.name_en, required=g.required, multi=g.multi, sort=g.sort); db.add(ng); db.commit(); db.refresh(ng)
            for o in db.exec(select(Option).where(Option.group_id == g.id)).all(): db.add(Option(group_id=ng.id, name=o.name, name_en=o.name_en, price_cents=o.price_cents))
            db.commit()
@router.post("/api/r/{slug}/owner/branches", status_code=201)
def branch_add(b: BranchIn, request: Request, r=Depends(owner), db=Depends(get_db)):
    limit(request, "branch", 5, 86400); need_feat(db, r, "branches")
    ow = console.owner_of(db, r.id); bp = branch_plan(db)
    if not ow or not bp: raise HTTPException(503, "branches_unavailable")
    if len(org_branches(db, r)) >= 20: raise HTTPException(422, "branch_limit")
    if not r.org_id:
        o = Org(name=r.name, owner_email=ow.username); db.add(o); db.commit(); db.refresh(o); r.org_id = o.id; db.add(r); db.commit()
    main = min(org_branches(db, r), key=lambda x: x.id)
    base = re.sub(r"[^a-z0-9]+", "-", b.name.lower()).strip("-")[:30] or "branch"; slug, n = base, 1
    while db.exec(select(Restaurant).where(Restaurant.slug == slug)).first(): n += 1; slug = f"{base}-{n}"
    nr = Restaurant(slug=slug, name=b.name.strip(), currency=main.currency, timezone=main.timezone, language=main.language, logo="", org_id=main.org_id, branch_of=main.id, status="pending", plan="branch", created_at=now(), agent_id=main.agent_id,
                    contact_name=main.contact_name, phone=main.phone, city=b.city.strip() or main.city, billing_email=main.billing_email, paper_mm=main.paper_mm, reservations_on=main.reservations_on,
                    delivery_on=main.delivery_on, delivery_fee_cents=main.delivery_fee_cents, delivery_min_cents=main.delivery_min_cents)
    billing.apply_plan(nr, bp); db.add(nr); db.commit(); db.refresh(nr)
    db.add(User(restaurant_id=nr.id, username=ow.username, password_hash=ow.password_hash, role="owner", totp_enabled=ow.totp_enabled, totp_secret=ow.totp_secret, recovery_hashes=ow.recovery_hashes))
    for t in range(1, min(b.tables, nr.max_tables) + 1): db.add(DiningTable(restaurant_id=nr.id, number=t))
    db.commit()
    if main.logo: copy_files(main.id, nr.id); nr.logo = main.logo; db.add(nr); db.commit()
    if b.copy_menu: clone_menu(db, main, nr); copy_files(main.id, nr.id)
    billing.log(db, "branch_request", nr.id, f"of {main.slug}")
    mailer.notify(console.DEFAULT_ADMIN, f"Extra branch request: {nr.name}", f"{main.name} asks for a new branch: {nr.name}. Fee: {bp.price_month_cents / 100:.2f}/month. Approve it after the payment arrives.")
    return {"slug": nr.slug, "status": nr.status, "fee_month_cents": bp.price_month_cents, "fee_year_cents": bp.price_year_cents}
@router.post("/api/r/{slug}/owner/branches/{bslug}/proofs", status_code=201)
def branch_proof(bslug: str, request: Request, r=Depends(owner), data: bytes = Depends(console.body_bytes), m: console.ProofMeta = Depends(), db=Depends(get_db)):
    limit(request, "proof", 20, 3600)
    t = db.exec(select(Restaurant).where(Restaurant.slug == bslug)).first()
    if not t or not r.org_id or t.org_id != r.org_id: raise HTTPException(404)
    return console.proof_dict(console.add_proof(db, t, data, m, console.owner_of(db, r.id).username, "owner"))
@router.post("/api/r/{slug}/owner/switch/{bslug}")
def branch_switch(bslug: str, request: Request, r=Depends(owner), db=Depends(get_db)):
    limit(request, "switch", 60, 3600)
    t = db.exec(select(Restaurant).where(Restaurant.slug == bslug)).first()
    me = console.owner_of(db, r.id)
    if not t or not me or not r.org_id or t.org_id != r.org_id: raise HTTPException(404)
    if t.status in billing.LOCKED: raise HTTPException(403, "pending_approval" if t.status == "pending" else "blocked")
    u = db.exec(select(User).where(User.restaurant_id == t.id, User.role == "owner", User.username == me.username)).first()
    if not u: raise HTTPException(404)
    if u.password_hash != me.password_hash: u.password_hash = me.password_hash; db.add(u); db.commit(); db.refresh(u)
    return {"token": make_token(t, u), "slug": t.slug, "role": "owner", "url": f"/r/{t.slug}/admin"}
@router.get("/api/r/{slug}/owner/org-report")
def org_report(r=Depends(owner), db=Depends(get_db)):
    out = []; d30 = now() - timedelta(days=30)
    for x in org_branches(db, r):
        if x.status in billing.LOCKED: continue
        def tot(since_): 
            row = db.exec(select(func.count(Order.id), func.coalesce(func.sum(Order.total_cents), 0)).where(Order.restaurant_id == x.id, Order.status != "cancelled", Order.created_at >= since_)).one(); return int(row[0]), int(row[1])
        t, t30 = tot(local_midnight(x)), tot(d30)
        out.append({"slug": x.slug, "name": x.name, "currency": x.currency, "orders_today": t[0], "sales_today_cents": t[1], "orders_30d": t30[0], "sales_30d_cents": t30[1]})
    return out

