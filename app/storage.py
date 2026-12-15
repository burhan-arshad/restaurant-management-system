"""Archivos subidos (modelos 3D y comprobantes de pago). Viven en DATA_DIR, fuera de /static."""
import os, re, secrets, shutil
from pathlib import Path
from fastapi import HTTPException

MAX_MODEL = 15 * 1024 * 1024
MAX_PROOF = 5 * 1024 * 1024
MODEL_QUOTA = int(os.getenv("MODEL_QUOTA_MB", "300")) * 1024 * 1024

def data_dir():
    p = Path(os.getenv("DATA_DIR", "userdata")); p.mkdir(parents=True, exist_ok=True)
    if not (p / ".gitignore").exists(): (p / ".gitignore").write_text("*\n")  # claves y archivos de clientes: nunca a GitHub
    return p
def uploads_dir(): return data_dir() / "uploads"
def folder(rid, kind):
    p = uploads_dir() / str(int(rid)) / kind; p.mkdir(parents=True, exist_ok=True); return p
def dir_size(p): return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.exists() else 0

def save_model(rid, data):
    # el contenido manda, no el nombre del archivo: cabecera GLB 2.0 y longitud declarada correcta
    if len(data) > MAX_MODEL: raise HTTPException(413, "Modelo demasiado grande (max 15 MB)")
    if len(data) < 20 or data[:4] != b"glTF" or int.from_bytes(data[4:8], "little") != 2 or int.from_bytes(data[8:12], "little") != len(data):
        raise HTTPException(422, "No es un archivo .glb valido")
    d = folder(rid, "models")
    if dir_size(d) + len(data) > MODEL_QUOTA: raise HTTPException(413, "Espacio de modelos agotado")
    name = "u" + secrets.token_hex(10)
    (d / f"{name}.glb").write_bytes(data); return name
def delete_model(rid, name):
    if name and re.fullmatch(r"u[0-9a-f]{20}", name): (folder(rid, "models") / f"{name}.glb").unlink(missing_ok=True)

KINDS = ((b"%PDF-", "pdf", "application/pdf"), (b"\x89PNG\r\n\x1a\n", "png", "image/png"), (b"\xff\xd8\xff", "jpg", "image/jpeg"))
def save_proof(rid, data):
    if not data: raise HTTPException(422, "Archivo vacio")
    if len(data) > MAX_PROOF: raise HTTPException(413, "Archivo demasiado grande (max 5 MB)")
    kind = next(((e, t) for m, e, t in KINDS if data.startswith(m)), None)
    if not kind and data[:4] == b"RIFF" and data[8:12] == b"WEBP": kind = ("webp", "image/webp")
    if not kind: raise HTTPException(422, "Solo PDF, JPG, PNG o WEBP")
    name = f"{secrets.token_hex(12)}.{kind[0]}"
    (folder(rid, "proofs") / name).write_bytes(data); return name, kind[1]
def copy_uploads(old_rid, new_rid):
    src = uploads_dir() / str(int(old_rid))
    if src.is_dir(): shutil.copytree(src, uploads_dir() / str(int(new_rid)), dirs_exist_ok=True)
def delete_uploads(rid): shutil.rmtree(uploads_dir() / str(int(rid)), ignore_errors=True)

# ---- logotipo y fotos de platos (PNG, JPG o WEBP; el contenido manda, no el nombre)
MAX_IMAGE = 1024 * 1024
IMAGE_QUOTA = int(os.getenv("IMAGE_QUOTA_MB", "100")) * 1024 * 1024
def image_kind(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"): return "png", "image/png"
    if data.startswith(b"\xff\xd8\xff"): return "jpg", "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP": return "webp", "image/webp"
    return None
MAX_RAW_IMAGE = 12 * 1024 * 1024
def shrink_image(data):
    """Foto grande (movil, Excel) -> JPEG de hasta 1280 px y menos de 1 MB. Solo se decodifica si el contenido es de verdad PNG/JPG/WEBP."""
    if not image_kind(data): raise HTTPException(422, "Solo PNG, JPG o WEBP")
    try:
        import io
        from PIL import Image, ImageOps
        Image.MAX_IMAGE_PIXELS = 60_000_000
        im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))); im.load()
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA"); bg = Image.new("RGB", im.size, (255, 255, 255)); bg.paste(im, mask=im.split()[-1]); im = bg
        else: im = im.convert("RGB")
        for side in (1280, 1000, 800, 600):
            t = im.copy(); t.thumbnail((side, side))
            for q in (85, 72, 60, 48):
                b = io.BytesIO(); t.save(b, "JPEG", quality=q, optimize=True)
                if b.tell() <= MAX_IMAGE - 4096: return b.getvalue()
    except HTTPException: raise
    except Exception: raise HTTPException(422, "No se pudo leer la imagen")
    raise HTTPException(413, "Imagen demasiado grande")
def save_image(rid, data):
    if not data: raise HTTPException(422, "Archivo vacio")
    if len(data) > MAX_RAW_IMAGE: raise HTTPException(413, "Imagen demasiado grande (max 12 MB)")
    if len(data) > MAX_IMAGE or (image_kind(data) or ("", ""))[0] == "png" and len(data) > 300 * 1024: data = shrink_image(data)
    kind = image_kind(data)
    if not kind: raise HTTPException(422, "Solo PNG, JPG o WEBP")
    d = folder(rid, "img")
    if dir_size(d) + len(data) > IMAGE_QUOTA: raise HTTPException(413, "Espacio de imagenes agotado")
    name = f"i{secrets.token_hex(10)}.{kind[0]}"; (d / name).write_bytes(data); return name
def delete_image(rid, name):
    if name and re.fullmatch(r"i[0-9a-f]{20}\.(png|jpg|webp)", name): (folder(rid, "img") / name).unlink(missing_ok=True)
