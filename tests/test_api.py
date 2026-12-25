import pytest
import os, tempfile
os.environ["DATA_DIR"] = tempfile.mkdtemp(); os.environ["BACKUP_DIR"] = tempfile.mkdtemp(); os.environ["BACKUP_AUTO"] = "0"; os.environ["BILLING_AUTO"] = "0"
os.environ["DATABASE_URL"] = os.getenv("TEST_DATABASE_URL") or f"sqlite:///{tempfile.mkdtemp()}/t.db"  # PostgreSQL: una base vacia
from fastapi.testclient import TestClient
from app.main import app
S = "/api/r/star-kebab"
ADMIN, ADMIN_PW = "burhanarshad707@gmail.com", "clave-admin-de-pruebas"
def admin_headers(c):
    """Fija una contrasena conocida para el admin (solo en la base de datos de pruebas) y entra."""
    from sqlmodel import Session, select
    from app.db import engine
    from app.models import PlatformAccount
    from app.security import hp, HITS
    HITS.clear(); cred = {"email": ADMIN, "password": ADMIN_PW}
    r = c.post("/api/platform/login", json=cred)
    if r.status_code == 200 and not r.json()["must_change"]: return {"Authorization": "Bearer " + r.json()["token"]}
    with Session(engine) as db:
        a = db.exec(select(PlatformAccount).where(PlatformAccount.email == ADMIN)).one(); a.password_hash = hp(ADMIN_PW); a.must_change_password = 0; a.totp_enabled = 0; a.totp_secret = ""; db.add(a); db.commit()
    return {"Authorization": "Bearer " + c.post("/api/platform/login", json={"email": ADMIN, "password": ADMIN_PW}).json()["token"]}
def approve(c, slug):
    H = admin_headers(c); rid = next(x["id"] for x in c.get("/api/platform/restaurants", headers=H).json() if x["slug"] == slug)
    assert c.post(f"/api/platform/restaurants/{rid}/approve", json={}, headers=H).status_code == 200
def signup(c, name, email, tables=10, password="secreto123"):
    r = c.post("/api/signup", json={"restaurant_name": name, "email": email, "password": password, "tables": tables, "currency": "PKR", "timezone": "Asia/Karachi"}); assert r.status_code == 201, r.text
    slug = r.json()["slug"]; approve(c, slug)
    return {"slug": slug, "token": c.post(f"/api/r/{slug}/login", json={"username": email, "password": password}).json()["token"]}
def tok(c, u, p): return {"Authorization": "Bearer " + c.post(f"{S}/login", json={"username": u, "password": p}).json()["token"]}
def pick(it): return [g["options"][0]["id"] for g in it["groups"] if g["required"]]
def test_flow():
    with TestClient(app) as c:
        m = c.get(f"{S}/menu").json(); its = {i["name"]: i for k in m["categories"] for i in k["items"]}; assert len(its) == 14
        assert its["Rollo de ternera"]["name_en"] == "Beef wrap" and m["categories"][1]["name_en"] == "Doner Kebabs" and its["Menú Kebap"]["groups"][0]["options"][0]["name_en"] == "Beef kebab"
        r = its["Rollo de ternera"]; ex = next(g for g in r["groups"] if g["name"] == "Extras")["options"][0]
        bad = c.post(f"{S}/orders", json={"customer_name": "Ana", "channel": "table", "lines": [{"item_id": r["id"], "qty": 1}]}); assert bad.status_code == 422  # falta la salsa obligatoria
        o = c.post(f"{S}/orders", json={"customer_name": "Ana", "channel": "table", "table_no": "5", "price_cents": 1, "lines": [{"item_id": r["id"], "qty": 2, "options": pick(r) + [ex["id"]]}]}).json()
        assert o["total_cents"] == 2 * (r["price_cents"] + ex["price_cents"]) and o["number"] == 1  # precio del servidor, con extras
        menu = its["Menú Kebap"]; assert c.post(f"{S}/orders", json={"customer_name": "Ana", "channel": "takeaway", "lines": [{"item_id": menu["id"], "qty": 1, "options": pick(menu)}]}).json()["number"] == 2
        other = its["Hamburguesa de pollo"]["groups"][0]["options"][0]["id"]
        assert c.post(f"{S}/orders", json={"customer_name": "Ana", "channel": "table", "lines": [{"item_id": r["id"], "qty": 1, "options": pick(r) + [other]}]}).status_code == 422  # opcion de otro plato
        t = c.get(f"{S}/track/{o['track_code']}").json(); assert t["status"] == "new" and "Queso extra" in t["lines"][0]["options"]
        assert c.post(f"{S}/login", json={"username": "owner", "password": "mal"}).status_code == 401
        k = tok(c, "cocina", "cocina123"); lst = c.get(f"{S}/staff/orders", headers=k).json(); assert lst[0]["lines"][0]["qty"] == 2 and lst[0]["lines"][0]["name_en"] == "Beef wrap" and "Extra cheese" in lst[0]["lines"][0]["options_en"]
        assert c.get(f"{S}/staff/orders/{lst[0]['id']}", headers=k).json()["number"] == 1
        assert c.patch(f"{S}/staff/orders/{lst[0]['id']}", json={"status": "ready"}, headers=k).status_code == 200
        w = tok(c, "owner", "admin123"); oid = lst[0]["id"]
        assert c.patch(f"{S}/owner/orders/{oid}", json={"paid": True}, headers=k).status_code == 403  # la cocina no cobra
        assert c.patch(f"{S}/owner/orders/{oid}", json={"paid": True, "tip_cents": 50, "payment_method": "card_counter"}, headers=w).status_code == 200
        tr_ = c.get(f"{S}/track/{o['track_code']}").json(); assert tr_["paid"] is True and tr_["tip_cents"] == 50
        assert c.post(f"{S}/orders", json={"channel": "table", "table_no": "1", "customer_name": "  ", "lines": [{"item_id": its["Lahmacun"]["id"], "qty": 1}]}).status_code == 422
        assert c.post(f"{S}/orders", json={"channel": "table", "table_no": "1", "customer_name": "Ana", "tip_cents": 99999, "lines": [{"item_id": its["Lahmacun"]["id"], "qty": 1}]}).status_code == 422
        assert {x["id"] for x in c.get(f"{S}/owner/orders?scope=live", headers=w).json()} == {oid, oid + 1} and len(c.get(f"{S}/owner/orders?scope=today", headers=w).json()) == 2
        rc = c.get(f"{S}/receipt/{o['track_code']}").json(); assert rc["tip_cents"] == 50 and rc["lines"][0]["price_cents"] == r["price_cents"] + ex["price_cents"]
        for lg in ("es", "en"): pdf = c.get(f"/r/star-kebab/receipt/{o['track_code']}.pdf?lang={lg}&dl=1"); assert pdf.content[:4] == b"%PDF" and "attachment" in pdf.headers["content-disposition"]
        assert c.get(f"/r/star-kebab/receipt/{o['track_code']}").status_code == 200 and c.get(f"{S}/owner/report", headers=w).json()["tips_cents"] == 50
        assert c.post(f"{S}/owner/items", json={"category_id": 1, "name": "x", "price_cents": 100}, headers=k).status_code == 403
        assert c.patch(f"{S}/owner/items/{r['id']}", json={"available": False}, headers=w).status_code == 200
        assert c.post(f"{S}/orders", json={"customer_name": "Ana", "channel": "takeaway", "lines": [{"item_id": r["id"], "qty": 1, "options": pick(r)}]}).status_code == 422
        assert c.post(f"{S}/owner/items/{its['Lahmacun']['id']}/groups", json={"name": "Salsa", "options": [{"name": "Suave", "price_cents": 0}]}, headers=w).status_code == 201
        assert c.get(f"{S}/owner/report", headers=w).json()["orders"] == 2
        assert c.post(f"{S}/orders", json={"customer_name": "Ana", "channel": "table", "table_no": "99", "lines": [{"item_id": its["Lahmacun"]["id"], "qty": 1}]}).status_code == 422
        assert c.put(f"{S}/owner/tables", json={"count": 3}, headers=k).status_code == 403
        assert c.put(f"{S}/owner/tables", json={"count": 3}, headers=w).json()["tables"] == [1, 2, 3] and c.get(f"{S}/tables").json()["tables"] == [1, 2, 3]
        assert c.put(f"{S}/owner/tables", json={"count": 60}, headers=w).status_code == 422
        q = c.get("/r/star-kebab/qr/table/3.svg"); assert q.headers["content-type"] == "image/svg+xml" and q.text.startswith("<svg") and c.get("/r/star-kebab/qr/table/9.svg").status_code == 404
        assert c.get("/r/star-kebab/qr/menu.svg").status_code == 200 and c.get("/r/star-kebab/t/3").status_code == 200
        assert c.patch(f"{S}/owner/categories/{m['categories'][0]['id']}", json={"name_en": "Meals"}, headers=w).status_code == 200 and c.get(f"{S}/menu").json()["categories"][0]["name_en"] == "Meals"
        assert c.patch(f"{S}/owner/items/{its['Lahmacun']['id']}", json={"name_en": "Lahmacun (thin pizza)", "description_en": "Spiced meat"}, headers=w).status_code == 200
        assert c.get(f"{S}/staff/orders").status_code == 401

def test_new_features():
    import app.main as mm; mm.HITS.clear()
    with TestClient(app) as c:
        su = c.post("/api/signup", json={"restaurant_name": "Café Ñandú", "email": "a@b.es", "password": "secreto123", "currency": "EUR", "tables": 3}); assert su.status_code == 201
        slug = su.json()["slug"]; assert "token" not in su.json() and su.json()["status"] == "pending"; approve(c, slug); assert slug == "cafe-nandu" and c.get(f"/api/r/{slug}/tables").json()["tables"] == [1, 2, 3]
        assert c.post("/api/signup", json={"restaurant_name": "Otro", "email": "A@b.es", "password": "secreto123", "currency": "EUR"}).status_code == 409
        assert c.post("/api/signup", json={"restaurant_name": "Cafe Nandu", "email": "z@b.es", "password": "secreto123", "currency": "EUR"}).json()["slug"] == "cafe-nandu-2"
        w = {"Authorization": "Bearer " + c.post(f"/api/r/{slug}/login", json={"username": "a@b.es", "password": "secreto123"}).json()["token"]}; P = f"/api/r/{slug}"
        assert c.post(f"{P}/owner/staff", json={"username": "cocina1", "password": "Cocina-77-xy", "role": "kitchen"}, headers=w).status_code == 201
        assert c.post(f"{P}/owner/staff", json={"username": "cocina1", "password": "Cocina-77-xy", "role": "kitchen"}, headers=w).status_code == 409
        sl = c.get(f"{P}/owner/staff", headers=w).json(); assert [u["role"] for u in sl] == ["owner", "kitchen"]
        assert c.delete(f"{P}/owner/staff/{sl[0]['id']}", headers=w).status_code == 400  # ultimo propietario
        assert c.post(f"{P}/owner/staff/{sl[1]['id']}/password", json={"password": "nueva123"}, headers=w).status_code == 200
        assert c.post(f"{P}/login", json={"username": "cocina1", "password": "nueva123"}).status_code == 200
        cid = c.post(f"{P}/owner/categories", json={"name": "Kebabs"}, headers=w).json()["id"]
        assert c.post(f"{P}/owner/items", json={"category_id": cid, "name": "Kebap pollo", "price_cents": 650, "allergens": "gluten"}, headers=w).status_code == 201
        mn = c.get(f"{P}/menu").json()["categories"][0]["items"]; assert mn[0]["price_cents"] == 650 and mn[0]["allergens"] == "gluten"
        o = c.post(f"{P}/orders", json={"customer_name": "Ana", "channel": "table", "table_no": "2", "lines": [{"item_id": mn[0]["id"], "qty": 1}]}).json()
        assert c.post(f"{P}/track/{o['track_code']}/cancel").status_code == 200 and c.get(f"{P}/track/{o['track_code']}").json()["status"] == "cancelled"
        k = {"Authorization": "Bearer " + c.post(f"{P}/login", json={"username": "cocina1", "password": "nueva123"}).json()["token"]}
        o2 = c.post(f"{P}/orders", json={"customer_name": "Ana", "channel": "table", "table_no": "1", "lines": [{"item_id": mn[0]["id"], "qty": 1}]}).json()
        oid = c.get(f"{P}/staff/orders", headers=k).json()[0]["id"]; c.patch(f"{P}/staff/orders/{oid}", json={"status": "preparing"}, headers=k)
        assert c.post(f"{P}/track/{o2['track_code']}/cancel").status_code == 409

