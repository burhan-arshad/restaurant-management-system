"""Delivery con repartidores: rol rider, asignacion, ubicacion en vivo, ETA del repartidor, confirmacion del cliente y pago online (Stripe Checkout)."""
import asyncio, json, math, time, urllib.error, urllib.parse, urllib.request
from datetime import timedelta
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, WebSocket
from pydantic import BaseModel, Field
from sqlmodel import Session, select
from . import aikeys, billing, fiscal
from .db import engine, get_db
from .models import Order, OrderLine, Restaurant, RiderPos, User, now
from .main import base, hub, is_active, need_feat, ops, owner, rest, token_user, ws_loop

router = APIRouter()
DEFAULT_TRAVEL_MIN = 15  # si el repartidor aun no dio su tiempo
STALE_S = 90  # una posicion mas vieja que esto se muestra como "sin senal"
ZERO_DEC = {"BIF", "CLP", "DJF", "GNF", "JPY", "KMF", "KRW", "MGA", "PYG", "RWF", "UGX", "VND", "VUV", "XAF", "XOF", "XPF"}
_last_pub = {}  # rider_id -> ultima vez que se aviso a los clientes (maximo 1 aviso cada 4 s)

def mins_since(t): return (now() - t).total_seconds() / 60 if t else 0
def pub_order(bg, r, o):
    bg.add_task(hub.pub, f"k:{r.id}"); bg.add_task(hub.pub, f"t:{o.track_code}")
    if o.rider_id: bg.add_task(hub.pub, f"rd:{r.id}:{o.rider_id}")

# ------------------------------------------------------------------ ajustes del dueno (Stripe + ubicacion del local)
class DeliverySettingsIn(BaseModel):
    stripe_on: bool = False; stripe_key: str = Field("", max_length=200); stripe_clear: bool = False
    rest_lat: float | None = Field(None, ge=-90, le=90); rest_lng: float | None = Field(None, ge=-180, le=180)
def settings_dict(r):
    key = aikeys.unseal(r.stripe_key) if r.stripe_key else ""
    return {"delivery_on": bool(r.delivery_on), "stripe_on": bool(r.stripe_on), "stripe_set": bool(key), "stripe_mask": aikeys.mask(key) if key else "", "rest_lat": r.rest_lat, "rest_lng": r.rest_lng}
@router.get("/api/r/{slug}/owner/delivery")
def settings_get(r=Depends(owner)): return settings_dict(r)
@router.put("/api/r/{slug}/owner/delivery")
def settings_put(b: DeliverySettingsIn, r=Depends(owner), db=Depends(get_db)):
    need_feat(db, r, "delivery")
    if b.stripe_clear: r.stripe_key = ""; r.stripe_on = 0
    k = b.stripe_key.strip()
    if k:
        if not (k.startswith("sk_") or k.startswith("rk_")) or len(k) < 20 or not k.isascii() or any(c.isspace() for c in k): raise HTTPException(422, "stripe_key")
        stripe_call(k, "GET", "/v1/balance", check=True)  # solo falla si Stripe dice que la clave no vale; sin red se acepta
        r.stripe_key = aikeys.seal(k)
    r.stripe_on = 1 if b.stripe_on and r.stripe_key and not b.stripe_clear else 0
    if b.stripe_on and not r.stripe_key: raise HTTPException(422, "stripe_key")
    r.rest_lat, r.rest_lng = b.rest_lat, b.rest_lng
    db.add(r); db.commit(); return settings_dict(r)

# ------------------------------------------------------------------ Stripe (sin libreria: la API es REST)
def stripe_call(key, method, path, data=None, check=False):
    req = urllib.request.Request("https://api.stripe.com" + path, method=method, headers={"Authorization": "Bearer " + key, "Content-Type": "application/x-www-form-urlencoded"},
                                 data=urllib.parse.urlencode(data).encode() if data else None)
    try:
        with urllib.request.urlopen(req, timeout=12) as f: return json.loads(f.read())
    except urllib.error.HTTPError as e:
        if check and e.code not in (401, 403): return {}
        raise HTTPException(502 if not check else 422, "stripe_key" if check else "stripe_error")
    except Exception:
        if check: return {}
        raise HTTPException(502, "stripe_error")
