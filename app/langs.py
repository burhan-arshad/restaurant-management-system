"""Idiomas: interfaz generada (guardada en la base) + traduccion automatica de la carta."""
import hashlib, json, threading, time
from pathlib import Path
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from fastapi.responses import Response
from sqlmodel import Session, select
from .db import engine, get_db
from .models import AiKey, Setting, UiText, Translation, Restaurant, Category, Item, OptionGroup, Option, now
from . import translate as T, billing, aikeys
from .console import admin, put_setting
from .security import limit

router = APIRouter()
UI_EN = json.loads((Path(__file__).parent / "ui_en.json").read_text(encoding="utf-8"))
_C = {"t": 0, "v": ("en", "es")}
def bust(): _C["t"] = 0
def ready_codes():
    if time.time() - _C["t"] > 15:
        try:
            with Session(engine) as db: _C["v"] = tuple(T.STATIC) + tuple(sorted(x for x in db.exec(select(UiText.lang)).all() if x not in T.STATIC))
        except Exception: pass
        _C["t"] = time.time()
    return _C["v"]
def pick(request, default="en"):
    """Idioma preferido del navegador entre los que estan listos; si ninguno, el de por defecto."""
    ok = ready_codes()
    for part in (request.headers.get("accept-language") or "").split(",")[:8]:
        c = part.split(";")[0].strip().lower()[:2]
        if c in ok: return c
    return default if default in ok else "en"
def lang_tags(code):
    """Cabecera que mete page(): idioma + (si no es en/es) el diccionario generado."""
    if code not in ready_codes(): code = "en"
    h = f'<meta name="rlang" content="{code}">'
    if code not in T.STATIC: h += '<script src="/i18n/' + code + '.js"></script>'
    return h

@router.get("/api/languages")
def languages(): return [{"code": c, "name": T.ENGLISH[c], "rtl": T.is_rtl(c)} for c in ready_codes() if c in T.ENGLISH]
@router.get("/i18n/{code}.js")
def i18n_js(code: str, db=Depends(get_db)):
    row = db.get(UiText, code) if code in T.CATALOG and code not in T.STATIC else None
    if not row: raise HTTPException(404)
    d = json.loads(row.data)
    js = "window.XT=window.XT||{I18N:{},TX:{},H:{}};" + "".join(f"XT.{k}[{json.dumps(code)}]={json.dumps(d.get(k, {}), ensure_ascii=False)};" for k in ("I18N", "TX", "H"))
    return Response(js, media_type="text/javascript", headers={"Cache-Control": "no-cache"})

# ------------------------------------------------------------ admin: generar idiomas de la interfaz
STATE = {}
def gen_ui(code):
    key = "ui:" + code
    try:
        flat = {f"{s}|{k}": v for s, d in UI_EN.items() for k, v in T.flatten(d).items()}
        keys = list(flat); out = {}; STATE[code] = {"state": "running", "done": 0, "total": len(keys)}
        for i in range(0, len(keys), 40):
            part = keys[i:i + 40]
            for attempt in range(4):  # con la capa gratuita un lote puede toparse con el limite por minuto: se espera y se repite
                res = T.translate([flat[k] for k in part], code, "en")
                if all(x for x in res) or attempt == 3 or T.provider() != "gemini": break
                time.sleep(25)
            for k, x in zip(part, res):
                if x: out[k] = x
            STATE[code]["done"] = min(len(keys), i + 40)
            if T.provider() == "gemini": time.sleep(4)  # la capa gratuita limita las peticiones por minuto
        if len(out) < 0.9 * len(keys): STATE[code] = {"state": "error", "error": f"Only {len(out)} of {len(keys)} texts were translated. Check the provider key and try again."}; return
        data = {s: T.unflatten(d, {k.split("|", 1)[1]: v for k, v in out.items() if k.startswith(s + "|")}) for s, d in UI_EN.items()}
        with Session(engine) as db:
            row = db.get(UiText, code) or UiText(lang=code); row.data = json.dumps(data, ensure_ascii=False); row.created_at = now(); db.add(row); db.commit()
        bust(); STATE[code] = {"state": "done"}
    except Exception as e: STATE[code] = {"state": "error", "error": str(e)[:150]}
    finally: T.release(key)
@router.get("/api/platform/languages", dependencies=[Depends(admin)])
def plat_languages():
    rdy = ready_codes()
    return {"provider": T.provider(), "languages": [{"code": c, "name": n, "english": T.EN_NAME[c], "rtl": T.is_rtl(c), "builtin": c in T.STATIC, "ready": c in rdy, **({} if c in T.STATIC else STATE.get(c, {}))} for c, (n, _) in T.CATALOG.items()]}
@router.post("/api/platform/languages/{code}", dependencies=[Depends(admin)])
def plat_lang_generate(code: str):
    if code not in T.CATALOG or code in T.STATIC: raise HTTPException(404)
    if not T.provider(): raise HTTPException(503, "No translation provider: set GEMINI_API_KEY (free) or ANTHROPIC_API_KEY (or DEEPL_API_KEY / GOOGLE_TRANSLATE_API_KEY / LIBRETRANSLATE_URL) in your server settings")
    if not T.claim("ui:" + code): return {"state": "running"}
    STATE[code] = {"state": "running", "done": 0, "total": 1}; threading.Thread(target=gen_ui, args=(code,), daemon=True).start(); return {"state": "running"}