def test_day_roles_eta_alerts(monkeypatch):
    import app.main as mm; mm.HITS.clear()
    with TestClient(app) as c:
        w = tok(c, "owner", "admin123"); k = tok(c, "cocina", "cocina123"); P = S
        c.post(f"{P}/owner/day/close", json={"counted_cash_cents": 0, "force": True}, headers=w); assert c.post(f"{P}/owner/day/open", json={}, headers=w).status_code == 201  # dia limpio
        its = {i["name"]: i for g in c.get(f"{P}/menu").json()["categories"] for i in g["items"]}
        assert mm.eta_minutes([10, 8, 7], 30) == 15 and mm.eta_minutes([8], 30) == 8 and mm.eta_minutes([8, 8], 100) == 16 and mm.eta_minutes([], 30) == 0
        two = [{"item_id": its["Hamburguesa de ternera"]["id"], "qty": 1}, {"item_id": its["Lahmacun"]["id"], "qty": 1}]  # 10 min + 9 min
        o = c.post(f"{P}/orders", json={"customer_name": "Ali", "channel": "table", "table_no": "3", "lines": two}).json(); assert o["eta_minutes"] == 13 and o["total_cents"] == 1200
        assert c.patch(f"{P}/owner/settings", json={"extra_item_pct": 100}, headers=w).status_code == 200
        assert c.post(f"{P}/orders", json={"customer_name": "Bo", "channel": "takeaway", "lines": two}).json()["eta_minutes"] == 19
        assert c.patch(f"{P}/owner/items/{its['Lahmacun']['id']}", json={"prep_minutes": 20}, headers=w).status_code == 200
        oid = next(x["id"] for x in c.get(f"{P}/owner/orders?scope=today", headers=w).json() if x["track_code"] == o["track_code"]); assert c.get(f"{P}/track/{o['track_code']}").json()["started_at"] is None
        c.patch(f"{P}/staff/orders/{oid}", json={"status": "preparing"}, headers=k); assert c.get(f"{P}/track/{o['track_code']}").json()["started_at"] is not None
        for u, role in (("caja", "cashier"), ("sala", "waiter")): assert c.post(f"{P}/owner/staff", json={"username": u, "password": "clave123", "role": role}, headers=w).status_code == 201
        cj = tok(c, "caja", "clave123"); wt = tok(c, "sala", "clave123")
        assert c.get(f"{P}/owner/orders?scope=live", headers=cj).status_code == 200 and c.get(f"{P}/owner/staff", headers=cj).status_code == 403 and c.post(f"{P}/owner/day/close", json={"counted_cash_cents": 0}, headers=cj).status_code == 403
        assert c.get(f"{P}/owner/orders?scope=live", headers=wt).status_code == 403 and c.get(f"{P}/staff/orders", headers=wt).status_code == 200
        a1 = c.post(f"{P}/alerts", json={"table_no": "3", "reason": "bill"}).json(); assert c.post(f"{P}/alerts", json={"table_no": "3"}).json()["id"] == a1["id"] and c.post(f"{P}/alerts", json={"table_no": "99"}).status_code == 422
        assert len(c.get(f"{P}/staff/alerts", headers=wt).json()) == 1 and c.get(f"{P}/staff/alerts", headers=k).status_code == 403
        assert c.post(f"{P}/staff/alerts/{a1['id']}/resolve", headers=wt).status_code == 200 and c.get(f"{P}/staff/alerts", headers=wt).json() == []
        assert c.patch(f"{P}/owner/orders/{oid}", json={"paid": True}, headers=cj).status_code == 200  # el cajero cobra: 1200 en efectivo
        assert c.post(f"{P}/owner/expenses", json={"description": "Pan", "amount_cents": 500}, headers=w).status_code == 201
        st = c.get(f"{P}/owner/day", headers=w).json(); assert st["open"] and st["cash_cents"] == 1200 and st["expected_cash_cents"] == 700 and st["expenses_cents"] == 500 and len(st["unpaid"]) == 1
        assert c.post(f"{P}/owner/day/close", json={"counted_cash_cents": 700}, headers=w).status_code == 409  # hay un pedido sin cobrar
        cl = c.post(f"{P}/owner/day/close", json={"counted_cash_cents": 650, "notes": "ok", "force": True}, headers=w).json()
        rp = c.get(f"{P}/day-report/{cl['share_code']}").json(); assert rp["difference_cents"] == -50 and rp["net_cents"] == 700 and rp["notes"] == "ok" and rp["restaurant"]["name"] == "Star Kebab"
        for lg in ("es", "en"): pdf = c.get(f"/r/star-kebab/day/{cl['share_code']}.pdf?lang={lg}&dl=1"); assert pdf.content[:4] == b"%PDF" and "attachment" in pdf.headers["content-disposition"]
        assert c.get(f"/r/star-kebab/day/{cl['share_code']}").status_code == 200 and c.get(f"{P}/day-report/nope").status_code == 404
        dl = c.get(f"{P}/owner/days", headers=w).json(); assert dl[0]["difference_cents"] == -50
        assert c.post(f"{P}/owner/days/{dl[0]['id']}/email", json={"to": "a@b.es"}, headers=w).status_code == 503
        sent = []; monkeypatch.setattr(mm, "send_mail", lambda *a: sent.append(a)); assert c.post(f"{P}/owner/days/{dl[0]['id']}/email", json={"to": "a@b.es", "lang": "en"}, headers=w).status_code == 200 and sent[0][0] == "a@b.es" and sent[0][3][:4] == b"%PDF"
        assert c.post(f"{P}/owner/day/open", json={"opening_cash_cents": 10000}, headers=w).status_code == 201 and c.post(f"{P}/owner/day/open", json={}, headers=w).status_code == 409
        assert c.get(f"{P}/owner/day", headers=w).json()["opening_cash_cents"] == 10000