def stripe_amount(r, o):
    cents = o.total_cents + o.tip_cents
    return cents // 100 if r.currency in ZERO_DEC else cents
def stripe_key_of(r):
    if not (r.stripe_on and r.stripe_key): raise HTTPException(422, "online_off")
    k = aikeys.unseal(r.stripe_key)
    if not k: raise HTTPException(422, "online_off")
    return k
def mark_paid(db, r, o):
    if o.paid: return
    o.paid = True; o.paid_at = now(); db.add(o); db.commit()
    if billing.features(db, r)["invoices"]:
        try: fiscal.issue_invoice(db, r, o)
        except Exception: pass  # el cobro ya esta hecho; la factura se puede emitir luego desde la ficha

def order_by_code(db, r, code):
    o = db.exec(select(Order).where(Order.restaurant_id == r.id, Order.track_code == code)).first()
    if not o: raise HTTPException(404, "Pedido no encontrado")
    return o
@router.post("/api/r/{slug}/track/{code}/pay")
def pay_start(code: str, request: Request, r=Depends(rest), db=Depends(get_db)):
    from .security import limit
    limit(request, "stripepay", 15, 600)
    o = order_by_code(db, r, code)
    if o.paid or o.payment_method != "online" or o.status == "cancelled": raise HTTPException(409, "not_payable")
    key = stripe_key_of(r); home = f"{base(request)}/r/{r.slug}"
    s = stripe_call(key, "POST", "/v1/checkout/sessions", {
        "mode": "payment", "success_url": home + "?paid=1", "cancel_url": home + "?paid=0", "client_reference_id": o.track_code,
        "line_items[0][quantity]": 1, "line_items[0][price_data][currency]": r.currency.lower(), "line_items[0][price_data][unit_amount]": stripe_amount(r, o),
        "line_items[0][price_data][product_data][name]": f"{r.name} - #{o.number}"})
    if not s.get("url") or not s.get("id"): raise HTTPException(502, "stripe_error")
    o.stripe_session = s["id"]; db.add(o); db.commit(); return {"url": s["url"]}
@router.post("/api/r/{slug}/track/{code}/pay/verify")
def pay_verify(code: str, bg: BackgroundTasks, request: Request, r=Depends(rest), db=Depends(get_db)):
    from .security import limit
    limit(request, "stripeverify", 40, 600)
    o = order_by_code(db, r, code)
    if o.paid: return {"paid": True}
    if o.payment_method != "online" or not o.stripe_session: return {"paid": False}
    s = stripe_call(stripe_key_of(r), "GET", "/v1/checkout/sessions/" + urllib.parse.quote(o.stripe_session))
    ok = s.get("payment_status") == "paid" and s.get("amount_total") == stripe_amount(r, o) and str(s.get("currency", "")).upper() == r.currency  # el importe debe coincidir con el pedido actual
    if ok: mark_paid(db, r, o); pub_order(bg, r, o)
    return {"paid": bool(ok)}

# ------------------------------------------------------------------ vista del cliente (se mezcla en GET /track/{code})
def kitchen_left(o):
    if o.status in ("ready", "done", "cancelled"): return 0
    if o.status == "preparing" and o.started_at: return max(0, math.ceil(o.eta_minutes - mins_since(o.started_at)))
    return o.eta_minutes
