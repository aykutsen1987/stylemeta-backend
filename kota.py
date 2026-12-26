"""Günlük hak (rate limit). Kaggle ve Modal aynı kodu kullanır.
Depo: varsayılan bir sözlük (Kaggle: bellek, Modal: modal.Dict) veya SUPABASE_URL + SUPABASE_SERVICE_KEY varsa Supabase.
Modal'da web katmanı TEK konteyner çalışır; bu yüzden kilit, sayaçları tutarlı tutar."""
import hmac, json, os, re, threading, urllib.request
from datetime import datetime, timedelta, timezone

TR = timezone(timedelta(hours=3))
CIHAZ_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


class HakBitti(Exception):
    def __init__(self, mesaj, kota):
        super().__init__(mesaj)
        self.mesaj, self.kota = mesaj, kota


class Kota:
    def __init__(self, uygulama, depo=None):
        self.app = uygulama
        self.depo = {} if depo is None else depo
        self.limit = int(os.environ.get("DAILY_LIMIT", "3"))
        # Cihaz kimliği istemciden gelir, değiştirilebilir. Bu iki sınır bütçeyi korur.
        self.ip_limit = int(os.environ.get("IP_DAILY_LIMIT", "10"))
        self.genel_limit = int(os.environ.get("GLOBAL_DAILY_LIMIT", "100"))
        self.admin_key = os.environ.get("ADMIN_KEY", "")
        self.sb_url = os.environ.get("SUPABASE_URL", "").rstrip("/")
        self.sb_key = os.environ.get("SUPABASE_SERVICE_KEY", "")
        self.kilit = threading.Lock()

    def admin_mi(self, anahtar):
        return len(self.admin_key) >= 16 and hmac.compare_digest((anahtar or "").encode(), self.admin_key.encode())

    def _a(self, tur, kim):
        return f"{datetime.now(TR):%Y-%m-%d}|{self.app}|{tur}|{kim}"

    def _say(self, a):
        return self.depo.get(a, 0)

    def _rpc(self, ad, **veri):
        r = urllib.request.Request(f"{self.sb_url}/rest/v1/rpc/{ad}", data=json.dumps(veri).encode(),
                                   headers={"apikey": self.sb_key, "Authorization": f"Bearer {self.sb_key}",
                                            "Content-Type": "application/json"})
        with urllib.request.urlopen(r, timeout=15) as c:
            return json.load(c)

    def _ozet(self, kullanilan, admin=False):
        if admin:
            return {"limit": 999999, "kullanilan": 0, "kalan": 999999}
        return {"limit": self.limit, "kullanilan": kullanilan, "kalan": max(0, self.limit - kullanilan)}

    def _stat(self, olay):          # kilit altında çağrılır
        a = self._a("stat", olay)
        self.depo[a] = self._say(a) + 1

    def durum(self, cihaz, admin=False):
        if admin:
            return self._ozet(0, True)
        if self.sb_url:
            return self._ozet(self._rpc("get_quota", p_device=cihaz, p_app=self.app))
        return self._ozet(self._say(self._a("c", cihaz)))

    def al(self, cihaz, ip, admin=False):
        if admin:
            return self._ozet(0, True)
        with self.kilit:
            ia, ga = self._a("ip", ip), self._a("genel", "*")
            if self._say(ga) >= self.genel_limit:
                self._stat("red")
                raise HakBitti("Bugünkü toplam kapasite doldu, yarın tekrar dene.", self.durum(cihaz))
            if self._say(ia) >= self.ip_limit:
                raise HakBitti("Bu ağdan bugün çok fazla istek geldi, yarın tekrar dene.", self.durum(cihaz))
            dolu = f"Günlük {self.limit} ücretsiz hakkın doldu. Haklar 00:00'da (Türkiye saati) yenilenir."
            if self.sb_url:
                n = self._rpc("use_quota", p_device=cihaz, p_app=self.app, p_limit=self.limit)
                if n < 0:
                    raise HakBitti(dolu, self._ozet(self.limit))
            else:
                ca = self._a("c", cihaz)
                if self._say(ca) >= self.limit:
                    self._stat("red")
                    raise HakBitti(dolu, self._ozet(self.limit))
                n = self._say(ca) + 1
                self.depo[ca] = n
            self.depo[ia] = self._say(ia) + 1
            self.depo[ga] = self._say(ga) + 1
            self._stat("android" if cihaz.startswith("and-") else "pc")
            if n == 1:
                self._stat("cihaz")
            return self._ozet(n)

    def say(self, olay, gun=None):
        with self.kilit:
            a = self._a("stat", olay)
            self.depo[a] = self._say(a) + 1

    def ozet(self):
        """Yönetim sayfası için: son 7 günün sayaçları (cihaz kimliği içermez)."""
        gunler = []
        for i in range(7):
            g = f"{datetime.now(TR) - timedelta(days=i):%Y-%m-%d}"
            o = lambda tur, kim, g=g: self.depo.get(f"{g}|{self.app}|{tur}|{kim}", 0)
            gunler.append({"gun": g, "hak": o("genel", "*"), "pc": o("stat", "pc"), "android": o("stat", "android"),
                           "cihaz": o("stat", "cihaz"), "red": o("stat", "red"), "hata": o("stat", "hata")})
        return {"app": self.app, "gunler": gunler, "limit": self.limit, "genel_limit": self.genel_limit}

    def iade(self, cihaz, ip):
        """Yalnızca sunucu hatasında çağrılır (içerik reddinde hak geri verilmez)."""
        with self.kilit:
            if self.sb_url:
                self._rpc("refund_quota", p_device=cihaz, p_app=self.app)
                anahtarlar = [self._a("ip", ip), self._a("genel", "*")]
            else:
                anahtarlar = [self._a("c", cihaz), self._a("ip", ip), self._a("genel", "*")]
            for a in anahtarlar:
                if self._say(a) > 0:
                    self.depo[a] = self._say(a) - 1
