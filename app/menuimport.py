"""Importar / exportar la carta en CSV (o ZIP con el CSV + las fotos). Una fila = un plato; si ya existe (misma categoria + nombre) se actualiza."""
import csv, io, ipaddress, re, socket, time, unicodedata, zipfile
from urllib.parse import urlparse, urljoin
import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlmodel import select
from . import console, storage, langs, aikeys, translate as T
from .db import get_db
from .models import Category, Item, OptionGroup, Option
from .security import limit
from .main import owner

router = APIRouter()
COLS = ["category", "name", "description", "price", "prep_minutes", "available", "allergens", "size_cm", "image", "options"]
ALIAS = {"category": ["categoria", "categoría", "section", "group"], "name": ["nombre", "dish", "item", "plato"], "description": ["descripcion", "descripción", "desc", "details", "ingredients"], "price": ["precio", "cost"],
         "prep_minutes": ["prep", "prep_min", "minutes", "minutos", "time"], "available": ["disponible", "active", "in_stock"], "allergens": ["alergenos", "alérgenos", "allergen"],
         "size_cm": ["size", "cm", "tamano", "tamaño"], "image": ["photo", "picture", "imagen", "foto", "image_url", "photo_url"], "options": ["extras", "opciones", "modifiers"]}
MAX_ROWS, MAX_CSV, MAX_ZIP_FILES, MAX_UNZIPPED = 500, 2 * 1024 * 1024, 300, 40 * 1024 * 1024
BAD = re.compile(r"[<>\"'&`]")

def _norm_headers(fields):
    m = {}
    for f in fields or []:
        k = (f or "").strip().lower().replace(" ", "_").lstrip("﻿")
        for std in COLS:
            if k == std or k in ALIAS[std]: m[f] = std
    return m
def _price(s):
    s = re.sub(r"[^\d.,]", "", s or "")
    if not s: raise ValueError("price is empty")
    if "," in s and "." in s: s = s.replace(",", "") if s.rfind(".") > s.rfind(",") else s.replace(".", "").replace(",", ".")
    elif "," in s: s = s.replace(",", ".") if len(s.split(",")[-1]) <= 2 else s.replace(",", "")
    v = round(float(s) * 100)
    if not 0 <= v <= 100_000_000: raise ValueError("price out of range")
    return v
def _bool(s):
    s = (s or "").strip().lower()
    if s in ("", "yes", "y", "true", "1", "si", "sí", "available"): return True
    if s in ("no", "n", "false", "0", "off", "hidden"): return False
    raise ValueError("available must be yes or no")
def _clean(s):
    s = (s or "").strip()
    return s[1:] if len(s) > 1 and s[0] == "'" and s[1] in "=+-@" else s   # anti-"formula injection" de las exportaciones

def parse_options(text):
    """'Extras (multi): Cheese:0.80; Bacon:1.5 | Size (required): Small; Large:2'"""
    groups = []
    for part in [p for p in (text or "").split("|") if p.strip()]:
        head, _, body = part.partition(":")
        m = re.match(r"^(.*?)\s*\(([^)]*)\)\s*$", head.strip()); flags = set()
        if m: head = m.group(1); flags = {x.strip().lower() for x in m.group(2).replace(";", ",").split(",")}
        if not head.strip() or not body.strip(): raise ValueError("options: use  Group (required, multi): Option:price; Option:price")
        if flags - {"required", "multi", ""}: raise ValueError("options flags can only be required / multi")
        opts = []
        for o in [x for x in body.split(";") if x.strip()]:
            n, _, p = o.rpartition(":") if re.search(r":\s*[\d.,]+\s*$", o) else (o, "", "")
            opts.append((n.strip()[:80], _price(p) if p.strip() else 0))
        if not opts or len(opts) > 30 or any(not n for n, _ in opts): raise ValueError("options: 1-30 named options per group")
        groups.append((head.strip()[:40], "required" in flags, "multi" in flags, opts))
    if len(groups) > 10: raise ValueError("options: at most 10 groups")
    return groups
