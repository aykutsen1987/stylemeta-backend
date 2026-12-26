"""StyleMeta Render sunucusu: uygulama -> burası (kuyruk) -> Kaggle GPU (ücretsiz).
Kaggle'ı Görsel3D sunucusu uyandırır (VoxeraMeta'daki gibi). Kaggle not defteri işleri buradan çeker.

Render Environment:  APP_KEY, ADMIN_KEY, KAPI_SECRET (Görsel3D'dekiyle AYNI),
                     KAPI_URL (varsayılan https://gorsel3d.onrender.com)
"""
import hashlib, hmac, os, threading, time, uuid
import base64

import requests
from fastapi import FastAPI, File, Form, Header, HTTPException, Request, Response, UploadFile
from fastapi.responses import JSONResponse

from kota import CIHAZ_RE, HakBitti, Kota

APP_KEY = os.environ.get("APP_KEY", "")
KAPI_SECRET = os.environ.get("KAPI_SECRET", "").strip()
KAPI_URL = os.environ.get("KAPI_URL", "https://gorsel3d.onrender.com").strip().rstrip("/")
# Kaggle'ın bu sunucuya giriş anahtarı KAPI_SECRET'tan türetilir: ayrı bir ayar gerekmez
WORKER_TOKEN = hashlib.sha256(("stylemeta-worker|" + KAPI_SECRET).encode()).hexdigest()
KOTA = Kota("stylemeta")

MAX_BYTES = 8 * 1024 * 1024
MAX_KUYRUK = 8                 # ücretsiz Render'da bellek 512 MB
BEKLEME_SN = 14 * 60           # uygulama 15 dk bekliyor
ISLEME_SN = 8 * 60
ISLER, KILIT = {}, threading.Lock()
WORKER = {"son": 0.0, "uyandirma": 0.0}
app = FastAPI()


def esit(a, b):
    return hmac.compare_digest(a.encode(), b.encode())


@app.get("/")
def root():
    eksik = [ad for ad, v in (("APP_KEY", APP_KEY), ("KAPI_SECRET", KAPI_SECRET)) if not v]
    return {"status": "ok" if not eksik else "eksik_ayar", "eksik": eksik,
            "kaggle": "bagli" if time.time() - WORKER["son"] < 60 else "uyuyor",
            "kuyruk": sum(1 for i in ISLER.values() if i["durum"] != "bitti")}


@app.get("/admin/ozet")
def admin_ozet(x_admin_key: str = Header("")):
    if not KOTA.admin_mi(x_admin_key):
        raise HTTPException(401, "Yetkisiz")
    return KOTA.ozet()


def uyandir(cihaz):
    """Kaggle çalışmıyorsa Görsel3D sunucusundan başlatmasını ister."""
    if time.time() - WORKER["son"] < 30:
        return
    try:
        r = requests.post(f"{KAPI_URL}/kapi/stylemeta", json={"istemci": cihaz},
                          headers={"X-Kapi-Secret": KAPI_SECRET}, timeout=90)   # Görsel3D uyuyorsa uyanması sürer
    except requests.RequestException:
        raise HTTPException(503, "Uyandırma sunucusuna ulaşılamadı, biraz sonra tekrar dene")
    if r.status_code == 409:          # GPU başka uygulamada: iş sırada bekler, 30 sn'de bir yeniden denenir
        WORKER["uyandirma"] = time.time() - 150
        return
    if not r.ok:
        try:
            mesaj = r.json()["hata"]
        except Exception:
            mesaj = f"Kaggle uyandırılamadı ({r.status_code})"
        raise HTTPException(403 if r.status_code == 403 else 503, mesaj)
    WORKER["uyandirma"] = time.time()


def bitir(i, sonuc, iade):
    i.update(durum="bitti", sonuc=sonuc, veri=None, t=time.time())
    if iade and not i["admin"]:
        KOTA.iade(i["cihaz"], i["ip"])
        KOTA.say("hata")


def temizle():
    """KILIT altında çağrılır."""
    simdi = time.time()
    for k, i in list(ISLER.items()):
        if i["durum"] == "bekliyor" and simdi - i["t"] > BEKLEME_SN:
            bitir(i, {"detail": "Sunucu zamanında açılamadı, tekrar dene (hakkın iade edildi)"}, True)
        elif i["durum"] == "isleniyor" and simdi - i["t"] > ISLEME_SN:
            bitir(i, {"detail": "İşlem yarıda kaldı, tekrar dene (hakkın iade edildi)"}, True)
        elif i["durum"] == "bitti" and simdi - i["t"] > 1800:
            del ISLER[k]


