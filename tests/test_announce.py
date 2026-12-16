"""Bir martalik e'lon: narx 9 900 bo'lsa hammaga (bloklamaganlarga) banner bilan bir marta yuboriladi.

Ishga tushirish: python -m tests.test_announce
"""

import asyncio
import os
import tempfile
from types import SimpleNamespace

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{tempfile.mkdtemp()}/an.db"
os.environ["BOT_TOKEN"] = "123456:TEST"
os.environ["ADMIN_IDS"] = "1"

from app import admin, announce, store, videobot  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import Session, User, init_db  # noqa: E402


class Bot:
    def __init__(self):
        self.photos, self.texts = [], []

    async def send_photo(self, chat_id, photo, caption=None, **kw):
        self.photos.append((chat_id, photo if isinstance(photo, str) else "upload", caption, kw.get("reply_markup")))
        return SimpleNamespace(photo=[SimpleNamespace(file_id="small"), SimpleNamespace(file_id="BANNER")])

    async def send_message(self, chat_id, text, **kw):
        self.texts.append((chat_id, text))


async def main() -> None:
    await init_db()
    async with Session() as s:
        s.add_all([User(tg_id=1, first_name="Admin"), User(tg_id=20, first_name="A"), User(tg_id=21, first_name="B"),
                   User(tg_id=22, first_name="C", blocked=True)])
        await s.commit()
    assert announce.ANNOUNCE["image"].exists() and len(announce.ANNOUNCE["text"]) <= admin.CAPTION_MAX
    bot = Bot()
    videobot.BOT = bot
    old_price, old_url = settings.song_price, settings.base_url
    settings.base_url = "https://tayyorla.test"
    try:
        # narx hali 9 900 emas — yuborilmaydi va belgi qo'yilmaydi
        settings.song_price = 69000
        assert await announce.run_once(bot, delay=0) == "skip:price" and not bot.photos and not await store.get(announce.KEY)

        settings.song_price = 9900
        assert await announce.run_once(bot, delay=0) == "sent"
        upload, *sent = bot.photos
        assert upload[:2] == (1, "upload")  # banner bir marta yuklanadi, keyin file_id bilan
        assert sorted(p[0] for p in sent) == [1, 20, 21] and all(p[1] == "BANNER" and "9 900" in p[2] for p in sent)
        assert sent[0][3].inline_keyboard[0][0].web_app.url.endswith("/app?song=new")
        assert "3 kishiga yetdi" in bot.texts[-1][1] and not admin.BROADCAST["running"]

        # qayta ishga tushganda — takror yuborilmaydi
        n = len(bot.photos)
        assert await announce.run_once(bot, delay=0) == "done" and len(bot.photos) == n
    finally:
        settings.song_price, settings.base_url = old_price, old_url
    print("test_announce: OK")


if __name__ == "__main__":
    asyncio.run(main())
