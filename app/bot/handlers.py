import asyncio
import html
import logging
import re
import time
import uuid
from collections import defaultdict

from aiogram import Bot, F, Router
from aiogram.enums import ChatAction
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, ChatMemberUpdated, FSInputFile, InputMediaPhoto, Message
from sqlalchemy import select

from .. import ai, billing, track, videobot
from ..catalog import photo_limit, site_price, site_title
from ..i18n import tr
from ..surprise import human, locked_until
from ..config import MEDIA_DIR, ROOT, settings
from ..db import Rsvp, Session, Site, User, new_slug
from ..render import parse_date
from ..sites import CATEGORIES, PALETTES, build_config
from . import keyboards as kb

log = logging.getLogger(__name__)
router = Router()

MAX_PHOTOS = 10
MAX_FILE = 20 * 1024 * 1024  # Telegram Bot API yuklab olish chegarasi
_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)


class Form(StatesGroup):
    step = State()
    ai_brief = State()


class Edit(StatesGroup):
    waiting = State()


class Pay(StatesGroup):
    receipt = State()


# ---------------------------------------------------------------- yordamchilar

async def save_media(bot: Bot, file_id: str, ext: str) -> str:
    name = f"{uuid.uuid4().hex}.{ext}"
    await bot.download(file_id, destination=MEDIA_DIR / name)
    return f"/media/{name}"


async def load_site(site_id: int, user_id: int) -> Site | None:
    async with Session() as s:
        site = await s.get(Site, site_id)
    if site and (site.owner_id == user_id or user_id in settings.admins):
        return site
    return None


def site_card(site: Site) -> str:
    status = {"draft": "📝 Hali to'lov qilinmadi (namuna)", "pending": "⏳ To'lov tekshirilmoqda", "paid": "✅ Faol"}[site.status]
    left = settings.max_edits - site.edits_used
    lock = locked_until(site.config)
    surprise = f"⏰ Syurpriz: {human(lock)} da ochiladi\n" if lock else ""
    return (
        f"<b>{site_title(site.config)}</b>\n"
        f"{surprise}"
        f"Holati: {status}\n"
        f"🔗 {site.url}\n"
        f"✏️ Qolgan tahrirlar: {left}"
    )


def current_step(data: dict):
    return CATEGORIES[data["category"]].steps[data["idx"]]