@app.post("/tryon/base64")
def tryon(request: Request, person: UploadFile = File(...), garment: UploadFile = File(...),
          garment_type: str = Form("upper"), seed: int = Form(42), steps: int = Form(20),
          x_app_key: str = Header(""), x_cihaz: str = Header(""), x_admin_key: str = Header("")):
    if not APP_KEY or not KAPI_SECRET:
        raise HTTPException(503, "Sunucu ayarı eksik: Render > Environment bölümüne APP_KEY ve KAPI_SECRET ekle")
    if not esit(x_app_key, APP_KEY):
        raise HTTPException(401, "Yetkisiz istek")
    if garment_type not in ("upper", "lower", "dress"):
        raise HTTPException(400, "garment_type: upper, lower veya dress")
    if not CIHAZ_RE.match(x_cihaz):
        raise HTTPException(400, "Uygulamayı güncelle (cihaz kimliği yok)")
    admin = KOTA.admin_mi(x_admin_key)
    p, g = person.file.read(MAX_BYTES + 1), garment.file.read(MAX_BYTES + 1)
    if len(p) > MAX_BYTES or len(g) > MAX_BYTES:
        raise HTTPException(413, "Görsel çok büyük")
    with KILIT:
        temizle()
        if sum(1 for i in ISLER.values() if i["durum"] != "bitti") >= MAX_KUYRUK:
            raise HTTPException(429, "Sıra dolu, birkaç dakika sonra tekrar dene")
    if KOTA.durum(x_cihaz, admin)["kalan"] > 0:
        uyandir(x_cihaz)                  # saat dışı / GPU meşgulse hak harcanmadan reddedilir
    ip = request.headers.get("x-forwarded-for", "?").split(",")[0].strip()
    try:
        hak = KOTA.al(x_cihaz, ip, admin)
    except HakBitti as e:
        return JSONResponse({"detail": e.mesaj, "quota": e.kota}, status_code=429)
    is_id = str(uuid.uuid4())
    with KILIT:
        ISLER[is_id] = {"durum": "bekliyor", "t": time.time(), "cihaz": x_cihaz, "ip": ip, "admin": admin,
                        "sonuc": None, "veri": {"person": p, "garment": g, "category": garment_type,
                                                "steps": max(10, min(steps, 20)), "seed": seed}}
    return {"job_id": is_id, "quota": hak}


@app.get("/result/{job}")
def result(job: str):
    with KILIT:
        temizle()
        i = ISLER.get(job)
        if not i:
            return {"detail": "İş bulunamadı (sunucu yeniden başlamış olabilir)"}
        if i["durum"] == "bitti":
            return i["sonuc"]
        cihaz, bekliyor = i["cihaz"], i["durum"] == "bekliyor"
    # Kaggle kapanırken iş gelmiş olabilir: 3 dakikada bir yeniden uyandır
    if bekliyor and time.time() - WORKER["son"] > 60 and time.time() - WORKER["uyandirma"] > 180:
        WORKER["uyandirma"] = time.time()
        try:
            uyandir(cihaz)
        except HTTPException as e:
            print("yeniden uyandırma:", e.detail)
    return {"status": "processing"}


# ───────── Kaggle not defterinin kullandığı uçlar ─────────
def worker_mi(token):
    if not KAPI_SECRET or not esit(token, WORKER_TOKEN):
        raise HTTPException(401, "Yetkisiz")
    WORKER["son"] = time.time()


@app.get("/worker/is")
def worker_is(x_worker_token: str = Header("")):
    worker_mi(x_worker_token)
    with KILIT:
        temizle()
        for is_id, i in sorted(ISLER.items(), key=lambda x: x[1]["t"]):
            if i["durum"] == "bekliyor":
                i.update(durum="isleniyor", t=time.time())
                v = i["veri"]
                return dict(v, id=is_id, person=base64.b64encode(v["person"]).decode(),
                            garment=base64.b64encode(v["garment"]).decode())
    return Response(status_code=204)


@app.post("/worker/sonuc/{job}")
async def worker_sonuc(job: str, request: Request, x_worker_token: str = Header("")):
    worker_mi(x_worker_token)
    s = await request.json()
    with KILIT:
        i = ISLER.get(job)
        if i and i["durum"] == "isleniyor":
            if "hata" in s:
                bitir(i, {"detail": "Giydirme başarısız, tekrar dene (hakkın iade edildi)"}, True)
                print("Kaggle hatası:", s["hata"])
            elif "red" in s:
                bitir(i, {"detail": s["red"]}, False)
            else:
                bitir(i, s, False)
    return {"ok": True}
