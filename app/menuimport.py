"""Importar / exportar la carta en CSV (o ZIP con el CSV + las fotos). Una fila = un plato; si ya existe (misma categoria + nombre) se actualiza."""
import csv, io, ipaddress, posixpath, re, socket, time, unicodedata, zipfile
from defusedxml import ElementTree as ET
from urllib.parse import urlparse, urljoin
import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlmodel import select
from . import console, storage, langs, aikeys, translate as T
from .db import get_db
from .models import Category, Item, OptionGroup, Option
from .security import limit
from .main import owner, need_feat

router = APIRouter()
COLS = ["category", "name", "description", "price", "prep_minutes", "available", "allergens", "size_cm", "image", "options"]
ALIAS = {"category": ["categoria", "categoría", "section", "group"], "name": ["nombre", "dish", "item", "plato"], "description": ["descripcion", "descripción", "desc", "details", "ingredients"], "price": ["precio", "cost"],
         "prep_minutes": ["prep", "prep_min", "minutes", "minutos", "time"], "available": ["disponible", "active", "in_stock"], "allergens": ["alergenos", "alérgenos", "allergen"],
         "size_cm": ["size", "cm", "tamano", "tamaño"], "image": ["photo", "picture", "imagen", "foto", "image_url", "photo_url"], "options": ["extras", "opciones", "modifiers"]}
MAX_ROWS, MAX_CSV, MAX_ZIP_FILES, MAX_UNZIPPED = 500, 2 * 1024 * 1024, 300, 40 * 1024 * 1024
BAD = re.compile(r"[<>\"'&`]")

HEAD_WORDS = [("image", {"image", "photo", "picture", "foto", "imagen", "pic", "img", "url", "link"}), ("description", {"description", "desc", "descripcion", "details", "ingredients"}),
              ("options", {"options", "extras", "opciones", "modifiers", "addons", "add"}), ("allergens", {"allergens", "allergen", "alergenos"}),
              ("available", {"available", "availability", "disponible", "stock", "active"}), ("prep_minutes", {"prep", "preparation", "minutes", "minutos", "mins", "time"}),
              ("size_cm", {"size", "cm", "tamano"}), ("category", {"category", "categoria", "section", "group", "type", "categories"}),
              ("price", {"price", "precio", "cost", "amount", "rate", "rs", "pkr", "usd", "eur"}), ("name", {"name", "nombre", "item", "dish", "plato", "product", "title", "items"})]
CURRENCY = re.compile(r"[€$£¥₹]|\(\s*(rs|pkr|usd|eur|gbp|aed|inr)\.?\s*\)", re.I)
LANG_WORDS = {"en": ("english", "ingles", "inglés"), "es": ("spanish", "espanol", "español", "castellano"), "fr": ("french", "francais", "français"), "de": ("german", "deutsch", "aleman", "alemán"),
              "it": ("italian", "italiano"), "pt": ("portuguese", "portugues", "português"), "tr": ("turkish", "turkce", "türkçe"), "ar": ("arabic", "arabe", "árabe"), "ur": ("urdu",), "nl": ("dutch", "nederlands")}
def _fold(f):
    k = unicodedata.normalize("NFKD", (f or "").lower().lstrip("\ufeff")); return "".join(c for c in k if not unicodedata.combining(c))
def classify(f):
    """Texto de una cabecera -> campo ('Item Name', 'Price (Rs)', 'Mediana 32 cm (€)', 'Photo URL'...). Una moneda en la cabecera = precio."""
    k = _fold(f); words = set(re.findall(r"[a-z]+", k)); exact = re.sub(r"[^a-z_]", "", k.replace(" ", "_"))
    if exact in COLS: return exact
    if CURRENCY.search(f or ""): return "price"
    return next((st for st, ws in HEAD_WORDS if words & ws), None)
def pick_cols(head, lang="en"):
    """-> ({campo: columna}, [columnas de precio extra]). Si hay varias columnas del mismo campo (p. ej. Descripcion ES / EN) gana la del idioma del restaurante."""
    found = {}
    for i, f in enumerate(head): 
        st = classify(f)
        if st: found.setdefault(st, []).append(i)
    cols = {}
    for st, idxs in found.items():
        mine = [i for i in idxs if any(w in _fold(head[i]) for w in LANG_WORDS.get(lang, ()))]
        cols[st] = (mine or idxs)[0] if st != "price" else idxs[0]
    return cols, [i for i in found.get("price", [])[1:]]
