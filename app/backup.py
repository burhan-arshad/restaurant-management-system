"""Copias de seguridad: exportacion JSON por restaurante (portable SQLite/Postgres), copia completa de la base de datos y restauracion."""
import gzip, json, os, re, secrets, shutil, sqlite3, subprocess, threading, time
from datetime import datetime
from pathlib import Path
from sqlmodel import Session, select
from . import storage
from .db import DB, engine
from .models import Restaurant, User, Category, Item, OptionGroup, Option, DiningTable, Order, OrderLine, BusinessDay, Expense, TableAlert, Invoice, WeeklyMenuItem
ORDER = [Restaurant, User, Category, Item, OptionGroup, Option, DiningTable, Order, OrderLine, BusinessDay, Expense, TableAlert, Invoice, WeeklyMenuItem]
REMAP = {"restaurant_id": Restaurant, "category_id": Category, "group_id": OptionGroup, "order_id": Order, "item_id": Item, "rectifies_id": Invoice}
def bdir():
    p = Path(os.getenv("BACKUP_DIR", "backups")); p.mkdir(parents=True, exist_ok=True); return p
def tname(M): return M.__tablename__
def export_restaurant(db, r):
    out = {"version": 1, "exported_at": datetime.utcnow().isoformat(), "tables": {}}; ids = {}
    for M in ORDER:
        if M is Restaurant: q = select(M).where(M.id == r.id)
        elif M is Option: q = select(M).where(M.group_id.in_(ids[OptionGroup] or [0]))
        elif M is OrderLine: q = select(M).where(M.order_id.in_(ids[Order] or [0]))
        else: q = select(M).where(M.restaurant_id == r.id)
        rows = db.exec(q).all(); ids[M] = [x.id for x in rows]; out["tables"][tname(M)] = [x.model_dump(mode="json") for x in rows]
    for row in out["tables"][tname(Restaurant)]:
        for k in ("notes", "agent_id", "discount_pct"): row.pop(k, None)  # datos internos del admin del software
    return out
def to_gz(data): return gzip.compress(json.dumps(data, ensure_ascii=False).encode("utf-8"))
def import_restaurant(db, data, slug=None):
    maps = {M: {} for M in ORDER}; new_r = None
    for M in ORDER:
        for row in data["tables"].get(tname(M), []):
            row = dict(row); old = row.pop("id")
            for f, T in REMAP.items():
                if f in row and row[f] is not None: row[f] = maps[T].get(row[f], row[f])
            if M is Restaurant:
                row["stripe_customer_id"] = ""; row["stripe_subscription_id"] = ""  # no duplicar el vinculo de cobro
                base = slug or row["slug"]; s, n = base, 1
                while db.exec(select(Restaurant).where(Restaurant.slug == s)).first(): n += 1; s = f"{base}-restored" if n == 2 else f"{base}-restored{n - 1}"
                row["slug"] = s
            if M is Order and db.exec(select(Order).where(Order.track_code == row["track_code"])).first(): row["track_code"] = secrets.token_urlsafe(6)
            obj = M.model_validate(row); db.add(obj); db.commit(); db.refresh(obj); maps[M][old] = obj.id
            if M is Restaurant: new_r = obj
    old = data["tables"].get(tname(Restaurant), [{}])[0].get("id")
    if old and old != new_r.id: storage.copy_uploads(old, new_r.id)
    db.refresh(new_r); db.expunge(new_r)  # queda usable fuera de la sesion
    return new_r
def prune(d):
    keep = int(os.getenv("BACKUP_KEEP", "14")); groups = {}
    for f in d.iterdir():
        m = re.fullmatch(r"(.+)-\d{8}-\d{4}\.(json\.gz|sqlite|dump)", f.name)
        if m: groups.setdefault((m.group(1), m.group(2)), []).append(f)
    for fs in groups.values():
        for f in sorted(fs, key=lambda x: x.name)[:-keep]: f.unlink()
def mirror_uploads(d):  # los archivos subidos nunca cambian: solo se copian los nuevos
    src = storage.uploads_dir()
    for f in src.rglob("*") if src.exists() else []:
        t = d / "uploads" / f.relative_to(src)
        if f.is_file() and not t.exists(): t.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(f, t)
def run_backup(only_slug=None):
    d = bdir(); stamp = datetime.now().strftime("%Y%m%d-%H%M"); files = []
    with Session(engine) as db:
        for r in db.exec(select(Restaurant)).all():
            if only_slug and r.slug != only_slug: continue
            name = f"{r.slug}-{stamp}.json.gz"; (d / name).write_bytes(to_gz(export_restaurant(db, r))); files.append(name)
    if not only_slug:  # copia completa de la base de datos (solo la guarda el servidor, contiene todos los restaurantes)
        if DB.startswith("sqlite"):
            src = sqlite3.connect(DB.split("///", 1)[1]); dst = sqlite3.connect(d / f"db-{stamp}.sqlite"); src.backup(dst); dst.close(); src.close()
        elif shutil.which("pg_dump"): subprocess.run(["pg_dump", "--no-owner", "--format=custom", "-f", str(d / f"db-{stamp}.dump"), DB.replace("+psycopg", "")], timeout=600, check=True)
        else: print("AVISO: pg_dump no esta instalado, no hay copia completa de la base de datos", flush=True)
        mirror_uploads(d)
    prune(d); return files
def start_scheduler(after=None):
    if os.getenv("BACKUP_AUTO", "1") != "1": return
    def loop():
        while True:
            try:
                newest = max([f.stat().st_mtime for f in bdir().glob("db-*")], default=0)
                if time.time() - newest >= float(os.getenv("BACKUP_HOURS", "24")) * 3600:
                    files = run_backup()
                    if after: after(files)
            except Exception as e: print("ERROR en la copia automatica:", e, flush=True)
            time.sleep(900)
    threading.Thread(target=loop, daemon=True).start()
