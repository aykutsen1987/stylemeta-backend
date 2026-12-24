"""StyleMeta backend: uygulama -> bu sunucu -> FASHN API (ücretli)."""
import base64, os, secrets, time
import requests
from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile

API = "https://api.fashn.ai/v1"
KEY = os.environ["FASHN_API_KEY"]
APP_KEY = os.environ["APP_KEY"]
CATEGORY = {"upper": "tops", "lower": "bottoms", "dress": "one-pieces"}
MAX_BYTES = 8 * 1024 * 1024
app = FastAPI()

@app.get("/")
def root():
    return {"status": "ok"}

def data_uri(upload: UploadFile) -> str:
    raw = upload.file.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise HTTPException(413, "Görsel çok büyük")
    return "data:image/jpeg;base64," + base64.b64encode(raw).decode()

@app.post("/tryon/base64")
def tryon(person: UploadFile = File(...), garment: UploadFile = File(...),
          garment_type: str = Form("upper"), seed: int = Form(42),
          x_app_key: str = Header("")):
    if not secrets.compare_digest(x_app_key.encode(), APP_KEY.encode()):
        raise HTTPException(401, "Yetkisiz istek")
    if garment_type not in CATEGORY:
        raise HTTPException(400, "garment_type: upper, lower veya dress")
    start = time.time()
    headers = {"Authorization": f"Bearer {KEY}"}
    body = {"model_name": "tryon-v1.6", "inputs": {
        "model_image": data_uri(person), "garment_image": data_uri(garment),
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
                return {"image_base64": d["output"][0].split(",", 1)[-1], "format": "jpeg",
                        "inference_time": f"{time.time() - start:.1f}s", "pipeline": "FASHN-API"}
            if d["status"] == "failed":
                raise HTTPException(502, f"Giydirme başarısız: {d.get('error')}")
            time.sleep(2)
    except requests.RequestException as e:
        raise HTTPException(502, f"FASHN API hatası: {e}")
    raise HTTPException(504, "Zaman aşımı")