def _clean_title(t):
    t = re.split(r"\s[-–—:]\s|:\s*$", t.strip())[0].strip(" -–—:")
    base = t.split("(")[0]
    if base.strip() and base.upper() == base: t = base.title() + ("(" + t.split("(", 1)[1] if "(" in t else "")
    return t[:60]
def _label(h):
    return re.sub(r"\s*\([^)]{0,6}\)\s*$", "", (h or "").strip()).strip() or (h or "").strip()
def _price(s):
    m = re.search(r"\d[\d.,\s]*", (s or "").replace("\u00a0", " "))   # "Rs. 1,250/-", "$12.50", "12.5 USD", "10 - 12" (the first number)
    if not m: raise ValueError("price is empty or not a number")
    s = re.sub(r"\s", "", m.group(0)).rstrip(".,")
    if "," in s and "." in s: s = s.replace(",", "") if s.rfind(".") > s.rfind(",") else s.replace(".", "").replace(",", ".")
    elif "," in s: s = s.replace(",", ".") if len(s.split(",")[-1]) <= 2 else s.replace(",", "")
    elif s.count(".") > 1: s = s.replace(".", "")
    v = round(float(s) * 100)
    if not 0 <= v <= 100_000_000: raise ValueError("price out of range")
    return v
def _bool(s):
    s = (s or "").strip().lower()
    return not (s in ("no", "n", "false", "0", "off", "hidden", "x") or s.startswith(("unavail", "out of", "sold", "not ", "agotado", "no ")))   # unknown words = available
def _int(s, lo, hi):
    m = re.search(r"\d+(?:[.,]\d+)?", s or "")
    return min(hi, max(lo, int(float(m.group(0).replace(",", "."))))) if m else None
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

XNS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main", "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships", "xdr": "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing",
       "a": "http://schemas.openxmlformats.org/drawingml/2006/main", "rel": "http://schemas.openxmlformats.org/package/2006/relationships", "rv": "http://schemas.microsoft.com/office/spreadsheetml/2017/richdata"}
def _col_idx(letters):
    n = 0
    for ch in letters: n = n * 26 + ord(ch) - 64
    return n - 1
def _rels(z, path):
    d, f = path.rsplit("/", 1) if "/" in path else ("", path); rp = (d + "/" if d else "") + "_rels/" + f + ".rels"
    if rp not in z.namelist(): return {}
    out = {}
    for rel in ET.fromstring(z.read(rp)).findall("rel:Relationship", XNS):
        t = rel.get("Target"); full = t.lstrip("/") if t.startswith("/") else posixpath.normpath(posixpath.join(d, t)); out[rel.get("Id")] = full
    return out
def _first_sheet_path(z):
    wb = ET.fromstring(z.read("xl/workbook.xml")); sh = wb.find("m:sheets/m:sheet", XNS)
    return _rels(z, "xl/workbook.xml")[sh.get("{%s}id" % XNS["r"])]
