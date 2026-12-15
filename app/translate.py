"""Traduccion automatica: el dueno escribe cada plato UNA vez; el resto de idiomas se generan solos y se guardan en la base de datos.

Proveedor (el primero que tenga clave): GEMINI_API_KEY (gratis) > ANTHROPIC_API_KEY (Claude) > DEEPL_API_KEY > GOOGLE_TRANSLATE_API_KEY > LIBRETRANSLATE_URL.
Sin ninguna, todo sigue funcionando: se muestra el texto original.
"""
import json, os, re, threading
import httpx

# code -> (name in its own language, right-to-left?)
CATALOG = {
    "en": ("English", 0), "es": ("Español", 0), "fr": ("Français", 0), "de": ("Deutsch", 0), "it": ("Italiano", 0), "pt": ("Português", 0),
    "nl": ("Nederlands", 0), "tr": ("Türkçe", 0), "ru": ("Русский", 0), "ar": ("العربية", 1), "ur": ("اردو", 1), "hi": ("हिन्दी", 0),
    "bn": ("বাংলা", 0), "id": ("Bahasa Indonesia", 0), "zh": ("中文", 0), "ja": ("日本語", 0), "ko": ("한국어", 0),
}
ENGLISH = {c: n for c, (n, _) in CATALOG.items()}
EN_NAME = {"en": "English", "es": "Spanish", "fr": "French", "de": "German", "it": "Italian", "pt": "Portuguese", "nl": "Dutch", "tr": "Turkish", "ru": "Russian", "ar": "Arabic",
           "ur": "Urdu", "hi": "Hindi", "bn": "Bengali", "id": "Indonesian", "zh": "Simplified Chinese", "ja": "Japanese", "ko": "Korean"}
STATIC = ("en", "es")  # incluidos en el codigo: funcionan sin red ni base de datos
def is_rtl(code): return bool(CATALOG.get(code, ("", 0))[1])

def provider():
    from . import aikeys
    if aikeys.available(): return "gemini"
    if os.getenv("ANTHROPIC_API_KEY"): return "claude"
    if os.getenv("DEEPL_API_KEY"): return "deepl"
    if os.getenv("GOOGLE_TRANSLATE_API_KEY"): return "google"
    if os.getenv("LIBRETRANSLATE_URL"): return "libre"
    return None

_PH = re.compile(r"\{[^{}]*\}|\$\{[^{}]*\}|<[^<>]+>|%[sd]")
def _same_tokens(a, b): return sorted(_PH.findall(a)) == sorted(_PH.findall(b))

def _claude(texts, target, source):
    sysm = ("You translate user-interface texts and restaurant menu texts. Translate every string of the JSON array into " + EN_NAME[target] +
            (f" (source language: {EN_NAME[source]})" if source in EN_NAME else "") + ". Keep placeholders like {n}, ${x}, %s and HTML tags EXACTLY as they are. "
            "Keep brand names (StarOps), numbers and emojis. Dish names: keep the natural name used on a menu. Return ONLY a JSON array of strings, same length and order, no commentary.")
    r = httpx.post("https://api.anthropic.com/v1/messages", timeout=90, headers={"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"},
                   json={"model": os.getenv("TRANSLATE_MODEL", "claude-haiku-5-5"), "max_tokens": 8000, "system": sysm, "messages": [{"role": "user", "content": json.dumps(texts, ensure_ascii=False)}]})
    r.raise_for_status(); t = "".join(b.get("text", "") for b in r.json()["content"]).strip()
    m = re.search(r"\[.*\]", t, re.S); return json.loads(m.group(0))

