import os, tempfile
os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/t.db"
from fastapi.testclient import TestClient
from app.main import app
S = "/api/r/star-kebab"
def tok(c, u, p): return {"Authorization": "Bearer " + c.post(f"{S}/login", json={"username": u, "password": p}).json()["token"]}
def pick(it): return [g["options"][0]["id"] for g in it["groups"] if g["required"]]
def test_flow():
    with TestClient(app) as c:
        m = c.get(f"{S}/menu").json(); its = {i["name"]: i for k in m["categories"] for i in k["items"]}; assert len(its) == 14
        r = its["Rollo de ternera"]; ex = next(g for g in r["groups"] if g["name"] == "Extras")["options"][0]
        bad = c.post(f"{S}/orders", json={"channel": "table", "lines": [{"item_id": r["id"], "qty": 1}]}); assert bad.status_code == 422  # falta la salsa obligatoria
        o = c.post(f"{S}/orders", json={"channel": "table", "table_no": "5", "price_cents": 1, "lines": [{"item_id": r["id"], "qty": 2, "options": pick(r) + [ex["id"]]}]}).json()
        assert o["total_cents"] == 2 * (r["price_cents"] + ex["price_cents"]) and o["number"] == 1  # precio del servidor, con extras
        menu = its["Menú Kebap"]; assert c.post(f"{S}/orders", json={"channel": "takeaway", "lines": [{"item_id": menu["id"], "qty": 1, "options": pick(menu)}]}).json()["number"] == 2
        other = its["Hamburguesa de pollo"]["groups"][0]["options"][0]["id"]
        assert c.post(f"{S}/orders", json={"channel": "table", "lines": [{"item_id": r["id"], "qty": 1, "options": pick(r) + [other]}]}).status_code == 422  # opcion de otro plato
        t = c.get(f"{S}/track/{o['track_code']}").json(); assert t["status"] == "new" and "Queso extra" in t["lines"][0]["options"]
        assert c.post(f"{S}/login", json={"username": "owner", "password": "mal"}).status_code == 401
        k = tok(c, "cocina", "cocina123"); lst = c.get(f"{S}/staff/orders", headers=k).json(); assert lst[0]["lines"][0]["qty"] == 2
        assert c.get(f"{S}/staff/orders/{lst[0]['id']}", headers=k).json()["number"] == 1
        assert c.patch(f"{S}/staff/orders/{lst[0]['id']}", json={"status": "ready", "paid": True}, headers=k).status_code == 200
        assert c.get(f"{S}/track/{o['track_code']}").json()["paid"] is True
        assert c.post(f"{S}/owner/items", json={"category_id": 1, "name": "x", "price_cents": 100}, headers=k).status_code == 403
        w = tok(c, "owner", "admin123"); assert c.patch(f"{S}/owner/items/{r['id']}", json={"available": False}, headers=w).status_code == 200
        assert c.post(f"{S}/orders", json={"channel": "takeaway", "lines": [{"item_id": r["id"], "qty": 1, "options": pick(r)}]}).status_code == 422
        assert c.post(f"{S}/owner/items/{its['Lahmacun']['id']}/groups", json={"name": "Salsa", "options": [{"name": "Suave", "price_cents": 0}]}, headers=w).status_code == 201
        assert c.get(f"{S}/owner/report", headers=w).json()["orders"] == 2
        assert c.post(f"{S}/orders", json={"channel": "table", "table_no": "99", "lines": [{"item_id": its["Lahmacun"]["id"], "qty": 1}]}).status_code == 422
        assert c.put(f"{S}/owner/tables", json={"count": 3}, headers=k).status_code == 403
        assert c.put(f"{S}/owner/tables", json={"count": 3}, headers=w).json()["tables"] == [1, 2, 3] and c.get(f"{S}/tables").json()["tables"] == [1, 2, 3]
        assert c.put(f"{S}/owner/tables", json={"count": 60}, headers=w).status_code == 422
        q = c.get("/r/star-kebab/qr/table/3.svg"); assert q.headers["content-type"] == "image/svg+xml" and q.text.startswith("<svg") and c.get("/r/star-kebab/qr/table/9.svg").status_code == 404
        assert c.get("/r/star-kebab/qr/menu.svg").status_code == 200 and c.get("/r/star-kebab/t/3").status_code == 200
        assert c.get(f"{S}/staff/orders").status_code == 401

def test_new_features():
    with TestClient(app) as c:
        su = c.post("/api/signup", json={"restaurant_name": "Café Ñandú", "email": "a@b.es", "password": "secreto123", "tables": 3}); assert su.status_code == 201
        slug = su.json()["slug"]; assert slug == "cafe-nandu" and c.get(f"/api/r/{slug}/tables").json()["tables"] == [1, 2, 3]
        assert c.post("/api/signup", json={"restaurant_name": "Otro", "email": "A@b.es", "password": "secreto123"}).status_code == 409
        assert c.post("/api/signup", json={"restaurant_name": "Cafe Nandu", "email": "z@b.es", "password": "secreto123"}).json()["slug"] == "cafe-nandu-2"
        w = {"Authorization": "Bearer " + c.post(f"/api/r/{slug}/login", json={"username": "a@b.es", "password": "secreto123"}).json()["token"]}; P = f"/api/r/{slug}"
        assert c.post(f"{P}/owner/staff", json={"username": "cocina1", "password": "abc123", "role": "kitchen"}, headers=w).status_code == 201
        assert c.post(f"{P}/owner/staff", json={"username": "cocina1", "password": "abc123", "role": "kitchen"}, headers=w).status_code == 409
        sl = c.get(f"{P}/owner/staff", headers=w).json(); assert [u["role"] for u in sl] == ["owner", "kitchen"]
        assert c.delete(f"{P}/owner/staff/{sl[0]['id']}", headers=w).status_code == 400  # ultimo propietario
        assert c.post(f"{P}/owner/staff/{sl[1]['id']}/password", json={"password": "nueva123"}, headers=w).status_code == 200
        assert c.post(f"{P}/login", json={"username": "cocina1", "password": "nueva123"}).status_code == 200
        cid = c.post(f"{P}/owner/categories", json={"name": "Kebabs"}, headers=w).json()["id"]
        assert c.post(f"{P}/owner/items", json={"category_id": cid, "name": "Kebap pollo", "price_cents": 650, "allergens": "gluten"}, headers=w).status_code == 201
        mn = c.get(f"{P}/menu").json()["categories"][0]["items"]; assert mn[0]["price_cents"] == 650 and mn[0]["allergens"] == "gluten"
        o = c.post(f"{P}/orders", json={"channel": "table", "table_no": "2", "lines": [{"item_id": mn[0]["id"], "qty": 1}]}).json()
        assert c.post(f"{P}/track/{o['track_code']}/cancel").status_code == 200 and c.get(f"{P}/track/{o['track_code']}").json()["status"] == "cancelled"
        k = {"Authorization": "Bearer " + c.post(f"{P}/login", json={"username": "cocina1", "password": "nueva123"}).json()["token"]}
        o2 = c.post(f"{P}/orders", json={"channel": "table", "table_no": "1", "lines": [{"item_id": mn[0]["id"], "qty": 1}]}).json()
        oid = c.get(f"{P}/staff/orders", headers=k).json()[0]["id"]; c.patch(f"{P}/staff/orders/{oid}", json={"status": "preparing"}, headers=k)
        assert c.post(f"{P}/track/{o2['track_code']}/cancel").status_code == 409
