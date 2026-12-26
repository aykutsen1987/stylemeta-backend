"""StyleMeta backend: uygulama -> bu sunucu -> FASHN API (ücretli)."""
import base64, os, secrets, time
import requests
from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from kota import CIHAZ_RE, HakBitti, Kota

API = "https://api.fashn.ai/v1"
KEY = os.environ.get("FASHN_API_KEY", "")     # eksikse sunucu çökmez, /tryon 503 döner
APP_KEY = os.environ.get("APP_KEY", "")
KOTA = Kota("stylemeta")                      # günlük hak: DAILY_LIMIT (3), ADMIN_KEY, isteğe bağlı Supabase
CATEGORY = {"upper": "tops", "lower": "bottoms", "dress": "one-pieces"}
MAX_BYTES = 8 * 1024 * 1024
app = FastAPI()

@app.get("/")
def root():
    eksik = [ad for ad, v in (("FASHN_API_KEY", KEY), ("APP_KEY", APP_KEY)) if not v]
    return {"status": "ok" if not eksik else "eksik_ayar", "eksik": eksik}

@app.get("/admin/ozet")
def admin_ozet(x_admin_key: str = Header("")):
    if not KOTA.admin_mi(x_admin_key):
        raise HTTPException(401, "Yetkisiz")
    return KOTA.ozet()

def data_uri(upload: UploadFile) -> str:
    raw = upload.file.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise HTTPException(413, "Görsel çok büyük")
    return "data:image/jpeg;base64," + base64.b64encode(raw).decode()

@app.post("/tryon/base64")
def tryon(request: Request, person: UploadFile = File(...), garment: UploadFile = File(...),
          garment_type: str = Form("upper"), seed: int = Form(42),
          x_app_key: str = Header(""), x_cihaz: str = Header(""), x_admin_key: str = Header("")):
    if not KEY or not APP_KEY:
        raise HTTPException(503, "Sunucu ayarı eksik: Render > Environment bölümüne FASHN_API_KEY ve APP_KEY ekle")
    if not secrets.compare_digest(x_app_key.encode(), APP_KEY.encode()):
        raise HTTPException(401, "Yetkisiz istek")
    if garment_type not in CATEGORY:
        raise HTTPException(400, "garment_type: upper, lower veya dress")
    admin = KOTA.admin_mi(x_admin_key)
    if not admin and not CIHAZ_RE.match(x_cihaz):
        raise HTTPException(400, "Uygulamayı güncelle (cihaz kimliği yok)")
    ip = request.headers.get("x-forwarded-for", "?").split(",")[0].strip()
    kisi, giysi = data_uri(person), data_uri(garment)
    try:
        KOTA.al(x_cihaz, ip, admin)
    except HakBitti as e:
        return JSONResponse({"detail": e.mesaj, "quota": e.kota}, status_code=429)
    basarili = False
    start = time.time()
    headers = {"Authorization": f"Bearer {KEY}"}
    body = {"model_name": "tryon-v1.6", "inputs": {
        "model_image": kisi, "garment_image": giysi,
        "category": CATEGORY[garment_type], "seed": seed,
        "moderation_level": "conservative", "output_format": "jpeg", "return_base64": True}}
    try:
        r = requests.post(f"{API}/run", json=body, headers=headers, timeout=60)
        r.raise_for_status()
        job = r.json()["id"]
        while time.time() - start < 180:
            s = requests.get(f"{API}/status/{job}", headers=headers, timeout=30)
            s.raise_for_status()
            d = s.json()
            if d["status"] == "completed":
                basarili = True
                return {"image_base64": d["output"][0].split(",", 1)[-1], "format": "jpeg",
                        "inference_time": f"{time.time() - start:.1f}s", "pipeline": "FASHN-API"}
            if d["status"] == "failed":
                raise HTTPException(502, f"Giydirme başarısız: {d.get('error')}")
            time.sleep(2)
    except requests.RequestException as e:
        raise HTTPException(502, f"FASHN API hatası: {e}")
    finally:
        if not basarili and not admin:
            KOTA.iade(x_cihaz, ip)
    raise HTTPException(504, "Zaman aşımı")