def _gemini_post(secret, model, prompt):
    return httpx.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent", headers={"x-goog-api-key": secret}, timeout=90,
                      json={"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"responseMimeType": "application/json", "temperature": 0}})
def _gemini_text(r):
    t = "".join(p.get("text", "") for p in r.json()["candidates"][0]["content"]["parts"]); return json.loads(re.search(r"\[.*\]", t, re.S).group(0))

def _gemini(texts, target, source):
    """Gemini: prueba cada clave disponible (la menos usada primero) y, si ninguna sirve con el modelo principal, el modelo de reserva."""
    from . import aikeys
    prompt = ("Translate every string of this JSON array into " + EN_NAME[target] + (f" (source language: {EN_NAME[source]})" if source in EN_NAME else "") +
              ". Keep placeholders like {n}, ${x}, %s and HTML tags EXACTLY as they are; keep brand names (StarOps), numbers and emojis; dish names: the natural name used on a menu. "
              "Return ONLY a JSON array of strings, same length and order.\n" + json.dumps(texts, ensure_ascii=False))
    last = "no key available (all paused, over their daily limit, or none added)"
    for model in [m for m in aikeys.models() if m]:
        for kid, sec in aikeys.candidates():
            try: r = _gemini_post(sec, model, prompt)
            except httpx.HTTPError as e: last = "network: " + str(e)[:80]; continue
            if r.status_code == 404: last = f"model {model} not available"; break      # no es culpa de la clave: se pasa al siguiente modelo
            if r.status_code >= 400: aikeys.record(kid, r.status_code, r.text); last = f"{r.status_code} from Gemini"; continue
            try: out = _gemini_text(r)
            except Exception: aikeys.record(kid, 502, "unreadable answer"); last = "unreadable answer"; continue
            aikeys.record(kid); return out
    raise RuntimeError(last)

def gemini_json(prompt):
    """Pide a Gemini una respuesta JSON (objeto) usando la reserva de claves. Lanza RuntimeError si no hay clave o falla."""
    from . import aikeys
    last = "no Gemini key available"
    for model in [m for m in aikeys.models() if m]:
        for kid, sec in aikeys.candidates():
            try: r = _gemini_post(sec, model, prompt)
            except httpx.HTTPError as e: last = "network: " + str(e)[:80]; continue
            if r.status_code == 404: last = f"model {model} not available"; break
            if r.status_code >= 400: aikeys.record(kid, r.status_code, r.text); last = f"{r.status_code} from Gemini"; continue
            try:
                t = "".join(p.get("text", "") for p in r.json()["candidates"][0]["content"]["parts"]); out = json.loads(re.search(r"\{.*\}", t, re.S).group(0))
            except Exception: aikeys.record(kid, 502, "unreadable answer"); last = "unreadable answer"; continue
            aikeys.record(kid); return out
    raise RuntimeError(last)

def _deepl(texts, target, source):
    k = os.environ["DEEPL_API_KEY"]; host = "api-free.deepl.com" if k.endswith(":fx") else "api.deepl.com"
    tl = {"pt": "PT-PT", "zh": "ZH", "en": "EN-GB"}.get(target, target.upper())
    data = [("text", t) for t in texts] + [("target_lang", tl), ("tag_handling", "html")] + ([("source_lang", source.upper())] if source in ("en", "es", "fr", "de", "it", "pt", "nl", "tr", "ru", "ar", "id", "zh", "ja", "ko") else [])
    r = httpx.post(f"https://{host}/v2/translate", data=data, headers={"Authorization": "DeepL-Auth-Key " + k}, timeout=60)
    r.raise_for_status(); return [x["text"] for x in r.json()["translations"]]

def _google(texts, target, source):
    body = {"q": texts, "target": target, "format": "text"}
    if source in CATALOG: body["source"] = source
    r = httpx.post("https://translation.googleapis.com/language/translate/v2", params={"key": os.environ["GOOGLE_TRANSLATE_API_KEY"]}, json=body, timeout=60)
    r.raise_for_status(); import html; return [html.unescape(x["translatedText"]) for x in r.json()["data"]["translations"]]

def _libre(texts, target, source):
    out = []
    for t in texts:
        r = httpx.post(os.environ["LIBRETRANSLATE_URL"].rstrip("/") + "/translate", json={"q": t, "source": source if source in CATALOG else "auto", "target": target, "format": "text", "api_key": os.getenv("LIBRETRANSLATE_KEY", "")}, timeout=60)
        r.raise_for_status(); out.append(r.json()["translatedText"])
    return out

PROVIDERS = {"gemini": _gemini, "claude": _claude, "deepl": _deepl, "google": _google, "libre": _libre}

def translate(texts, target, source=None):
    """Lista de textos -> lista traducida (misma longitud). Un texto que falla o pierde un marcador {x} se devuelve como None (se usa el original)."""
    p = provider()
    if not p or target not in CATALOG or not texts: return [None] * len(texts)
    out = [None] * len(texts); idx = [i for i, t in enumerate(texts) if t and t.strip()]
    for s in range(0, len(idx), 40):  # lotes: pocas llamadas, errores acotados
        part = idx[s:s + 40]
        try:
            res = PROVIDERS[p]([texts[i] for i in part], target, source)
            if len(res) != len(part): continue
            for i, x in zip(part, res):
                if isinstance(x, str) and x.strip() and _same_tokens(texts[i], x): out[i] = x.strip()
        except Exception: continue
    return out

# ---- diccionarios de la interfaz: se aplanan a "ruta -> texto" y se reconstruyen ----
def flatten(o, pre=""):
    if isinstance(o, str): return {pre: o}
    r = {}
    for k, v in (o.items() if isinstance(o, dict) else enumerate(o)): r.update(flatten(v, f"{pre}.{k}" if pre else str(k)))
    return r
def unflatten(tpl, flat, pre=""):
    if isinstance(tpl, str): return flat.get(pre, tpl)
    if isinstance(tpl, dict): return {k: unflatten(v, flat, f"{pre}.{k}" if pre else str(k)) for k, v in tpl.items()}
    return [unflatten(v, flat, f"{pre}.{i}" if pre else str(i)) for i, v in enumerate(tpl)]

# ---- evitar trabajos duplicados ----
_BUSY = set(); _LOCK = threading.Lock()
def claim(key):
    with _LOCK:
        if key in _BUSY: return False
        _BUSY.add(key); return True
def release(key):
    with _LOCK: _BUSY.discard(key)
def busy(key):
    with _LOCK: return key in _BUSY