async def ask(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    steps = CATEGORIES[data["category"]].steps
    if data["idx"] >= len(steps):
        await finish(message, state)
        return
    step = steps[data["idx"]]
    await state.set_state(Form.step)
    progress = f"<i>{data['idx'] + 1}/{len(steps)}</i>\n"
    markup = None
    if step.kind == "message":
        markup = kb.message_mode()
    elif step.kind == "choice":
        markup = kb.choice(step.options)
    elif step.kind == "photos":
        markup = kb.done("✅ Tayyor" if data["answers"].get("photos") else "⏭ Rasmsiz davom etish")
    elif step.kind == "palette":
        markup = kb.palettes()
    elif step.kind == "features":
        cat = CATEGORIES[data["category"]]
        enabled = data["answers"].setdefault("features", list(cat.default_features))
        await state.update_data(answers=data["answers"])
        markup = kb.features(data["category"], enabled)
    elif step.optional:
        markup = kb.skip()
    await message.answer(progress + step.prompt, reply_markup=markup)


async def answer_and_next(message: Message, state: FSMContext, value) -> None:
    data = await state.get_data()
    step = current_step(data)
    data["answers"][step.key] = value
    await state.update_data(answers=data["answers"], idx=data["idx"] + 1, msg_mode=None)
    await ask(message, state)


async def finish(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    await state.clear()
    cfg = build_config(data["category"], data["answers"])
    user = message.chat
    async with Session() as s:
        site = Site(slug=new_slug(), owner_id=user.id, owner_name=user.full_name or "", category=data["category"], config=cfg)
        s.add(site)
        await s.commit()
    await message.answer(created_text(site), reply_markup=kb.site_actions(site))


def created_text(site: Site) -> str:
    return (
        "🎉 <b>Saytingiz tayyor!</b>\n\n"
        "Hozir u <b>namuna</b> holatida, ustida «Hali to'lov qilinmadi · namuna» yozuvi bor. Ko'rib chiqing, "
        "biror joyini o'zgartirmoqchi bo'lsangiz «✏️ Tahrirlash» ni bosib, o'z so'zingiz bilan yozing.\n\n"
        "Hammasi yoqsa, to'lov qilib toza linkni oling va yaqiningizga yuboring 💌\n\n" + site_card(site)
    )


# ---------------------------------------------------------------- start / menyu

async def remember_user(user, args: str = "") -> tuple[str, int | None]:
    """Foydalanuvchini yozadi; yangi bo'lsa referalni hisoblaydi. Til boshida o'zbekcha (ilovada almashtiriladi)."""
    async with Session() as s:
        u, new = await billing.touch_user(s, user.id, user.first_name or "", user.username or "", user.language_code or "",
                                          ref=args if args and not args.startswith("ref_") else "")
        inviter = None
        if new:
            u.lang = "uz"
            inviter = await billing.apply_referral(s, u, args)
        await s.commit()
        return u.lang or "uz", inviter


async def user_lang(uid: int) -> str:
    async with Session() as s:
        u = await s.get(User, uid)
    return (u.lang if u else "") or "uz"


# «Tayyorla nima qila oladi» karuseli: /start da tugmali xabardan oldin yuboriladi.
START_ALBUM = sorted((ROOT / "static" / "promo").glob("start-*.jpg"))
ALBUM_EVERY = 6 * 3600  # bitta odamga shundan tez-tez qayta yuborilmaydi (soniya)
_album_ids: list[str] = []      # Telegram file_id lar: birinchi yuborishdan keyin qayta yuklanmaydi
_album_seen: dict[int, float] = {}


async def send_start_album(message: Message) -> bool:
    if not settings.start_album or not START_ALBUM:
        return False
    uid, now = message.from_user.id, time.time()
    if now - _album_seen.get(uid, 0) < ALBUM_EVERY:
        return False
    if len(_album_seen) > 100_000:
        _album_seen.clear()
    _album_seen[uid] = now
    try:
        cached = len(_album_ids) == len(START_ALBUM)
        media = [InputMediaPhoto(media=_album_ids[i] if cached else FSInputFile(p)) for i, p in enumerate(START_ALBUM)]
        sent = await message.answer_media_group(media)
        if not cached:
            ids = [m.photo[-1].file_id for m in sent if m.photo]
            if len(ids) == len(START_ALBUM):
                _album_ids[:] = ids
        return True
    except Exception:
        _album_ids.clear()
        log.exception("Start karuselini yuborib bo'lmadi")
        return False


@router.message(CommandStart())
async def start(message: Message, state: FSMContext, command: CommandObject | None = None):
    await state.clear()
    args = (command.args or "") if command else ""
    lang, inviter = await remember_user(message.from_user, args)
    await track.log_event("start", message.from_user.id, args)
    name = html.escape(message.from_user.first_name or "")
    if inviter:
        try:
            ilang = await user_lang(inviter)
            await message.bot.send_message(inviter, tr(ilang, "bot.ref_joined", name=name or "Do'stingiz"))
        except Exception:
            log.exception("Referal xabarini yuborib bo'lmadi")
    key = "bot.welcome_gift" if args.startswith("r_") else "bot.welcome"
    await send_start_album(message)
    await message.answer(tr(lang, key, name=name, free=settings.free_videos_per_day), reply_markup=kb.main_menu(lang))
    from .. import pricing
    # 1+1 aksiya faol bo'lsa — salomlashuvdan keyin aksiya e'loni (bir kishiga bir aksiyada bir marta; o'zi xato chiqarmaydi)
    await pricing.start_notice(message.bot, message.from_user.id, lang)


@router.my_chat_member()
async def bot_member(upd: ChatMemberUpdated):
    """Shaxsiy chatda Telegram faqat botni bloklash va blokdan chiqarishni bildiradi — blok hisoboti uchun aniq vaqt.
    Bu yangilanish turi ro'yxatdan o'tgan handler'lar bo'yicha o'zi so'raladi (aiogram: allowed_updates)."""
    if upd.chat.type != "private" or not upd.from_user:
        return
    new, old = (str(getattr(m.status, "value", m.status)) for m in (upd.new_chat_member, upd.old_chat_member))
    if new == "kicked":
        await track.mark_blocked(upd.from_user.id, "update")
    elif new == "member" and old == "kicked":
        await track.mark_unblocked(upd.from_user.id, "update")


@router.callback_query(F.data == "legacy")
async def legacy(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await cb.message.answer("Oddiy shablonlar — savol-javob orqali tayyorlanadi. Qaysi birini tanlaysiz?", reply_markup=kb.legacy_menu())
    await cb.answer()


@router.callback_query(F.data == "home")
async def home(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    lang = await user_lang(cb.from_user.id)
    await cb.message.answer(tr(lang, "bot.home"), reply_markup=kb.main_menu(lang))
    await cb.answer()


@router.message(Command("oferta"))
async def oferta_cmd(message: Message):
    lang = await videobot.user_lang(message.from_user.id)
    base = settings.base_url.rstrip("/")
    await message.answer(tr(lang, "bot.legal", oferta=f"{base}/oferta", privacy=f"{base}/maxfiylik"), disable_web_page_preview=True)


@router.message(Command("help"))
async def help_cmd(message: Message):
    lang = await user_lang(message.from_user.id)
    await message.answer(tr(lang, "bot.help" if settings.video_price else "bot.help_free", free=settings.free_videos_per_day,
                            price=kb.price_text(settings.video_price)))


@router.callback_query(F.data.startswith("cat:"))
async def choose_category(cb: CallbackQuery, state: FSMContext):
    key = cb.data.split(":", 1)[1]
    cat = CATEGORIES[key]
    await state.clear()
    await state.update_data(category=key, idx=0, answers={})
    await cb.message.answer(cat.intro)
    await ask(cb.message, state)
    await cb.answer()


# ---------------------------------------------------------------- savollar

@router.callback_query(Form.step, F.data == "skip")
async def skip_step(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    step = current_step(data)
    if not step.optional:
        await cb.answer("Bu savol majburiy", show_alert=True)
        return
    await cb.answer()
    await answer_and_next(cb.message, state, None)


@router.message(Form.step, F.text & ~F.text.startswith("/"))
async def text_answer(message: Message, state: FSMContext):
    data = await state.get_data()
    step = current_step(data)
    text = message.text.strip()

    if step.kind == "message":
        if data.get("msg_mode") != "own":
            await message.answer("Avval tanlang: matnni AI yozsinmi yoki o'zingiz yozasizmi? 👇", reply_markup=kb.message_mode())
            return
        await answer_and_next(message, state, text[:3000])
    elif step.kind in ("choice", "photos", "music", "palette", "features"):
        await message.answer("Iltimos, yuqoridagi tugmalardan foydalaning 👆")
    elif step.kind == "number":
        if not text.isdigit() or not 0 < int(text) < 150:
            await message.answer("Iltimos, faqat raqam yozing (masalan: 25)")
            return
        await answer_and_next(message, state, text)
    elif step.kind == "date":
        if not parse_date(text):
            await message.answer("Sanani kun.oy.yil ko'rinishida yozing, masalan: 25.12.2026")
            return
        await answer_and_next(message, state, text)
    elif step.kind == "time":
        if not re.fullmatch(r"\d{1,2}[:.]\d{2}", text):
            await message.answer("Vaqtni soat:daqiqa ko'rinishida yozing, masalan: 18:00")
            return
        await answer_and_next(message, state, text.replace(".", ":"))
    else:
        await answer_and_next(message, state, text[:1000 if step.key == "promises" else 300])


@router.message(Form.step, F.location)
async def location_answer(message: Message, state: FSMContext):
    data = await state.get_data()
    if current_step(data).kind != "location":
        return
    data["answers"]["lat"] = str(message.location.latitude)
    data["answers"]["lon"] = str(message.location.longitude)
    await state.update_data(answers=data["answers"])
    await message.answer("📍 Joylashuv saqlandi. Endi manzilni so'z bilan ham yozing (masalan: «Yunusobod, Amir Temur 108»):")


# --- tabrik matni

@router.callback_query(Form.step, F.data == "msg:own")
async def msg_own(cb: CallbackQuery, state: FSMContext):
    await state.update_data(msg_mode="own")
    await cb.message.answer("✍️ Matnni yozib yuboring. Xatboshilarni yangi qatordan boshlashingiz mumkin.")
    await cb.answer()


@router.callback_query(Form.step, F.data == "msg:ai")
async def msg_ai(cb: CallbackQuery, state: FSMContext):
    await state.set_state(Form.ai_brief)
    await cb.message.answer(
        "✨ Ajoyib! Matn yanada samimiy chiqishi uchun qisqacha yozing:\n"
        "• u qanday inson (xarakteri, sevimli mashg'uloti)\n"
        "• birga o'tgan esda qolarli lahzalar\n"
        "• uslub: rasmiy, samimiy yoki hazilomuz\n\n"
        "Masalan: «Onam, juda mehribon, shirin taomlar pishiradi, samimiy uslubda bo'lsin»"
    )
    await cb.answer()


async def generate(message: Message, state: FSMContext, previous: str | None = None):
    data = await state.get_data()
    wait = await message.answer("✍️ Yozyapman, bir oz kuting...")
    await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)
    try:
        text = await ai.write_message(data["category"], data["answers"], data.get("brief", ""), previous)
    except Exception:
        log.exception("AI matn yozishda xato")
        await wait.edit_text("😔 Hozir matn yozib bo'lmadi. Qayta urinib ko'ring yoki o'zingiz yozing.", reply_markup=kb.message_mode())
        await state.set_state(Form.step)
        return
    await state.set_state(Form.step)
    await state.update_data(ai_text=text)
    await wait.edit_text(f"💬 <b>Variant:</b>\n\n{html.escape(text)}", reply_markup=kb.ai_review())


@router.message(Form.ai_brief, F.text)
async def ai_brief(message: Message, state: FSMContext):
    await state.update_data(brief=message.text[:1000])
    await generate(message, state)


@router.callback_query(Form.step, F.data == "ai:again")
async def ai_again(cb: CallbackQuery, state: FSMContext):
    await cb.answer()
    data = await state.get_data()
    await generate(cb.message, state, previous=data.get("ai_text"))


@router.callback_query(Form.step, F.data == "ai:ok")
async def ai_ok(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    await cb.answer("Saqlandi ✅")
    await cb.message.edit_reply_markup(reply_markup=None)
    await answer_and_next(cb.message, state, data.get("ai_text", ""))


# --- rasmlar va musiqa

@router.message(Form.step, F.photo)
async def photo_answer(message: Message, state: FSMContext):
    async with _locks[message.chat.id]:
        data = await state.get_data()
        if current_step(data).kind != "photos":
            await message.answer("Rasmlarni keyinroq, tegishli qadamda so'raymiz 🙂")
            return
        photos = data["answers"].setdefault("photos", [])
        if len(photos) >= MAX_PHOTOS:
            await message.answer(f"Ko'pi bilan {MAX_PHOTOS} ta rasm qo'shish mumkin.", reply_markup=kb.done())
            return
        photos.append(await save_media(message.bot, message.photo[-1].file_id, "jpg"))
        await state.update_data(answers=data["answers"])
        await message.answer(f"📸 {len(photos)} ta rasm qabul qilindi. Yana yuboring yoki «Tayyor» ni bosing.", reply_markup=kb.done())


@router.message(Form.step, F.audio | F.voice | F.document)
async def music_answer(message: Message, state: FSMContext):
    data = await state.get_data()
    if current_step(data).kind != "music":
        return
    media = message.audio or message.voice or message.document
    mime = getattr(media, "mime_type", "") or ""
    if message.document and not mime.startswith("audio/"):
        await message.answer("Bu audio fayl emas. Iltimos, mp3 yuboring.")
        return
    if (media.file_size or 0) > MAX_FILE:
        await message.answer("Fayl juda katta (20 MB dan oshmasin).")
        return
    ext = "ogg" if message.voice else ("m4a" if "mp4" in mime else "mp3")
    path = await save_media(message.bot, media.file_id, ext)
    await message.answer("🎵 Musiqa qabul qilindi!")
    await answer_and_next(message, state, path)


@router.callback_query(Form.step, F.data == "done")
async def step_done(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    step = current_step(data)
    await cb.answer()
    await cb.message.edit_reply_markup(reply_markup=None)
    if step.kind == "photos":
        await answer_and_next(cb.message, state, data["answers"].get("photos", []))
    elif step.kind == "features":
        await cb.message.answer("⏳ Saytingizni yig'yapman...")
        await answer_and_next(cb.message, state, data["answers"]["features"])


@router.callback_query(Form.step, F.data.startswith("choice:"))
async def choice_answer(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    step = current_step(data)
    value = cb.data.split(":", 1)[1]
    if step.kind != "choice" or value not in step.options:
        return await cb.answer()
    await cb.answer()
    await cb.message.edit_text(f"{step.prompt} {step.options[value]}")
    await answer_and_next(cb.message, state, value)


@router.callback_query(Form.step, F.data.startswith("pal:"))
async def palette_answer(cb: CallbackQuery, state: FSMContext):
    key = cb.data.split(":", 1)[1]
    await cb.answer(PALETTES[key]["title"])
    await cb.message.edit_text(f"🎨 Tanlandi: {PALETTES[key]['title']}")
    await answer_and_next(cb.message, state, key)


@router.callback_query(Form.step, F.data.startswith("feat:"))
async def feature_toggle(cb: CallbackQuery, state: FSMContext):
    key = cb.data.split(":", 1)[1]
    data = await state.get_data()
    enabled = data["answers"]["features"]
    if key in enabled:
        enabled.remove(key)
    else:
        enabled.append(key)
    await state.update_data(answers=data["answers"])
    await cb.message.edit_reply_markup(reply_markup=kb.features(data["category"], enabled))
    await cb.answer()


# ---------------------------------------------------------------- mening saytlarim

@router.message(Command("mysites"))
@router.callback_query(F.data == "my")
async def my_sites(event: Message | CallbackQuery, state: FSMContext):
    message = event.message if isinstance(event, CallbackQuery) else event
    await state.clear()
    async with Session() as s:
        sites = (await s.execute(select(Site).where(Site.owner_id == event.from_user.id, Site.kind == "site")
                                 .order_by(Site.id.desc()).limit(10))).scalars().all()
    if not sites:
        await message.answer("Sizda hali sayt yo'q. Keling, birinchisini tayyorlaymiz! 👇", reply_markup=kb.main_menu())
    for site in sites:
        await message.answer(site_card(site), reply_markup=kb.site_actions(site))
    if isinstance(event, CallbackQuery):
        await event.answer()


@router.callback_query(F.data.startswith("site:"))
async def show_site(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    site = await load_site(int(cb.data.split(":")[1]), cb.from_user.id)
    if site:
        await cb.message.answer(site_card(site), reply_markup=kb.site_actions(site))
    await cb.answer()


@router.callback_query(F.data.startswith("guests:"))
async def guests(cb: CallbackQuery):
    site = await load_site(int(cb.data.split(":")[1]), cb.from_user.id)
    if not site:
        return await cb.answer()
    async with Session() as s:
        rows = (await s.execute(select(Rsvp).where(Rsvp.site_id == site.id).order_by(Rsvp.id))).scalars().all()
    if not rows:
        await cb.message.answer("Hali hech kim javob bermadi. Linkni mehmonlarga yuboring 💌")
        return await cb.answer()
    yes = [r for r in rows if r.attending]
    lines = [f"📋 <b>Mehmonlar</b>: {len(yes)} ta oila, jami {sum(r.guests for r in yes)} kishi keladi\n"]
    for r in rows:
        lines.append(f"{'✅' if r.attending else '❌'} {html.escape(r.name)}" + (f" — {r.guests} kishi" if r.attending else ""))
    await cb.message.answer("\n".join(lines)[:4000])
    await cb.answer()


# ---------------------------------------------------------------- tahrirlash

@router.callback_query(F.data.startswith("edit:"))
async def edit_start(cb: CallbackQuery, state: FSMContext):
    site = await load_site(int(cb.data.split(":")[1]), cb.from_user.id)
    if not site:
        return await cb.answer()
    if site.edits_used >= settings.max_edits:
        return await cb.answer("Bepul tahrirlar tugadi", show_alert=True)
    await state.clear()
    await state.set_state(Edit.waiting)
    await state.update_data(site_id=site.id)
    await cb.message.answer(
        "✏️ <b>Tahrirlash rejimi</b>\n\n"
        "Nimani o'zgartirishni o'z so'zingiz bilan yozing. Masalan:\n"
        "• «Fonni och havorang qil, matnni kattaroq qil»\n"
        "• «Tabrik matniga buvisini ham qo'sh»\n"
        "• «Sarlavhani 'Eng aziz onajonim' deb o'zgartir»\n"
        "• «Taymerni olib tashla, ikkinchi rasmni o'chir»\n\n"
        "📸 Yangi rasm qo'shish uchun shunchaki rasm yuboring.",
        reply_markup=kb.edit_mode(),
    )
    await cb.answer()


@router.message(Edit.waiting, F.text & ~F.text.startswith("/"))
async def edit_request(message: Message, state: FSMContext):
    site_id = (await state.get_data())["site_id"]
    site = await load_site(site_id, message.from_user.id)
    if not site:
        return await state.clear()
    if site.edits_used >= settings.max_edits:
        await state.clear()
        return await message.answer("Bepul tahrirlar soni tugadi 🙏", reply_markup=kb.site_actions(site))
    try:  # Mini App bilan umumiy soatlik AI limiti (Claude xarajati cheksiz o'smasin)
        from ..webapp import _rate_limit
        _rate_limit({"id": message.from_user.id})
    except Exception:
        return await message.answer("⏳ Juda ko'p so'rov. Birozdan so'ng qayta urinib ko'ring.", reply_markup=kb.edit_mode())
    wait = await message.answer("🪄 O'zgartiryapman, bir oz kuting...")
    await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)
    try:
        edit = ai.apply_catalog_edit if site.config.get("engine") == "catalog" else ai.apply_edit
        new_config, reply = await edit(site.config, message.text[:1500])
    except Exception:
        log.exception("AI tahrirda xato")
        return await wait.edit_text("😔 Hozir o'zgartirib bo'lmadi. Birozdan so'ng qayta urinib ko'ring.", reply_markup=kb.edit_mode())
    async with Session() as s:
        db_site = await s.get(Site, site.id)
        db_site.config = new_config
        db_site.edits_used += 1
        await s.commit()
        site = db_site
    left = settings.max_edits - site.edits_used
    await wait.edit_text(
        f"✅ {html.escape(reply)}\n\n🔗 {site.url}\n✏️ Qolgan tahrirlar: {left}\n\nYana nimadir o'zgartiramizmi? Yozing yoki tugating.",
        reply_markup=kb.edit_mode(),
    )


@router.message(Edit.waiting, F.photo)
async def edit_photo(message: Message, state: FSMContext):
    async with _locks[message.chat.id]:
        site_id = (await state.get_data())["site_id"]
        async with Session() as s:
            site = await s.get(Site, site_id)
            if not site or site.owner_id != message.from_user.id:
                return
            photos = list(site.config.get("photos", []))
            limit = photo_limit(site.config)
            if len(photos) >= limit:
                return await message.answer(f"Bu tarifda ko'pi bilan {limit} ta rasm bo'lishi mumkin.")
            photos.append(await save_media(message.bot, message.photo[-1].file_id, "jpg"))
            cfg = dict(site.config, photos=photos)
            if "features" in cfg:
                cfg["features"] = dict(cfg["features"], gallery=True)
            site.config = cfg
            await s.commit()
    await message.answer(f"📸 Rasm qo'shildi (jami {len(photos)} ta). Bu tahrir hisobiga kirmaydi.", reply_markup=kb.edit_mode())


@router.callback_query(F.data == "edit_done")
async def edit_done(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    await state.clear()
    site = await load_site(data.get("site_id", 0), cb.from_user.id)
    if site:
        await cb.message.answer(site_card(site), reply_markup=kb.site_actions(site))
    await cb.answer()


# ---------------------------------------------------------------- to'lov

@router.callback_query(F.data.startswith("buy:"))
async def buy(cb: CallbackQuery):
    site = await load_site(int(cb.data.split(":")[1]), cb.from_user.id)
    if not site:
        return await cb.answer()
    if not site_price(site.config):  # bepul tarif — to'lov o'rniga shartlar tekshiriladi
        from .money import site_free
        return await site_free(cb, site.id)
    async with Session() as s:
        u = await s.get(User, cb.from_user.id)
    balance = u.balance if u else 0
    await cb.message.answer(
        f"💳 <b>To'lov: {kb.money(site_price(site.config))}</b>\n{site_title(site.config)}\n\n"
        "«Click orqali to'lash» tugmasini bosing. To'lov o'tishi bilan toza link avtomatik sizga yuboriladi ✨"
        + (f"\n\n💰 Balansingiz: {kb.money(balance)}" if balance else ""),
        reply_markup=kb.pay(site, balance),
    )
    await cb.answer()


@router.callback_query(F.data.startswith("paid:"))
async def paid(cb: CallbackQuery, state: FSMContext):
    """Eski xabarlardagi «To'ladim» tugmasi: chek endi qabul qilinmaydi, faqat Click."""
    await state.clear()
    await cb.answer(tr(await videobot.user_lang(cb.from_user.id), "bot.receipt_off"), show_alert=True)


@router.message(Pay.receipt)
async def receipt_wrong(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(tr(await videobot.user_lang(message.from_user.id), "bot.receipt_off"))


@router.callback_query(F.data.startswith(("approve:", "reject:")))
async def admin_decision(cb: CallbackQuery):
    if cb.from_user.id not in settings.admins:
        return await cb.answer("Ruxsat yo'q", show_alert=True)
    action, site_id = cb.data.split(":")
    async with Session() as s:
        site = await s.get(Site, int(site_id))
        if not site:
            return await cb.answer("Topilmadi")
        if site.status == "paid":
            return await cb.answer("Allaqachon tasdiqlangan")
        site.status = "paid" if action == "approve" else "draft"
        await s.commit()
    if action == "approve":
        await cb.bot.send_message(
            site.owner_id,
            "🎉 <b>To'lov tasdiqlandi!</b>\n\n"
            f"Mana sizning saytingiz:\n{site.url}\n\n"
            "Linkni nusxalab, yaqiningizga yuboring 💌 U birinchi marta ochganda sizga xabar beramiz 👀",
            reply_markup=kb.site_actions(site),
        )
        await cb.message.edit_text(cb.message.html_text + "\n\n✅ <b>Tasdiqlandi</b>")
    else:
        await cb.bot.send_message(
            site.owner_id,
            "😔 To'lov tasdiqlanmadi. Agar to'lagan bo'lsangiz, chekni qayta yuboring yoki administratorga yozing.",
            reply_markup=kb.site_actions(site),
        )
        await cb.message.edit_text(cb.message.html_text + "\n\n❌ <b>Rad etildi</b>")
    await cb.answer()


# «📅 Yaqinlarim» bo'limi alohida faylda
from .admin import router as admin_router  # noqa: E402
from .money import router as money_router  # noqa: E402
from .people import router as people_router  # noqa: E402
from .surprise import router as surprise_router  # noqa: E402
from .videos import router as videos_router  # noqa: E402

router.include_router(people_router)
router.include_router(surprise_router)
router.include_router(money_router)
router.include_router(videos_router)
router.include_router(admin_router)