def xlsx_pictures(z, sheet):
    """{fila (0-based): bytes} con las fotos de la primera hoja: 'Colocar en celda' (richData) y flotantes (dibujos)."""
    pics = {}; names = set(z.namelist()); sx = z.read(sheet).decode("utf-8", "ignore")
    def media(path): return z.read(path) if path in names and z.getinfo(path).file_size <= storage.MAX_RAW_IMAGE else None
    # 1) imagenes dentro de la celda
    if "xl/metadata.xml" in names and "xl/richData/rdrichvalue.xml" in names and "xl/richData/richValueRel.xml" in names:
        meta = ET.fromstring(z.read("xl/metadata.xml"))
        fm = [int(e.get("i")) for bk in meta.findall("m:futureMetadata[@name='XLRICHVALUE']/m:bk", XNS) for e in bk.iter("{%s}rvb" % XNS["rv"])]
        vm = [int(rc.get("v")) for bk in meta.findall("m:valueMetadata/m:bk", XNS) for rc in bk.findall("m:rc", XNS)][:len(meta.findall("m:valueMetadata/m:bk", XNS))]
        rvs = [[v.text or "" for v in rv.findall("rv:v", XNS)] for rv in ET.fromstring(z.read("xl/richData/rdrichvalue.xml")).findall("rv:rv", XNS)]
        key_i = 0
        if "xl/richData/rdrichvaluestructure.xml" in names:
            for st in ET.fromstring(z.read("xl/richData/rdrichvaluestructure.xml")).iter("{%s}s" % XNS["rv"]):
                ks = [k.get("n") for k in st.findall("rv:k", XNS)]
                if "_rvRel:LocalImageIdentifier" in ks: key_i = ks.index("_rvRel:LocalImageIdentifier"); break
        relids = [e.get("{%s}id" % XNS["r"]) for e in ET.fromstring(z.read("xl/richData/richValueRel.xml")) if e.get("{%s}id" % XNS["r"])]
        rel = _rels(z, "xl/richData/richValueRel.xml")
        for col, row, v in re.findall(r'<c r="([A-Z]+)(\d+)"[^>]*?\bvm="(\d+)"', sx):
            try:
                rvi = fm[vm[int(v) - 1]]; path = rel[relids[int(rvs[rvi][key_i])]]; d = media(path)
                if d and (int(row) - 1) not in pics: pics[int(row) - 1] = d
            except (IndexError, KeyError, ValueError): continue
    # 2) imagenes flotantes
    srels = _rels(z, sheet)
    for rid, target in srels.items():
        if "/drawings/" not in target or target not in names: continue
        drel = _rels(z, target)
        for anc in ET.fromstring(z.read(target)):
            fr = anc.find("xdr:from/xdr:row", XNS); bl = anc.find(".//a:blip", XNS)
            if fr is None or bl is None: continue
            d = media(drel.get(bl.get("{%s}embed" % XNS["r"]), ""))
            if d and int(fr.text) not in pics: pics[int(fr.text)] = d
    return pics
def xlsx_rows(data):
    """-> (filas como texto, {fila: bytes de la foto}). Valores calculados; hipervinculos a fotos; =IMAGE("url")."""
    try: z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile: raise HTTPException(422, "Invalid Excel file")
    if sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED or len(z.infolist()) > 2000: raise HTTPException(413, "Excel file too big")
    try:
        from openpyxl import load_workbook
        wv = load_workbook(io.BytesIO(data), data_only=True).worksheets[0]; wf = load_workbook(io.BytesIO(data), data_only=False).worksheets[0]
        sheet = _first_sheet_path(z); pics = xlsx_pictures(z, sheet)
    except HTTPException: raise
    except Exception: raise HTTPException(422, "Could not read this Excel file. Try saving it again as .xlsx or CSV.")
    rows = []
    for ri in range(1, min(wv.max_row, 3000) + 1):
        row = []
        for ci in range(1, min(wv.max_column, 40) + 1):
            v = wv.cell(ri, ci).value; f = wf.cell(ri, ci); fv = f.value
            if isinstance(fv, str) and fv.upper().startswith("=IMAGE("):
                m = re.search(r'"(https?://[^"]+)"', fv); v = m.group(1) if m else ""
            elif isinstance(v, float): v = format(v, "f").rstrip("0").rstrip(".") if abs(v) < 1e15 else str(v)
            elif v is None or (isinstance(v, str) and v.startswith("#") and v.endswith(("!", "?", "A"))): v = ""
            v = str(v).strip()
            if f.hyperlink and f.hyperlink.target and re.search(r"\.(jpe?g|png|webp)(\?|$)", f.hyperlink.target, re.I) and not v.lower().startswith("http"): v = f.hyperlink.target
            row.append(v)
        rows.append(row)
    return rows, pics

