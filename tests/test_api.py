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
        assert c.get(f"{S}/staff/orders").status_code == 401