def track_extra(db, r, o, d):
    for k in ("rider_id", "stripe_session", "eta_set_at"): d.pop(k, None)
    if o.channel != "delivery": return d
    kl = kitchen_left(o); pos = None
    if o.dstatus == "picked" and o.rider_id:
        p = db.get(RiderPos, o.rider_id)
        if p: pos = {"lat": p.lat, "lng": p.lng, "age_s": int((now() - p.updated_at).total_seconds())}
    if o.dstatus == "delivered": travel = 0
    elif o.rider_eta_min and o.eta_set_at: travel = max(1, math.ceil(o.rider_eta_min - mins_since(o.eta_set_at))) if o.dstatus == "picked" else o.rider_eta_min
    else: travel = DEFAULT_TRAVEL_MIN
    d["delivery"] = {"dstatus": o.dstatus, "rider_name": o.rider_name, "kitchen_left_min": kl, "travel_min": travel, "eta_from_rider": bool(o.rider_eta_min), "total_min": 0 if o.dstatus == "delivered" else (travel if o.dstatus == "picked" else kl + travel),
                     "rider": pos, "cust": {"lat": o.cust_lat, "lng": o.cust_lng} if o.cust_lat is not None else None, "rest": {"lat": r.rest_lat, "lng": r.rest_lng} if r.rest_lat is not None else None,
                     "cust_ok": o.cust_ok, "online_pending": o.payment_method == "online" and not o.paid and o.status != "cancelled", "stripe": bool(r.stripe_on and r.stripe_key), "stale_s": STALE_S}
    return d
class ReceivedIn(BaseModel): ok: bool
@router.post("/api/r/{slug}/track/{code}/received")
def received(code: str, b: ReceivedIn, bg: BackgroundTasks, request: Request, r=Depends(rest), db=Depends(get_db)):
    from .security import limit
    limit(request, "received", 20, 600)
    o = order_by_code(db, r, code)
    if o.channel != "delivery" or o.dstatus != "delivered": raise HTTPException(409, "not_delivered")
    o.cust_ok = 1 if b.ok else 2; db.add(o); db.commit(); pub_order(bg, r, o); return {"ok": True}

# ------------------------------------------------------------------ asignacion (dueno / cajero)
def rider_rows(db, r):
    us = db.exec(select(User).where(User.restaurant_id == r.id, User.role == "rider").order_by(User.username)).all()
    pos = {p.user_id: p for p in db.exec(select(RiderPos).where(RiderPos.restaurant_id == r.id)).all()}
    busy = {}
    for o in db.exec(select(Order).where(Order.restaurant_id == r.id, Order.channel == "delivery", Order.dstatus.in_(["assigned", "picked"]))).all(): busy[o.rider_id] = busy.get(o.rider_id, 0) + 1
    return [{"id": u.id, "username": u.username, "active": busy.get(u.id, 0), "pos": ({"lat": pos[u.id].lat, "lng": pos[u.id].lng, "age_s": int((now() - pos[u.id].updated_at).total_seconds())} if u.id in pos else None)} for u in us]
@router.get("/api/r/{slug}/owner/riders")
def riders_list(r=Depends(ops), db=Depends(get_db)): return rider_rows(db, r)
def expire_online(db, r):  # pedido con pago online sin pagar tras 45 min: se cancela solo
    for o in db.exec(select(Order).where(Order.restaurant_id == r.id, Order.payment_method == "online", Order.paid == False, Order.status == "new", Order.created_at < now() - timedelta(minutes=45))).all():  # noqa: E712
        o.status = "cancelled"; db.add(o)
    db.commit()
def delivery_row(o, lines):
    return {"id": o.id, "number": o.number, "name": o.customer_name, "phone": o.phone, "address": o.address, "lat": o.cust_lat, "lng": o.cust_lng, "note": o.note, "status": o.status, "dstatus": o.dstatus,
            "rider_id": o.rider_id, "rider_name": o.rider_name, "rider_eta_min": o.rider_eta_min, "total_cents": o.total_cents, "tip_cents": o.tip_cents, "paid": o.paid, "payment_method": o.payment_method,
            "created_at": o.created_at.isoformat(), "kitchen_left_min": kitchen_left(o), "cust_ok": o.cust_ok, "track_code": o.track_code,
            "summary": ", ".join(f"{l.qty}× {l.name}" for l in lines)}
