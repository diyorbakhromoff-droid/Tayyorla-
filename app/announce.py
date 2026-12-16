"""Bir martalik e'lon: server yangilangach botning barcha foydalanuvchilariga yuboriladi (admin «Xabar yuborish» bilan
bir xil yo'l — app/admin.py: _run_broadcast). Belgisi bazada: qayta ishga tushganda takror yuborilmaydi.

Hozirgi e'lon — qo'shiq narxi 9 900 so'm (app/pricing.py: PRICE_UPDATE). Narx haqiqatan 9 900 bo'lmasa (admin
o'zgartirgan yoki yangilanish qo'llanmagan) yuborilmaydi.
"""

import asyncio
import logging
from pathlib import Path

from . import store
from .config import settings
from .db import utcnow

log = logging.getLogger(__name__)

KEY = "announce"
ROOT = Path(__file__).resolve().parent.parent
ANNOUNCE = {
    "id": "price-9900-2026-12",
    "image": ROOT / "static" / "promo" / "narx-9900.jpg",
    "price": 9900,
    "text": ("🎵 Shaxsiy qo‘shiqlar endi ancha arzon!\n\n"
             "Yaqinlaringizga ularning ismi va sizning tilaklaringiz bilan yozilgan shaxsiy qo‘shiq sovg‘a qiling — "
             "endi atigi 9 900 so‘mga.\n\n"
             "🎧 Namunasi bepul: avval eshitasiz, yoqsa olasiz.\n"
             "🎁 Tug‘ilgan kun, to‘y, sevgi izhori, uzr yoki shunchaki ko‘nglini olish uchun.\n\n"
             "Bir piyola choy narxiga — bir umr esda qoladigan sovg‘a.\n\n"
             "👇 Pastdagi tugmani bosing va qo‘shiqni hoziroq tayyorlang."),
    "button": "song",
}
START_DELAY = 60  # ishga tushgandan keyin (bot va server tayyor bo'lsin)


async def run_once(bot, delay: float = START_DELAY) -> str:
    """E'lonni bir marta yuboradi. Natija: sent | done (avval yuborilgan) | skip:<sabab>."""
    from . import admin
    a = ANNOUNCE
    try:
        await asyncio.sleep(delay)
        if (await store.get(KEY) or {}).get("id") == a["id"]:
            return "done"
        if not bot or not settings.admins:
            return "skip:no_bot"
        if settings.song_price != a["price"]:
            log.warning("E'lon yuborilmadi: qo'shiq narxi %s, e'londa %s", settings.song_price, a["price"])
            return "skip:price"
        if admin.BROADCAST.get("running"):
            return "skip:busy"
        # avval belgi — uzilish yoki qayta ishga tushishda ikki marta ketmasin
        await store.put(KEY, {"id": a["id"], "at": utcnow().isoformat(timespec="seconds")})
        from aiogram.types import FSInputFile
        first = sorted(settings.admins)[0]
        m = await bot.send_photo(first, FSInputFile(a["image"]), caption="📣 E'lon hammaga yuborilmoqda (narx 9 900 so'm)")
        media = m.photo[-1].file_id
        ids = await admin.segment_ids("all", "", first)
        admin.BROADCAST.clear()
        admin.BROADCAST.update(running=True, total=len(ids), sent=0, failed=0, blocked=0, segment=admin.SEGMENTS["all"],
                               started=utcnow().isoformat(), by=0)
        log.warning("E'lon %s: %s kishiga yuborilmoqda", a["id"], len(ids))
        await admin._run_broadcast(ids, a["text"], a["button"], media, "photo")
        b = admin.BROADCAST
        for adm in settings.admins:
            try:
                await bot.send_message(adm, f"✅ E'lon yuborildi: {b.get('sent', 0)} kishiga yetdi, {b.get('failed', 0)} tasi "
                                            f"yetmadi ({b.get('blocked', 0)} tasi botni bloklagan).", parse_mode=None)
            except Exception:  # noqa: BLE001
                pass
        return "sent"
    except Exception:
        log.exception("Bir martalik e'lonni yuborib bo'lmadi")
        return "skip:error"
