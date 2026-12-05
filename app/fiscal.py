"""Facturas simplificadas con numeracion correlativa, desglose de IVA y huella SHA-256 encadenada
(formato de huella segun la especificacion tecnica de la AEAT para VERI*FACTU).
NO incluye el envio a la AEAT ni el XML/firma: ver README."""
import hashlib, json, re
from datetime import datetime
from zoneinfo import ZoneInfo
from sqlalchemy.exc import IntegrityError
from sqlmodel import select, func
from .models import Invoice, OrderLine, now
MAD = ZoneInfo("Europe/Madrid")

def huella(nif, num, fecha, tipo, cuota, importe, prev, gen):
    campos = [("IDEmisorFactura", nif), ("NumSerieFactura", num), ("FechaExpedicionFactura", fecha), ("TipoFactura", tipo), ("CuotaTotal", cuota), ("ImporteTotal", importe), ("Huella", prev), ("FechaHoraHusoGenRegistro", gen)]
    return hashlib.sha256("&".join(f"{k}={str(v).strip()}" for k, v in campos).encode("utf-8")).hexdigest().upper()
def money(c): return f"{c / 100:.2f}"
def vat_split(total, pct):  # precio con IVA incluido -> (base, cuota) en centimos
    sign = -1 if total < 0 else 1; base = int(abs(total) * 100 / (100 + pct) + 0.5) * sign; return base, total - base
def valid_nif(v):
    v = (v or "").upper().strip()
    if re.fullmatch(r"\d{8}[A-Z]", v): return v[-1] == "TRWAGMYFPDXBNJZSQVHLCKE"[int(v[:8]) % 23]
    if re.fullmatch(r"[XYZ]\d{7}[A-Z]", v): return v[-1] == "TRWAGMYFPDXBNJZSQVHLCKE"[int(str("XYZ".index(v[0])) + v[1:8]) % 23]
    return bool(re.fullmatch(r"[A-HJNPQRSUVW]\d{7}[0-9A-J]", v))  # CIF: solo formato
def _chain(db, r, o_id, kind, total, vat_pct, tip, method, name, lines_json, rectifies=None, reason=""):
    for _ in range(5):
        last = db.exec(select(Invoice).where(Invoice.restaurant_id == r.id).order_by(Invoice.id.desc())).first(); t = datetime.now(MAD); series = f"S{t.year}"
        number = (db.exec(select(func.max(Invoice.number)).where(Invoice.restaurant_id == r.id, Invoice.series == series)).one() or 0) + 1
        base, vat = vat_split(total, vat_pct); full = f"{series}-{number:06d}"; fecha = t.strftime("%d-%m-%Y"); gen = t.isoformat(timespec="seconds"); prev = last.hash if last else ""
        inv = Invoice(restaurant_id=r.id, order_id=o_id, series=series, number=number, full_number=full, kind=kind, fecha_exp=fecha, gen_at=gen, total_cents=total, base_cents=base, vat_cents=vat, vat_pct=vat_pct,
                      tip_cents=tip, payment_method=method, customer_name=name, issuer_nif=r.nif, issuer_name=r.legal_name, issuer_address=r.address, rectifies_id=rectifies, reason=reason, lines_json=lines_json,
                      prev_hash=prev, hash=huella(r.nif, full, fecha, kind, money(vat), money(total), prev, gen))
        try: db.add(inv); db.commit(); db.refresh(inv); return inv
        except IntegrityError: db.rollback()
    raise RuntimeError("No se pudo numerar la factura")
def issue_invoice(db, r, o):
    if not (r.nif and r.legal_name and r.address): return None
    for ex in db.exec(select(Invoice).where(Invoice.order_id == o.id, Invoice.kind == "F2").order_by(Invoice.id)).all():
        if not db.exec(select(Invoice).where(Invoice.rectifies_id == ex.id)).first(): return ex  # ya tiene una factura vigente
    ls = db.exec(select(OrderLine).where(OrderLine.order_id == o.id)).all()
    snap = [{"name": l.name, "name_en": l.name_en, "qty": l.qty, "price_cents": l.price_cents, "options": [x["name"] for x in json.loads(l.options or "[]")], "options_en": [x.get("name_en") for x in json.loads(l.options or "[]")]} for l in ls]
    return _chain(db, r, o.id, "F2", o.total_cents, r.vat_pct, o.tip_cents, o.payment_method, o.customer_name, json.dumps(snap))
def rectify(db, r, inv, reason):
    return _chain(db, r, inv.order_id, "R5", -inv.total_cents, inv.vat_pct, 0, inv.payment_method, inv.customer_name, inv.lines_json, inv.id, reason)
def verify_chain(db, r):
    prev = ""; n = 0
    for i in db.exec(select(Invoice).where(Invoice.restaurant_id == r.id).order_by(Invoice.id)).all():
        n += 1
        if i.prev_hash != prev or i.hash != huella(i.issuer_nif, i.full_number, i.fecha_exp, i.kind, money(i.vat_cents), money(i.total_cents), i.prev_hash, i.gen_at): return {"ok": False, "count": n, "broken_at": i.full_number}
        prev = i.hash
    return {"ok": True, "count": n, "broken_at": None}