def options_text(db, item):
    out = []
    for g in db.exec(select(OptionGroup).where(OptionGroup.item_id == item.id).order_by(OptionGroup.sort, OptionGroup.id)).all():
        fl = ", ".join(x for x, on in (("required", g.required), ("multi", g.multi)) if on); fl = f" ({fl})" if fl else ""
        os_ = db.exec(select(Option).where(Option.group_id == g.id).order_by(Option.id)).all()
        out.append(f"{g.name}{fl}: " + "; ".join(f"{o.name}:{o.price_cents / 100:.2f}" if o.price_cents else o.name for o in os_))
    return " | ".join(out)

def _key(s):
    s = unicodedata.normalize("NFKD", (s or "").lower()); s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"\.(jpe?g|png|webp)$", "", s); s = re.sub(r"[_\-.]+", " ", s); s = re.sub(r"\(\d+\)|\b\d+$", " ", s)
    return " ".join(re.findall(r"[^\W_]+", s))
def match_score(fname, dish):
    a, b = _key(fname), _key(dish)
    if not a or not b: return 0
    if a == b: return 1
    ta, tb = set(a.split()), set(b.split()); j = len(ta & tb) / len(ta | tb)
    return max(j, 0.8 if min(len(a), len(b)) >= 4 and (a in b or b in a) else 0)
def match_dish(fname, items):
    best = max(((match_score(fname, i.name), -len(i.name), i) for i in items), key=lambda x: x[:2], default=None)
    return best[2] if best and best[0] >= 0.6 else None

AI_PROMPT = """You map the columns of a restaurant-menu spreadsheet to fixed fields. Rows (JSON array of arrays, row 0 first; columns are numbered from 0):
%s

Fields: category, name (dish name), description, price (one number per dish), prep_minutes, available (yes/no), allergens, size_cm, image (a picture URL or picture file name), options (extras/modifiers).
Return ONLY a JSON object: {"header_row": <0-based index of the header row, or -1 if there is none>, "map": {"<field>": <column index>}}.
Use each column for at most one field and omit fields that do not exist. If there are several price columns (e.g. sizes), use the first/lowest one."""
FIELDS = set(COLS)
def ai_mapping(rows):
    """Gemini mira SOLO la cabecera y unas pocas filas (nunca todo el archivo) y dice que columna es cada cosa."""
    sample = [[(c or "")[:80] for c in row[:30]] for row in rows[:8]]
    out = T.gemini_json(AI_PROMPT % __import__("json").dumps(sample, ensure_ascii=False)); width = max((len(x) for x in rows[:8]), default=0)
    hr = out.get("header_row", -1); hr = hr if isinstance(hr, int) and -1 <= hr < 8 else -1
    m = {k: v for k, v in (out.get("map") or {}).items() if k in FIELDS and isinstance(v, int) and 0 <= v < width}
    if len(set(m.values())) != len(m): raise ValueError("ambiguous columns")
    return hr, m
