"""Bepul rejim: narxi 0 qilib qo'yilgan sayt tariflari va video — kanal obunasi, do'st taklifi va kunlik limit bilan.

Shartlar admin paneldagi «Narxlar» → «Bepul rejim» da (app/pricing.py: clean_free): obuna kanali, kuniga nechta bepul
sayt va video, bepul olish uchun nechta do'st taklif qilish kerak (0 — shart emas). Do'st hisoblanadi: «ref_<id>»
havolasi bilan kelib, botda START bosgan yangi foydalanuvchi (billing.apply_referral). Shart bir marta bajariladi —
yetarli do'st taklif qilgan odamga bepul rejim doim ochiq, faqat kunlik limit bor.
"""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .billing import day_start_utc, lock_user
from .config import settings
from .db import Event, Site, User

SITE_EVENT = "site_free"  # bepul faollashtirilgan sayt (kunlik limit shu hodisalar bo'yicha sanaladi)


def ref_link(uid: int) -> str:
    return f"https://t.me/{settings.bot_username}?start=ref_{uid}"


async def invited(s: AsyncSession, uid: int) -> int:
    return await s.scalar(select(func.count()).select_from(User).where(User.ref == f"ref_{uid}")) or 0


async def refs_state(s: AsyncSession, uid: int) -> dict:
    """Do'st sharti: {"need", "have", "ok"}. Shart o'chiq bo'lsa (0) — doim ok."""
    need = settings.free_refs
    have = await invited(s, uid) if need > 0 else 0
    return {"need": need, "have": have, "ok": have >= need}


async def sites_today(s: AsyncSession, uid: int) -> int:
    return await s.scalar(select(func.count()).select_from(Event).where(
        Event.user_id == uid, Event.kind == SITE_EVENT, Event.created_at >= day_start_utc())) or 0


async def activate_site(s: AsyncSession, site: Site, bot=None) -> dict | None:
    """Narxi 0 bo'lgan saytni bepul faollashtiradi (commit chaqiruvchida). Shart bajarilmasa — sabab:
    need_ref (do'st), need_sub (kanal), daily_limit (bugungi bepul saytlar tugagan); bajarilsa None."""
    uid = site.owner_id
    await lock_user(s, uid)  # bir vaqtda ikki marta bosilsa ham kunlik limitdan oshmasin
    refs = await refs_state(s, uid)
    if not refs["ok"]:
        return {"code": "need_ref", "have": refs["have"], "need": refs["need"], "link": ref_link(uid)}
    if bot and settings.channel_username:
        from .videobot import is_subscribed
        if not await is_subscribed(bot, uid):
            return {"code": "need_sub", "channel": settings.channel_link, "channels": settings.channel_links}
    limit = settings.free_sites_per_day
    if await sites_today(s, uid) >= limit:
        return {"code": "daily_limit", "what": "sites", "limit": limit}
    site.status = "paid"
    site.config = {**(site.config or {}), "free": True}
    user = await s.get(User, uid)
    s.add(Event(user_id=uid, kind=SITE_EVENT, src=((user.ref if user else "") or "")[:32], ref=f"site:{site.id}"[:24], num=0))
    return None
