"""Bepul rejim: narxi 0 qilingan sayt tariflari va video — do'st taklifi, kanal obunasi, kunlik limit; admin panel
(«Narxlar» → «Bepul rejim»), bot va oferta: python -m tests.test_free"""

import asyncio
import hashlib
import hmac
import json
import os
import tempfile
import time
from datetime import datetime
from urllib.parse import urlencode

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{tempfile.mkdtemp()}/free.db"
os.environ["BOT_TOKEN"] = "123456:TEST"
os.environ["ADMIN_IDS"] = "999"
os.environ["CHANNEL_ID"] = "@tayyorlaai"
os.environ["BASE_URL"] = "https://tayyorla.test"
os.environ["BOT_USERNAME"] = "tayyorla_bot"

from aiogram import Bot, Dispatcher  # noqa: E402
from aiogram.client.default import DefaultBotProperties  # noqa: E402
from aiogram.client.session.base import BaseSession  # noqa: E402
from aiogram.types import (CallbackQuery, Chat, ChatMemberAdministrator, ChatMemberLeft, ChatMemberMember,  # noqa: E402
                           Message, Update, User)
from fastapi import HTTPException  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app import admin, billing, freeplan, legal, pricing, videoapi, videobot  # noqa: E402
from app.bot import handlers, keyboards  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import Event, Session, Site, User as DbUser, init_db, new_slug  # noqa: E402

TOY = {"marosim": "nikoh", "kuyov": "Jasur", "kelin": "Malika", "sana": "2026-11-21", "ikki_kunlik": True, "sana2": "2026-11-22",
       "vaqt": "18:00", "joy": "«Navro‘z» to‘yxonasi", "manzil": "Toshkent", "xarita": "41.2856, 69.2034",
       "matn": "Sizni kutamiz", "imzo": "Karimovlar oilasi", "toyona": True, "karta": "8600 1234 5678 9012", "karta_egasi": "Malika"}