def read_upload(data):
    """-> (filas, {nombre_minuscula: bytes} fotos del zip, {fila: bytes} fotos dentro del Excel)"""
    files, pics = {}, {}
    if data[:2] == b"PK":
        try: z = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile: raise HTTPException(422, "Invalid ZIP file")
        names = z.namelist()
        if "xl/workbook.xml" in names: rows, pics = xlsx_rows(data); return rows, files, pics     # un .xlsx
        infos = [i for i in z.infolist() if not i.is_dir()]
        if len(infos) > MAX_ZIP_FILES or sum(i.file_size for i in infos) > MAX_UNZIPPED: raise HTTPException(413, "ZIP too big")
        good = lambda i: not i.filename.startswith("__MACOSX") and not i.filename.rsplit("/", 1)[-1].startswith(("._", "~$"))
        for i in infos:
            n = i.filename.rsplit("/", 1)[-1].lower()
            if n.endswith((".jpg", ".jpeg", ".png", ".webp")) and i.file_size <= storage.MAX_RAW_IMAGE and good(i): files[n] = z.read(i)
        xl = [i for i in infos if i.filename.lower().endswith(".xlsx") and good(i)]; csvs = [i for i in infos if i.filename.lower().endswith(".csv") and good(i)]
        if xl and not csvs: rows, pics = xlsx_rows(z.read(xl[0])); return rows, files, pics
        if not csvs: raise HTTPException(422, "The ZIP needs a menu.csv (or .xlsx) file")
        csvs.sort(key=lambda i: (i.filename.lower().rsplit("/", 1)[-1] != "menu.csv", len(i.filename))); data_csv = z.read(csvs[0])
    else: data_csv = data
    if len(data_csv) > MAX_CSV: raise HTTPException(413, "CSV too big (max 2 MB)")
    for enc in ("utf-8-sig", "cp1252"):
        try: text = data_csv.decode(enc); break
        except UnicodeDecodeError: pass
    else: raise HTTPException(422, "Save the CSV as UTF-8")
    first = text.split("\n", 1)[0]
    return list(csv.reader(io.StringIO(text), delimiter=max(",;\t", key=first.count))), files, pics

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
                if len(buf) > storage.MAX_RAW_IMAGE: raise ValueError("image is bigger than 12 MB")
            return buf
    raise ValueError("too many redirects")