@router.delete("/api/platform/languages/{code}", dependencies=[Depends(admin)])
def plat_lang_delete(code: str, db=Depends(get_db)):
    row = db.get(UiText, code) if code in T.CATALOG and code not in T.STATIC else None
    if not row: raise HTTPException(404)
    if db.exec(select(Restaurant).where(Restaurant.language == code)).first(): raise HTTPException(409, "A restaurant uses this language")
    db.delete(row); db.commit(); bust(); STATE.pop(code, None); return {"ok": True}

# ------------------------------------------------------------ carta: cada texto se escribe una vez
FIELDS = (("item", "name"), ("item", "description"), ("category", "name"), ("group", "name"), ("option", "name"))
_FAIL = {}
def _collect(db, r):
    cats = db.exec(select(Category).where(Category.restaurant_id == r.id)).all(); items = db.exec(select(Item).where(Item.restaurant_id == r.id)).all()
    gs = db.exec(select(OptionGroup).where(OptionGroup.restaurant_id == r.id)).all(); os_ = db.exec(select(Option).where(Option.group_id.in_([g.id for g in gs]))).all() if gs else []
    src = {}
    for kind, rows in (("category", cats), ("item", items), ("group", gs), ("option", os_)):
        for x in rows:
            for k, f in FIELDS:
                if k == kind and (getattr(x, f, "") or "").strip(): src[(kind, x.id, f)] = getattr(x, f)
    return src, {("item", i.id): i for i in items}, {("category", c.id): c for c in cats}, {("group", g.id): g for g in gs}, {("option", o.id): o for o in os_}
def _legacy_en(x, f): return getattr(x, f + "_en", None) if f in ("name", "description") else None

def _have(db, r, lang):
    return {(t.kind, t.ref_id, t.field): t.text for t in db.exec(select(Translation).where(Translation.restaurant_id == r.id, Translation.lang == lang)).all()}

def missing(db, r, lang):
    if lang == r.language: return []
    src, *objs = _collect(db, r); have = _have(db, r, lang); allobj = {k: v for d in objs for k, v in d.items()}
    return [k for k in src if k not in have and not (lang == "en" and _legacy_en(allobj[(k[0], k[1])], k[2]))]

def run_translate(rid, langs):
    """Hilo: traduce lo que falta de un restaurante a cada idioma y lo guarda."""
    try:
        with Session(engine) as db:
            r = db.get(Restaurant, rid)
            if not r: return
            for lang in langs:
                key = f"menu:{rid}:{lang}"
                if lang == r.language or lang not in T.CATALOG or not T.claim(key): continue
                try:
                    miss = missing(db, r, lang)
                    if not miss: continue
                    src = _collect(db, r)[0]; res = T.translate([src[k] for k in miss], lang, r.language); n = 0
                    for k, x in zip(miss, res):
                        if x: db.add(Translation(restaurant_id=rid, kind=k[0], ref_id=k[1], field=k[2], lang=lang, text=x[:400])); n += 1
                    db.commit()
                    if n < len(miss): _FAIL[(rid, lang)] = time.time()
                finally: T.release(key)
    except Exception: pass

def touch(rid, kind, ref_id, fields):
    """El dueno edito un texto: se borran sus traducciones viejas y se vuelven a generar."""
    with Session(engine) as db:
        for f in fields:
            for t in db.exec(select(Translation).where(Translation.restaurant_id == rid, Translation.kind == kind, Translation.ref_id == ref_id, Translation.field == f)).all(): db.delete(t)
        db.commit()
def retranslate(rid):
    if not T.provider(): return
    with Session(engine) as db:
        r = db.get(Restaurant, rid)
        have = {t for t in db.exec(select(Translation.lang).where(Translation.restaurant_id == rid)).all()}
    langs = sorted(({"en", "es"} | have) - {r.language} if r else [])
    threading.Thread(target=run_translate, args=(rid, langs), daemon=True).start()

def localize(db, r, lang, out):
    """Pone nombre/descripcion en el idioma pedido (traduccion > texto antiguo en ingles > original). Marca translating si falta algo."""
    if not lang or lang == r.language or lang not in ready_codes(): return out
    have = _have(db, r, lang); miss = False
    def put(kind, d, f, raw):
        nonlocal miss
        if not (d.get(f) or "").strip(): return
        t = have.get((kind, d["id"], f))
        if t: d[f] = t
        elif lang == "en" and raw.get(f + "_en"): d[f] = raw[f + "_en"]
        else: miss = True
    for c in out["categories"]:
        put("category", c, "name", c)
        for i in c["items"]:
            put("item", i, "name", i); put("item", i, "description", i)
            for g in i["groups"]:
                put("group", g, "name", g)
                for o in g["options"]: put("option", o, "name", o)
    if miss and T.provider() and time.time() - _FAIL.get((r.id, lang), 0) > 600:
        out["translating"] = True
        if not T.busy(f"menu:{r.id}:{lang}"): threading.Thread(target=run_translate, args=(r.id, [lang]), daemon=True).start()
    return out