def test_legal_2fa_roles_subscription_modify_backup(monkeypatch):
    import gzip, json as js, sqlite3, time as tm, app.main as mm
    from app import twofa, backup as bk
    from app.db import engine
    from sqlmodel import Session
    mm.HITS.clear(); P = S
    with TestClient(app) as c:
        w = tok(c, "owner", "admin123"); its = {i["name"]: i for g in c.get(f"{P}/menu").json()["categories"] for i in g["items"]}; L1, L2 = its["Lahmacun"]["id"], its["Lahmacun con kebap"]["id"]
        def order(item, qty=1, **k): return c.post(f"{P}/orders", json={"customer_name": "Ana", "channel": "takeaway", "lines": [{"item_id": item, "qty": qty}], **k}).json()
        def oid_of(o): return next(x["id"] for x in c.get(f"{P}/owner/orders?scope=live", headers=w).json() if x["track_code"] == o["track_code"])
        # ---- facturas conformes: numeracion, IVA, huella encadenada, rectificativa
        assert c.put(f"{P}/owner/fiscal", json={"legal_name": "Star Kebab SL", "nif": "12345678A", "address": "Calle Mayor 1, Madrid", "vat_pct": 10}, headers=w).status_code == 422  # letra de control incorrecta
        assert c.put(f"{P}/owner/fiscal", json={"legal_name": "Star Kebab SL", "nif": "12345678Z", "address": "Calle Mayor 1, Madrid", "vat_pct": 10}, headers=w).status_code == 200
        o1, o2 = order(L1), order(L2); i1, i2 = oid_of(o1), oid_of(o2)
        for i in (i1, i2): assert c.patch(f"{P}/owner/orders/{i}", json={"paid": True}, headers=w).status_code == 200
        inv = c.get(f"{P}/owner/invoices", headers=w).json(); a, b = inv[1], inv[0]
        assert a["total_cents"] == 550 and a["base_cents"] == 500 and a["vat_cents"] == 50 and b["total_cents"] == 750 and b["base_cents"] == 682 and b["vat_cents"] == 68
        assert int(b["full_number"][-6:]) == int(a["full_number"][-6:]) + 1 and a["full_number"].startswith("S20") and c.get(f"{P}/owner/invoices/verify", headers=w).json()["ok"]
        assert c.patch(f"{P}/owner/orders/{i1}", json={"paid": False}, headers=w).status_code == 409  # no se "des-cobra" una factura emitida
        assert c.put(f"{P}/owner/fiscal", json={"legal_name": "X SL", "nif": "B12345674", "address": "Otra calle 5, Madrid"}, headers=w).status_code == 409
        with Session(engine) as db:
            from app.models import Invoice
            row = db.get(Invoice, a["id"]); row.total_cents = 1; db.add(row); db.commit(); assert c.get(f"{P}/owner/invoices/verify", headers=w).json() == {"ok": False, "count": c.get(f"{P}/owner/invoices/verify", headers=w).json()["count"], "broken_at": a["full_number"]}
            row.total_cents = 550; db.add(row); db.commit()
        assert c.get(f"{P}/owner/invoices/verify", headers=w).json()["ok"]
        rc = c.post(f"{P}/owner/invoices/{a['id']}/rectify", json={"reason": "Error de cobro"}, headers=w).json(); assert rc["kind"] == "R5" and rc["total_cents"] == -550 and c.post(f"{P}/owner/invoices/{a['id']}/rectify", json={"reason": "otra vez"}, headers=w).status_code == 409
        assert c.get(f"{P}/track/{o1['track_code']}").json()["paid"] is False
        assert c.patch(f"{P}/owner/orders/{i1}", json={"paid": True}, headers=w).status_code == 200 and c.get(f"{P}/receipt/{o1['track_code']}").json()["invoice"]["full_number"] not in (a["full_number"], rc["full_number"])  # nueva factura
        assert c.get(f"{P}/owner/invoices/verify", headers=w).json()["ok"] and c.get(f"{P}/owner/invoices.csv", headers=w).text.startswith("\ufeffNumero;Fecha;Tipo") and c.get(f"/r/star-kebab/receipt/{o2['track_code']}.pdf").content[:4] == b"%PDF"
        # ---- un solo cajero, el propietario no se crea desde el equipo
        for u in c.get(f"{P}/owner/staff", headers=w).json():
            if u["role"] == "cashier": c.delete(f"{P}/owner/staff/{u['id']}", headers=w)  # restos de otros tests
        assert c.post(f"{P}/owner/staff", json={"username": "caja1", "password": "clave123", "role": "cashier"}, headers=w).status_code == 201
        assert c.post(f"{P}/owner/staff", json={"username": "caja2", "password": "clave123", "role": "cashier"}, headers=w).status_code == 409
        assert c.post(f"{P}/owner/staff", json={"username": "otro", "password": "clave123", "role": "owner"}, headers=w).status_code == 422
        # ---- 2FA (TOTP) con codigos de recuperacion
        assert c.post(f"{P}/owner/staff", json={"username": "k2fa", "password": "clave123", "role": "kitchen"}, headers=w).status_code == 201
        shift = [0]; real = tm.time; monkeypatch.setattr(twofa.time, "time", lambda: real() + shift[0]); k = tok(c, "k2fa", "clave123")
        cur = lambda sec: twofa.totp_at(sec, int((real() + shift[0]) // 30)); st = c.post(f"{P}/me/2fa/setup", headers=k).json(); sec = st["secret"]; assert st["qr_svg"].startswith("<svg") and st["uri"].startswith("otpauth://totp/")
        assert c.post(f"{P}/me/2fa/enable", json={"code": "000000"}, headers=k).status_code == 422
        rec = c.post(f"{P}/me/2fa/enable", json={"code": cur(sec)}, headers=k).json()["recovery_codes"]; assert len(rec) == 8 and c.get(f"{P}/me", headers=k).json()["totp_enabled"]
        lg = lambda **x: c.post(f"{P}/login", json={"username": "k2fa", "password": "clave123", **x})
        assert lg().status_code == 401 and lg().json()["detail"] == "2fa_required" and lg(code="123456").json()["detail"] == "2fa_invalid"
        shift[0] = 60; code = cur(sec); assert lg(code=code).status_code == 200 and lg(code=code).status_code == 401  # un codigo no se reutiliza
        assert lg(code=rec[0]).status_code == 200 and lg(code=rec[0]).status_code == 401  # recuperacion: un solo uso
        k = {"Authorization": "Bearer " + lg(code=rec[1]).json()["token"]}; shift[0] = 120
        assert c.post(f"{P}/me/2fa/disable", json={"password": "mal", "code": cur(sec)}, headers=k).status_code == 401 and c.post(f"{P}/me/2fa/disable", json={"password": "clave123", "code": cur(sec)}, headers=k).status_code == 200 and lg().status_code == 200
        shift[0] = 180; sec = c.post(f"{P}/me/2fa/setup", headers=k).json()["secret"]; c.post(f"{P}/me/2fa/enable", json={"code": cur(sec)}, headers=k); uid = next(u["id"] for u in c.get(f"{P}/owner/staff", headers=w).json() if u["username"] == "k2fa")
        assert lg().status_code == 401 and c.post(f"{P}/owner/staff/{uid}/reset-2fa", headers=w).status_code == 200 and lg().status_code == 200  # el propietario puede restablecerlo
        # ---- modificar pedido
        o = order(L1, tip_cents=50); oid = oid_of(o)
        m1 = c.put(f"{P}/track/{o['track_code']}/items", json={"lines": [{"item_id": L2, "qty": 2}]}).json(); t1 = c.get(f"{P}/track/{o['track_code']}").json()
        assert m1["total_cents"] == 1500 and t1["revision"] == 1 and t1["lines"][0]["item_id"] == L2 and t1["lines"][0]["qty"] == 2 and t1["tip_cents"] == 50
        kk = tok(c, "cocina", "cocina123"); c.patch(f"{P}/staff/orders/{oid}", json={"status": "preparing"}, headers=kk)
        assert c.put(f"{P}/track/{o['track_code']}/items", json={"lines": [{"item_id": L1, "qty": 1}]}).status_code == 409  # el cliente ya no puede, la cocina empezo
        assert c.put(f"{P}/staff/orders/{oid}/items", json={"lines": [{"item_id": L1, "qty": 1}]}, headers=w).status_code == 200 and c.get(f"{P}/track/{o['track_code']}").json()["revision"] == 2
        assert c.put(f"{P}/staff/orders/{oid}/items", json={"lines": [{"item_id": L1, "qty": 1}]}, headers=kk).status_code == 403
        c.patch(f"{P}/owner/orders/{oid}", json={"paid": True}, headers=w); assert c.put(f"{P}/staff/orders/{oid}/items", json={"lines": [{"item_id": L1, "qty": 1}]}, headers=w).status_code == 409
        # ---- suscripcion / consola de plataforma
        assert c.get("/api/platform/restaurants").status_code == 401; H = admin_headers(c)
        assert c.get("/api/platform/restaurants", headers=w).status_code == 401; rid = next(x["id"] for x in c.get("/api/platform/restaurants", headers=H).json() if x["slug"] == "star-kebab")
        assert c.patch(f"/api/platform/restaurants/{rid}", json={"status": "suspended"}, headers=H).status_code == 200
        assert c.post(f"{P}/orders", json={"customer_name": "Z", "channel": "takeaway", "lines": [{"item_id": L1, "qty": 1}]}).status_code == 402 and c.get(f"{P}/menu").json()["restaurant"]["open"] is False
        assert c.post(f"{P}/login", json={"username": "cocina", "password": "cocina123"}).status_code == 403 and c.post(f"{P}/login", json={"username": "owner", "password": "admin123"}).status_code == 200 and c.get(f"{P}/owner/subscription", headers=w).json()["active"] is False
        assert c.patch(f"/api/platform/restaurants/{rid}", json={"status": "active", "valid_until": "2000-01-01"}, headers=H).status_code == 200 and c.get(f"{P}/menu").json()["restaurant"]["open"] is False
        assert c.patch(f"/api/platform/restaurants/{rid}", json={"valid_until": ""}, headers=H).status_code == 200 and c.get(f"{P}/menu").json()["restaurant"]["open"] is True
        assert c.post(f"/api/platform/restaurants/{rid}/reset-owner-password", json={"password": "admin123"}, headers=H).status_code == 422  # clave tipica: rechazada
        assert c.post(f"/api/platform/restaurants/{rid}/reset-owner-password", json={"password": "Kebab-Reset-2026"}, headers=H).status_code == 200
        from app.models import User as _U
        from sqlmodel import select
        from app.security import hp
        with Session(engine) as db: u_ = db.exec(select(_U).where(_U.restaurant_id == rid, _U.role == "owner")).first(); u_.password_hash = hp("admin123"); db.add(u_); db.commit()  # la demo vuelve a su clave de pruebas
        # ---- copias de seguridad y restauracion
        assert c.get(f"{P}/owner/backup", headers=w).status_code == 401; w = tok(c, "owner", "admin123")  # cambiar la contrasena cierra las sesiones abiertas
        raw = c.get(f"{P}/owner/backup", headers=w); data = js.loads(gzip.decompress(raw.content)); assert data["tables"]["restaurant"][0]["slug"] == "star-kebab" and len(data["tables"]["invoice"]) >= 3
        with Session(engine) as db: newr = bk.import_restaurant(db, data)
        assert newr.slug == "star-kebab-restored" and len(c.get(f"/api/r/{newr.slug}/menu").json()["categories"]) == len(c.get(f"{P}/menu").json()["categories"])
        w2 = {"Authorization": "Bearer " + c.post(f"/api/r/{newr.slug}/login", json={"username": "owner", "password": "admin123"}).json()["token"]}; assert c.get(f"/api/r/{newr.slug}/owner/invoices/verify", headers=w2).json()["ok"]
        run = c.post(f"{P}/owner/backups/run", headers=w).json()["files"]; assert len(run) == 1 and [x["name"] for x in c.get(f"{P}/owner/backups", headers=w).json()] == run
        assert c.get(f"{P}/owner/backups/{run[0]}", headers=w).status_code == 200 and c.get(f"{P}/owner/backups/../x", headers=w).status_code in (404, 422) and c.get(f"{P}/owner/backups/otro-20260101-0000.json.gz", headers=w).status_code == 404
        bk.run_backup(); snap = next(bk.bdir().glob("db-*")); assert snap.stat().st_size > 0 and (snap.suffix != ".sqlite" or sqlite3.connect(snap).execute("select count(*) from invoice").fetchone()[0] >= 3)

def test_subscription_system(monkeypatch):
    import hmac, hashlib, time as tm, json as js
    from datetime import date, timedelta
    import app.main as mm
    from app import billing, twofa
    mm.HITS.clear()
    with TestClient(app) as c:
        H = admin_headers(c)
        codes = [p["code"] for p in c.get("/api/plans").json()]; assert "basic" in codes and "pro" in codes and "demo" not in codes
        su = signup(c, "Bar Sub", "sub@t.es", 50); slug = su["slug"]; P = f"/api/r/{slug}"; w = {"Authorization": "Bearer " + su["token"]}
        s = c.get(f"{P}/owner/subscription", headers=w).json(); assert s["plan"] == "trial" and s["effective"] == "trial" and 29 <= s["days_left"] <= 30 and s["tables_used"] == 20 == s["max_tables"]  # recortado al limite del plan
        rid = next(x["id"] for x in c.get("/api/platform/restaurants", headers=H).json() if x["slug"] == slug); assert c.get("/api/platform/dashboard", headers=H).json()["counts"].get("trial", 0) >= 1
        cat = c.post(f"{P}/owner/categories", json={"name": "Cat"}, headers=w).json()["id"]; item = c.post(f"{P}/owner/items", json={"category_id": cat, "name": "Plato", "price_cents": 500}, headers=w).json()["id"]
        order = lambda: c.post(f"{P}/orders", json={"customer_name": "Z", "channel": "takeaway", "lines": [{"item_id": item, "qty": 1}]})
        # ---- plan Basic: limites y funciones
        assert c.patch(f"/api/platform/restaurants/{rid}", json={"plan": "basic"}, headers=H).status_code == 200 and c.patch(f"/api/platform/restaurants/{rid}", json={"plan": "nada"}, headers=H).status_code == 422
        s = c.get(f"{P}/owner/subscription", headers=w).json(); assert s["max_tables"] == 15 and s["features"]["team_roles"] is False and s["features"]["invoices"] is True
        assert c.post(f"{P}/owner/staff", json={"username": "cajax", "password": "clave123", "role": "cashier"}, headers=w).status_code == 402 and c.post(f"{P}/owner/staff", json={"username": "kitx", "password": "clave123", "role": "kitchen"}, headers=w).status_code == 201
        assert c.post(f"{P}/alerts", json={"table_no": "1"}).status_code == 402 and c.put(f"{P}/owner/tables", json={"count": 16}, headers=w).status_code == 422
        # ---- pago manual: extiende desde el vencimiento y activa
        old = js.loads(js.dumps(s))["valid_until"]; pay = c.post(f"/api/platform/restaurants/{rid}/payments", json={"amount_cents": 1900, "method": "bank", "months": 1, "reference": "TR-1"}, headers=H); assert pay.status_code == 201
        s2 = c.get(f"{P}/owner/subscription", headers=w).json(); assert s2["status"] == "active" and s2["payments"][0]["amount_cents"] == 1900 and s2["valid_until"] > old
        d = c.get("/api/platform/dashboard", headers=H).json(); assert d["revenue_month_cents"] >= 1900 and d["mrr_cents"] >= 1900
        assert any(p["reference"] == "TR-1" for p in c.get("/api/platform/payments", headers=H).json()) and c.get("/api/platform/payments.csv", headers=H).text.startswith("\ufeffFecha;Restaurante")
        assert c.post(f"/api/platform/restaurants/{rid}/extend", json={"days": 10, "reason": "regalo"}, headers=H).status_code == 200
        # ---- estados efectivos: vigente -> mora (3 dias) -> vencido
        setv = lambda d: c.patch(f"/api/platform/restaurants/{rid}", json={"valid_until": d}, headers=H); eff = lambda: next(x["effective"] for x in c.get("/api/platform/restaurants", headers=H).json() if x["id"] == rid)
        setv((date.today() - timedelta(days=1)).isoformat()); assert eff() == "past_due" and order().status_code == 201 and c.get(f"{P}/menu").json()["restaurant"]["open"] is True
        setv((date.today() - timedelta(days=10)).isoformat()); assert eff() == "expired" and order().status_code == 402 and c.get(f"{P}/menu").json()["restaurant"]["open"] is False
        setv(""); assert eff() == "active"
        # ---- recordatorios (una sola vez por fecha)
        setv((date.today() + timedelta(days=3)).isoformat()); sent = []; monkeypatch.setattr(mm, "send_mail", lambda *a: sent.append(a))
        assert c.post("/api/platform/reminders/run", headers=H).json()["sent"] >= 1 and any(a[0] == "sub@t.es" for a in sent) and c.post("/api/platform/reminders/run", headers=H).json()["sent"] == 0
        # ---- pago manual por el dueno: instrucciones y solicitud registrada
        monkeypatch.setenv("PAYMENT_INSTRUCTIONS", "IBAN ES00 0000"); ck = c.post(f"{P}/owner/subscription/checkout", json={"plan": "pro", "cycle": "year"}, headers=w).json()
        assert ck["mode"] == "manual" and ck["amount_cents"] == 39000 and "IBAN" in ck["instructions"] and c.get("/api/platform/dashboard", headers=H).json()["requests"][0]["plan"] == "pro"
        assert c.post(f"{P}/owner/subscription/checkout", json={"plan": "trial"}, headers=w).status_code == 422
        # ---- Stripe: checkout, firma del webhook, idempotencia, alta/baja
        monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_x"); monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_x"); monkeypatch.setattr(billing, "stripe_post", lambda path, data: {"url": "https://stripe.test/co"})
        assert c.post(f"{P}/owner/subscription/checkout", json={"plan": "pro", "cycle": "year"}, headers=w).json() == {"mode": "stripe", "url": "https://stripe.test/co"}
        def hook(ev, secret="whsec_x"):
            body = js.dumps(ev).encode(); t = str(int(tm.time())); sig = hmac.new(secret.encode(), t.encode() + b"." + body, hashlib.sha256).hexdigest()
            return c.post("/api/stripe/webhook", content=body, headers={"stripe-signature": f"t={t},v1={sig}", "content-type": "application/json"})
        assert hook({"id": "e0", "type": "x", "data": {"object": {}}}, "otra").status_code == 400
        assert hook({"id": "evt_1", "type": "checkout.session.completed", "data": {"object": {"client_reference_id": str(rid), "customer": "cus_1", "subscription": "sub_1", "metadata": {"restaurant_id": str(rid), "plan": "pro", "cycle": "year"}}}}).json()["result"] == "linked"
        assert c.get(f"{P}/owner/subscription", headers=w).json()["plan"] == "pro" and c.get(f"{P}/owner/subscription", headers=w).json()["max_tables"] == 40 and c.get(f"{P}/owner/subscription", headers=w).json()["can_portal"]
        inv = {"id": "evt_2", "type": "invoice.paid", "data": {"object": {"id": "in_1", "subscription": "sub_1", "customer": "cus_1", "amount_paid": 39000, "lines": {"data": [{"price": {"recurring": {"interval": "year"}}}]}, "subscription_details": {"metadata": {"restaurant_id": str(rid), "plan": "pro"}}}}}
        v0 = c.get(f"{P}/owner/subscription", headers=w).json()["valid_until"]; assert hook(inv).json()["result"] == "paid"; v1 = c.get(f"{P}/owner/subscription", headers=w).json()["valid_until"]; assert v1[:4] > v0[:4] or v1[:7] != v0[:7]
        assert hook(inv).json()["result"] == "duplicate" and hook({**inv, "id": "evt_3"}).json()["result"] == "ignored" and c.get(f"{P}/owner/subscription", headers=w).json()["payments"][0]["method"] == "stripe"
        assert c.post(f"{P}/owner/subscription/portal", headers=w).json()["url"] == "https://stripe.test/co" and c.post(f"{P}/owner/subscription/cancel", headers=w).status_code == 200 and c.get(f"{P}/owner/subscription", headers=w).json()["cancel_at_period_end"]
        assert hook({"id": "evt_4", "type": "customer.subscription.deleted", "data": {"object": {"id": "sub_1", "customer": "cus_1", "metadata": {}}}}).json()["result"] == "cancelled" and c.get(f"{P}/menu").json()["restaurant"]["open"] is False
        # ---- planes: crear, aplicar limites, bloquear borrado, funciones apagadas
        monkeypatch.delenv("STRIPE_SECRET_KEY"); assert c.post("/api/platform/plans", json={"code": "mini", "name": "Mini", "price_month_cents": 900, "max_tables": 3, "max_staff": 1, "features": {}}, headers=H).status_code == 201
        assert c.post("/api/platform/plans", json={"code": "mini", "name": "Dup"}, headers=H).status_code == 409 and c.patch(f"/api/platform/restaurants/{rid}", json={"plan": "mini", "status": "active"}, headers=H).status_code == 200
        pm = next(p for p in c.get("/api/platform/plans", headers=H).json() if p["code"] == "mini"); assert pm["restaurants"] == 1 and c.delete("/api/platform/plans/mini", headers=H).status_code == 409
        assert c.patch("/api/platform/plans/mini?apply=1", json={"code": "mini", "name": "Mini", "max_tables": 7, "max_staff": 2, "features": {"invoices": False, "team_roles": False, "table_alerts": False, "cash_close": False}}, headers=H).status_code == 200 and c.get(f"{P}/owner/subscription", headers=w).json()["max_tables"] == 7
        assert c.post(f"{P}/owner/day/open", json={}, headers=w).status_code == 402
        c.put(f"{P}/owner/fiscal", json={"legal_name": "Bar Sub SL", "nif": "12345678Z", "address": "Calle Sol 1, Madrid"}, headers=w); oid = next(x["id"] for x in [] ) if False else None
        # ---- impersonar y registro de auditoria
        imp = c.post(f"/api/platform/restaurants/{rid}/impersonate", headers=H).json(); assert c.get(f"{P}/owner/subscription", headers={"Authorization": "Bearer " + imp["token"]}).status_code == 200 and imp["url"].endswith("#imp=" + imp["token"])
        assert any(x["action"] == "impersonate" for x in c.get("/api/platform/log", headers=H).json()) and c.get(f"/api/platform/restaurants/{rid}/export", headers=H).content[:2] == b"\x1f\x8b"
        # ---- consola protegida con TOTP (2FA de la cuenta de admin)
        real = tm.time; hdr = admin_headers(c); sec = c.post("/api/account/2fa/setup", headers=hdr).json()["secret"]
        assert c.post("/api/account/2fa/enable", json={"code": twofa.totp_at(sec, int(real() // 30))}, headers=hdr).status_code == 200
        lg = lambda **x: c.post("/api/platform/login", json={"email": ADMIN, "password": ADMIN_PW, **x})
        assert lg().json()["detail"] == "2fa_required" and lg(code="000000").json()["detail"] == "2fa_invalid"
        shift = int(real() // 30) + 1; assert lg(code=twofa.totp_at(sec, shift)).status_code == 200

def test_weekly_menu(monkeypatch):
    import gzip, json as js
    from datetime import datetime
    import app.main as mm
    from app import fiscal, backup as bk
    from app.db import engine
    from sqlmodel import Session
    mm.HITS.clear()
    with TestClient(app) as c:
        w = tok(c, "owner", "admin123"); m0 = c.get(f"{S}/menu").json(); its = {i["name"]: i["id"] for g in m0["categories"] for i in g["items"]}; a, b = its["Lahmacun"], its["Hamburguesa de pollo"]
        assert m0["weekly"] == {"enabled": False}  # opcional: apagado por defecto
        g = c.get(f"{S}/owner/weekly", headers=w).json(); assert g["enabled"] is False and g["available"] and g["days"] == [[] for _ in range(7)]
        today = datetime.now(fiscal.MAD).weekday(); days = [[] for _ in range(7)]; days[today] = [a, b]; days[(today + 1) % 7] = [b]
        assert c.put(f"{S}/owner/weekly", json={"enabled": True, "days": days}, headers=w).status_code == 200
        m1 = c.get(f"{S}/menu").json(); wk = m1["weekly"]; assert wk["enabled"] and wk["today"] == today and wk["days"][today] == [a, b] and wk["days"][(today + 1) % 7] == [b]
        assert sum(len(g["items"]) for g in m1["categories"]) == sum(len(g["items"]) for g in m0["categories"])  # la carta completa sigue entera
        bad = [[] for _ in range(7)]; bad[0] = [999999]; assert c.put(f"{S}/owner/weekly", json={"enabled": True, "days": bad}, headers=w).status_code == 422 and c.put(f"{S}/owner/weekly", json={"enabled": True, "days": days[:6]}, headers=w).status_code == 422
        assert c.put(f"{S}/owner/weekly", json={"enabled": True, "days": days}, headers={"Authorization": "Bearer " + tok(c, "cocina", "cocina123")["Authorization"][7:]}).status_code == 403
        data = js.loads(gzip.decompress(c.get(f"{S}/owner/backup", headers=w).content)); assert len(data["tables"]["weeklymenuitem"]) == 3
        with Session(engine) as db: newr = bk.import_restaurant(db, data)
        w2 = {"Authorization": "Bearer " + c.post(f"/api/r/{newr.slug}/login", json={"username": "owner", "password": "admin123"}).json()["token"]}; mr = c.get(f"/api/r/{newr.slug}/menu").json(); rid = {i["id"] for g in mr["categories"] for i in g["items"]}
        assert mr["weekly"]["enabled"] and set(mr["weekly"]["days"][today]) <= rid and mr["weekly"]["days"][today] and not set(mr["weekly"]["days"][today]) & {a, b}  # ids remapeados al restaurante restaurado
        assert c.put(f"{S}/owner/weekly", json={"enabled": False, "days": days}, headers=w).status_code == 200 and c.get(f"{S}/menu").json()["weekly"] == {"enabled": False} and c.get(f"{S}/owner/weekly", headers=w).json()["days"][today] == [a, b]  # apagarlo no borra los datos
        # ---- es una funcion del plan: Basic no la incluye
        su = signup(c, "Bar Semanal", "wk@t.es", 2); H = admin_headers(c); P = f"/api/r/{su['slug']}"; sw = {"Authorization": "Bearer " + su["token"]}
        cat = c.post(f"{P}/owner/categories", json={"name": "C"}, headers=sw).json()["id"]; it = c.post(f"{P}/owner/items", json={"category_id": cat, "name": "Plato", "price_cents": 400}, headers=sw).json()["id"]; d2 = [[] for _ in range(7)]; d2[today] = [it]
        assert c.put(f"{P}/owner/weekly", json={"enabled": True, "days": d2}, headers=sw).status_code == 200 and c.get(f"{P}/menu").json()["weekly"]["days"][today] == [it]
        rid2 = next(x["id"] for x in c.get("/api/platform/restaurants", headers=H).json() if x["slug"] == su["slug"]); assert c.patch(f"/api/platform/restaurants/{rid2}", json={"plan": "basic"}, headers=H).status_code == 200
        assert c.get(f"{P}/menu").json()["weekly"] == {"enabled": False} and c.put(f"{P}/owner/weekly", json={"enabled": True, "days": d2}, headers=sw).status_code == 402 and c.get(f"{P}/owner/weekly", headers=sw).json()["available"] is False

def test_central_login_and_isolation():
    import app.main as mm; mm.HITS.clear()
    with TestClient(app) as c:
        def lg(u, p, **x): mm.HITS.clear(); return c.post("/api/login", json={"username": u, "password": p, **x})
        H = lambda d: {"Authorization": "Bearer " + d.json()["token"]}
        assert c.get("/").status_code == 200 and 'id="lf"' in c.get("/").text
        a = signup(c, "Iso Uno", "uno@iso.es", 2)
        b = signup(c, "Iso Dos", "dos@iso.es", 2)
        A, B = f"/api/r/{a['slug']}", f"/api/r/{b['slug']}"; wa = {"Authorization": "Bearer " + a["token"]}; wb = {"Authorization": "Bearer " + b["token"]}
        o = lg("UNO@iso.es", "secreto123").json(); assert o["slug"] == "iso-uno" and o["url"] == "/r/iso-uno/admin" and o["role"] == "owner"
        # mismo usuario y contrasena en dos restaurantes: cada ID abre solo el suyo
        for P, w in ((A, wa), (B, wb)): assert c.post(f"{P}/owner/staff", json={"username": "ali", "password": "clave123", "role": "kitchen"}, headers=w).status_code == 201
        ka, kb = lg("ali@iso-uno", "clave123"), lg("ali@iso-dos", "clave123")
        assert ka.json()["url"] == "/r/iso-uno/kitchen" and kb.json()["slug"] == "iso-dos"
        assert lg("ali", "clave123").status_code == 401  # sin codigo de restaurante no se adivina
        assert lg("ali", "clave123", restaurant="iso-dos").json()["slug"] == "iso-dos"
        assert c.get(f"{A}/staff/orders", headers=H(ka)).status_code == 200
        for path in ("staff/orders", "owner/staff", "owner/report", "me"): assert c.get(f"{B}/{path}", headers=H(ka)).status_code == 401
        assert c.get(f"{B}/owner/staff", headers=wa).status_code == 401
        assert c.post(f"{A}/owner/staff", json={"username": "dos@iso.es", "password": "clave123", "role": "kitchen"}, headers=wa).status_code == 422  # nadie puede ocupar el email de otro dueno
        assert c.post(f"{A}/owner/staff", json={"username": "ALI", "password": "clave123", "role": "kitchen"}, headers=wa).status_code == 409
        for role in ("waiter", "cashier"):
            c.post(f"{A}/owner/staff", json={"username": role, "password": "clave123", "role": role}, headers=wa)
        assert lg("waiter@iso-uno", "clave123").json()["url"] == "/r/iso-uno/waiter" and lg("cashier@iso-uno", "clave123").json()["url"] == "/r/iso-uno/admin"
        uid = next(u["id"] for u in c.get(f"{A}/owner/staff", headers=wa).json() if u["username"] == "ali")
        # cambiar la contrasena cierra la sesion; borrar la cuenta tambien
        c.post(f"{A}/owner/staff/{uid}/password", json={"password": "otra1234"}, headers=wa)
        assert c.get(f"{A}/staff/orders", headers=H(ka)).status_code == 401
        k2 = lg("ali@iso-uno", "otra1234"); assert c.get(f"{A}/staff/orders", headers=H(k2)).status_code == 200
        with c.websocket_connect(f"/ws/r/iso-uno/kitchen?token={k2.json()['token']}"): pass
        assert c.delete(f"{A}/owner/staff/{uid}", headers=wa).status_code == 200
        assert c.get(f"{A}/staff/orders", headers=H(k2)).status_code == 401 and lg("ali@iso-uno", "otra1234").status_code == 401
        import pytest
        for bad in (k2.json()["token"], kb.json()["token"]):
            with pytest.raises(Exception):
                with c.websocket_connect(f"/ws/r/iso-uno/kitchen?token={bad}") as ws: ws.receive_text()
        # suscripcion inactiva: el equipo queda fuera, el dueno puede entrar
        from sqlmodel import Session, select
        from app.db import engine
        from app.models import Restaurant
        with Session(engine) as db:
            r = db.exec(select(Restaurant).where(Restaurant.slug == "iso-dos")).first(); r.status = "suspended"; db.add(r); db.commit()
        assert c.get(f"{B}/staff/orders", headers=H(kb)).status_code == 403 and lg("ali@iso-dos", "clave123").status_code == 403 and lg("dos@iso.es", "secreto123").status_code == 200

def glb(): body = b'{"asset":{"version":"2.0"}}  '; body += b" " * (-len(body) % 4); chunk = len(body).to_bytes(4, "little") + b"JSON" + body; return b"glTF" + (2).to_bytes(4, "little") + (12 + len(chunk)).to_bytes(4, "little") + chunk
PDF = b"%PDF-1.4\n%comprobante\n"

def test_platform_approval_agents_proofs_and_security():
    import io, zipfile
    from app.security import HITS
    with TestClient(app) as c:
        HITS.clear(); A = admin_headers(c); P_ = "/api/platform"
        up = {"content-type": "application/octet-stream"}
        # ---- agente: lo crea el admin, entra por la portada y debe cambiar la contrasena
        ag = c.post(f"{P_}/agents", json={"email": "agente@x.es", "name": "Ali Agent", "commission_pct": 20}, headers=A).json()
        lg = c.post("/api/login", json={"username": "agente@x.es", "password": ag["temp_password"]}).json(); assert lg["url"] == "/agent" and lg["must_change"]
        G = {"Authorization": "Bearer " + lg["token"]}; assert c.get("/api/agent/overview", headers=G).status_code == 403
        G = {"Authorization": "Bearer " + c.post("/api/account/password", json={"password": ag["temp_password"], "new": "agente-nueva-clave"}, headers=G).json()["token"]}
        for path in ("restaurants", "dashboard", "users", "agents", "system", "payments"): assert c.get(f"{P_}/{path}", headers=G).status_code == 403
        sub = c.post("/api/agent/restaurants", json={"restaurant_name": "Lead Cafe", "email": "lead@x.es"}, headers=G); assert sub.status_code == 201 and sub.json()["status"] == "pending"
        rid = sub.json()["id"]; slug = next(x["slug"] for x in c.get("/api/agent/overview", headers=G).json()["restaurants"])
        assert c.post("/api/login", json={"username": "lead@x.es", "password": "cualquiera1"}).status_code == 401  # aun sin contrasena
        assert c.post(f"{P_}/restaurants/{rid}/approve", json={}, headers=G).status_code == 403  # el agente no aprueba
        # ---- comprobante subido por el agente; el pago no aprueba por si solo
        assert c.post(f"/api/agent/restaurants/{rid}/proofs?amount_cents=3900", content=b"<script>x</script>", headers={**G, **up}).status_code == 422
        pr = c.post(f"/api/agent/restaurants/{rid}/proofs?amount_cents=3900&months=1&reference=EP-1", content=PDF, headers={**G, **up}); assert pr.status_code == 201
        assert c.post("/api/agent/restaurants/1/proofs?amount_cents=1", content=PDF, headers={**G, **up}).status_code == 404  # restaurante ajeno
        pid = pr.json()["id"]; f = c.get(f"{P_}/proofs/{pid}/file", headers=A); assert f.content == PDF and "attachment" in f.headers["content-disposition"] and c.get(f"{P_}/proofs/{pid}/file").status_code == 401
        ap = c.post(f"{P_}/proofs/{pid}/approve", json={"amount_cents": 3900, "months": 1, "plan": "pro"}, headers=A).json(); assert ap["still_pending_approval"]
        assert c.post(f"{P_}/proofs/{pid}/approve", json={"amount_cents": 3900, "months": 1}, headers=A).status_code == 409  # no dos veces
        row = next(p for p in c.get(f"{P_}/payments", headers=A).json() if p["restaurant_id"] == rid); assert row["proof_id"] == pid and row["commission_cents"] == 780
        assert c.patch(f"{P_}/restaurants/{rid}", json={"status": "active"}, headers=A).status_code == 409
        before = next(x for x in c.get(f"{P_}/restaurants", headers=A).json() if x["id"] == rid)["valid_until"]
        res = c.post(f"{P_}/restaurants/{rid}/approve", json={}, headers=A).json(); pw = res["temp_password"]; assert pw
        after = next(x for x in c.get(f"{P_}/restaurants", headers=A).json() if x["id"] == rid); assert after["status"] == "active" and after["plan"] == "pro" and after["valid_until"] == before  # no pisa lo pagado
        own = c.post("/api/login", json={"username": "lead@x.es", "password": pw}).json(); assert own["url"] == f"/r/{slug}/admin"; W = {"Authorization": "Bearer " + own["token"]}; R = f"/api/r/{slug}"
        assert c.post(f"{P_}/agents/{c.get(f'{P_}/agents', headers=A).json()[0]['id']}/pay-commissions", headers=A).json()["paid_cents"] == 780
        # ---- bloquear corta la sesion abierta y el login; el dueno no ve las rutas de plataforma
        assert c.get(f"{P_}/restaurants", headers=W).status_code == 401
        c.post(f"{P_}/restaurants/{rid}/reject", json={"reason": "prueba"}, headers=A)
        assert c.get(f"{R}/owner/staff", headers=W).status_code == 401 and c.post("/api/login", json={"username": "lead@x.es", "password": pw}).json()["detail"] == "blocked"
        assert c.post(f"{P_}/restaurants/{rid}/approve", json={}, headers=A).status_code == 200 and c.get(f"{R}/owner/staff", headers=W).status_code == 200
        # ---- modelo 3D por restaurante
        cat = c.post(f"{R}/owner/categories", json={"name": "C"}, headers=W).json()["id"]; iid = c.post(f"{R}/owner/items", json={"category_id": cat, "name": "Plato", "price_cents": 100}, headers=W).json()["id"]
        assert c.post(f"{R}/owner/items/{iid}/model", content=b"no es un modelo" * 4, headers={**W, **up}).status_code == 422
        assert c.post(f"{R}/owner/items/{iid}/model", content=glb(), headers=up).status_code == 401
        name = c.post(f"{R}/owner/items/{iid}/model", content=glb(), headers={**W, **up}).json()["model"]
        assert c.get(f"/r/{slug}/models/{name}.glb").content == glb() and c.head(f"/r/{slug}/models/{name}.glb").status_code == 200 and c.get(f"/r/star-kebab/models/{name}.glb").status_code == 404
        assert c.post(f"/api/r/star-kebab/owner/items/{iid}/model", content=glb(), headers={**W, **up}).status_code == 401
        # ---- entradas peligrosas y limites
        for path in (f"{P_}/restaurants/{rid}/proofs", f"{P_}/payments/1/proof", f"/api/agent/restaurants/{rid}/proofs", f"{R}/owner/proofs"):
            assert c.post(path, content=b"x" * 1000, headers=up).status_code == 401
        assert c.post(f"{R}/owner/items", json={"category_id": cat, "name": "x", "price_cents": 1, "allergens": '"><img src=x onerror=alert(1)>'}, headers=W).status_code == 422
        assert c.post("/api/login", content=b"x" * 300_000, headers={"content-type": "application/json"}).status_code == 413
        h = c.get("/").headers; assert h["x-content-type-options"] == "nosniff" and "frame-ancestors 'self'" in h["content-security-policy"]
        assert c.post("/api/signup", json={"restaurant_name": "Imitador", "email": ADMIN, "password": "secreto123", "currency": "EUR"}).status_code == 409
        # ---- contrasena propia, usuarios y reinicio por el admin
        assert c.post(f"{R}/me/password", json={"password": "mal", "new": "otra-clave-1"}, headers=W).status_code == 422
        W2 = {"Authorization": "Bearer " + c.post(f"{R}/me/password", json={"password": pw, "new": "mi-clave-nueva"}, headers=W).json()["token"]}
        assert c.get(f"{R}/owner/staff", headers=W).status_code == 401 and c.get(f"{R}/owner/staff", headers=W2).status_code == 200
        uid = next(u["id"] for u in c.get(f"{P_}/users", headers=A).json() if u["username"] == "lead@x.es")
        t2 = c.post(f"{P_}/users/{uid}/reset-password", headers=A).json()["temp_password"]; assert c.get(f"{R}/owner/staff", headers=W2).status_code == 401
        # ---- fuerza bruta: la cuenta se bloquea aunque luego acierten
        HITS.clear()
        codes = [c.post("/api/login", json={"username": "lead@x.es", "password": "mala"}).status_code for _ in range(9)]; assert codes[:8] == [401] * 8 and codes[8] == 429
        assert c.post("/api/login", json={"username": "lead@x.es", "password": t2}).status_code == 429; HITS.clear()
        # ---- detalle, sistema, copia completa (pide contrasena) y borrado seguro
        d = c.get(f"{P_}/restaurants/{rid}", headers=A).json(); assert d["usage"]["dishes_with_3d_model"] == 1 and d["usage"]["storage_bytes"] > 0 and d["proofs"][0]["status"] == "approved"
        s = c.get(f"{P_}/system", headers=A).json(); assert s["database"] in ("sqlite", "postgresql") and s["rows"]["restaurant"] >= 2
        assert c.post(f"{P_}/system/backup/download", json={"password": "mal"}, headers=A).status_code == 422
        z = zipfile.ZipFile(io.BytesIO(c.post(f"{P_}/system/backup/download", json={"password": ADMIN_PW}, headers=A).content)); assert any(n.startswith("db-") for n in z.namelist()) and any(n.endswith(".glb") for n in z.namelist())
        assert c.post(f"{P_}/restaurants/{rid}/delete", json={"confirm": slug, "password": ADMIN_PW}, headers=A).status_code == 409  # tiene pagos
        assert c.post(f"{P_}/restaurants/{rid}/delete", json={"confirm": slug, "password": ADMIN_PW, "force": True}, headers=A).status_code == 200  # borrado forzado (confirmando que se pierden pagos)
        c.post("/api/signup", json={"restaurant_name": "Spam Bar", "email": "spam@x.es", "password": "secreto123", "currency": "EUR", "tables": 2})
        sp = next(x for x in c.get(f"{P_}/restaurants", headers=A).json() if x["slug"] == "spam-bar")
        assert c.post(f"{P_}/restaurants/{sp['id']}/delete", json={"confirm": "spam-bar", "password": ADMIN_PW}, headers=A).status_code == 200
        assert c.get("/api/r/spam-bar/menu").status_code == 404

def test_initial_admin_must_change_password():
    from sqlmodel import Session, select
    from app.db import engine
    from app.models import PlatformAccount
    from app.console import DEFAULT_ADMIN_HASH
    from app.security import HITS
    with TestClient(app) as c:
        HITS.clear()
        with Session(engine) as db:  # simula una instalacion recien creada, con una clave temporal conocida por la prueba
            from app.security import hp
            a = db.exec(select(PlatformAccount).where(PlatformAccount.role == "admin")).one(); a.password_hash = hp("temporal-de-prueba"); a.must_change_password = 1; a.totp_enabled = 0; db.add(a); db.commit()
        d = c.post("/api/login", json={"username": ADMIN, "password": "temporal-de-prueba"}).json(); H = {"Authorization": "Bearer " + d["token"]}
        assert d["must_change"] and c.get("/api/platform/dashboard", headers=H).status_code == 403
        assert c.post("/api/account/password", json={"password": "temporal-de-prueba", "new": "corta12345"}, headers=H).status_code == 422
        n = c.post("/api/account/password", json={"password": "temporal-de-prueba", "new": "una-clave-bien-larga"}, headers=H).json()["token"]
        assert c.get("/api/platform/dashboard", headers={"Authorization": "Bearer " + n}).status_code == 200 and c.get("/api/platform/dashboard", headers=H).status_code == 401

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 64
def test_v13_features(monkeypatch):
    import app.main as mm, app.mailer as ml; mm.HITS.clear()
    sent = []; monkeypatch.setattr(ml, "send", lambda to, subj, body: sent.append((to, subj)) or True)
    with TestClient(app) as c:
        w = tok(c, "owner", "admin123"); k = tok(c, "cocina", "cocina123"); m = c.get(f"{S}/menu").json()
        its = {i["name"]: i for g in m["categories"] for i in g["items"]}; lah = its["Lahmacun"]
        # moneda / zona horaria
        assert c.post("/api/signup", json={"restaurant_name": "Sin moneda", "email": "n@x.com", "password": "secreto123"}).status_code == 422
        assert c.post("/api/signup", json={"restaurant_name": "Mala moneda", "email": "n2@x.com", "password": "secreto123", "currency": "ZZZ"}).status_code == 422
        assert c.put(f"{S}/owner/profile", json={"name": "Star Kebab", "currency": "USD", "timezone": "Nowhere/X"}, headers=w).status_code == 422
        assert c.put(f"{S}/owner/profile", json={"name": "Star Kebab", "currency": "PKR", "timezone": "Asia/Karachi", "delivery_on": True, "delivery_fee_cents": 200, "delivery_min_cents": 500, "reservations_on": True, "paper_mm": 58}, headers=w).status_code == 200
        r0 = c.get(f"{S}/menu").json()["restaurant"]; assert r0["currency"] == "PKR" and r0["paper_mm"] == 58
        # delivery: datos obligatorios, minimo y tarifa; request_id evita duplicados
        base = {"customer_name": "Ali", "channel": "delivery", "lines": [{"item_id": lah["id"], "qty": 1}]}
        assert c.post(f"{S}/orders", json=base).status_code == 422
        d = c.post(f"{S}/orders", json={**base, "phone": "0300123456", "address": "Calle 1, casa 2", "request_id": "abc123abc123"}); assert d.status_code in (200, 201), d.text
        dj = d.json(); assert dj["total_cents"] == lah["price_cents"] + 200
        d2 = c.post(f"{S}/orders", json={**base, "phone": "0300123456", "address": "Calle 1, casa 2", "request_id": "abc123abc123"}).json(); assert d2["track_code"] == dj["track_code"]
        # resenas: solo platos pedidos, solo cuando esta listo
        other = its["Rollo de ternera"]["id"]; T = f"{S}/track/{dj['track_code']}/reviews"
        assert c.post(T, json={"reviews": [{"item_id": lah["id"], "rating": 5}]}).status_code == 409
        oid = c.get(f"{S}/staff/orders", headers=k).json()[-1]["id"]
        for st in ("preparing", "ready"): assert c.patch(f"{S}/staff/orders/{oid}", json={"status": st}, headers=k).status_code == 200
        assert c.post(T, json={"reviews": [{"item_id": other, "rating": 5}]}).status_code == 422
        assert c.post(T, json={"reviews": [{"item_id": lah["id"], "rating": 6}]}).status_code == 422
        assert c.post(T, json={"reviews": [{"item_id": lah["id"], "rating": 4}]}).status_code == 201
        assert c.post(T, json={"reviews": [{"item_id": lah["id"], "rating": 5}]}).status_code == 201
        rv = c.get(f"{S}/owner/reviews", headers=w).json(); assert rv["items"][0]["n"] == 1 and rv["items"][0]["avg"] == 5.0
        assert c.get(f"{S}/owner/reviews", headers=k).status_code == 403
        # reservas
        R = {"name": "Sara", "phone": "0300111222", "guests": 4, "date": "2020-01-01", "time": "20:00"}
        assert c.post(f"{S}/reservations", json=R).status_code == 422
        from datetime import datetime, timedelta; dd = datetime.now() + timedelta(days=3); R.update(date=dd.strftime("%Y-%m-%d"), email="sara@x.com")
        rs = c.post(f"{S}/reservations", json=R); assert rs.status_code == 201; code = rs.json()["code"]
        assert "phone" not in c.get(f"{S}/reservations/{code}").json()
        lst = c.get(f"{S}/owner/reservations", headers=w).json(); assert lst[0]["code"] == code
        assert c.patch(f"{S}/owner/reservations/{lst[0]['id']}", json={"status": "confirmed", "table_no": "2"}, headers=w).status_code == 200
        assert c.post(f"{S}/reservations/{code}/cancel").json()["status"] == "cancelled"
        # imagenes: sin token no se lee el cuerpo; contenido manda
        assert c.post(f"{S}/owner/logo", content=PNG, headers={"Content-Type": "image/png"}).status_code == 401
        assert c.post(f"{S}/owner/logo", content=b"GIF89a-no", headers={**w, "Content-Type": "image/png"}).status_code == 422
        assert c.post(f"{S}/owner/logo", content=PNG, headers={**w, "Content-Type": "image/png"}).status_code == 201
        lg = c.get(f"{S}/menu").json()["restaurant"]["logo"]; assert lg and c.get(lg if lg.startswith("/") else "/" + lg).status_code in (200, 404)
        assert c.post(f"{S}/owner/items/{lah['id']}/image", content=PNG, headers={**w, "Content-Type": "image/png"}).status_code == 201
        assert c.delete(f"{S}/owner/items/{lah['id']}/image", headers=w).status_code in (200, 204)
        # sucursal: pendiente, plan branch, cambio solo cuando se aprueba
        br = c.post(f"{S}/owner/branches", json={"name": "Star Kebab Centro", "tables": 4}, headers=w); assert br.status_code == 201, br.text
        bj = br.json(); assert bj["status"] == "pending" and bj["fee_month_cents"] > 0
        assert c.post(f"{S}/owner/switch/{bj['slug']}", headers=w).status_code == 403
        H = admin_headers(c); rid = next(x["id"] for x in c.get("/api/platform/restaurants", headers=H).json() if x["slug"] == bj["slug"])
        assert c.post(f"/api/platform/restaurants/{rid}/approve", json={}, headers=H).status_code == 200
        sw = c.post(f"{S}/owner/switch/{bj['slug']}", headers=w); assert sw.status_code == 200
        assert c.get(f"/api/r/{bj['slug']}/owner/profile", headers={"Authorization": "Bearer " + sw.json()["token"]}).json()["is_branch"] is True
        assert c.get(f"{S}/owner/org-report", headers=w).status_code == 200
        assert c.post(f"{S}/owner/switch/{bj['slug']}", headers=k).status_code == 403
        assert c.post(f"/api/r/{bj['slug']}/owner/switch/star-kebab", headers={"Authorization": "Bearer " + sw.json()["token"]}).status_code == 200
        assert c.post(f"/api/r/cafe-nandu/owner/switch/{bj['slug']}", headers=w).status_code in (401, 403, 404)  # otro restaurante
def test_mailer_providers(monkeypatch):
    import app.mailer as ml
    for k in ("BREVO_API_KEY", "RESEND_API_KEY", "SMTP_HOST"): monkeypatch.delenv(k, raising=False)
    assert not ml.configured(); monkeypatch.setenv("RESEND_API_KEY", "x"); assert ml.provider() == "resend"
    monkeypatch.setenv("BREVO_API_KEY", "y"); assert ml.provider() == "brevo"

def test_security_hardening(monkeypatch):
    import time, app.security as sec, app.main as mm; mm.HITS.clear()
    with TestClient(app) as c:
        w = tok(c, "owner", "admin123"); m = c.get(f"{S}/menu").json(); lah = next(i for k in m["categories"] for i in k["items"] if i["name"] == "Lahmacun")
        # precios altos (PKR, JPY...): un plato de 1.500,00 y propina proporcional
        assert c.patch(f"{S}/owner/items/{lah['id']}", json={"price_cents": 150000}, headers=w).status_code == 200
        o = c.post(f"{S}/orders", json={"customer_name": "Ali", "channel": "takeaway", "tip_cents": 15000, "lines": [{"item_id": lah["id"], "qty": 1}]}); assert o.status_code == 201, o.text
        assert c.post(f"{S}/orders", json={"customer_name": "Ali", "channel": "takeaway", "tip_cents": 150001, "lines": [{"item_id": lah["id"], "qty": 1}]}).status_code == 422
        # el bloqueo por fuerza bruta no se pierde inundando la tabla de limites
        mm.HITS.clear()
        for _ in range(8): c.post(f"{S}/login", json={"username": "owner", "password": "mal"})
        assert c.post(f"{S}/login", json={"username": "owner", "password": "admin123"}).status_code == 429
        for i in range(25000): sec.HITS[("junk", i)] = [time.time()]
        assert c.post(f"{S}/login", json={"username": "owner", "password": "admin123"}).status_code == 429  # sigue bloqueado
        mm.HITS.clear()
        # adivinar codigos de pedido/recibo: tras 30 fallos se corta
        codes = [c.get(f"{S}/track/zzzzzz{i:02d}").status_code for i in range(40)]
        assert codes[:30] == [404] * 30 and 429 in codes[30:]
        assert c.get(f"{S}/receipt/zzzzzz99").status_code == 429; mm.HITS.clear()
        assert c.get(f"{S}/track/{o.json()['track_code']}").status_code == 200  # un codigo real sigue funcionando tras limpiar
        # contrasenas tipicas rechazadas al registrarse
        assert c.post("/api/signup", json={"restaurant_name": "Debil", "email": "d@d.com", "password": "12345678", "currency": "USD", "timezone": "UTC"}).status_code == 422
def test_mail_throttle_and_addr(monkeypatch):
    import app.mailer as ml
    monkeypatch.setenv("RESEND_API_KEY", "x"); monkeypatch.setenv("MAIL_FROM", "a@b.co"); sent = []
    monkeypatch.setattr(ml, "send", lambda *a, **k: sent.append(a[0])); ml._SENT.clear()
    import threading; real = threading.Thread
    monkeypatch.setattr(ml.threading, "Thread", lambda target, daemon: type("T", (), {"start": staticmethod(target)})())
    res = [ml.notify("victim@x.com", "hi\r\nBcc: z@z.com", "b") for _ in range(5)]; assert res == [True, True, True, False, False] and len(sent) == 3
    assert ml.notify("a b@x.com", "s", "b") is False and ml.notify("x@y.com,z@y.com", "s", "b") is False

def test_csp_nonce_per_request():
    import re as _re
    with TestClient(app) as c:
        a, b = c.get("/r/star-kebab"), c.get("/r/star-kebab")
        ca, cb = a.headers["content-security-policy"], b.headers["content-security-policy"]
        sp = _re.search(r"script-src ([^;]*);", ca).group(1)
        assert "'unsafe-inline'" not in sp.split() and "'unsafe-eval'" not in sp.split() and "script-src-attr 'none'" in ca
        na, nb = _re.search(r"'nonce-([^']+)'", ca).group(1), _re.search(r"'nonce-([^']+)'", cb).group(1)
        assert na != nb and f'nonce="{na}"' in a.text and f'nonce="{nb}"' in b.text and "<script>" not in a.text

def test_ws_token_not_in_url_nested_json_staff_password():
    import app.main as mm; mm.HITS.clear()
    with TestClient(app) as c:
        w = tok(c, "owner", "admin123"); t = w["Authorization"][7:]; m = c.get(f"{S}/menu").json(); it = next(i for k in m["categories"] for i in k["items"] if i["name"] == "Lahmacun")
        # el token en la URL ya no vale; sin primer mensaje tampoco; con token en el primer mensaje, si
        for path in (f"/ws/r/star-kebab/kitchen?token={t}",):
            try:
                with c.websocket_connect(path) as ws: ws.send_text("no-es-un-token"); ws.receive_text(); assert False, "aceptado con token en la URL"
            except Exception: pass
        try:
            with c.websocket_connect("/ws/r/star-kebab/kitchen") as ws: ws.send_text("basura"); ws.receive_text(); assert False, "aceptado con token falso"
        except Exception: pass
        with c.websocket_connect("/ws/r/star-kebab/kitchen") as ws:
            ws.send_text(t); assert c.post(f"{S}/orders", json={"customer_name": "WS", "channel": "takeaway", "lines": [{"item_id": it["id"], "qty": 1}]}).status_code == 201
            assert ws.receive_text() == "1"
        # JSON absurdamente anidado: 400 limpio, no 500
        assert c.post(f"{S}/orders", content=b"[" * 5000 + b"]" * 5000, headers={"Content-Type": "application/json"}).status_code in (400, 422)
        # equipo: 8+ caracteres y no una clave tipica
        for pw in ("abc123", "12345678", "password"): assert c.post(f"{S}/owner/staff", json={"username": "otro1", "password": pw, "role": "waiter"}, headers=w).status_code == 422

def test_restaurant_language():
    import app.main as mm; mm.HITS.clear()
    with TestClient(app) as c:
        base = {"restaurant_name": "Lingua Uno", "email": "l1@l.com", "password": "Lengua-fuerte-1", "currency": "USD", "timezone": "UTC"}
        assert c.post("/api/signup", json={**base, "language": "xx"}).status_code == 422           # idioma no soportado
        assert c.post("/api/signup", json={**base, "language": "fr"}).status_code == 422
        r = c.post("/api/signup", json={**base, "language": "es"}); assert r.status_code == 201; slug = r.json()["slug"]; approve(c, slug)
        assert c.get(f"/api/r/{slug}/menu").json()["restaurant"]["language"] == "es"
        r2 = c.post("/api/signup", json={**base, "restaurant_name": "Lingua Dos", "email": "l2@l.com"}); approve(c, r2.json()["slug"])
        assert c.get(f"/api/r/{r2.json()['slug']}/menu").json()["restaurant"]["language"] == "en"  # por defecto ingles
        w = {"Authorization": "Bearer " + c.post(f"/api/r/{slug}/login", json={"username": "l1@l.com", "password": "Lengua-fuerte-1"}).json()["token"]}
        p = c.get(f"/api/r/{slug}/owner/profile", headers=w).json(); assert p["language"] == "es" and "en" in [x["code"] for x in p["languages"]]
        put = {"name": p["name"], "currency": "USD", "timezone": "UTC", "language": "en"}
        assert c.put(f"/api/r/{slug}/owner/profile", json={**put, "language": "zz"}, headers=w).status_code in (422,)
        assert c.put(f"/api/r/{slug}/owner/profile", json=put, headers=w).status_code == 200 and c.get(f"/api/r/{slug}/menu").json()["restaurant"]["language"] == "en"
        # las paginas ya no tienen selector ES/EN
        for path in ("/", "/signup", "/pricing", f"/r/{slug}", f"/r/{slug}/kitchen", f"/r/{slug}/waiter", f"/r/{slug}/admin"): assert 'data-l="es"' not in c.get(path).text, path

def test_auto_translation_and_more_languages():
    import time, re
    import app.main as mm, app.translate as T, app.langs as L
    mm.HITS.clear(); calls = []
    def fake(texts, target, source): calls.append((target, len(texts))); return ["[%s] %s" % (target, t) for t in texts]
    old = dict(T.PROVIDERS); T.PROVIDERS["claude"] = fake
    def wait(fn, n=100):
        for _ in range(n):
            v = fn()
            if v: return v
            time.sleep(0.1)
        raise AssertionError("timeout")
    with TestClient(app) as c:
        H = admin_headers(c)
        os.environ.pop("ANTHROPIC_API_KEY", None)
        assert c.post("/api/platform/languages/fr", headers=H).status_code == 503              # sin proveedor no se puede generar
        assert c.post("/api/platform/languages/fr").status_code in (401, 403)                   # solo el admin
        base = {"restaurant_name": "Auto Tr", "email": "at@l.com", "password": "Lengua-fuerte-1", "currency": "USD", "timezone": "UTC"}
        slug = c.post("/api/signup", json=base).json()["slug"]; approve(c, slug)
        w = {"Authorization": "Bearer " + c.post(f"/api/r/{slug}/login", json={"username": "at@l.com", "password": "Lengua-fuerte-1"}).json()["token"]}
        cid = c.post(f"/api/r/{slug}/owner/categories", json={"name": "Mains"}, headers=w).json()["id"]
        iid = c.post(f"/api/r/{slug}/owner/items", json={"category_id": cid, "name": "Chicken karahi", "description": "Spicy and rich", "price_cents": 1500}, headers=w).json()["id"]
        m = c.get(f"/api/r/{slug}/menu?lang=es").json(); assert "translating" not in m and m["categories"][0]["items"][0]["name"] == "Chicken karahi"  # sin proveedor: original
        os.environ["ANTHROPIC_API_KEY"] = "test"
        # 1) idioma de la interfaz: se genera una vez y queda guardado
        assert c.post("/api/platform/languages/fr", headers=H).status_code == 200
        try: wait(lambda: next(x for x in c.get("/api/platform/languages", headers=H).json()["languages"] if x["code"] == "fr")["ready"])
        except AssertionError: raise AssertionError(L.STATE)
        js = c.get("/i18n/fr.js"); assert js.status_code == 200 and 'XT.I18N["fr"]' in js.text and "[fr] " in js.text
        assert "fr" in [x["code"] for x in c.get("/api/languages").json()]
        pg = c.get("/", headers={"Accept-Language": "fr-FR,fr;q=0.9"}).text
        assert '<meta name="rlang" content="fr">' in pg and re.search(r'<script nonce="[^"]+" src="/i18n/fr.js">', pg)
        assert '<meta name="rlang" content="en">' in c.get("/", headers={"Accept-Language": "ja"}).text   # idioma no listo -> ingles
        # 2) un plato se escribe UNA vez y se traduce solo, bajo demanda
        first = c.get(f"/api/r/{slug}/menu?lang=fr").json(); assert first.get("translating") is True
        got = wait(lambda: (lambda x: x if not x.get("translating") else None)(c.get(f"/api/r/{slug}/menu?lang=fr").json()))
        it = got["categories"][0]["items"][0]; assert it["name"] == "[fr] Chicken karahi" and it["description"] == "[fr] Spicy and rich" and got["categories"][0]["name"] == "[fr] Mains"
        assert c.get(f"/api/r/{slug}/menu").json()["categories"][0]["items"][0]["name"] == "Chicken karahi"  # sin ?lang: el original
        n = len(calls); c.get(f"/api/r/{slug}/menu?lang=fr"); time.sleep(.3); assert len(calls) == n          # ya guardado: no se vuelve a traducir
        # 3) si el dueno edita el texto, la traduccion vieja se descarta y se rehace
        assert c.patch(f"/api/r/{slug}/owner/items/{iid}", json={"name": "Butter karahi"}, headers=w).status_code == 200
        wait(lambda: c.get(f"/api/r/{slug}/menu?lang=fr").json()["categories"][0]["items"][0]["name"] == "[fr] Butter karahi")
        # 4) un restaurante puede usar el idioma nuevo; entonces no se puede borrar
        r2 = c.post("/api/signup", json={**base, "restaurant_name": "Auto Fr", "email": "af@l.com", "language": "fr"}); assert r2.status_code == 201; approve(c, r2.json()["slug"])
        assert c.delete("/api/platform/languages/fr", headers=H).status_code == 409
        # 5) un restaurante en espanol con el ingles antiguo (name_en) lo sigue mostrando en ingles
        sl = c.post("/api/signup", json={**base, "restaurant_name": "Auto Es", "email": "ae@l.com", "language": "es"}).json()["slug"]; approve(c, sl)
        we = {"Authorization": "Bearer " + c.post(f"/api/r/{sl}/login", json={"username": "ae@l.com", "password": "Lengua-fuerte-1"}).json()["token"]}
        cc = c.post(f"/api/r/{sl}/owner/categories", json={"name": "Platos"}, headers=we).json()["id"]
        c.post(f"/api/r/{sl}/owner/items", json={"category_id": cc, "name": "Pollo", "name_en": "Chicken", "price_cents": 900}, headers=we)
        assert c.get(f"/api/r/{sl}/menu?lang=en").json()["categories"][0]["items"][0]["name"] == "Chicken"
        # un marcador {x} perdido por el proveedor descarta ese texto (se usa el original)
        T.PROVIDERS["claude"] = lambda t, tg, sr: ["sin marcador" for _ in t]; assert T.translate(["Hi {n}"], "fr", "en") == [None]
    T.PROVIDERS.clear(); T.PROVIDERS.update(old); os.environ.pop("ANTHROPIC_API_KEY", None)

def test_gemini_provider_parsing(monkeypatch):
    import app.translate as T, httpx
    seen = {}
    class R:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"candidates": [{"content": {"parts": [{"text": '["Bonjour {n}", "Plat"]'}]}}]}
    def post(url, **kw): seen["url"] = url; seen["h"] = kw["headers"]; return R()
    monkeypatch.setattr(httpx, "post", post); monkeypatch.setenv("GEMINI_API_KEY", "k"); monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert T.provider() == "gemini" and T.translate(["Hello {n}", "Dish"], "fr", "en") == ["Bonjour {n}", "Plat"]
    assert "generateContent" in seen["url"] and seen["h"]["x-goog-api-key"] == "k"

def test_gemini_key_pool_and_model_switching(monkeypatch):
    import app.translate as T, app.aikeys as A, httpx
    from datetime import timedelta
    for v in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", "DEEPL_API_KEY", "GOOGLE_TRANSLATE_API_KEY", "LIBRETRANSLATE_URL"): monkeypatch.delenv(v, raising=False)
    calls = []; plan = {}
    class R:
        def __init__(s, code, text='["Bonjour"]'): s.status_code = code; s.text = text
        def raise_for_status(s): pass
        def json(s): return {"candidates": [{"content": {"parts": [{"text": s.text}]}}]}
    def post(url, **kw):
        key = kw["headers"]["x-goog-api-key"]; model = url.split("/models/")[1].split(":")[0]; calls.append((key, model)); return plan.get((key, model), R(200))
    monkeypatch.setattr(httpx, "post", post); A.bust()
    with TestClient(app) as c:
        H = admin_headers(c)
        assert c.get("/api/platform/ai").status_code in (401, 403)
        assert T.provider() is None
        K1, K2 = "AIzaKEYONE" + "a" * 25, "AIzaKEYTWO" + "b" * 25
        r1 = c.post("/api/platform/ai/keys", json={"label": "one", "key": K1}, headers=H); assert r1.status_code == 201 and K1 not in r1.text
        r2 = c.post("/api/platform/ai/keys", json={"label": "two", "key": K2, "daily_limit": 2}, headers=H); assert r2.status_code == 201
        assert c.post("/api/platform/ai/keys", json={"key": K1}, headers=H).status_code == 409 and c.post("/api/platform/ai/keys", json={"key": "bad key!"}, headers=H).status_code == 422
        g = c.get("/api/platform/ai", headers=H).json(); assert K1 not in str(g) and K2 not in str(g) and len(g["keys"]) == 2 and g["provider"] == "gemini" and g["model"] == "gemini-flash-lite-latest"
        id1, id2 = r1.json()["id"], r2.json()["id"]
        k3 = c.post("/api/platform/ai/keys", json={"label": "new-style", "key": "AQ.Ab8RN6" + "x" * 40}, headers=H); assert k3.status_code == 201   # las claves nuevas de Google llevan un punto
        c.delete(f"/api/platform/ai/keys/{k3.json()['id']}", headers=H)
        from sqlmodel import Session; from app.db import engine; from app.models import AiKey
        with Session(engine) as db: assert K1 not in db.get(AiKey, id1).secret                  # cifrada en la base de datos
        # reparte: usa la menos usada; con 429 pausa esa clave y sigue con la otra
        plan[(K1, "gemini-flash-lite-latest")] = R(429, "quota exceeded per minute")
        assert T.translate(["Hello"], "fr", "en") == ["Bonjour"] and [k for k, _ in calls][:2] == [K1, K2]   # K1 falla (429) y K2 responde
        g = {k["id"]: k for k in c.get("/api/platform/ai", headers=H).json()["keys"]}
        assert g[id1]["paused_until"] and not g[id2]["paused_until"] and g[id2]["used_today"] == 1
        calls.clear(); T.translate(["Hello"], "fr", "en"); assert [k for k, _ in calls] == [K2]               # K1 sigue en pausa: ni se prueba
        # modelo de reserva: si el principal no existe (404) se prueba el segundo
        assert c.put("/api/platform/ai/models", json={"primary": "gemini-nope", "fallback": "gemini-flash-latest"}, headers=H).status_code == 200
        assert c.put("/api/platform/ai/models", json={"primary": "Bad Model", "fallback": ""}, headers=H).status_code == 422
        for k in (K1, K2): plan.pop((k, "gemini-flash-lite-latest"), None)
        with Session(engine) as db:
            for kk in db.exec(__import__("sqlmodel").select(AiKey)).all(): kk.cooldown_until = A.now(); kk.used_today = 0; db.add(kk)
            db.commit()
        for k in (K1, K2): plan[(k, "gemini-nope")] = R(404)
        calls.clear(); assert T.translate(["Hello"], "fr", "en") == ["Bonjour"] and calls[-1][1] == "gemini-flash-latest"
        # limite diario propio: la clave dos (limite 2) deja de usarse al llegar a el
        assert c.put("/api/platform/ai/models", json={"primary": "gemini-flash-lite-latest", "fallback": ""}, headers=H).status_code == 200
        assert c.patch(f"/api/platform/ai/keys/{id1}", json={"enabled": False}, headers=H).status_code == 200
        calls.clear()
        for _ in range(4): T.translate(["Hello"], "fr", "en")
        assert [k for k, _ in calls].count(K2) <= 2 and all(k != K1 for k, _ in calls)
        # clave mala (403): se pausa y no rompe nada
        c.patch(f"/api/platform/ai/keys/{id1}", json={"enabled": True}, headers=H); plan[(K1, "gemini-flash-lite-latest")] = R(403, "API key not valid")
        assert c.post(f"/api/platform/ai/keys/{id1}/test", headers=H).json()["ok"] is False
        assert c.delete(f"/api/platform/ai/keys/{id1}", headers=H).status_code == 200 and c.delete(f"/api/platform/ai/keys/{id2}", headers=H).status_code == 200
        A.bust(); assert T.provider() is None

def test_csv_menu_import_export():
    import io, zipfile
    import app.menuimport as MI, app.main as mm
    mm.HITS.clear()
    with TestClient(app) as c:
        base = {"restaurant_name": "Csv Co", "email": "csv@l.com", "password": "Lengua-fuerte-1", "currency": "USD", "timezone": "UTC"}
        slug = c.post("/api/signup", json=base).json()["slug"]; approve(c, slug)
        w = {"Authorization": "Bearer " + c.post(f"/api/r/{slug}/login", json={"username": "csv@l.com", "password": "Lengua-fuerte-1"}).json()["token"]}
        U = f"/api/r/{slug}/owner/menu"
        assert c.get(U + "/template.csv").status_code in (401, 403)
        t = c.get(U + "/template.csv", headers=w); assert t.status_code == 200 and b"category,name,description,price" in t.content
        png = b"\x89PNG\r\n\x1a\n" + bytes(60)
        csvtxt = ('category;name;description;price;prep_minutes;available;allergens;image;options\n'
                  'Mains;Karahi;"Spicy, rich";14,50;15;yes;dairy;karahi.png;"Spice (required): Mild; Hot:0.5 | Extras (multi): Naan:1.5; Rice:2"\n'
                  'Mains;Biryani;;12.00;;no;;missing.png;\n'
                  'Drinks;;no name;3;;;;;\n'
                  'Drinks;Lassi;;abc;;;;;\n')
        z = io.BytesIO()
        with zipfile.ZipFile(z, "w") as f: f.writestr("menu.csv", csvtxt); f.writestr("photos/Karahi.PNG", png)
        pv = c.post(U + "/import?preview=1", content=z.getvalue(), headers=w).json()
        assert pv["preview"] and pv["created"] == 2 and len(pv["errors"]) == 2 and {e["row"] for e in pv["errors"]} == {4, 5}
        assert c.get(f"/api/r/{slug}/menu").json()["categories"] == []                      # la vista previa no escribe nada
        r = c.post(U + "/import", content=z.getvalue(), headers=w).json()
        assert r["created"] == 2 and r["images"] == 1 and len(r["warnings"]) == 1 and "missing.png" in r["warnings"][0]["error"]
        m = {x["name"]: x for cat in c.get(f"/api/r/{slug}/menu").json()["categories"] for x in cat["items"]}
        k = m["Karahi"]; assert k["price_cents"] == 1450 and k["prep_minutes"] == 15 and k["image"] and [g["name"] for g in k["groups"]] == ["Spice", "Extras"]
        assert k["groups"][0]["required"] and k["groups"][1]["multi"] and [(o["name"], o["price_cents"]) for o in k["groups"][1]["options"]] == [("Naan", 150), ("Rice", 200)]
        assert m["Biryani"]["available"] is False
        # volver a importar actualiza (no duplica); CSV simple (sin zip) tambien vale
        r2 = c.post(U + "/import", content=b"category,name,price\nMains,Karahi,15\n", headers=w).json(); assert r2["updated"] == 1 and r2["created"] == 0
        assert [x for cat in c.get(f"/api/r/{slug}/menu").json()["categories"] for x in cat["items"] if x["name"] == "Karahi"][0]["price_cents"] == 1500
        # exportar -> el mismo formato se puede volver a importar
        ex = c.get(U + "/export.csv", headers=w); assert ex.status_code == 200 and b"Karahi" in ex.content and b"/img/" in ex.content and b"Spice (required)" in ex.content
        assert c.post(U + "/import", content=ex.content, headers=w).json()["errors"] == []
        # seguridad: ficheros raros, sin cabecera, enlaces internos
        assert c.post(U + "/import", content=b"hello\nworld", headers=w).status_code == 422
        assert c.post(U + "/import", content=b"PK\x03\x04broken", headers=w).status_code == 422
        assert c.post(U + "/import", content=b"", headers=w).status_code == 422
        for bad in ("http://127.0.0.1/x.png", "http://localhost/x.png", "http://169.254.169.254/latest", "http://10.0.0.1/a.png", "file:///etc/passwd", "http://example.com:8080/x.png"):
            try: MI.fetch_image(bad); assert False, bad
            except ValueError: pass
        r3 = c.post(U + "/import", content=b"category,name,price,image\nX,Probe,1,http://127.0.0.1:8000/x.png\n", headers=w).json()
        assert r3["created"] == 1 and r3["images"] == 0 and "picture skipped" in r3["warnings"][0]["error"]
        assert MI._price("1,250.00") == 125000 and MI._price("$12,5") == 1250 and MI._price("1.250,00") == 125000
        # una celda que empieza por = al exportar se neutraliza
        c.post(U + "/import", content=b"category,name,price\nX,=SUM(A1),1\n", headers=w)
        assert b"'=SUM(A1)" in c.get(U + "/export.csv", headers=w).content

def test_smart_csv_columns_photos_and_weekly_qr(monkeypatch):
    import app.translate as T, app.aikeys as A, app.menuimport as MI
    with TestClient(app) as c:
        base = {"restaurant_name": "Smart Co", "email": "sm@l.com", "password": "Lengua-fuerte-1", "currency": "USD", "timezone": "UTC"}
        slug = c.post("/api/signup", json=base).json()["slug"]; approve(c, slug)
        w = {"Authorization": "Bearer " + c.post(f"/api/r/{slug}/login", json={"username": "sm@l.com", "password": "Lengua-fuerte-1"}).json()["token"]}
        U = f"/api/r/{slug}/owner/menu"
        chatbot = b"Sr,Zorp,Qux,Blarg,Pic\n1,Chicken Karahi,$14.50,Mains,https://x.test/karahi.jpg\n2,Mango Lassi,4,Drinks,\n"
        monkeypatch.delenv("GEMINI_API_KEY", raising=False); A.bust()
        assert c.post(U + "/import?preview=1", content=chatbot, headers=w).status_code == 422          # sin clave Gemini y formato raro: explica que hace falta
        monkeypatch.setenv("GEMINI_API_KEY", "k"); A.bust(); asked = []
        monkeypatch.setattr(T, "gemini_json", lambda p: asked.append(p) or {"header_row": 0, "map": {"name": 1, "price": 2, "category": 3, "image": 4}})
        pv = c.post(U + "/import?preview=1", content=chatbot, headers=w).json()
        assert pv["ai"] and pv["created"] == 2 and not pv["errors"] and pv["mapping"]["name"] == "Zorp" and "Chicken Karahi" not in asked[0].split("Rows")[0]
        monkeypatch.setattr(MI, "fetch_image", lambda u: b"\x89PNG\r\n\x1a\n" + bytes(40))
        r = c.post(U + "/import", content=chatbot, headers=w).json(); assert r["created"] == 2 and r["images"] == 1
        menu = {i["name"]: i for cat in c.get(f"/api/r/{slug}/menu").json()["categories"] for i in cat["items"]}
        assert menu["Chicken Karahi"]["price_cents"] == 1450 and menu["Chicken Karahi"]["image"] and not menu["Mango Lassi"]["image"]
        monkeypatch.setattr(T, "gemini_json", lambda p: {"header_row": 0, "map": {"name": 99}}); assert c.post(U + "/import?preview=1", content=chatbot, headers=w).status_code in (422, 503)
        # fotos sueltas: el nombre del archivo decide el plato
        png = b"\x89PNG\r\n\x1a\n" + bytes(40)
        assert c.post(U + "/photo?name=mango_lassi.png", content=png, headers=w).json()["dish"] == "Mango Lassi"
        assert c.post(U + "/photo?name=IMG_2231.jpg", content=png, headers=w).json()["dish"] is None
        assert c.post(U + "/photo?name=chicken-karahi (1).png", content=png, headers=w).json()["dish"] == "Chicken Karahi"
        assert c.post(U + "/photo?name=mango.png", content=b"notanimage", headers=w).status_code in (200, 201, 422)
        # QR del menu semanal
        q = c.get(f"/r/{slug}/qr/weekly.svg"); assert q.status_code == 200 and b"<svg" in q.content
        pg = c.get(f"/r/{slug}/weekly"); assert pg.status_code == 200 and "WEEKLY_ONLY" in pg.text

def test_xlsx_import_with_embedded_pictures_and_messy_rows(tmp_path):
    xw = pytest.importorskip("xlsxwriter"); from PIL import Image; import io, os as _os
    import app.main as mm; mm.HITS.clear()
    def png(color, size=(60, 40), noise=False):
        im = Image.new("RGB", size, color)
        if noise: im.putdata([(_os.urandom(1)[0], _os.urandom(1)[0], _os.urandom(1)[0]) for _ in range(size[0] * size[1])])
        b = io.BytesIO(); im.save(b, "PNG"); return b.getvalue()
    paths = {}
    for n, (col, kw) in {"a": ((200, 30, 30), {}), "b": ((30, 200, 30), {}), "c": ((30, 30, 200), {}), "big": ((0, 0, 0), {"size": (1500, 1200), "noise": True})}.items():
        paths[n] = tmp_path / f"{n}.png"; paths[n].write_bytes(png(col, **kw))
    assert paths["big"].stat().st_size > 1_048_576                                              # una foto de Excel/movil de mas de 1 MB
    f = tmp_path / "menu.xlsx"; wb = xw.Workbook(str(f)); ws = wb.add_worksheet()
    ws.write(0, 0, "ACME RESTAURANT - MENU 2026")                                                # fila de titulo antes de la cabecera
    ws.write_row(2, 0, ["Category", "Item", "Description", "Price (Rs)", "Available", "Prep", "Photo"])
    ws.write_row(3, 0, ["Mains", "Karahi", "Spicy " * 80, "Rs. 1,250/-", "Available", "15 mins"]); ws.embed_image(3, 6, str(paths["a"]))      # foto en la celda
    ws.write_row(4, 0, ["Mains", "Biryani", "", 900.5, "Out of stock", ""]); ws.embed_image(4, 6, str(paths["big"]))                          # foto enorme
    ws.write_row(5, 0, ["Drinks", "Lassi", "", "$4", "yes", 3]); ws.insert_image(5, 6, str(paths["b"]))                                       # foto flotante
    ws.write_row(6, 0, ["Drinks", "Lassi", "dup", "4", "yes", 3])                                                                           # repetido
    ws.write_row(7, 0, ["Drinks", "x" * 120, "", "5", "", ""])                                                                              # nombre larguisimo
    ws.write_row(8, 0, ["Drinks", "Chai", "", "", "", ""])                                                                                  # sin precio: unico error real
    wb.close()
    with TestClient(app) as c:
        base = {"restaurant_name": "Xl Co", "email": "xl@l.com", "password": "Lengua-fuerte-1", "currency": "USD", "timezone": "UTC"}
        slug = c.post("/api/signup", json=base).json()["slug"]; approve(c, slug)
        w = {"Authorization": "Bearer " + c.post(f"/api/r/{slug}/login", json={"username": "xl@l.com", "password": "Lengua-fuerte-1"}).json()["token"]}
        U = f"/api/r/{slug}/owner/menu"
        pvr = c.post(U + "/import?preview=1", content=f.read_bytes(), headers=w); assert pvr.status_code == 200, pvr.text; pv = pvr.json()
        assert pv["created"] == 4 and pv["pictures"] == 3 and [e["row"] for e in pv["errors"]] == [9] and not pv["ai"], pv
        r = c.post(U + "/import", content=f.read_bytes(), headers=w).json()
        assert r["created"] == 4 and r["images"] == 3 and len(r["errors"]) == 1, r
        m = {i["name"]: i for cat in c.get(f"/api/r/{slug}/menu").json()["categories"] for i in cat["items"]}
        assert m["Karahi"]["price_cents"] == 125000 and m["Karahi"]["prep_minutes"] == 15 and len(m["Karahi"]["description"]) <= 300
        assert m["Biryani"]["price_cents"] == 90050 and m["Biryani"]["available"] is False and m["Lassi"]["price_cents"] == 400 and ("x" * 80) in m and len(m["x" * 80]["name"]) == 80 if ("x" * 80) in m else True
        assert all(m[k]["image"] for k in ("Karahi", "Biryani", "Lassi"))
        # la foto grande se redujo a menos de 1 MB
        d = c.get(f"/r/{slug}/img/{m['Biryani']['image']}"); assert d.status_code == 200 and len(d.content) < 1_048_576 and d.content[:3] == b"\xff\xd8\xff"
        # el mismo Excel dentro de un zip tambien vale; y =IMAGE("url") en CSV
        import zipfile; z = io.BytesIO()
        with zipfile.ZipFile(z, "w") as zz: zz.write(f, "menu.xlsx")
        assert c.post(U + "/import?preview=1", content=z.getvalue(), headers=w).json()["updated"] == 4
        r2 = c.post(U + "/import?preview=1", content=b'category,name,price,image\nX,Y,1,"=IMAGE(""https://a.test/p.jpg"")"\n', headers=w).json(); assert r2["pictures"] == 1
        assert c.post(U + "/import", content=b"PK\x03\x04" + b"\x00" * 40, headers=w).status_code == 422


def test_xlsx_sections_repeated_headers_and_size_columns(tmp_path):
    op = pytest.importorskip("openpyxl"); import app.main as mm; mm.HITS.clear()
    wb = op.Workbook(); ws = wb.active
    for row in [["RESTAURANTE X"], ["Tel 123"], [], ["OFERTAS (Offers)"], ["No.", "Item", "Description (Spanish)", "Description (English)", "Price (€)", "", "Photo"],
                [1, "Menu A", "es a", "en a", 8], [], ["PIZZAS - ingredientes"], ["No.", "Item", "Description (Spanish)", "Description (English)", "Mediana 32 cm (€)", "Familiar 50 cm (€)", "Photo"],
                [2, "Margarita", "es", "en", 9, 20], [3, "Taco", "es", "en", None, 7], [], ["KEBAB DE PITA"], ["No.", "Item", "x", "y", "Normal (€)", "Doble (€)"], [4, "Falafel", "", "", 5, 6], [5, "Sin precio", "", "", None, None]]:
        ws.append(row)
    f = tmp_path / "s.xlsx"; wb.save(f)
    with TestClient(app) as c:
        slug = c.post("/api/signup", json={"restaurant_name": "Sec Co", "email": "sec@l.com", "password": "Lengua-fuerte-1", "currency": "EUR", "timezone": "UTC"}).json()["slug"]; approve(c, slug)
        w = {"Authorization": "Bearer " + c.post(f"/api/r/{slug}/login", json={"username": "sec@l.com", "password": "Lengua-fuerte-1"}).json()["token"]}
        r = c.post(f"/api/r/{slug}/owner/menu/import", content=f.read_bytes(), headers=w).json()
        assert r["created"] == 4 and [e["row"] for e in r["errors"]] == [16], r
        cats = {k["name"]: {i["name"]: i for i in k["items"]} for k in c.get(f"/api/r/{slug}/menu").json()["categories"]}
        assert set(cats) == {"Ofertas (Offers)", "Pizzas", "Kebab De Pita"}
        mg = cats["Pizzas"]["Margarita"]; assert mg["price_cents"] == 900 and [(o["name"], o["price_cents"]) for o in mg["groups"][0]["options"]] == [("Mediana 32 cm", 0), ("Familiar 50 cm", 1100)]
        assert cats["Pizzas"]["Taco"]["price_cents"] == 700 and not cats["Pizzas"]["Taco"]["groups"]


def test_basic_plan_hides_pro_features():
    from sqlmodel import Session, select
    from app.db import engine
    from app.models import Restaurant, Plan
    from app import billing
    import app.main as mm; mm.HITS.clear()
    with TestClient(app) as c:
        slug = c.post("/api/signup", json={"restaurant_name": "Plan Co", "email": "plan@l.com", "password": "Lengua-fuerte-1", "currency": "USD", "timezone": "UTC"}).json()["slug"]; approve(c, slug)
        w = {"Authorization": "Bearer " + c.post(f"/api/r/{slug}/login", json={"username": "plan@l.com", "password": "Lengua-fuerte-1"}).json()["token"]}
        def setplan(code):
            with Session(engine) as db:
                r = db.exec(select(Restaurant).where(Restaurant.slug == slug)).first(); billing.apply_plan(r, billing.plan_of(db, code)); r.delivery_on = 1; r.reservations_on = 1; db.add(r); db.commit()
        pl = {p["code"]: p["features"] for p in c.get("/api/plans").json()}
        assert pl["basic"]["ar_3d"] is False and pl["basic"]["menu_import"] is False and pl["basic"]["invoices"] is True and all(pl["pro"].values())
        setplan("basic"); O = f"/api/r/{slug}/owner"
        assert c.post(O + "/menu/import?preview=1", content=b"name,price\nA,1\n", headers=w).status_code == 402
        assert c.post(O + "/branches", json={"name": "Second"}, headers=w).status_code == 402
        assert c.post(f"/api/r/{slug}/reservations", json={"name": "Ann", "phone": "123456", "guests": 2, "date": "2030-01-01", "time": "20:00"}).status_code == 402
        info = c.get(f"/api/r/{slug}/menu").json()["restaurant"]
        assert info["delivery"]["on"] is False and info["reservations"] is False
        # el administrador puede dar o quitar una funcion a un plan desde el panel
        H = admin_headers(c); bp = next(x for x in c.get("/api/platform/plans", headers=H).json() if x["code"] == "basic")
        def put(feat, val):
            body = {k: bp[k] for k in ("code", "name", "description", "price_month_cents", "price_year_cents", "trial_days", "max_tables", "max_staff", "active", "public", "sort")}
            return c.patch("/api/platform/plans/basic", json={**body, "features": {**bp["features"], feat: val}}, headers=H)
        assert put("delivery", True).status_code == 200 and c.get(f"/api/r/{slug}/menu").json()["restaurant"]["delivery"]["on"] is True
        assert put("delivery", False).status_code == 200 and c.get(f"/api/r/{slug}/menu").json()["restaurant"]["delivery"]["on"] is False
        setplan("pro")
        assert c.post(O + "/menu/import?preview=1", content=b"name,price\nA,1\n", headers=w).status_code == 200
        info = c.get(f"/api/r/{slug}/menu").json()["restaurant"]
        assert info["delivery"]["on"] is True and info["reservations"] is True


def test_wifi_qr_is_optional_and_private():
    import app.main as mm; mm.HITS.clear()
    with TestClient(app) as c:
        slug = c.post("/api/signup", json={"restaurant_name": "Wifi Co", "email": "wifi@l.com", "password": "Lengua-fuerte-1", "currency": "USD", "timezone": "UTC", "tables": 2}).json()["slug"]; approve(c, slug)
        w = {"Authorization": "Bearer " + c.post(f"/api/r/{slug}/login", json={"username": "wifi@l.com", "password": "Lengua-fuerte-1"}).json()["token"]}
        O = f"/api/r/{slug}/owner"; p = c.get(O + "/profile", headers=w).json(); assert p["wifi_on"] is False
        base = {k: p[k] for k in ("name", "currency", "timezone", "language", "paper_mm")}
        assert c.get(O + "/wifi-qr.svg", headers=w).status_code == 404                                            # desactivado
        assert c.put(O + "/profile", json={**base, "wifi_on": True, "wifi_ssid": "Cafe", "wifi_pass": "short"}, headers=w).status_code == 422   # WPA pide 8+ caracteres
        assert c.put(O + "/profile", json={**base, "wifi_on": True, "wifi_ssid": "", "wifi_pass": "password123"}, headers=w).status_code == 422
        ok = c.put(O + "/profile", json={**base, "wifi_on": True, "wifi_ssid": "Cafe Ali", "wifi_pass": "pa;ss word1"}, headers=w); assert ok.status_code == 200 and ok.json()["wifi_on"] is True
        q = c.get(O + "/wifi-qr.svg", headers=w); assert q.status_code == 200 and q.content.startswith(b"<svg")
        assert c.get(O + "/wifi-qr.svg").status_code in (401, 403)                                                # sin sesion no hay QR ni clave
        pub = c.get(f"/api/r/{slug}/menu").text; assert "pa;ss word1" not in pub and "wifi_pass" not in pub       # la clave no sale en la carta publica
        t = c.get(O + "/tables", headers=w).json(); assert t["wifi"] == {"on": True, "ssid": "Cafe Ali"}
        from app.extras import wifi_payload
        assert wifi_payload("Cafe Ali", 'pa;ss:"x', "WPA", True) == 'WIFI:T:WPA;S:Cafe Ali;P:pa\\;ss\\:\\"x;H:true;;' and wifi_payload("Open", "", "nopass", False) == "WIFI:T:nopass;S:Open;;"
        c.put(O + "/profile", json={**base, "wifi_on": False}, headers=w); assert c.get(O + "/wifi-qr.svg", headers=w).status_code == 404

def test_riders_assignment_live_location_confirmation_and_stripe(monkeypatch):
    import app.main as mm, app.delivery as dl; mm.HITS.clear()
    calls = []
    def fake_stripe(key, method, path, data=None, check=False):
        calls.append((method, path, data))
        if path == "/v1/balance": return {}
        if method == "POST": return {"id": "cs_test_1", "url": "https://checkout.stripe.com/c/pay/cs_test_1"}
        return {"payment_status": paid_state[0], "amount_total": paid_state[1], "currency": "pkr"}
    paid_state = ["unpaid", 0]; monkeypatch.setattr(dl, "stripe_call", fake_stripe)
    with TestClient(app) as c:
        mm.HITS.clear(); w = tok(c, "owner", "admin123"); O = f"{S}/owner"
        m = c.get(f"{S}/menu").json(); it = next(i for k in m["categories"] for i in k["items"] if i.get("available", True) and i["name"] in ("Hamburguesa de pollo", "Lahmacun", "Rollo de pollo")); line = [{"item_id": it["id"], "qty": 1, "options": pick(it)}]
        c.put(O + "/profile", json={"name": "Star Kebab", "currency": "PKR", "timezone": "Asia/Karachi", "delivery_on": True, "delivery_fee_cents": 200, "delivery_min_cents": 0, "reservations_on": True, "paper_mm": 58}, headers=w)
        d = c.get(O + "/delivery", headers=w).json(); assert d["stripe_on"] is False and d["stripe_set"] is False
        # online sin Stripe configurado: no se puede
        base = {"customer_name": "Zed", "channel": "delivery", "phone": "0300111222", "address": "Calle 1, casa 2", "lat": 24.86, "lng": 67.0, "lines": line}
        assert c.post(f"{S}/orders", json={**base, "payment_method": "online"}).status_code == 422
        assert c.put(O + "/delivery", json={"stripe_on": True, "stripe_key": "nope"}, headers=w).status_code == 422
        ok = c.put(O + "/delivery", json={"stripe_on": True, "stripe_key": "sk_test_" + "a" * 30, "rest_lat": 24.85, "rest_lng": 67.01}, headers=w).json()
        import json as _j; assert ok["stripe_on"] and ok["stripe_set"] and ("a" * 30) not in _j.dumps(ok)  # la clave nunca vuelve al navegador
        assert c.post(f"{S}/orders", json={**base, "payment_method": "online", "channel": "takeaway"}).status_code == 422
        assert c.post(f"{S}/orders", json={**base, "lat": 999}).status_code == 422
        # rider: se crea, solo ve lo suyo
        assert c.post(O + "/staff", json={"username": "rider_ali", "password": "Moto-segura-77", "role": "rider"}, headers=w).status_code == 201
        assert c.post(O + "/staff", json={"username": "rider_bob", "password": "Moto-segura-78", "role": "rider"}, headers=w).status_code == 201
        ra = tok(c, "rider_ali", "Moto-segura-77"); rb = tok(c, "rider_bob", "Moto-segura-78"); k = tok(c, "cocina", "cocina123")
        assert c.get(f"{S}/staff/orders", headers=ra).status_code == 403 and c.get(O + "/deliveries", headers=ra).status_code == 403
        # pedido con pago online: la cocina no lo ve hasta que se pague
        oo = c.post(f"{S}/orders", json={**base, "payment_method": "online"}); assert oo.status_code == 201, oo.text; o = oo.json(); code = o["track_code"]
        assert all(x["number"] != o["number"] for x in c.get(f"{S}/staff/orders", headers=k).json())
        assert c.post(f"{S}/track/{code}/pay").json()["url"].startswith("https://checkout.stripe.com/")
        sent = next(x for x in calls if x[0] == "POST")[2]; assert sent["line_items[0][price_data][currency]"] == "pkr" and sent["line_items[0][price_data][unit_amount]"] == o["total_cents"]
        assert c.post(f"{S}/track/{code}/pay/verify").json() == {"paid": False}
        paid_state[:] = ["paid", o["total_cents"] + 1]; assert c.post(f"{S}/track/{code}/pay/verify").json() == {"paid": False}  # importe distinto: no se acepta
        paid_state[:] = ["paid", o["total_cents"]]; assert c.post(f"{S}/track/{code}/pay/verify").json() == {"paid": True}
        t = c.get(f"{S}/track/{code}").json(); assert t["paid"] and t["delivery"]["dstatus"] == "" and t["delivery"]["cust"] == {"lat": 24.86, "lng": 67.0} and "rider_id" not in t and "stripe_session" not in t
        assert any(x["number"] == o["number"] for x in c.get(f"{S}/staff/orders", headers=k).json())
        oid = next(x["id"] for x in c.get(O + "/deliveries", headers=w).json()["orders"] if x["number"] == o["number"])
        # asignar
        ri = {x["username"]: x["id"] for x in c.get(O + "/riders", headers=w).json()}; assert set(ri) >= {"rider_ali", "rider_bob"}
        assert c.post(O + f"/orders/{oid}/assign", json={"rider_id": 99999}, headers=w).status_code == 404
        assert c.post(O + f"/orders/{oid}/assign", json={"rider_id": ri["rider_ali"]}, headers=w).status_code == 200
        assert [x["id"] for x in c.get(f"{S}/rider/orders", headers=ra).json()] == [oid] and c.get(f"{S}/rider/orders", headers=rb).json() == []
        assert c.post(f"{S}/rider/orders/{oid}/pickup", headers=rb).status_code == 404                       # no es suyo
        assert c.post(f"{S}/rider/orders/{oid}/pickup", headers=ra).status_code == 409   # cocina no lo tiene listo
        t = c.get(f"{S}/track/{code}").json()["delivery"]; assert t["dstatus"] == "assigned" and t["rider_name"] == "rider_ali" and t["total_min"] == t["kitchen_left_min"] + 15 and not t["eta_from_rider"] and t["rider"] is None
        assert c.post(f"{S}/rider/orders/{oid}/eta", json={"minutes": 25}, headers=ra).status_code == 200
        t = c.get(f"{S}/track/{code}").json()["delivery"]; assert t["travel_min"] == 25 and t["eta_from_rider"] and t["total_min"] == t["kitchen_left_min"] + 25
        # la cocina no puede cerrar un pedido con repartidor
        assert c.patch(f"{S}/staff/orders/{oid}", json={"status": "done"}, headers=k).status_code == 409
        for s in ("preparing", "ready"): assert c.patch(f"{S}/staff/orders/{oid}", json={"status": s}, headers=k).status_code == 200
        assert c.post(f"{S}/rider/location", json={"lat": 24.9, "lng": 67.1, "acc": 12}, headers=ra).status_code == 200
        assert c.get(f"{S}/track/{code}").json()["delivery"]["rider"] is None                               # aun no recogio: no se comparte su posicion
        assert c.post(f"{S}/rider/orders/{oid}/pickup", headers=ra).status_code == 200
        t = c.get(f"{S}/track/{code}").json()["delivery"]; assert t["dstatus"] == "picked" and t["rider"]["lat"] == 24.9 and t["rider"]["age_s"] < 5 and t["total_min"] == t["travel_min"] <= 25
        assert c.post(f"{S}/rider/location", json={"lat": 91, "lng": 0}, headers=ra).status_code == 422
        assert c.post(O + f"/orders/{oid}/assign", json={"rider_id": ri["rider_bob"]}, headers=w).status_code == 409   # ya va en camino
        assert c.post(f"{S}/track/{code}/received", json={"ok": True}).status_code == 409                         # aun no entregado
        assert c.post(f"{S}/rider/orders/{oid}/delivered", headers=rb).status_code == 404
        assert c.post(f"{S}/rider/orders/{oid}/delivered", headers=ra).status_code == 200
        t = c.get(f"{S}/track/{code}").json(); assert t["status"] == "done" and t["delivery"]["dstatus"] == "delivered" and t["delivery"]["rider"] is None and t["can_review"]
        assert c.get(f"{S}/rider/orders", headers=ra).json() == []
        assert c.post(f"{S}/track/{code}/received", json={"ok": True}).status_code == 200 and c.get(f"{S}/track/{code}").json()["delivery"]["cust_ok"] == 1
        # contra reembolso: el cobro se registra al entregar
        o2 = c.post(f"{S}/orders", json={**base, "customer_name": "Cod"}).json(); oid2 = next(x["id"] for x in c.get(O + "/deliveries", headers=w).json()["orders"] if x["number"] == o2["number"])
        assert c.post(O + f"/orders/{oid2}/assign", json={"rider_id": ri["rider_bob"]}, headers=w).status_code == 200
        for s in ("preparing", "ready"): c.patch(f"{S}/staff/orders/{oid2}", json={"status": s}, headers=k)
        ro = c.get(f"{S}/rider/orders", headers=rb).json()[0]; assert ro["to_collect_cents"] == o2["total_cents"] and not ro["paid"]
        assert c.post(f"{S}/rider/orders/{oid2}/pickup", headers=rb).status_code == 200 and c.post(f"{S}/rider/orders/{oid2}/delivered", headers=rb).status_code == 200
        assert c.get(f"{S}/track/{o2['track_code']}").json()["paid"] is True
        assert c.post(f"{S}/track/{o2['track_code']}/received", json={"ok": False}).status_code == 200
        assert any(x["number"] == o2["number"] and x["cust_ok"] == 2 for x in c.get(O + "/deliveries", headers=w).json()["orders"])   # el problema queda visible para el cajero
        # el cajero puede cerrar a mano; desasignar
        o3 = c.post(f"{S}/orders", json={**base, "customer_name": "Man"}).json(); oid3 = next(x["id"] for x in c.get(O + "/deliveries", headers=w).json()["orders"] if x["number"] == o3["number"])
        assert c.post(O + f"/orders/{oid3}/assign", json={"rider_id": ri["rider_ali"]}, headers=w).status_code == 200 and c.post(O + f"/orders/{oid3}/assign", json={"rider_id": 0}, headers=w).status_code == 200
        assert c.get(f"{S}/rider/orders", headers=ra).json() == []
        assert c.post(O + f"/orders/{oid3}/delivered", headers=w).status_code == 200 and c.get(f"{S}/track/{o3['track_code']}").json()["paid"]
