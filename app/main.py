"""Bot va veb-serverni birga ishga tushiradi: python -m app.main"""

import asyncio
import html
import logging

import uvicorn
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand, BotCommandScopeChat, MenuButtonWebApp, WebAppInfo

from . import videobot, web, webapp
from .bot import keyboards as kb
from .bot.handlers import created_text, router
from .bot.middleware import TouchUser
from .config import settings
from .db import init_db
from .i18n import tr
from .reminders import reminder_loop
from . import nudges, payflow, paysurvey, pricing, songs


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    await init_db()
    try:
        await payflow.start()  # to'lov statistikasi: birinchi ishga tushishda eski to'lovlardan hodisalar tiklanadi
    except Exception:
        logging.exception("To'lov statistikasini boshlab bo'lmadi")
    try:
        from . import songflow
        await songflow.start()  # qo'shiq voronkasi: birinchi ishga tushishda mavjud qo'shiqlardan hodisalar tiklanadi
    except Exception:
        logging.exception("Qo'shiq voronkasini boshlab bo'lmadi")
    try:
        from . import msgstats
        await msgstats.start()  # progrev xabarlari: tugma, blok vaqti va sabablar shu paytdan beri yoziladi
    except Exception:
        logging.exception("Xabarlar statistikasini boshlab bo'lmadi")
    from . import songs as _songs
    await _songs.music_cfg()  # admin paneldagi Lyria kaliti (menyu va qo'shiq bo'limi shunga qarab yoqiladi)

    bot = Bot(settings.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.message.outer_middleware(TouchUser())
    dp.callback_query.outer_middleware(TouchUser())
    dp.include_router(router)
    videobot.BOT = bot

    async def notify(chat_id: int, text: str) -> None:
        try:
            await bot.send_message(chat_id, text)
        except Exception:
            logging.exception("Xabar yuborib bo'lmadi")

    async def on_created(site) -> None:
        try:
            await bot.send_message(site.owner_id, created_text(site), reply_markup=kb.site_actions(site))
        except Exception:
            logging.exception("Sayt haqida xabar yuborib bo'lmadi")

    async def on_referral(inviter: int, name: str) -> None:
        lang = await videobot.user_lang(inviter)
        await notify(inviter, tr(lang, "bot.ref_joined", name=html.escape(name or "")))

    web.notify = notify
    webapp.on_created = on_created
    webapp.on_referral = on_referral
    if settings.base_url.startswith("https://"):
        # Mini App faqat HTTPS da ishlaydi
        await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="✨ Tayyorlash", web_app=WebAppInfo(url=f"{settings.base_url}/app")))
    commands = [
        BotCommand(command="start", description="Bosh menyu"),
        BotCommand(command="yaqinlar", description="Yaqinlarim kalendari"),
        BotCommand(command="mysites", description="Mening saytlarim"),
        BotCommand(command="help", description="Yordam"),
        BotCommand(command="oferta", description="Oferta va maxfiylik siyosati"),
    ]
    await bot.set_my_commands(commands)
    for admin_id in settings.admins:  # adminlarga panel buyruqlari ham ko'rinadi
        try:
            await bot.set_my_commands(commands + [
                BotCommand(command="admin", description="Admin panel"),
                BotCommand(command="stats", description="Qisqa statistika"),
                BotCommand(command="broadcast", description="Hammaga xabar"),
            ], scope=BotCommandScopeChat(chat_id=admin_id))
        except Exception:
            logging.warning("Admin buyruqlarini o'rnatib bo'lmadi: %s", admin_id)

    server = uvicorn.Server(uvicorn.Config(web.app, host=settings.host, port=settings.port, log_level="info",
                                           proxy_headers=True, forwarded_allow_ips="*"))  # haqiqiy IP Caddy dan (app porti tashqariga ochilmagan)
    await pricing.apply()  # admin paneldagi narxlar
    asyncio.create_task(videobot.check_channels(bot))  # bot har bir obuna kanalida admin bo'lmasa — adminlarga ogohlantirish
    from . import announce
    asyncio.create_task(announce.run_once(bot))  # bir martalik e'lon (narx yangilanishi) — bir marta, keyin o'tkazib yuboriladi
    await asyncio.gather(server.serve(), dp.start_polling(bot), reminder_loop(bot), songs.worker(bot), nudges.loop(bot), pricing.loop(bot),
                         paysurvey.loop(bot))


if __name__ == "__main__":
    asyncio.run(main())