def guess_image_col(rows, used):
    for ci in range(max((len(x) for x in rows), default=0)):
        if ci in used: continue
        vals = [x[ci].strip() for x in rows if ci < len(x) and x[ci].strip()]
        if vals and sum(bool(re.match(r"^https?://\S+\.(jpe?g|png|webp)(\?\S*)?$", v, re.I)) for v in vals) >= max(1, len(vals) // 2): return ci
    return None

def read_upload(data):
    """-> (texto del csv, {nombre_minuscula: bytes} de las fotos del zip)"""
    files = {}
    if data[:2] == b"PK":
        try: z = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile: raise HTTPException(422, "Invalid ZIP file")
        infos = [i for i in z.infolist() if not i.is_dir()]
        if len(infos) > MAX_ZIP_FILES or sum(i.file_size for i in infos) > MAX_UNZIPPED: raise HTTPException(413, "ZIP too big")
        csvs = [i for i in infos if i.filename.lower().endswith(".csv") and not i.filename.startswith("__MACOSX")]
        if not csvs: raise HTTPException(422, "The ZIP needs a .csv file (menu.csv)")
        csvs.sort(key=lambda i: (i.filename.lower().rsplit("/", 1)[-1] != "menu.csv", len(i.filename)))
        data_csv = z.read(csvs[0])
        for i in infos:
            n = i.filename.rsplit("/", 1)[-1].lower()
            if n.endswith((".jpg", ".jpeg", ".png", ".webp")) and i.file_size <= storage.MAX_IMAGE and not i.filename.startswith("__MACOSX"): files[n] = z.read(i)
    else: data_csv = data
    if len(data_csv) > MAX_CSV: raise HTTPException(413, "CSV too big (max 2 MB)")
    for enc in ("utf-8-sig", "cp1252"):
        try: return data_csv.decode(enc), files
        except UnicodeDecodeError: pass
    raise HTTPException(422, "Save the CSV as UTF-8")

def _public_ip(host):
    try: infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError: raise ValueError("address not found")
    for i in infos:
        ip = ipaddress.ip_address(i[4][0])
        if not ip.is_global: raise ValueError("address not allowed")
def fetch_image(url):
    """Descarga una foto por URL publica. Solo http/https en puertos normales, sin IPs privadas (tampoco tras redirecciones), max 1 MB, 8 s."""
    for _ in range(4):
        u = urlparse(url)
        if u.scheme not in ("http", "https") or not u.hostname or u.port not in (None, 80, 443) or u.username: raise ValueError("image link not allowed")
        _public_ip(u.hostname)
        with httpx.Client(timeout=8, follow_redirects=False, headers={"User-Agent": "StarOps-menu-import"}) as c, c.stream("GET", url) as r:
            if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"): url = urljoin(url, r.headers["location"]); continue
            if r.status_code != 200: raise ValueError(f"image link answered {r.status_code} (it must be a direct link to the picture)")
            buf = b""
            for ch in r.iter_bytes():
                buf += ch
                if len(buf) > storage.MAX_IMAGE: raise ValueError("image is bigger than 1 MB")
            return buf
    raise ValueError("too many redirects")

def run(db, r, text, files, preview, smart=False):
    allrows = list(csv.reader(io.StringIO(text), delimiter=(lambda s: max(",;\t", key=s.count))(text.split("\n", 1)[0])))
    if not allrows: raise HTTPException(422, "The file is empty")
    head = allrows[0]; hm = _norm_headers(head); cols = {hm[h]: i for i, h in enumerate(head) if h in hm}; used_ai = False; skip = 1
    if "name" not in cols or "price" not in cols or smart:      # otro formato (por ejemplo, un CSV hecho por un chatbot): Gemini detecta las columnas
        if not aikeys.available() and ("name" not in cols or "price" not in cols):
            raise HTTPException(422, "Columns not recognised. Use the template, or ask the admin to add a Gemini key so any format can be read.")
        try: hr, cm = ai_mapping(allrows); used_ai = True
        except (RuntimeError, ValueError, TypeError, AttributeError) as e:
            if "name" not in cols or "price" not in cols: raise HTTPException(503, "Could not read the columns automatically (" + str(e)[:80] + "). Try again in a minute, or use the template.")
        else:
            if "name" in cm and "price" in cm: cols = cm; skip = hr + 1
            elif "name" not in cols or "price" not in cols: raise HTTPException(422, "Could not find the dish name and price columns. Use the template.")
    if "image" not in cols:
        gi = guess_image_col(allrows[skip:], set(cols.values()))
        if gi is not None: cols["image"] = gi
    rows = [x for x in allrows[skip:] if any(c.strip() for c in x)]
    if len(rows) > MAX_ROWS: raise HTTPException(413, f"Too many dishes in one file (max {MAX_ROWS})")
    labels = {f: (head[i] if i < len(head) and skip else f"column {i + 1}") for f, i in cols.items()}
    cats = {c.name.lower(): c for c in db.exec(select(Category).where(Category.restaurant_id == r.id)).all()}
    items = {(i.category_id, i.name.lower()): i for i in db.exec(select(Item).where(Item.restaurant_id == r.id)).all()}
    res = {"preview": preview, "created": 0, "updated": 0, "images": 0, "errors": [], "warnings": [], "ai": used_ai, "mapping": labels}; t0 = time.time(); seen = set()
    for n, row in enumerate(rows, start=2):
        g = lambda k: _clean(row[cols[k]]) if k in cols and cols[k] < len(row) else ""
        try:
            name, cat = g("name"), g("category") or "Menu"
            if not name or len(name) > 80: raise ValueError("name is required (max 80 letters)")
            if len(cat) > 60: raise ValueError("category too long (max 60)")
            if (cat.lower(), name.lower()) in seen: raise ValueError("this dish appears twice in the file")
            desc = g("description")
            if len(desc) > 300: raise ValueError("description too long (max 300 letters)")
            price = _price(g("price")); avail = _bool(g("available"))
            prep = int(float(g("prep_minutes"))) if g("prep_minutes") else None
            if prep is not None and not 1 <= prep <= 120: raise ValueError("prep_minutes must be 1-120")
            size = int(float(g("size_cm"))) if g("size_cm") else None
            if size is not None and not 1 <= size <= 100: raise ValueError("size_cm must be 1-100")
            al = g("allergens")
            if len(al) > 80 or BAD.search(al): raise ValueError("allergens: max 80 letters, no < > \" ' & `")
            opts = parse_options(g("options")) if g("options") else None
            img = g("image"); data = None
            if not img and files:
                hit = max(files, key=lambda fn: match_score(fn, name)); img = hit if match_score(hit, name) >= 0.6 else ""
        except (ValueError, OverflowError) as e: res["errors"].append({"row": n, "name": row[cols["name"]][:40] if cols["name"] < len(row) else "", "error": str(e)}); continue
        seen.add((cat.lower(), name.lower()))
        if img and not preview:
            try:
                if re.match(r"^https?://", img, re.I):
                    if time.time() - t0 > 75: raise ValueError("time budget used up: import the rest in a second file")
                    data = fetch_image(img)
                else:
                    data = files.get(img.rsplit("/", 1)[-1].lower())
                    if data is None: raise ValueError(f"picture '{img}' is not in the ZIP (send the CSV and the pictures together as a .zip)")
                if not storage.image_kind(data): raise ValueError("the picture must be PNG, JPG or WEBP")
            except (ValueError, httpx.HTTPError) as e: res["warnings"].append({"row": n, "name": name, "error": "picture skipped: " + str(e)[:140]}); data = None
        if preview:
            c0 = cats.get(cat.lower()); res["updated" if c0 and (c0.id, name.lower()) in items else "created"] += 1; continue
        c = cats.get(cat.lower())
        if not c: c = Category(restaurant_id=r.id, name=cat, sort=len(cats)); db.add(c); db.commit(); db.refresh(c); cats[cat.lower()] = c
        it = items.get((c.id, name.lower())); new = it is None
        if new: it = Item(restaurant_id=r.id, category_id=c.id, name=name, price_cents=price); res["created"] += 1
        else: res["updated"] += 1
        changed = new or it.description != desc
        it.description = desc; it.price_cents = price; it.available = avail; it.allergens = al
        if prep is not None: it.prep_minutes = prep
        elif new: it.prep_minutes = 8
        if size is not None: it.size_cm = size
        if changed and not new: langs.touch(r.id, "item", it.id, ["description"])
        db.add(it); db.commit(); db.refresh(it); items[(c.id, name.lower())] = it
        if data:
            try: old = it.image; it.image = storage.save_image(r.id, data); db.add(it); db.commit(); storage.delete_image(r.id, old); res["images"] += 1
            except HTTPException as e: res["warnings"].append({"row": n, "name": name, "error": "picture skipped: " + str(e.detail)})
        if opts is not None:
            for og in db.exec(select(OptionGroup).where(OptionGroup.item_id == it.id)).all():
                for o in db.exec(select(Option).where(Option.group_id == og.id)).all(): db.delete(o)
                db.delete(og)
            db.commit()
            for k, (gn, req, multi, os_) in enumerate(opts):
                og = OptionGroup(restaurant_id=r.id, item_id=it.id, name=gn, required=req, multi=multi, sort=k); db.add(og); db.commit(); db.refresh(og)
                for on, op in os_: db.add(Option(group_id=og.id, name=on, price_cents=op))
            db.commit()
    if not preview and (res["created"] or res["updated"]): langs.retranslate(r.id)
    return res

def csv_bytes(rows):
    b = io.StringIO(newline=""); w = csv.writer(b, lineterminator="\r\n"); w.writerow(COLS)
    for x in rows: w.writerow([("'" + c if isinstance(c, str) and c[:1] in ("=", "+", "-", "@") else c) for c in x])
    return ("﻿" + b.getvalue()).encode("utf-8")   # BOM: Excel lo abre bien con acentos
def attach(data, name): return Response(data, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})