def sign(user: dict, token="123456:TEST") -> str:
    """Mini App initData imzosi (tests/test_webapp.py dagidek; u faylni import qilsak uning tekshiruvlari ishga tushadi)."""
    pairs = {"auth_date": str(int(time.time())), "user": json.dumps(user)}
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    pairs["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(pairs)

SUBSCRIBED: set[int] = set()
NOT_IN: set[tuple[str, int]] = set()  # (kanal, foydalanuvchi): shu kanalga obuna emas
BOT_ADMIN_IN: set[str] = set()  # kanallar: bot shu yerda admin


class FakeSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.calls: list[tuple[str, object]] = []

    async def make_request(self, bot, method, timeout=None):
        name = type(method).__name__
        self.calls.append((name, method))
        chat = getattr(method, "chat_id", None) or 1
        if name in ("SendMessage", "EditMessageText"):
            return Message(message_id=len(self.calls), date=datetime.now(), chat=Chat(id=chat, type="private"), text=method.text).as_(bot)
        if name == "GetChatMember":
            u = User(id=method.user_id, is_bot=method.user_id == 123456, first_name="x")
            if method.user_id == 123456:
                if method.chat_id not in BOT_ADMIN_IN:
                    raise RuntimeError("chat not found")
                return ChatMemberAdministrator.model_construct(user=u, status="administrator")
            ok = method.user_id in SUBSCRIBED and (method.chat_id, method.user_id) not in NOT_IN
            return ChatMemberMember(user=u) if ok else ChatMemberLeft(user=u)
        return True

    async def stream_content(self, *a, **k):
        yield b""

    async def close(self):
        pass

    def texts(self) -> list[str]:
        return [t for t in (getattr(m, "text", None) for _, m in self.calls) if t]

    def last(self, name: str):
        return next(m for n, m in reversed(self.calls) if n == name)


session = FakeSession()
bot = Bot("123456:TEST", session=session, default=DefaultBotProperties(parse_mode="HTML"))
videobot.BOT = bot
dp = Dispatcher()
dp.include_router(handlers.router)
upd = 0


async def click(data: str, uid: int):
    global upd
    upd += 1
    user = User(id=uid, is_bot=False, first_name="Ali")
    m = Message(message_id=1, date=datetime.now(), chat=Chat(id=uid, type="private"), from_user=user, text="...")
    await dp.feed_update(bot, Update(update_id=upd, callback_query=CallbackQuery(id=str(upd), from_user=user, chat_instance="x", data=data, message=m)))


async def code(coro):
    try:
        return 200, await coro
    except HTTPException as e:
        return e.status_code, e.detail


async def mk_user(uid: int, ref: str = "", balance: int = 0):
    async with Session() as s:
        s.add(DbUser(tg_id=uid, first_name="U", ref=ref, balance=balance))
        await s.commit()


async def mk_site(uid: int, tarif: str = "standart") -> Site:
    async with Session() as s:
        site = Site(slug=new_slug(), owner_id=uid, category="tugilgan-kun", kind="site", status="draft",
                    config={"engine": "catalog", "template": "tk-oltin", "tarif": tarif})
        s.add(site)
        await s.commit()
        return site


async def status_of(site_id: int) -> tuple[str, dict]:
    async with Session() as s:
        x = await s.get(Site, site_id)
        return x.status, x.config


async def main():
    await init_db()

    # --- narxlar: sayt tariflari va videoni 0 (bepul) qilsa bo'ladi, qo'shiqni emas; 1–999 so'm — xato
    base = pricing.clean({})
    assert base["free"] == {"channel": "@tayyorlaai", "sites_per_day": 2, "videos_per_day": 2, "refs": 0}, "boshlanishi .env dagidek"
    cfg = pricing.clean({"prices": {"standart": 0, "premium": 0, "vip": 19000, "video": 0}})
    assert cfg["prices"]["standart"] == 0 and cfg["prices"]["video"] == 0 and cfg["prices"]["vip"] == 19000
    for bad, why in (({"prices": {"song": 0}}, "qo'shiq doim pullik"), ({"prices": {"standart": 500}}, "500 so'm — xato"),
                     ({"free": {"channel": "kanal nomi!"}}, "noto'g'ri kanal"), ({"free": {"refs": 11}}, "do'stlar 0–10")):
        try:
            pricing.clean(bad)
            raise AssertionError(why)
        except pricing.PriceError:
            pass
    assert pricing.channel_of("https://t.me/Diyor_Kanal/") == "@Diyor_Kanal" and pricing.channel_of("diyor_kanal") == "@diyor_kanal"
    assert pricing.channel_of(" ") == ""

    # --- admin: yangi kanalda bot admin bo'lmasa saqlanmaydi (aks holda obuna tekshiruvi jimgina o'chib qolardi)
    full = {"prices": {"standart": 0, "premium": 0, "vip": 19000, "video": 0}, "packs": base["packs"], "promo": base["promo"],
            "ab": base["ab"], "sale": base["sale"], "free": {"channel": "t.me/diyor_kanal", "sites_per_day": 2, "videos_per_day": 2, "refs": 1}}
    st, detail = await code(admin.pricing_save(full, uid=999))
    assert st == 400 and "admin" in detail, detail
    assert settings.channel_id == "@tayyorlaai", "saqlanmadi"
    BOT_ADMIN_IN.add("@diyor_kanal")
    videobot._SUBSCRIBED[777] = 1e12  # eski kanal bo'yicha natija — yangi kanalga o'tganda o'chadi
    st, out = await code(admin.pricing_save(full, uid=999))
    assert st == 200 and out["free"]["channel"] == "@diyor_kanal", out
    assert settings.channel_id == "@diyor_kanal" and settings.free_refs == 1 and settings.video_price == 0 and settings.price_standart == 0
    assert settings.channel_link == "https://t.me/diyor_kanal" and 777 not in videobot._SUBSCRIBED
    st, out = await code(admin.pricing_save({k: v for k, v in full.items() if k != "free"}, uid=999))
    assert st == 200 and out["free"]["refs"] == 1, "«free» yuborilmasa avvalgisi qoladi"

    # --- Mini App: bepul sayt — avval do'st, keyin kanal, keyin kuniga 2 ta
    U = sign({"id": 501, "first_name": "Diyor", "language_code": "uz"})
    await mk_user(501)
    s1 = await mk_site(501)
    st, d = await code(videoapi.pay_site_from_balance(s1.slug, U))
    assert st == 403 and d["code"] == "need_ref" and d["have"] == 0 and d["need"] == 1 and d["link"].endswith("start=ref_501"), d
    await mk_user(601, ref="ref_501")  # do'st havola orqali botga kirdi
    st, d = await code(videoapi.pay_site_from_balance(s1.slug, U))
    assert st == 403 and d["code"] == "need_sub" and d["channel"] == "https://t.me/diyor_kanal", d
    assert d["channels"] == [{"name": "@diyor_kanal", "url": "https://t.me/diyor_kanal"}], d
    SUBSCRIBED.add(501)
    st, d = await code(videoapi.pay_site_from_balance(s1.slug, U))
    assert st == 200 and d["free"], d
    status, conf = await status_of(s1.id)
    assert status == "paid" and conf["free"] is True and conf["template"] == "tk-oltin"
    assert any("Sayt faollashtirildi" in t for t in session.texts()), "toza havola botga keldi"
    s2, s3 = await mk_site(501), await mk_site(501)
    assert (await code(videoapi.pay_site_from_balance(s2.slug, U)))[0] == 200
    st, d = await code(videoapi.pay_site_from_balance(s3.slug, U))
    assert st == 403 and d == {"code": "daily_limit", "what": "sites", "limit": 2}, d
    assert (await status_of(s3.id))[0] == "draft"
    async with Session() as s:
        assert await s.scalar(select(func.count()).select_from(Event).where(Event.kind == freeplan.SITE_EVENT)) == 2
    vip = await mk_site(501, "vip")  # VIP pullik qoldi — odatdagi to'lov
    st, d = await code(videoapi.pay_site_from_balance(vip.slug, U))
    assert st == 402 and d["code"] == "paywall" and d["need"] == 19000, d

    # --- bot: «Linkni bepul olish» → do'st sharti → obuna → faollashadi
    await mk_user(502)
    b1 = await mk_site(502)
    async with Session() as s:
        draft = await s.get(Site, b1.id)
    texts = [b.text for row in keyboards.site_actions(draft).inline_keyboard for b in row]
    assert "🎁 Linkni bepul olish" in texts and not any("so'm" in t for t in texts), texts
    await click(f"buy:{b1.id}", 502)  # eski xabardagi tugma ham bepul yo'lga o'tadi
    m = session.last("SendMessage")
    assert "do‘stingizni taklif qiling" in m.text and "0/1" in m.text, m.text
    urls = [b.url for row in m.reply_markup.inline_keyboard for b in row if b.url]
    assert urls and urls[0].startswith("https://t.me/share/url?url=") and "ref_502" in urls[0], urls
    await mk_user(602, ref="ref_502")
    await click(f"sfree:{b1.id}", 502)
    m = session.last("SendMessage")
    assert "obuna bo‘ling:</b> @diyor_kanal" in m.text and any(b.url == "https://t.me/diyor_kanal" for row in m.reply_markup.inline_keyboard for b in row)
    SUBSCRIBED.add(502)
    await click(f"sfree:{b1.id}", 502)
    assert "Sayt faollashtirildi" in session.last("SendMessage").text and (await status_of(b1.id))[0] == "paid"

    # --- video: do'st sharti bajarilmaguncha kunlik bepul yopiq; narx 0 bo'lsa balansdan yechilmaydi
    await mk_user(503, balance=50000)
    async with Session() as s:
        u = await s.get(DbUser, 503)
        q = await billing.quota(s, u)
        assert q["locked"] and q["free_left"] == 0 and q["refs"] == 0 and q["refs_need"] == 1, q
        assert await billing.take_video_charge(s, u) is None, "video bepul — pul yechilmaydi"
        await s.rollback()
    U3 = sign({"id": 503, "first_name": "Vali", "language_code": "uz"})
    st, d = await code(videoapi.create_video(videoapi.VideoIn(design="v-atlas", data=TOY, lang="uz"), U3))
    assert st == 403 and d["code"] == "need_ref" and d["what"] == "videos" and d["need"] == 1 and "ref_503" in d["link"], d
    await mk_user(603, ref="ref_503")
    st, r = await code(videoapi.create_video(videoapi.VideoIn(design="v-atlas", data=TOY, lang="uz"), U3))
    assert st == 200 and r["charge"] == "free" and r["quota"]["free_left"] == 1 and not r["quota"]["locked"], r
    st, r = await code(videoapi.create_video(videoapi.VideoIn(design="v-atlas", data={**TOY, "kimga": "Nodir"}, lang="uz"), U3))
    assert st == 200 and r["charge"] == "free", r
    st, d = await code(videoapi.create_video(videoapi.VideoIn(design="v-atlas", data={**TOY, "kimga": "Sardor"}, lang="uz"), U3))
    assert st == 403 and d["code"] == "daily_limit" and d["limit"] == 2, d
    async with Session() as s:
        assert (await s.get(DbUser, 503)).balance == 50000, "balansga tegilmadi"
    settings.video_price = 9900  # video pullik bo'lsa — do'st shartisiz ham to'lab olsa bo'ladi
    async with Session() as s:
        u = await s.get(DbUser, 503)
        assert await billing.take_video_charge(s, u) == ("paid", 9900)
        await s.rollback()

    # --- oferta: bepul narxlar va shartlar
    page = await legal.oferta()
    assert "bepul" in page and "Bepul tariflar sharti" in page and "@diyor_kanal" in page and "1 ta do‘stni" in page

    # --- ikki kanal: egasining kanali birinchi, hammasiga obuna shart
    assert pricing.channels_of("@diyor_kanal, t.me/tayyorlaai @diyor_kanal") == "@diyor_kanal,@tayyorlaai"
    two = {**full, "free": {**full["free"], "channel": "@diyor_kanal, @tayyorlaai"}}
    st, d = await code(admin.pricing_save(two, uid=999))
    assert st == 400 and "@tayyorlaai" in d, "yangi kanalda bot admin emas — saqlanmaydi"
    BOT_ADMIN_IN.add("@tayyorlaai")
    st, out = await code(admin.pricing_save(two, uid=999))
    assert st == 200 and out["free"]["channel"] == "@diyor_kanal,@tayyorlaai", out
    assert settings.channels == ["@diyor_kanal", "@tayyorlaai"] and settings.channel_username == "@diyor_kanal"
    assert [x["name"] for x in settings.channel_links] == ["@diyor_kanal", "@tayyorlaai"]
    await mk_user(504)
    await mk_user(604, ref="ref_504")
    SUBSCRIBED.add(504)
    NOT_IN.add(("@tayyorlaai", 504))  # birinchisiga obuna, ikkinchisiga emas
    two_site = await mk_site(504)
    U4 = sign({"id": 504, "first_name": "Sardor", "language_code": "uz"})
    st, d = await code(videoapi.pay_site_from_balance(two_site.slug, U4))
    assert st == 403 and d["code"] == "need_sub" and [x["name"] for x in d["channels"]] == ["@diyor_kanal", "@tayyorlaai"], d
    NOT_IN.discard(("@tayyorlaai", 504))
    assert (await code(videoapi.pay_site_from_balance(two_site.slug, U4)))[0] == 200, "ikkalasiga obuna — ochildi"
    kb = videobot.sub_keyboard(1, "uz")
    assert [b.text for row in kb.inline_keyboard for b in row][:2] == ["📢 @diyor_kanal", "📢 @tayyorlaai"]
    gate = keyboards.free_gate(1, {"code": "need_sub"}, "uz")
    assert [b.url for row in gate.inline_keyboard for b in row][:2] == ["https://t.me/diyor_kanal", "https://t.me/tayyorlaai"]
    assert "@diyor_kanal va @tayyorlaai kanallariga" in await legal.oferta()

    # --- bot kanalda admin bo'lmasa — adminlarga ogohlantirish (aks holda obunasiz ham o'tadi)
    BOT_ADMIN_IN.discard("@tayyorlaai")
    n = len(session.calls)
    assert await videobot.check_channels(bot) and any(getattr(m, "chat_id", None) == 999 and "@tayyorlaai" in m.text
                                                      for _, m in session.calls[n:] if hasattr(m, "text"))

    # --- bir martalik kanal yangilanishi: egasining kanali + Tayyorla, bir marta; keyin admin o'zgartirgani qoladi
    assert await pricing.channel_update()
    assert settings.channels == ["@uchinchishaxs_blog", "@tayyorlaai"] and (await pricing.config())["free"]["refs"] == 1
    assert not await pricing.channel_update()
    await pricing.save({**(await pricing.config()), "free": {**(await pricing.config())["free"], "channel": "@diyor_kanal"}})
    await pricing.apply()
    assert settings.channels == ["@diyor_kanal"], "ikkinchi ishga tushishda qayta qo'llanmaydi"
    print("✅ Bepul rejim tekshiruvi o'tdi")


asyncio.run(main())