# ------------------------------------------------------------ admin: claves Gemini y modelo
class KeyIn(BaseModel): label: str = Field("", max_length=40); key: str = Field(min_length=20, max_length=300, pattern=r"^[^\s]+$"); daily_limit: int = Field(0, ge=0, le=1_000_000)
class KeyPatch(BaseModel): label: str | None = Field(None, max_length=40); enabled: bool | None = None; daily_limit: int | None = Field(None, ge=0, le=1_000_000); clear_pause: bool = False
class ModelsIn(BaseModel): primary: str = Field(pattern=r"^[a-z0-9][a-z0-9.\-]{2,59}$"); fallback: str = Field("", pattern=r"^([a-z0-9][a-z0-9.\-]{2,59})?$")
def key_dict(k):
    day = aikeys.pacific_day(); t = now(); paused = k.cooldown_until > t
    return {"id": k.id, "label": k.label, "masked": aikeys.mask(aikeys.unseal(k.secret)), "enabled": bool(k.enabled), "daily_limit": k.daily_limit, "used_today": k.used_today if k.day == day else 0,
            "total_used": k.total_used, "errors": k.errors, "paused_until": k.cooldown_until.isoformat() if paused else None, "last_error": k.last_error, "last_used": k.last_used.isoformat() if k.last_used else None}
@router.get("/api/platform/ai", dependencies=[Depends(admin)])
def ai_get(db=Depends(get_db)):
    p, f = aikeys.models(); ks = db.exec(select(AiKey).order_by(AiKey.id)).all()
    return {"provider": T.provider(), "env_key": bool(__import__("os").getenv("GEMINI_API_KEY")), "model": p, "fallback": f, "presets": aikeys.PRESETS, "keys": [key_dict(k) for k in ks], "used_today": sum(x["used_today"] for x in map(key_dict, ks))}
@router.post("/api/platform/ai/keys", status_code=201, dependencies=[Depends(admin)])
def ai_add(b: KeyIn, db=Depends(get_db)):
    if any(aikeys.unseal(k.secret) == b.key for k in db.exec(select(AiKey)).all()): raise HTTPException(409, "That key is already added")
    k = AiKey(label=b.label.strip() or "Key", secret=aikeys.seal(b.key), daily_limit=b.daily_limit); db.add(k); db.commit(); aikeys.bust(); billing.log(db, "ai_key_add", None, k.label); return key_dict(k)
@router.patch("/api/platform/ai/keys/{kid}", dependencies=[Depends(admin)])
def ai_patch(kid: int, b: KeyPatch, db=Depends(get_db)):
    k = db.get(AiKey, kid)
    if not k: raise HTTPException(404)
    ch = b.model_dump(exclude_unset=True)
    if "label" in ch: k.label = (b.label or "").strip() or k.label
    if "enabled" in ch: k.enabled = int(b.enabled)
    if "daily_limit" in ch: k.daily_limit = b.daily_limit
    if b.clear_pause: k.cooldown_until = now(); k.last_error = ""
    db.add(k); db.commit(); aikeys.bust(); return key_dict(k)
@router.delete("/api/platform/ai/keys/{kid}", dependencies=[Depends(admin)])
def ai_del(kid: int, db=Depends(get_db)):
    k = db.get(AiKey, kid)
    if not k: raise HTTPException(404)
    db.delete(k); db.commit(); aikeys.bust(); billing.log(db, "ai_key_del", None, k.label); return {"ok": True}
@router.post("/api/platform/ai/keys/{kid}/test", dependencies=[Depends(admin)])
def ai_test(kid: int, request: Request, db=Depends(get_db)):
    limit(request, "aitest", 20, 60); k = db.get(AiKey, kid)
    if not k: raise HTTPException(404)
    m = aikeys.models()[0]
    try:
        r = T._gemini_post(aikeys.unseal(k.secret), m, 'Translate to French, return ONLY a JSON array: ["Hello"]')
        if r.status_code >= 400: aikeys.record(k.id, r.status_code, r.text); return {"ok": False, "error": f"Gemini answered {r.status_code}: {r.text[:140]}"}
        out = T._gemini_text(r); aikeys.record(k.id); return {"ok": True, "sample": str(out[0])[:40], "model": m}
    except Exception as e: return {"ok": False, "error": str(e)[:140]}
@router.put("/api/platform/ai/models", dependencies=[Depends(admin)])
def ai_models(b: ModelsIn, db=Depends(get_db)):
    put_setting(db, "ai_model", b.primary); put_setting(db, "ai_model_fallback", b.fallback if b.fallback != b.primary else ""); billing.log(db, "ai_models", None, f"{b.primary}/{b.fallback}"); return {"ok": True}
