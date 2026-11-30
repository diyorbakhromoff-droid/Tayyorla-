"""Aksiya. Bir martalik («Barakali juma»): admin sozlamasi, bir kishiga bitta qo'shiq aksiya narxida, tugagach oddiy narx,
pul kechikib tushganda 2 soatlik imkoniyat, aksiya paytida chegirma xabarlari to'xtashi, ilova uchun meta va e'lon matni.
1+1 («Super chegirma»): har bir pullik qo'shiq aksiya narxida va +1 bepul qo'shiq (bot xabari bir marta), bepul qo'shiq
bilan olingan qo'shiqqa bonus yo'q, keyingi pullik qo'shiqqa yana bonus, bir qo'shiqni ikki marta to'lash, chek/Click orqali
to'lov, 2 soatlik imkoniyat, «Super chegirma (3 kun)» qiymatlari, e'lon matni va hisob.

Ishga tushirish: python -m tests.test_sale
"""
import asyncio
import hashlib
import hmac
import json
import os
import tempfile
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{tempfile.mkdtemp()}/sale.db"
os.environ["BOT_TOKEN"] = "123456:TEST"
os.environ["ADMIN_IDS"] = "999"
os.environ["BASE_URL"] = "https://tayyorla.test"

from fastapi import HTTPException  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import admin, msgstats, pricing, songapi, songflow, songs, store, videobot  # noqa: E402
from app.billing import credit  # noqa: E402
from app.db import BalanceTx, Event, Payment, Session, Song, User, init_db, utcnow  # noqa: E402

LYR = "[Naqorat]\nOnajonim, nurim\nSen borsan dunyom\nOnajonim, quyoshim\nSen borsan bahorim"
TZ = timezone(timedelta(hours=5))


