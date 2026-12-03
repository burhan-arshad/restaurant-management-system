import os, tempfile
os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/t.db"
from fastapi.testclient import TestClient
from app.main import app
S = "/api/r/star-kebab"
def tok(c, u, p): return {"Authorization": "Bearer " + c.post(f"{S}/login", json={"username": u, "password": p}).json()["token"]}
def test_flow():
    with TestClient(app) as c:
        m = c.get(f"{S}/menu").json(); items = [i for k in m["categories"] for i in k["items"]]; assert len(items) == 13
        o = c.post(f"{S}/orders", json={"channel": "table", "table_no": "5", "lines": [{"item_id": items[0]["id"], "qty": 2}], "price_cents": 1}).json()
        assert o["total_cents"] == items[0]["price_cents"] * 2 and o["number"] == 1  # precio del servidor
        assert c.get(f"{S}/track/{o['track_code']}").json()["status"] == "new"
        assert c.post(f"{S}/login", json={"username": "owner", "password": "mal"}).status_code == 401
        k = tok(c, "cocina", "cocina123"); lst = c.get(f"{S}/staff/orders", headers=k).json(); assert lst[0]["lines"][0]["qty"] == 2
        assert c.patch(f"{S}/staff/orders/{lst[0]['id']}", json={"status": "ready", "paid": True}, headers=k).status_code == 200
        assert c.get(f"{S}/track/{o['track_code']}").json()["paid"] is True
        assert c.post(f"{S}/owner/items", json={"category_id": 1, "name": "x", "price_cents": 100}, headers=k).status_code == 403
        w = tok(c, "owner", "admin123"); assert c.patch(f"{S}/owner/items/{items[1]['id']}", json={"available": False}, headers=w).status_code == 200
        assert c.post(f"{S}/orders", json={"channel": "takeaway", "lines": [{"item_id": items[1]["id"], "qty": 1}]}).status_code == 422
        assert c.get(f"{S}/owner/report", headers=w).json()["orders"] == 1
        assert c.get(f"{S}/staff/orders").status_code == 401