@router.get("/api/r/{slug}/owner/deliveries")
def deliveries(r=Depends(ops), db=Depends(get_db)):
    expire_online(db, r)
    os_ = db.exec(select(Order).where(Order.restaurant_id == r.id, Order.channel == "delivery", Order.status != "cancelled", Order.created_at >= now() - timedelta(hours=14)).order_by(Order.id.desc())).all()
    os_ = [o for o in os_ if o.dstatus != "delivered" or o.cust_ok == 2 or (o.delivered_at and mins_since(o.delivered_at) < 120)]
    ls = db.exec(select(OrderLine).where(OrderLine.order_id.in_([o.id for o in os_]))).all() if os_ else []
    return {"orders": [delivery_row(o, [l for l in ls if l.order_id == o.id]) for o in os_], "riders": rider_rows(db, r)}
class AssignIn(BaseModel): rider_id: int = Field(ge=0)
def own_delivery(db, r, oid):
    o = db.get(Order, oid)
    if not o or o.restaurant_id != r.id or o.channel != "delivery": raise HTTPException(404)
    return o
@router.post("/api/r/{slug}/owner/orders/{oid}/assign")
def assign(oid: int, b: AssignIn, bg: BackgroundTasks, r=Depends(ops), db=Depends(get_db)):
    o = own_delivery(db, r, oid)
    if o.status in ("cancelled", "done") or o.dstatus in ("picked", "delivered"): raise HTTPException(409, "cannot_assign")
    if o.payment_method == "online" and not o.paid: raise HTTPException(409, "unpaid_online")
    old = o.rider_id
    if b.rider_id == 0: o.rider_id = None; o.rider_name = ""; o.dstatus = ""; o.rider_eta_min = 0; o.eta_set_at = None; o.assigned_at = None
    else:
        u = db.get(User, b.rider_id)
        if not u or u.restaurant_id != r.id or u.role != "rider": raise HTTPException(404, "rider")
        if u.id != old: o.rider_eta_min = 0; o.eta_set_at = None
        o.rider_id = u.id; o.rider_name = u.username; o.dstatus = "assigned"; o.assigned_at = now()
    db.add(o); db.commit(); pub_order(bg, r, o)
    if old and old != o.rider_id: bg.add_task(hub.pub, f"rd:{r.id}:{old}")
    return {"ok": True}
def finish(db, r, o, bg):  # entregado: cierra el pedido y, si era contra reembolso, lo cobra
    o.dstatus = "delivered"; o.delivered_at = now(); o.status = "done"
    db.add(o); db.commit()
    if not o.paid: mark_paid(db, r, o)
    pub_order(bg, r, o)
@router.post("/api/r/{slug}/owner/orders/{oid}/delivered")
def manual_delivered(oid: int, bg: BackgroundTasks, r=Depends(ops), db=Depends(get_db)):
    o = own_delivery(db, r, oid)
    if o.status == "cancelled" or o.dstatus == "delivered": raise HTTPException(409, "cannot_deliver")
    if o.payment_method == "online" and not o.paid: raise HTTPException(409, "unpaid_online")
    finish(db, r, o, bg); return {"ok": True}

# ------------------------------------------------------------------ repartidor
def rider_dep(request: Request, r=Depends(rest), db=Depends(get_db)):
    u = token_user(request.headers.get("authorization", "")[7:], r, db)
    if not u: raise HTTPException(401, "auth")
    if u.role != "rider": raise HTTPException(403, "forbidden")
    if not is_active(r): raise HTTPException(403, "Suscripcion inactiva")
    need_feat(db, r, "delivery"); return r, u
@router.get("/api/r/{slug}/rider/me")
def rider_me(ru=Depends(rider_dep)):
    r, u = ru; return {"username": u.username, "restaurant": r.name, "currency": r.currency, "rest": {"lat": r.rest_lat, "lng": r.rest_lng} if r.rest_lat is not None else None}
@router.get("/api/r/{slug}/rider/orders")
def rider_orders(ru=Depends(rider_dep), db=Depends(get_db)):
    r, u = ru
    os_ = db.exec(select(Order).where(Order.restaurant_id == r.id, Order.rider_id == u.id, Order.dstatus.in_(["assigned", "picked"]), Order.status != "cancelled").order_by(Order.id)).all()
    ls = db.exec(select(OrderLine).where(OrderLine.order_id.in_([o.id for o in os_]))).all() if os_ else []
    return [{**delivery_row(o, [l for l in ls if l.order_id == o.id]), "to_collect_cents": 0 if o.paid else o.total_cents + o.tip_cents} for o in os_]