def sign(uid: int) -> str:
    pairs = {"auth_date": str(int(time.time())), "user": json.dumps({"id": uid, "first_name": "Ali"})}
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", b"123456:TEST", hashlib.sha256).digest()
    pairs["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(pairs)


def local(d: datetime) -> str:
    """Admin paneli yuboradigan ko'rinish: Toshkent vaqti, «+05:00» bilan."""
    return d.replace(tzinfo=timezone.utc).astimezone(TZ).isoformat(timespec="minutes")


class Bot:
    def __init__(self):
        self.msgs = []

    async def send_message(self, chat, text, **kw):
        self.msgs.append((chat, text, kw.get("reply_markup")))


async def mk_song(uid, sid, preview_at=None, balance=0, credits=0):
    async with Session() as s:
        if not await s.get(User, uid):
            s.add(User(tg_id=uid, first_name="Ali", song_credits=credits))
            await s.flush()
            if balance:
                await credit(s, uid, balance, "topup", f"t{uid}")
        s.add(Song(id=sid, owner_id=uid, title="Onajonim", recipient="Onam", status="preview_ready", lyrics=LYR,
                   preview_at=preview_at or utcnow() - timedelta(hours=3)))
        await s.commit()


async def pay(uid, sid) -> int | None:
    """Qo'shiqni balansdan to'laydi; yechilgan narx (yetmasa None)."""
    async with Session() as s:
        song = await s.get(Song, sid)
        ok = await songs.pay(s, song, uid)
        await s.commit()
        return song.price if ok else None


async def price(uid, sid=None) -> int:
    async with Session() as s:
        return await songs.price_for(s, uid, await s.get(Song, sid) if sid else None)


async def sale_events(uid=None):
    async with Session() as s:
        q = select(Event).where(Event.kind == pricing.EV_SALE)
        return (await s.execute(q.where(Event.user_id == uid) if uid else q)).scalars().all()


async def put_sale(**kw):
    """Aksiyani to'g'ridan-to'g'ri bazaga yozadi (vaqtni qo'lda boshqarish uchun)."""
    cfg = await pricing.config()
    cfg["sale"] = {**cfg["sale"], **{k: pricing._iso(v) if isinstance(v, datetime) else v for k, v in kw.items()}}
    await store.put(pricing.KEY, cfg)


ZERO = {"buyers": 0, "songs": 0, "revenue": 0, "bonus_given": 0, "bonus_used": 0}


async def main():
    await init_db()
    cfg = await pricing.config()
    assert cfg["sale"] == {"on": False, "id": "", "name": "Barakali juma", "price": 19000, "until": None, "since": None,
                           "mode": "once", "bonus": 1}
    # avval saqlangan («Barakali juma» davridagi, turi yozilmagan) aksiya — bir martalik bo'lib o'qiladi
    old = {"on": True, "id": "fri0", "name": "Barakali juma", "price": 19000, "until": "2026-11-27T18:59:00", "since": "2026-11-27T05:00:00"}
    await store.put(pricing.KEY, {**cfg, "sale": old})
    assert (await pricing.config())["sale"] == {**old, "mode": "once", "bonus": 1}
    await store.put(pricing.KEY, cfg)
    assert pricing.default_until(datetime(2026, 11, 27, 6, 0)) == datetime(2026, 11, 27, 18, 59), "bugun 23:59 Toshkent"

    # --- aksiya yoqilmaguncha hech narsa o'zgarmaydi
    await mk_song(1, 10, balance=150000)
    await mk_song(1, 11)
    assert await price(1) == 69000 and await price(1, 10) == 69000
    meta = await songapi.songs_meta(x_init_data=sign(1))
    assert meta["price"] == 69000 and meta["sale"] is None

    # --- tekshiruv: narx oddiy narxdan kichik, tugash vaqti kelajakda
    soon = utcnow() + timedelta(hours=3)
    for bad in ({"price": 69000, "until": local(soon)}, {"price": 500, "until": local(soon)}, {"until": local(utcnow() - timedelta(minutes=5))},
                {"until": "ertaga"}):
        try:
            await admin.pricing_save({"sale": {"on": True, "name": "Barakali juma", "price": 19000, **bad}}, uid=999)
            raise AssertionError(f"qabul qilinmasligi kerak edi: {bad}")
        except HTTPException as e:
            assert e.status_code == 400, bad
    assert not (await pricing.config())["sale"]["on"]

    # --- yoqish: yangi id, Toshkent vaqti UTC ga o'giriladi; qayta saqlansa id o'zgarmaydi
    out = await admin.pricing_save({"sale": {"on": True, "name": "  Barakali   juma ", "price": 19000, "until": local(soon), "id": "hack"}}, uid=999)
    sale = out["sale"]
    sid1 = sale["id"]
    assert sale["on"] and sid1 and sid1 != "hack" and sale["name"] == "Barakali juma" and sale["price"] == 19000
    assert sale["until"] == soon.replace(second=0, microsecond=0).isoformat(timespec="seconds") and sale["since"]
    assert out["sale_active"] and out["sale_stats"] == ZERO and sale["mode"] == "once"
    out = await admin.pricing_save({"prices": {"song": 69000}, "sale": {**sale, "price": 19000}}, uid=999)
    assert out["sale"]["id"] == sid1, "faol aksiyani tahrirlash — o'sha aksiya"
    out = await admin.pricing_save({"prices": {"song": 69000}}, uid=999)
    assert out["sale"]["id"] == sid1 and out["sale"]["on"], "aksiya yuborilmasa — o'zgarmaydi"
    try:
        await admin.pricing_save({"prices": {"song": 15000}, "promo": {"on": False, "price": 9000}}, uid=999)
        raise AssertionError("oddiy narx aksiya narxidan past bo'lib qolmasin")
    except HTTPException as e:
        assert e.status_code == 400

    # --- meta: aksiya narxi, nomi, oddiy narx va tugash vaqti
    meta = await songapi.songs_meta(x_init_data=sign(1))
    assert meta["price"] == 19000 and meta["sale"]["name"] == "Barakali juma" and meta["sale"]["price"] == 19000
    assert meta["sale"]["mode"] == "once" and meta["gift"] is False
    assert meta["sale"]["regular"] == 69000 and meta["sale"]["until"].startswith(sale["until"]) and meta["sale"]["until"].endswith("+00:00")

    # --- bir kishiga bitta: birinchi qo'shiq 19 000, ikkinchisi oddiy narxda
    assert await price(1, 10) == 19000
    assert await pay(1, 10) == 19000
    ev = await sale_events(1)
    assert len(ev) == 1 and ev[0].ref == f"sale:{sid1}" and ev[0].num == 19000 and ev[0].meta == {"song": 10}
    assert await price(1) == 69000 and await price(1, 11) == 69000
    assert await pay(1, 11) == 69000 and len(await sale_events(1)) == 1
    async with Session() as s:
        assert (await s.get(User, 1)).balance == 150000 - 19000 - 69000
    meta = await songapi.songs_meta(x_init_data=sign(1))
    assert meta["price"] == 69000 and meta["sale"] is None, "aksiyada olgan odamga banner ko'rsatilmaydi"

    # --- paket krediti avvalgidek ishlaydi (aksiya hodisasi yozilmaydi, aksiya keyingi qo'shiqqa qoladi)
    await mk_song(2, 20, balance=50000, credits=1)
    assert await pay(2, 20) == 0 and not await sale_events(2)
    assert await price(2) == 19000

    # --- qo'shiq chegirmasi aksiyadan arzon bo'lsa — chegirma, aksiya ishlatilmaydi
    await mk_song(3, 30, balance=50000)
    async with Session() as s:
        s3 = await s.get(Song, 30)
        s3.promo_until, s3.promo_price = utcnow() + timedelta(hours=2), 15000
        await s.commit()
    assert await price(3, 30) == 15000 and await pay(3, 30) == 15000
    assert not await sale_events(3) and await price(3) == 19000

    # --- balans yetmasa: 402 dagi summa aksiya narxi (ilova shu summaga to'ldirishni taklif qiladi)
    await mk_song(5, 50)
    try:
        await songapi.song_pay(50, x_init_data=sign(5))
        raise AssertionError
    except HTTPException as e:
        assert e.status_code == 402 and e.detail["need"] == 19000

    # --- ilova hodisasi: «Sotib olish» aksiya narxi ko'rsatilganda sale: true
    assert await songflow.client_event(5, "buy_click", "song:50", 19000, {"kind": "single", "disc": False, "sale": True, "at": "sample"})
    async with Session() as s:
        bc = (await s.execute(select(Event).where(Event.kind == "buy_click", Event.user_id == 5))).scalar_one()
    assert bc.meta == {"kind": "single", "disc": False, "sale": True, "at": "sample"}

    st = await pricing.sale_stats((await pricing.config())["sale"])
    assert st == {**ZERO, "buyers": 1, "songs": 1, "revenue": 19000}
    async with Session() as s:  # bir martalikda bonus yo'q
        assert not (await s.execute(select(Event).where(Event.kind == pricing.EV_BONUS))).scalars().all()

    # --- e'lon: faqat faol aksiya uchun; matn, tugma va segment tayyor
    ann = await admin.sale_announce(uid=999)
    assert ann["button"] == "song" and ann["button_text"] == "🎵 Qo‘shiq tayyorlash" and ann["segment"] == "all"
    assert "Barakali juma chegirmasi" in ann["text"] and "69 000 so‘m emas — atigi 19 000 so‘m" in ann["text"]
    fixed = {**await pricing.config(), "sale": {**sale, "until": "2026-11-27T18:59:00"}}
    text = pricing.sale_announcement(fixed, datetime(2026, 11, 27, 9, 0))
    print(text)
    assert "Faqat bugun 23:59 gacha" in text and text.startswith("🎉 Barakali juma chegirmasi!")
    assert all(sum(ch in "🎉⏳👇" for ch in line) <= 1 for line in text.splitlines()), "har qatorda ko'pi bilan bitta emoji"
    assert "30-noyabr 23:59" in pricing.sale_announcement({**fixed, "sale": {**sale, "until": "2026-11-30T18:59:00"}}, datetime(2026, 11, 27, 9, 0))

    # --- aksiya paytida avtomatik chegirma xabarlari to'xtaydi, tugagach davom etadi (12:00 va 14:00 Toshkent)
    during, after = datetime(2026, 11, 17, 7, 0), datetime(2026, 11, 17, 9, 0)
    await put_sale(on=True, id="fri1", until=datetime(2026, 11, 17, 8, 0), since=datetime(2026, 11, 17, 3, 0))
    await mk_song(6, 60, preview_at=datetime(2026, 11, 17, 6, 0))                     # yangi namuna — taklif vaqti keladi
    await mk_song(7, 70, preview_at=datetime(2026, 11, 16, 6, 0))                     # chegirmasi bor — eslatma
    await mk_song(8, 80, preview_at=datetime(2026, 11, 10, 6, 0))                     # eski namuna — tarqatma
    async with Session() as s:
        s7 = await s.get(Song, 70)
        s7.promo_until, s7.promo_price = after + timedelta(minutes=20), 39000
        await s.commit()
    await pricing.backfill_set(True, 50)
    bot = Bot()
    assert await pricing.offer_due(bot, during) == 0 and await pricing.remind_due(bot, during) == 0
    assert await pricing.backfill_due(bot, during) == 0 and not bot.msgs
    assert (await pricing.backfill_state())["on"], "tarqatma o'chmaydi — aksiyadan keyin davom etadi"
    async with Session() as s:
        assert (await s.get(Song, 60)).promo_until is None and (await s.get(Song, 70)).promo_sent == 0
    assert await pricing.offer_due(bot, after) == 1 and await pricing.remind_due(bot, after) == 1
    assert await pricing.backfill_due(bot, after) == 1
    assert sorted(c for c, *_ in bot.msgs) == [6, 7, 8]

    # --- aksiya tugadi: oddiy narx; aksiya davomida ochilgan to'lovning puli 2 soat ichida tushsa — aksiya narxi
    end = utcnow().replace(microsecond=0) - timedelta(minutes=30)
    await put_sale(on=True, id="fri2", until=end, since=end - timedelta(hours=8))
    await mk_song(9, 90)
    await mk_song(9, 91)
    async with Session() as s:
        p = Payment(user_id=9, amount=19000, status="approved", song_id=90, purpose="song", created_at=end - timedelta(minutes=10))
        s.add(p)
        s.add(Payment(user_id=9, amount=19000, song_id=91, purpose="song", created_at=end + timedelta(minutes=5)))  # tugagach ochilgan
        await s.commit()
        await credit(s, 9, 19000, "topup", "pay:x")
        await s.commit()
        user = await s.get(User, 9)
    assert await price(9) == 69000 and await price(9, 91) == 69000 and await price(9, 90) == 19000
    meta = await songapi.songs_meta(x_init_data=sign(9))
    assert meta["price"] == 69000 and meta["sale"] is None
    from app.bot.money import after_topup
    await after_topup(Bot(), p, user)
    async with Session() as s:
        s9, u9 = await s.get(Song, 90), await s.get(User, 9)
        assert s9.paid and s9.price == 19000 and u9.balance == 0
    assert [e.ref for e in await sale_events(9)] == ["sale:fri2"]
    # 2 soatdan keyin — aksiya davomida ochilgan to'lov ham oddiy narxda
    await put_sale(until=utcnow() - timedelta(hours=3), since=utcnow() - timedelta(hours=10))
    await mk_song(4, 40)
    async with Session() as s:
        s.add(Payment(user_id=4, amount=19000, song_id=40, purpose="song", created_at=utcnow() - timedelta(hours=4)))
        await s.commit()
    assert await price(4, 40) == 69000
    await put_sale(until=utcnow() - timedelta(hours=1))
    assert await price(4, 40) == 19000, "2 soat ichida — aksiya narxi"

    # --- tugagan aksiyani qayta yoqish — yangi aksiya (yangi id): har kim yana bitta qo'shiq oladi
    out = await admin.pricing_save({"sale": {"on": True, "name": "Barakali juma", "price": 19000, "until": local(utcnow() + timedelta(hours=2))}}, uid=999)
    assert out["sale"]["id"] not in (sid1, "fri2") and out["sale_active"]
    assert await price(1) == 19000 and await price(9, 91) == 19000
    out = await admin.pricing_save({"sale": {**out["sale"], "on": False}}, uid=999)
    assert not out["sale_active"] and await price(1) == 69000
    try:
        await admin.sale_announce(uid=999)
        raise AssertionError("o'chiq aksiyaga e'lon tayyorlanmaydi")
    except HTTPException as e:
        assert e.status_code == 400
    await plus_mode()
    store.forget()
    print("✅ Aksiya tekshiruvi o'tdi")


class FailBot:
    async def send_message(self, chat, text, **kw):
        raise RuntimeError("Telegram ishlamayapti")


async def credits_of(uid) -> int:
    async with Session() as s:
        return (await s.get(User, uid)).song_credits


async def balance_of(uid) -> int:
    async with Session() as s:
        return (await s.get(User, uid)).balance


async def bonus_events(uid=None):
    async with Session() as s:
        q = select(Event).where(Event.kind == pricing.EV_BONUS)
        return (await s.execute(q.where(Event.user_id == uid) if uid else q)).scalars().all()


async def plus_mode():
    """1+1 («Super chegirma»): har bir pullik qo'shiq aksiya narxida va +1 bepul qo'shiq."""
    # --- «Super chegirma (3 kun)» qiymatlari: bugungi sanaga 3 kun, o'sha kunning 23:59 i (Toshkent)
    p = pricing.sale_preset(datetime(2026, 11, 30, 10, 0))  # Toshkent 15:00
    assert p == {"name": "Super chegirma", "mode": "plus", "price": 39000, "bonus": 1, "days": 3, "until": "2026-12-03T18:59:00"}, p
    assert pricing.sale_preset(datetime(2026, 11, 30, 19, 30))["until"] == "2026-12-04T18:59:00", "Toshkentda 1-dekabr 00:30 → 4-dekabr"
    got = await admin.pricing_get(uid=999)
    assert got["sale_preset"]["name"] == "Super chegirma" and got["sale_preset"]["mode"] == "plus" and got["sale_preset"]["price"] == 39000

    # --- tekshiruv: narx oddiy narxdan oshmasin, bepul qo'shiqlar 1–5, noma'lum tur — bir martalik
    soon = local(utcnow() + timedelta(days=3))
    for bad in ({"price": 70000}, {"bonus": 0}, {"bonus": 6}):
        try:
            await admin.pricing_save({"sale": {"on": True, "name": "Super chegirma", "mode": "plus", "price": 39000, "bonus": 1, "until": soon, **bad}}, uid=999)
            raise AssertionError(f"qabul qilinmasligi kerak edi: {bad}")
        except HTTPException as e:
            assert e.status_code == 400, bad
    assert pricing.clean({"sale": {"on": True, "id": "x", "mode": "plus", "price": 69000, "until": soon}})["sale"]["price"] == 69000, \
        "1+1 da oddiy narx ham mumkin (foydasi — bepul qo'shiqda)"
    assert pricing.clean({"sale": {"mode": "boshqa"}})["sale"]["mode"] == "once"

    # --- aksiya paytida avtomatik chegirma xabarlari to'xtaydi (1+1 da ham), tugagach davom etadi
    during, after = datetime(2026, 11, 18, 7, 0), datetime(2026, 11, 18, 9, 0)
    await put_sale(on=True, id="sup0", mode="plus", bonus=1, price=39000, until=datetime(2026, 11, 18, 8, 0), since=datetime(2026, 11, 18, 3, 0))
    await mk_song(30, 300, preview_at=datetime(2026, 11, 18, 6, 0))
    await mk_song(31, 310, preview_at=datetime(2026, 11, 9, 6, 0))
    await pricing.backfill_set(True, 50)
    bot = Bot()
    assert await pricing.offer_due(bot, during) == 0 and await pricing.backfill_due(bot, during) == 0 and not bot.msgs
    assert await pricing.offer_due(bot, after) == 1 and await pricing.backfill_due(bot, after) == 1
    assert sorted(c for c, *_ in bot.msgs) == [30, 31]
    await pricing.backfill_set(False, 50)

    # --- yoqish (admin «Super chegirma» ni saqlaydi): yangi aksiya
    out = await admin.pricing_save({"sale": {"on": True, "name": "Super chegirma", "mode": "plus", "price": 39000, "bonus": 1, "until": soon}}, uid=999)
    sale = out["sale"]
    sid = sale["id"]
    assert out["sale_active"] and sale["mode"] == "plus" and sale["bonus"] == 1 and sid not in ("sup0", "fri2") and out["sale_stats"] == ZERO

    # --- narx: har bir xaridda 39 000 (bir kishiga cheklov yo'q), aksiyada qo'shiq olganlarga ham
    bot = Bot()
    videobot.BOT = bot
    await mk_song(40, 400, balance=200000)
    for sid_ in (401, 402, 403, 404):
        await mk_song(40, sid_)
    assert await price(40) == 39000 and await price(40, 400) == 39000
    assert await price(1) == 39000, "bir martalik aksiyada qo'shiq olgan odamga ham 1+1 narxi"
    meta = await songapi.songs_meta(x_init_data=sign(40))
    assert meta["price"] == 39000 and meta["credits"] == 0 and meta["gift"] is False
    assert {k: meta["sale"][k] for k in ("name", "price", "regular", "mode", "bonus")} == \
        {"name": "Super chegirma", "price": 39000, "regular": 69000, "mode": "plus", "bonus": 1}

    # --- 1-qo'shiq: 39 000 va +1 bepul qo'shiq (kredit, balans jurnali, hodisa) va botga bitta xabar
    r = await songapi.song_pay(400, x_init_data=sign(40))
    assert r["paid"] and r["price"] == 39000 and r["bonus"] == 1
    assert await credits_of(40) == 1 and await balance_of(40) == 200000 - 39000
    ev = await bonus_events(40)
    assert len(ev) == 1 and ev[0].ref == f"sale:{sid}" and ev[0].num == 1 and ev[0].meta == {"song": 400}
    assert [(e.num, e.meta) for e in await sale_events(40)] == [(39000, {"song": 400})]
    async with Session() as s:
        tx = (await s.execute(select(BalanceTx).where(BalanceTx.user_id == 40, BalanceTx.kind == pricing.TX_BONUS))).scalars().all()
    assert [(t.amount, t.ref) for t in tx] == [(0, "song:400")]
    assert len(bot.msgs) == 1
    chat, text, kb = bot.msgs[0]
    assert chat == 40 and text == "🎁 Super chegirma: sizga 1 ta bepul qo‘shiq qo‘shildi! Keyingi qo‘shig‘ingiz bepul — hoziroq tayyorlang.", text
    btn = kb.inline_keyboard[0][0]
    assert btn.text == "🎵 Qo‘shiq tayyorlash" and btn.web_app.url == "https://tayyorla.test/app?song=new"
    print(text)
    # bepul qo'shig'i bor odamga ham aksiya ko'rinadi (bir martalikdagidan farqli), kreditlar «bepul qo'shiq»
    meta = await songapi.songs_meta(x_init_data=sign(40))
    assert meta["credits"] == 1 and meta["gift"] is True and meta["sale"] and meta["sale"]["mode"] == "plus"

    # --- 2-qo'shiq bepul qo'shiq bilan: pul yechilmaydi, bonus berilmaydi, xabar ketmaydi
    r = await songapi.song_pay(401, x_init_data=sign(40))
    assert r["paid"] and r["price"] == 0 and "bonus" not in r
    assert await credits_of(40) == 0 and await balance_of(40) == 200000 - 39000 and len(await bonus_events(40)) == 1 and len(bot.msgs) == 1

    # --- 3-qo'shiq yana pullik — yana bonus; to'langan qo'shiqni qayta to'lash — hech narsa o'zgarmaydi
    r = await songapi.song_pay(402, x_init_data=sign(40))
    assert r["price"] == 39000 and r["bonus"] == 1 and await credits_of(40) == 1 and len(bot.msgs) == 2
    r = await songapi.song_pay(402, x_init_data=sign(40))
    assert "bonus" not in r and await credits_of(40) == 1 and await balance_of(40) == 200000 - 2 * 39000 and len(bot.msgs) == 2
    assert await pay(40, 403) == 0 and await credits_of(40) == 0  # 4-qo'shiq — bepul

    # --- bir qo'shiq bir vaqtda ikki marta to'lansa (birinchisi hali to'lanmagan qo'shiqni o'qib bo'lgan): pul va bonus bir marta
    async with Session() as s1:
        stale = await s1.get(Song, 404)
        assert not stale.paid
        assert await pay(40, 404) == 39000 and await credits_of(40) == 1
        assert await songs.pay(s1, stale, 40) and stale.paid and stale.price == 39000
        await s1.commit()
        assert not pricing.take_bonus(s1)
    assert await balance_of(40) == 200000 - 3 * 39000 and await credits_of(40) == 1 and len(await bonus_events(40)) == 3

    # --- bir vaqtda ikki qo'shiq (bir sessiyada, bitta bepul qo'shiq bilan): bittasi bepul, ikkinchisi pullik va bonus
    await mk_song(44, 440, balance=100000, credits=1)
    await mk_song(44, 441)
    async with Session() as s:
        a, b = await s.get(Song, 440), await s.get(Song, 441)
        assert await songs.pay(s, a, 44) and await songs.pay(s, b, 44)
        await s.commit()
        assert (a.price, b.price) == (0, 39000) and len(pricing.take_bonus(s)) == 1
    assert await credits_of(44) == 1 and await balance_of(44) == 100000 - 39000

    # --- chek/Click orqali to'lov (money.after_topup): qo'shiq 39 000 ga olinadi, bonus va botga bitta xabar
    from app.bot.money import after_topup
    await mk_song(41, 410)
    async with Session() as s:
        p = Payment(user_id=41, amount=39000, status="approved", song_id=410, purpose="song", created_at=utcnow())
        s.add(p)
        await s.commit()
        await credit(s, 41, 39000, "topup", f"pay:{p.id}")
        await s.commit()
        user = await s.get(User, 41)
    tb = Bot()
    await after_topup(tb, p, user)
    assert await credits_of(41) == 1 and await balance_of(41) == 0
    assert [c for c, *_ in tb.msgs] == [41, 41] and "bepul qo‘shiq qo‘shildi" in tb.msgs[1][1], tb.msgs
    await after_topup(tb, p, user)  # qayta chaqirilsa (takroriy xabar) — qo'shiq to'langan, bonus va xabar qayta yo'q
    assert await credits_of(41) == 1 and len(await bonus_events(41)) == 1 and sum("bepul" in t for _, t, _ in tb.msgs) == 1

    # --- paketi bor odam: avval paketdan (bonus yo'q)
    await mk_song(42, 420, balance=50000, credits=2)
    assert await pay(42, 420) == 0 and not await bonus_events(42) and await credits_of(42) == 1

    # --- bot xabari yuborilmasa ham to'lov buziladi emas (xato chiqarmaydi)
    await mk_song(45, 450, balance=39000)
    videobot.BOT = FailBot()
    r = await songapi.song_pay(450, x_init_data=sign(45))
    assert r["paid"] and r["bonus"] == 1 and await credits_of(45) == 1
    assert await pricing.bonus_notice(None, [{"uid": 45, "n": 1, "name": "X"}]) == 0
    videobot.BOT = bot

    # --- hisob: kishilar, pullik qo'shiqlar, tushum, berilgan va ishlatilgan bepul qo'shiqlar
    st = (await admin.pricing_get(uid=999))["sale_stats"]
    # 40: 400, 402, 404 (pullik) + 401, 403 (bepul); 44: 441 (pullik; 440 — paketdagi kredit, bonusdan oldin); 41: 410; 45: 450; 1: —
    assert st == {"buyers": 4, "songs": 6, "revenue": 6 * 39000, "bonus_given": 6, "bonus_used": 2}, st
    assert pricing._bonus_used([(7, 1, datetime(2026, 1, 1, 10)), (7, 1, datetime(2026, 1, 3))],
                               [(7, datetime(2026, 1, 1, 9)), (7, datetime(2026, 1, 2)), (7, datetime(2026, 1, 2, 1)), (7, datetime(2026, 1, 4))]) == 2, \
        "bonusdan oldingi va bonus tugagandan keyingi (paketdagi) kreditlar sanalmaydi"
    ev = (await bonus_events(40))[0]
    assert msgstats.event_detail(ev.kind, ev.ref, ev.num, ev.meta, {}) == "qo'shiq #400 uchun · +1 ta bepul qo'shiq"

    # --- e'lon: 1+1 matni
    ann = await admin.sale_announce(uid=999)
    assert ann["button"] == "song" and "Super chegirma!" in ann["text"] and "yana bitta qo‘shiq sovg‘a" in ann["text"]
    fixed = {**await pricing.config(), "sale": {**sale, "until": "2026-12-03T18:59:00"}}
    text = pricing.sale_announcement(fixed, datetime(2026, 11, 30, 9, 0))
    print(text)
    assert text == ("🎉 Super chegirma!\n\n"
                    "Yaqinlaringizga ularning ismi va sizning tilaklaringiz bilan yozilgan shaxsiy qo‘shiq sovg‘a qiling.\n"
                    "Qo‘shiq narxi 69 000 so‘m emas — atigi 39 000 so‘m. Har bir qo‘shiqqa yana bitta qo‘shiq sovg‘a — ikkinchisi bepul!\n\n"
                    "⏳ 3 kun, 3-dekabr 23:59 gacha. Yangi foydalanuvchilarga ham amal qiladi.\n\n"
                    "👇 Pastdagi tugmani bosing va qo‘shiqni hoziroq tayyorlang."), text
    assert all(sum(ch in "🎉⏳👇" for ch in line) <= 1 for line in text.splitlines())
    assert "Faqat bugun 23:59 gacha" in pricing.sale_announcement(fixed, datetime(2026, 12, 3, 9, 0))
    assert "Ertaga 23:59 gacha" in pricing.sale_announcement(fixed, datetime(2026, 12, 2, 9, 0))
    assert "yana 2 ta qo‘shiq sovg‘a" in pricing.sale_announcement({**fixed, "sale": {**fixed["sale"], "bonus": 2}}, datetime(2026, 11, 30, 9, 0))

    # --- /start: salomlashuvdan keyin 1+1 e'loni «Qo'shiq tayyorlash» tugmasi bilan; bir kishiga bir aksiyada bir marta
    from types import SimpleNamespace

    from app.bot import handlers

    class StartMsg:
        def __init__(self, uid, log):
            self.from_user = SimpleNamespace(id=uid, first_name="Ali", username="", language_code="uz")
            self.log, self.bot = log, SimpleNamespace(send_message=self.send)

        async def answer(self, text, **kw):
            self.log.append(("answer", self.from_user.id, text))

        async def answer_media_group(self, media):
            self.log.append(("album", self.from_user.id, ""))
            return []

        async def send(self, chat, text, **kw):
            self.log.append(("bot", chat, text, kw.get("reply_markup")))

    class State:
        async def clear(self):
            pass

    log = []
    await handlers.start(StartMsg(60, log), State(), SimpleNamespace(args="src_insta"))  # yangi foydalanuvchi, manba bilan
    assert [x[0] for x in log] == ["album", "answer", "bot"], log
    until = pricing._when(sale["until"])
    assert log[2][1] == 60 and log[2][2] == (
        "🎁 <b>1 ta qo‘shiq puliga 2 ta qo‘shiq!</b>\n\n«Super chegirma»: qo‘shiqni <b>39 000 so‘m</b>ga oling (odatda <s>69 000 so‘m</s>) — "
        "2-qo‘shiq bepul. Har bir sotib olingan qo‘shiqqa yana bittasi sovg‘a.\n\n"
        f"⏳ {pricing._until_text(until, utcnow())} gacha."), log[2][2]
    print(log[2][2])
    assert log[2][3].inline_keyboard[0][0].web_app.url == "https://tayyorla.test/app?song=new"
    async with Session() as s:
        assert (await s.get(User, 60)).ref == "src_insta", "manba avvalgidek yoziladi"
    await handlers.start(StartMsg(60, log), State(), SimpleNamespace(args=""))
    assert [x[0] for x in log[3:]] == ["answer"], "qayta /start — e'lon takrorlanmaydi"
    await handlers.start(StartMsg(40, log), State(), None)  # qaytgan foydalanuvchi — bir marta
    await handlers.start(StartMsg(40, log), State(), None)
    assert sum(1 for x in log if x[0] == "bot" and x[1] == 40) == 1
    assert not await pricing.start_notice(FailBot(), 61) and not await pricing.start_notice(None, 62)
    async with Session() as s:
        assert {e.user_id for e in (await s.execute(select(Event).where(Event.kind == pricing.EV_START))).scalars()} == {60, 40, 61}

    # --- faol aksiyaning turi o'zgarsa — yangi aksiya (yangi id, hisob yangidan)
    out = await admin.pricing_save({"sale": {**sale, "mode": "once"}}, uid=999)
    assert out["sale"]["id"] != sid and out["sale"]["mode"] == "once" and out["sale_stats"] == ZERO
    assert await credits_of(40) == 1, "berilgan bepul qo'shiqlar qoladi"
    log = []
    await handlers.start(StartMsg(63, log), State(), None)
    assert [x[0] for x in log] == ["album", "answer"], "bir martalik aksiyada /start o'zgarmaydi"
    out = await admin.pricing_save({"sale": {**out["sale"], "on": False}}, uid=999)
    assert not out["sale_active"] and await price(40) == 69000 and await credits_of(40) == 1

    # --- 1+1 tugadi: aksiya davomida ochilgan to'lovning puli 2 soat ichida tushsa — aksiya narxi va bonus
    end = utcnow().replace(microsecond=0) - timedelta(minutes=30)
    await put_sale(on=True, id="sup2", mode="plus", bonus=1, price=39000, until=end, since=end - timedelta(days=3))
    await mk_song(43, 430)
    await mk_song(43, 431)
    async with Session() as s:
        p = Payment(user_id=43, amount=39000, status="approved", song_id=430, purpose="song", created_at=end - timedelta(minutes=10))
        s.add(p)
        await s.commit()
        await credit(s, 43, 39000, "topup", f"pay:{p.id}")
        await s.commit()
        user = await s.get(User, 43)
    assert await price(43, 430) == 39000 and await price(43, 431) == 69000 and await price(43) == 69000
    meta = await songapi.songs_meta(x_init_data=sign(43))
    assert meta["sale"] is None and meta["price"] == 69000
    tb = Bot()
    await after_topup(tb, p, user)
    async with Session() as s:
        assert (await s.get(Song, 430)).price == 39000
    assert await credits_of(43) == 1 and [e.ref for e in await bonus_events(43)] == ["sale:sup2"] and len(tb.msgs) == 2
    await put_sale(on=False)
    videobot.BOT = None


asyncio.run(main())
