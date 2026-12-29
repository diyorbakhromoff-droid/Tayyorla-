from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


# admin paneldan o'zgaradigan, ishga tushganda bazadan yuklanadigan qiymatlar (masalan, Lyria kaliti)
RUNTIME: dict = {}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    bot_token: str = ""
    anthropic_api_key: str = ""
    base_url: str = "http://localhost:8000"
    admin_ids: str = ""
    rahmat_url: str = ""
    # Qo'shiq (ElevenLabs Music): kalit faqat serverdagi .env da
    elevenlabs_api_key: str = ""
    gemini_api_key: str = ""         # Google Lyria (admin paneldan ham kiritiladi)
    song_provider: str = "elevenlabs"  # elevenlabs | lyria (admin paneldan almashtiriladi)
    lyria_model: str = "lyria-3.5"
    lyria_clip_model: str = "lyria-3-clip-preview"  # namuna uchun: 30 soniya, tez va arzon ($0.04)
    song_model: str = "music_v2_5"
    song_price: int = 69000          # to'liq qo'shiq (namunadagi qo'shiqning o'zi)
    song_site_price: int = 0         # sayt egasi uchun qo'shiq narxi (0 — song_price bilan bir xil)
    song_free_previews: int = 2      # har foydalanuvchiga KUNIGA bepul 20 soniyalik namuna (admin panelda o'zgaradi)
    song_preview_seconds: int = 20
    # namuna: «chorus» — faqat naqorat tayyorlanadi, to'lovdan keyin to'liq qo'shiq o'sha naqoratdan yasaladi (arzon);
    # «full» — namuna uchun ham to'liq qo'shiq tayyorlanadi (eski usul)
    song_preview_mode: str = "chorus"
    song_workers: int = 5            # bir vaqtda nechta qo'shiq yaratiladi (Lyria/ElevenLabs — tashqi xizmat, server yuklanmaydi)
    song_daily_previews: int = 30    # kuniga hamma uchun jami bepul namunalar — xarajat chegarasi (0 — cheklovsiz; admin panelda o'zgaradi)
    song_lyrics_per_day: int = 1     # bitta foydalanuvchi kuniga necha marta she'r yozdira oladi (yangi + AI bilan qayta yozish)
    song_lyrics_total: int = 5       # bir kishiga jami (balansida qo'shiq puli bo'lsa — cheklanmaydi)
    song_previews_total: int = 5     # bir kishiga jami bepul namuna (kunlik chegara alohida)
    song_preview_sub: bool = True    # bepul namuna uchun kanalga obuna sharti (kanal sozlangan bo'lsa)
    song_credit_alert: int = 15000   # ElevenLabs krediti shundan kam qolsa adminlarga ogohlantirish (~10 qo'shiq)
    # Click (SHOP API): kalitlar faqat serverdagi .env da turadi
    click_service_id: str = ""
    click_merchant_id: str = ""
    click_merchant_user_id: str = ""
    click_secret_key: str = ""
    price: int = 25000  # eski (oddiy) shablonlar uchun
    price_standart: int = 39000
    price_premium: int = 59000
    price_vip: int = 99000
    max_edits: int = 10
    database_url: str = "sqlite+aiosqlite:///tayyorla.db"
    host: str = "0.0.0.0"
    port: int = 8000
    bot_username: str = "tayyorla_aibot"

    # Premium sifat uchun eng kuchli Opus modeli
    ai_model: str = "claude-opus-5-5"

    # ---- video taklifnoma
    # Bepul videoni olish uchun obuna bo'linadigan kanal (@username). Bo'sh bo'lsa obuna so'ralmaydi.
    channel_id: str = "@tayyorlaai"  # bepul videolar uchun obuna kanali (bot unda admin bo'lishi kerak)
    free_videos_per_day: int = 2
    # Bepul rejim (narxi 0 qilingan sayt tariflari): kuniga nechta bepul sayt va nechta do'st taklif qilish shart (0 — shart emas).
    # Kanal, bu ikkisi va free_videos_per_day admin paneldagi «Narxlar» → «Bepul rejim» dan o'zgaradi (app/pricing.py)
    free_sites_per_day: int = 2
    free_refs: int = 0
    start_album: bool = True  # /start da «Tayyorla nima qila oladi» karuseli (static/promo/start-*.jpg)
    video_price: int = 9900
    # Balansni to'ldirish summalari (so'm)
    topup_amounts: str = "9900,29700,49500,99000"
    topup_min: int = 1000  # foydalanuvchi o'zi kiritadigan eng kichik summa (so'm)
    # Har bir mehmonga shaxsiy video paketlari: «mehmonlar soni:narx»
    guest_packages: str = "15:39000,40:69000,100:119000,300:199000"
    video_fps: int = 30
    video_scale: int = 2  # 2 => 720x1280 (~40 s), 3 => 1080x1920 (~1 daqiqa, kuchliroq server kerak)
    video_seconds: int = 20
    video_max_per_hour: int = 10
    video_keep_days: int = 7

    @property
    def gemini_key(self) -> str:
        return RUNTIME.get("gemini_key") or self.gemini_api_key

    @property
    def anthropic_key(self) -> str:
        """Claude kaliti: admin paneldan kiritilgani (AI xizmati) yoki .env dagi ANTHROPIC_API_KEY."""
        return RUNTIME.get("anthropic_key") or self.anthropic_api_key

    @property
    def songs_on(self) -> bool:
        return bool(self.elevenlabs_api_key or self.gemini_key)

    @property
    def click_on(self) -> bool:
        return bool(self.click_service_id and self.click_merchant_id and self.click_secret_key)

    @property
    def admins(self) -> set[int]:
        return {int(x) for x in self.admin_ids.replace(" ", "").split(",") if x}

    @property
    def channels(self) -> list[str]:
        """Obuna kanallari tartib bilan: channel_id da vergul bilan bir nechta bo'lishi mumkin («@a,@b»).
        Bepul olish uchun hammasiga obuna shart; tugmalar shu tartibda chiqadi."""
        out: list[str] = []
        for c in self.channel_id.replace(" ", ",").split(","):
            c = c.strip()
            for prefix in ("https://t.me/", "http://t.me/", "t.me/"):
                if c.startswith(prefix):
                    c = "@" + c[len(prefix):].strip("/")
            if c and c not in out:
                out.append(c)
        return out

    @property
    def channel_username(self) -> str:
        """Birinchi kanal (bitta kanal kerak bo'lgan joylar: obunachilar soni, matnlar)."""
        ch = self.channels
        return ch[0] if ch else ""

    @property
    def channel_link(self) -> str:
        c = self.channel_username
        return f"https://t.me/{c.lstrip('@')}" if c.startswith("@") else ""

    @property
    def channel_links(self) -> list[dict]:
        """Ilova va bot tugmalari uchun: [{"name": "@a", "url": "https://t.me/a"}, ...] — tartib bilan."""
        return [{"name": c, "url": f"https://t.me/{c.lstrip('@')}"} for c in self.channels if c.startswith("@")]

    @property
    def channel_names(self) -> str:
        return ", ".join(self.channels)

    @property
    def topups(self) -> list[int]:
        return [int(x) for x in self.topup_amounts.replace(" ", "").split(",") if x.isdigit()]

    @property
    def packages(self) -> list[tuple[int, int]]:
        out = []
        for part in self.guest_packages.replace(" ", "").split(","):
            if ":" in part:
                n, p = part.split(":", 1)
                if n.isdigit() and p.isdigit():
                    out.append((int(n), int(p)))
        return sorted(out)


settings = Settings()
MEDIA_DIR = ROOT / "media"
MEDIA_DIR.mkdir(exist_ok=True)
VIDEO_DIR = MEDIA_DIR / "video"
VIDEO_DIR.mkdir(exist_ok=True)
MUSIC_DIR = MEDIA_DIR / "music"
MUSIC_DIR.mkdir(exist_ok=True)