def my_order(db, r, u, oid):
    o = db.get(Order, oid)
    if not o or o.restaurant_id != r.id or o.rider_id != u.id or o.channel != "delivery": raise HTTPException(404)
    return o
class EtaIn(BaseModel): minutes: int = Field(ge=1, le=180)
@router.post("/api/r/{slug}/rider/orders/{oid}/eta")
def rider_eta(oid: int, b: EtaIn, bg: BackgroundTasks, ru=Depends(rider_dep), db=Depends(get_db)):
    r, u = ru; o = my_order(db, r, u, oid)
    if o.dstatus not in ("assigned", "picked"): raise HTTPException(409, "bad_state")
    o.rider_eta_min = b.minutes; o.eta_set_at = now(); db.add(o); db.commit(); pub_order(bg, r, o); return {"ok": True}
@router.post("/api/r/{slug}/rider/orders/{oid}/pickup")
def rider_pickup(oid: int, bg: BackgroundTasks, ru=Depends(rider_dep), db=Depends(get_db)):
    r, u = ru; o = my_order(db, r, u, oid)
    if o.dstatus != "assigned": raise HTTPException(409, "bad_state")
    if o.status != "ready": raise HTTPException(409, "not_ready")  # la cocina aun no lo tiene listo
    o.dstatus = "picked"; o.picked_at = now()
    if not o.rider_eta_min: o.rider_eta_min = DEFAULT_TRAVEL_MIN; o.eta_set_at = now()
    db.add(o); db.commit(); pub_order(bg, r, o); return {"ok": True}
@router.post("/api/r/{slug}/rider/orders/{oid}/delivered")
def rider_delivered(oid: int, bg: BackgroundTasks, ru=Depends(rider_dep), db=Depends(get_db)):
    r, u = ru; o = my_order(db, r, u, oid)
    if o.dstatus != "picked": raise HTTPException(409, "bad_state")
    finish(db, r, o, bg); return {"ok": True}
class PosIn(BaseModel): lat: float = Field(ge=-90, le=90); lng: float = Field(ge=-180, le=180); acc: int = Field(0, ge=0, le=100000)
@router.post("/api/r/{slug}/rider/location")
def rider_location(b: PosIn, bg: BackgroundTasks, request: Request, ru=Depends(rider_dep), db=Depends(get_db)):
    from .security import limit
    r, u = ru; limit(request, f"rloc:{u.id}", 40, 60)
    p = db.get(RiderPos, u.id) or RiderPos(user_id=u.id, restaurant_id=r.id, lat=b.lat, lng=b.lng)
    p.lat, p.lng, p.acc, p.updated_at, p.restaurant_id = b.lat, b.lng, b.acc, now(), r.id; db.add(p); db.commit()
    t = time.time()
    if t - _last_pub.get(u.id, 0) >= 4:  # los clientes de sus pedidos en camino reciben el aviso, como mucho cada 4 s
        _last_pub[u.id] = t
        for o in db.exec(select(Order).where(Order.rider_id == u.id, Order.dstatus == "picked")).all(): bg.add_task(hub.pub, f"t:{o.track_code}")
        bg.add_task(hub.pub, f"k:{r.id}")
    return {"ok": True}
@router.websocket("/ws/r/{slug}/rider")
async def ws_rider(ws: WebSocket, slug: str):
    await ws.accept()
    try: token = await asyncio.wait_for(ws.receive_text(), 8)
    except Exception: return await ws.close(code=1008)
    if len(token) > 2000: return await ws.close(code=1008)
    with Session(engine) as db:
        r = db.exec(select(Restaurant).where(Restaurant.slug == slug)).first()
        u = token_user(token, r, db) if r else None
        ok = bool(u) and u.role == "rider" and is_active(r)
    if not ok: return await ws.close(code=1008)
    await ws_loop(ws, f"rd:{r.id}:{u.id}")