def run(db, r, allrows, files, pics, preview, smart=False):
    if not allrows: raise HTTPException(422, "The file is empty")
    lang = r.language or "en"; cols, extra, head, skip, used_ai = {}, [], allrows[0], 1, False
    for i in range(min(15, len(allrows))):      # la cabecera puede tener encima titulo, direccion, telefono...
        c2, e2 = pick_cols(allrows[i], lang)
        if "name" in c2 and "price" in c2: cols, extra, head, skip = c2, e2, allrows[i], i + 1; break
    if "name" not in cols or "price" not in cols or smart:      # otro formato (por ejemplo, un CSV hecho por un chatbot): Gemini detecta las columnas
        if not aikeys.available() and ("name" not in cols or "price" not in cols):
            raise HTTPException(422, "Columns not recognised. Use the template, or ask the admin to add a Gemini key so any format can be read.")
        try: hr, cm = ai_mapping(allrows); used_ai = True
        except (RuntimeError, ValueError, TypeError, AttributeError) as e:
            if "name" not in cols or "price" not in cols: raise HTTPException(503, "Could not read the columns automatically (" + str(e)[:80] + "). Try again in a minute, or use the template.")
        else:
            if "name" in cm and "price" in cm: cols = cm; skip = hr + 1; extra = []; head = allrows[hr] if hr >= 0 else []
            elif "name" not in cols or "price" not in cols: raise HTTPException(422, "Could not find the dish name and price columns. Use the template.")
    if "image" not in cols:
        gi = guess_image_col(allrows[skip:], set(cols.values()))
        if gi is not None: cols["image"] = gi
    rows = [(i, x) for i, x in enumerate(allrows) if i >= skip and (any(c.strip() for c in x) or i in pics)]
    if len(rows) > MAX_ROWS: raise HTTPException(413, f"Too many rows in one file (max {MAX_ROWS})")
    def title_of(row, cs):
        ne = [i for i, c in enumerate(row) if c.strip()]
        return ne[0] if len(ne) == 1 and not re.fullmatch(r"[\d.,\s€$£]+", row[ne[0]].strip()) else None
    def is_header(row):
        c2, e2 = pick_cols(row, lang); return (c2, e2) if "name" in c2 and "price" in c2 else None
    section = _clean_title(allrows[skip - 2][title_of(allrows[skip - 2], cols)]) if skip >= 2 and title_of(allrows[skip - 2], cols) is not None else ""
    def label_map(): return {**{f: ((head[i] or f"column {i + 1}") if i < len(head) else f"column {i + 1}") for f, i in cols.items()}, **({"price+": ", ".join(_label(head[i]) for i in extra if i < len(head))} if extra else {})}
    cats = {c.name.lower(): c for c in db.exec(select(Category).where(Category.restaurant_id == r.id)).all()}
    items = {(i.category_id, i.name.lower()): i for i in db.exec(select(Item).where(Item.restaurant_id == r.id)).all()}
    res = {"preview": preview, "created": 0, "updated": 0, "images": 0, "errors": [], "warnings": [], "pictures": 0, "ai": used_ai, "mapping": label_map()}; t0 = time.time(); seen = set()
    for pos, (idx, row) in enumerate(rows):
        n = idx + 1   # numero de fila como en Excel
        h = is_header(row)
        if h: cols, extra, head = h[0], h[1], row; continue                         # otra cabecera mas abajo (cada seccion puede traer la suya)
        ti = title_of(row, cols); nxt = next((x for _, x in rows[pos + 1:] if any(c.strip() for c in x)), None)
        if ti is not None and not pics.get(idx) and (ti != cols.get("name") or row[ti].strip().isupper() or (nxt and is_header(nxt))):
            section = _clean_title(row[ti]); continue                               # titulo de seccion -> categoria de los platos que siguen
        g = lambda k: _clean(row[cols[k]]) if k in cols and cols[k] < len(row) else ""
        try:
            name, cat = g("name"), g("category") or section or "Menu"
            if not name: raise ValueError("the dish name is empty")
            if len(name) > 80: name = name[:80].rstrip(); res["warnings"].append({"row": n, "name": name, "error": "name shortened to 80 letters"})
            cat = cat[:60]
            if (cat.lower(), name.lower()) in seen: res["warnings"].append({"row": n, "name": name, "error": "same dish twice in the file: this row was skipped"}); continue
            desc = g("description")
            if len(desc) > 300: desc = desc[:297].rstrip() + "…"; res["warnings"].append({"row": n, "name": name, "error": "description shortened to 300 letters"})
            vals = []
            for ci in [cols["price"]] + extra:
                v = row[ci].strip() if ci < len(row) else ""
                if v:
                    try: vals.append((_label(head[ci]) if ci < len(head) else "", _price(v)))
                    except ValueError: pass
            if not vals: raise ValueError("price is empty")
            price = min(p for _, p in vals); avail = _bool(g("available"))
            sizes = [(lb or "?", p - price) for lb, p in vals] if len(vals) > 1 else []     # varias columnas de precio (Normal / Doble...) -> opciones de tamano
            prep = _int(g("prep_minutes"), 1, 120); size = _int(g("size_cm"), 1, 100)
            al = BAD.sub("", g("allergens"))[:80]
            try: opts = parse_options(g("options")) if g("options") else None
            except ValueError as e: opts = None; res["warnings"].append({"row": n, "name": name, "error": "options skipped: " + str(e)[:100]})
            if sizes: opts = [("Tamaño" if lang == "es" else "Size", True, False, sizes)] + (opts or [])
            img = g("image"); data = pics.get(idx)
            m_img = re.search(r'IMAGE\(\s*"([^"]+)"', img, re.I)
            if m_img: img = m_img.group(1)
            if data: img = ""   # la foto ya viene dentro del Excel
            if not img and files and not data:
                hit = max(files, key=lambda fn: match_score(fn, name)); img = hit if match_score(hit, name) >= 0.6 else ""
        except (ValueError, OverflowError) as e: res["errors"].append({"row": n, "name": (row[cols["name"]][:40] if cols["name"] < len(row) else ""), "error": str(e)}); continue
        seen.add((cat.lower(), name.lower()))
        if data or img: res["pictures"] = res.get("pictures", 0) + 1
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
        if data and not preview:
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
    limit(request, "mimport", 30, 3600); need_feat(db, r, "menu_import")
    if not data: raise HTTPException(422, "No file")
    allrows, files, pics = read_upload(data)
    if smart: limit(request, "mapai", 15, 86400)   # llamadas a Gemini por dia: pocas (cada una usa cuota)
    return run(db, r, allrows, files, pics, bool(preview), bool(smart))
@router.post("/api/r/{slug}/owner/menu/photo", status_code=201)
def import_photo(request: Request, name: str = "", r=Depends(owner), data: bytes = Depends(console.body_bytes), db=Depends(get_db)):
    """Fotos sueltas: cada foto se asigna al plato cuyo nombre se parece al nombre del archivo (kebab-pollo.jpg -> Kebab de pollo)."""
    limit(request, "mphoto", 600, 3600); need_feat(db, r, "menu_import")
    it = match_dish(name[:120], db.exec(select(Item).where(Item.restaurant_id == r.id)).all())
    if not it: return {"dish": None}
    old = it.image; it.image = storage.save_image(r.id, data); db.add(it); db.commit(); storage.delete_image(r.id, old); return {"dish": it.name}