@router.get("/api/r/{slug}/owner/menu/template.csv")
def template(r=Depends(owner)):
    return attach(csv_bytes([
        ["Starters", "Hummus", "Chickpea dip with olive oil", "5.50", 5, "yes", "sesame", "", "hummus.jpg", ""],
        ["Mains", "Chicken karahi", "Slow cooked, medium spicy", "14.00", 15, "yes", "dairy", "", "https://example.com/karahi.jpg", "Spice level (required): Mild; Medium; Hot | Extras (multi): Naan:1.50; Rice:2"],
        ["Drinks", "Mango lassi", "", "4.00", 3, "yes", "dairy", "", "", ""]]), "menu-template.csv")
@router.get("/api/r/{slug}/owner/menu/export.csv")
def export(request: Request, r=Depends(owner), db=Depends(get_db)):
    base = f"{request.url.scheme}://{request.headers.get('host', request.url.netloc)}/r/{r.slug}/img/"; rows = []
    for c in db.exec(select(Category).where(Category.restaurant_id == r.id).order_by(Category.sort, Category.id)).all():
        for i in db.exec(select(Item).where(Item.category_id == c.id).order_by(Item.id)).all():
            rows.append([c.name, i.name, i.description, f"{i.price_cents / 100:.2f}", i.prep_minutes, "yes" if i.available else "no", i.allergens, i.size_cm or "", (base + i.image) if i.image else "", options_text(db, i)])
    return attach(csv_bytes(rows), "menu.csv")
@router.post("/api/r/{slug}/owner/menu/import")
def import_menu(request: Request, preview: int = 0, smart: int = 0, r=Depends(owner), data: bytes = Depends(console.body_bytes), db=Depends(get_db)):
    limit(request, "mimport", 30, 3600)
    if not data: raise HTTPException(422, "No file")
    text, files = read_upload(data)
    if smart: limit(request, "mapai", 15, 86400)   # llamadas a Gemini por dia: pocas (cada una usa cuota)
    return run(db, r, text, files, bool(preview), bool(smart))
@router.post("/api/r/{slug}/owner/menu/photo", status_code=201)
def import_photo(request: Request, name: str = "", r=Depends(owner), data: bytes = Depends(console.body_bytes), db=Depends(get_db)):
    """Fotos sueltas: cada foto se asigna al plato cuyo nombre se parece al nombre del archivo (kebab-pollo.jpg -> Kebab de pollo)."""
    limit(request, "mphoto", 600, 3600)
    it = match_dish(name[:120], db.exec(select(Item).where(Item.restaurant_id == r.id)).all())
    if not it: return {"dish": None}
    old = it.image; it.image = storage.save_image(r.id, data); db.add(it); db.commit(); storage.delete_image(r.id, old); return {"dish": it.name}
