"""Bir martalik narx yangilanishi: qo'shiq 9 900, sotib olmaganlarga 3 soatdan keyin 4 900, boshqa chegirmalar o'chiq.

Ishga tushirish: python -m tests.test_price_update
"""

import asyncio
import os
import tempfile

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{tempfile.mkdtemp()}/pu.db"
os.environ["BOT_TOKEN"] = "123456:TEST"

from app import pricing, store  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import Session, Site, User, init_db  # noqa: E402


async def main() -> None:
    await init_db()
    # avvalgi holat: 69 000, chegirma 39 000 (1 soatdan keyin), paketlar va A/B yoqilgan, eski namunalarga taklif yoqilgan
    await pricing.save({"prices": {"song": 69000}, "promo": {"on": True, "price": 39000, "delay": 1, "hours": 12},
                        "ab": {"on": True, "price": 29000}})
    await pricing.backfill_set(True)
    assert (await pricing.config())["packs"][0]["on"]

    cfg = await pricing.apply()
    assert settings.song_price == 9900 and cfg["prices"]["song"] == 9900
    assert cfg["promo"]["on"] and cfg["promo"]["price"] == 4900 and cfg["promo"]["delay"] == 3 and cfg["promo"]["hours"] == 12
    assert not any(p["on"] for p in cfg["packs"]) and pricing.packs_public(cfg) == []
    assert not cfg["ab"]["on"] and not cfg["sale"]["on"] and not (await pricing.backfill_state())["on"]
    assert cfg["prices"]["video"] == settings.video_price  # boshqa narxlar o'zgarmaydi

    # ikkinchi ishga tushishda qayta qo'llanmaydi — admin o'zgartirgani saqlanadi
    await pricing.save({**cfg, "prices": {**cfg["prices"], "song": 12000}})
    assert not await pricing.price_update()
    assert (await pricing.apply())["prices"]["song"] == 12000

    # sayt egasi uchun alohida narx oddiy narxdan qimmat bo'lsa — oddiy narx
    from app import songs
    old = settings.song_site_price
    settings.song_site_price = 49000
    try:
        async with Session() as s:
            s.add(User(tg_id=5, first_name="A"))
            s.add(Site(owner_id=5, status="paid", kind="site", slug="x5", category="toy", config={}))
            await s.commit()
            assert (await songs.quote(s, 5))[0] == 12000
    finally:
        settings.song_site_price = old
    store.forget()
    print("test_price_update: OK")


if __name__ == "__main__":
    asyncio.run(main())
