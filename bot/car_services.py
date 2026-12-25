"""خدمات قسم السيارات: النص، المراجعة، الاعتماد، النشر، المطابقة، الانتهاء، الإحصائيات"""
import asyncio
import hashlib
import logging
from datetime import timedelta

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto
from sqlalchemy import and_, func, select

from .config import config
from .db import Car, CarMatch, CarRequest, CarSearchLog, Session, Showroom, User
from .keyboards import car_buttons, car_review_kb
from .utils import contact_html, fmt_num, fmt_price, fmt_range, h, norm_text

log = logging.getLogger(__name__)


def _now():
    from .services import now
    return now()


def is_featured(c: Car) -> bool:
    return bool(c.featured_until and c.featured_until > _now())


def car_title(c: Car) -> str:
    return f"{c.make} {c.model} {c.year}".strip()


def car_fingerprint(c: Car) -> str:
    raw = f"{norm_text(c.make)}|{norm_text(c.model)}|{c.year}|{c.mileage or 0}|{int(c.price or 0)}|{norm_text(c.city)}"
    return hashlib.sha1(raw.encode()).hexdigest()


def car_text(c: Car, showroom: Showroom | None = None, with_contact: bool = False, for_group: bool = False) -> str:
    from .services import deep_link
    title = f"🚗 <b>{h(car_title(c))} للبيع</b>"
    if is_featured(c):
        title = "⭐ <b>سيارة مميزة</b>\n" + title
    lines = [title, "", f"📍 {h(c.city)}"]
    if c.mileage is not None:
        lines.append(f"🛣 الممشى: {fmt_num(c.mileage)} كم")
    if c.transmission:
        lines.append(f"⚙️ القير: {h(c.transmission)}")
    if c.condition:
        lines.append(f"✨ الحالة: {h(c.condition)}")
    lines.append(f"💰 السعر: {fmt_price(c.price)}" if c.price else "💰 السعر: على السوم")
    if c.description:
        lines += ["", f"📝 {h(c.description)}"]
    if showroom:
        lines += ["", f"🏬 معرض: {h(showroom.name)} ✔️"]
    if with_contact:
        lines.append(f"📞 التواصل: {contact_html(c.contact)}")
    lines.append(f"\n🔖 رقم إعلان السيارة: {c.id}")
    if for_group and config.bot_username:
        lines.append(f'👈 <a href="{deep_link(f"c_{c.id}")}">التفاصيل والتواصل عبر البوت</a>')
    lines.append(f"#سيارات #{h(c.make).replace(' ', '_')} #{h(c.city).replace(' ', '_')}")
    return "\n".join(lines)[:1024]


async def get_showroom(session, c: Car) -> Showroom | None:
    if not c.showroom_id:
        return None
    return await session.get(Showroom, c.showroom_id)


async def send_car(bot: Bot, chat_id: int, c: Car, showroom: Showroom | None = None,
                   reply_markup=None, header: str = "") -> None:
    text = (header + "\n\n" if header else "") + car_text(c, showroom)
    markup = reply_markup if reply_markup is not None else car_buttons(c)
    if c.photos:
        if len(c.photos) == 1:
            await bot.send_photo(chat_id, c.photos[0]["id"], caption=text[:1024], reply_markup=markup)
        else:
            media = [InputMediaPhoto(media=x["id"], caption=text[:1024] if i == 0 else None)
                     for i, x in enumerate(c.photos[:10])]
            await bot.send_media_group(chat_id, media)
            await bot.send_message(chat_id, f"⬆️ إعلان سيارة رقم {c.id}", reply_markup=markup)
    else:
        await bot.send_message(chat_id, text, reply_markup=markup)


def review_targets() -> list[int]:
    return [config.review_chat_id] if config.review_chat_id else list(config.admin_ids)


# ---------------- المراجعة ----------------

async def find_duplicate(session, c: Car) -> Car | None:
    since = _now() - timedelta(days=60)
    q = select(Car).where(Car.id != c.id, Car.status.in_(["pending", "approved"]),
                          Car.created_at >= since, Car.fingerprint == c.fingerprint).limit(1)
    dup = (await session.execute(q)).scalar_one_or_none()
    if dup:
        return dup
    uids = {x["u"] for x in (c.photos or [])}
    if uids:
        q = select(Car).where(Car.id != c.id, Car.status.in_(["pending", "approved"]),
                              Car.created_at >= since).order_by(Car.id.desc()).limit(500)
        for other in (await session.execute(q)).scalars():
            if uids & {x["u"] for x in (other.photos or [])}:
                return other
    return None


async def send_for_review(bot: Bot, c: Car) -> None:
    async with Session() as s:
        showroom = await get_showroom(s, c)
        owner = await s.get(User, c.owner_id)
    who = f"👤 المعلن: {h(owner.full_name if owner else '')} "
    if owner and owner.username:
        who += f"@{h(owner.username)} "
    who += f"(<code>{c.owner_id}</code>)"
    header = "🆕 <b>سيارة جديدة بانتظار المراجعة</b>\n" + who
    if c.duplicate_of:
        header += f"\n⚠️ <b>يحتمل أنها مكررة لإعلان السيارة رقم {c.duplicate_of}</b>"
    header += f"\n📞 {contact_html(c.contact)}"
    for chat in review_targets():
        try:
            await send_car(bot, chat, c, showroom, reply_markup=car_review_kb(c.id), header=header)
        except TelegramAPIError as e:
            log.warning("car review send failed to %s: %s", chat, e)


async def approve_car(bot: Bot, cid: int, featured: bool = False) -> Car | None:
    async with Session() as s:
        c = await s.get(Car, cid)
        if not c or c.status != "pending":
            return None
        c.status = "approved"
        c.approved_at = _now()
        c.expires_at = _now() + timedelta(days=config.listing_days)
        c.publish_requested = True
        if featured:
            c.featured_until = _now() + timedelta(days=config.featured_days)
        await s.commit()
    try:
        await bot.send_message(
            c.owner_id,
            f"🎉 تم اعتماد إعلان سيارتك رقم {c.id} وبينشر في القروب خلال دقائق.\n"
            f"مدة الإعلان {config.listing_days} يوم، وتقدر تقفله من «📋 سياراتي» إذا انباعت.",
        )
    except TelegramAPIError:
        pass
    await match_car(bot, c)
    return c


async def reject_car(bot: Bot, cid: int, reason: str) -> Car | None:
    async with Session() as s:
        c = await s.get(Car, cid)
        if not c or c.status != "pending":
            return None
        c.status = "rejected"
        c.reject_reason = reason
        await s.commit()
    try:
        await bot.send_message(
            c.owner_id,
            f"❌ للأسف ما تم اعتماد إعلان سيارتك رقم {c.id}.\nالسبب: {h(reason)}\n\nتقدر تعدّل وتضيفه من جديد.",
        )
    except TelegramAPIError:
        pass
    return c


# ---------------- النشر في القروب ----------------

async def publish_car(bot: Bot, c: Car) -> list[int]:
    if not config.group_chat_id:
        return []
    async with Session() as s:
        showroom = await get_showroom(s, c)
    text = car_text(c, showroom, for_group=True)
    if c.photos:
        if len(c.photos) == 1:
            m = await bot.send_photo(config.group_chat_id, c.photos[0]["id"], caption=text)
            return [m.message_id]
        media = [InputMediaPhoto(media=x["id"], caption=text if i == 0 else None) for i, x in enumerate(c.photos[:10])]
        msgs = await bot.send_media_group(config.group_chat_id, media)
        return [m.message_id for m in msgs]
    m = await bot.send_message(config.group_chat_id, text, disable_web_page_preview=True)
    return [m.message_id]


async def delete_car_messages(bot: Bot, c: Car) -> None:
    if not config.group_chat_id or not c.group_message_ids:
        return
    for mid in c.group_message_ids:
        try:
            await bot.delete_message(config.group_chat_id, mid)
        except TelegramAPIError:
            pass


async def next_car_to_publish() -> Car | None:
    async with Session() as s:
        q = (select(Car).where(Car.status == "approved", Car.publish_requested.is_(True))
             .order_by(Car.featured_until.desc().nulls_last(), Car.approved_at).limit(1))
        return (await s.execute(q)).scalar_one_or_none()


async def publish_one(bot: Bot, c: Car) -> None:
    if c.group_message_ids and config.delete_expired_from_group:
        await delete_car_messages(bot, c)
    ids = await publish_car(bot, c)
    async with Session() as s:
        c2 = await s.get(Car, c.id)
        c2.publish_requested = False
        c2.published_at = _now()
        if ids:
            c2.group_message_ids = ids
        await s.commit()


# ---------------- المطابقة ----------------

def request_matches(r: CarRequest, c: Car) -> bool:
    if r.city and r.city != c.city:
        return False
    if r.make and norm_text(r.make) != norm_text(c.make):
        return False
    if r.model:
        a, b = norm_text(r.model), norm_text(c.model)
        if a not in b and b not in a:
            return False
    if r.min_year and c.year < r.min_year:
        return False
    if r.max_year and c.year > r.max_year:
        return False
    if c.price and r.min_price and c.price < r.min_price:
        return False
    if c.price and r.max_price and c.price > r.max_price:
        return False
    if r.transmission and c.transmission and r.transmission != c.transmission:
        return False
    return True


async def match_car(bot: Bot, c: Car) -> int:
    sent = 0
    async with Session() as s:
        q = select(CarRequest).where(CarRequest.active.is_(True), CarRequest.user_id != c.owner_id)
        reqs = [r for r in (await s.execute(q)).scalars() if request_matches(r, c)]
        showroom = await get_showroom(s, c)
        for r in reqs:
            exists = await s.scalar(select(CarMatch.id).where(CarMatch.request_id == r.id, CarMatch.car_id == c.id))
            if exists:
                continue
            s.add(CarMatch(request_id=r.id, car_id=c.id))
            await s.commit()
            try:
                await send_car(bot, r.user_id, c, showroom, header=f"🔔 <b>سيارة جديدة تطابق طلبك رقم {r.id}</b>")
                sent += 1
            except TelegramForbiddenError:
                pass
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
            except TelegramAPIError as e:
                log.warning("car match alert failed: %s", e)
            await asyncio.sleep(0.05)
    if sent:
        try:
            await bot.send_message(c.owner_id, f"🔔 إعلان سيارتك رقم {c.id} وصل لـ {sent} شخص عندهم طلب مطابق.")
        except TelegramAPIError:
            pass
    return sent


def car_filter(city=None, make=None, min_price=None, max_price=None, min_year=None, max_year=None,
               transmission=None):
    conds = [Car.status == "approved"]
    if city:
        conds.append(Car.city == city)
    if make:
        conds.append(Car.make == make)
    if min_price:
        conds.append(Car.price >= min_price)
    if max_price:
        conds.append(Car.price <= max_price)
    if min_year:
        conds.append(Car.year >= min_year)
    if max_year:
        conds.append(Car.year <= max_year)
    if transmission:
        conds.append(Car.transmission == transmission)
    return and_(*conds)


def year_range(a, b) -> str:
    if a and b:
        return f"من {a} إلى {b}"
    if a:
        return f"{a} فأحدث"
    if b:
        return f"حتى {b}"
    return "أي موديل"


def request_summary(r: CarRequest) -> str:
    what = " ".join(x for x in (r.make or "أي ماركة", r.model or "") if x)
    return (
        f"🔖 طلب سيارة رقم {r.id} {'🟢' if r.active else '⚪️'}\n"
        f"🚗 {h(what)}\n"
        f"📍 {h(r.city or 'كل المدن')}\n"
        f"📅 الموديل: {year_range(r.min_year, r.max_year)}\n"
        f"💰 {fmt_range(r.min_price, r.max_price, money=True)}"
        + (f"\n⚙️ {h(r.transmission)}" if r.transmission else "")
    )


# ---------------- الانتهاء التلقائي ----------------

async def expire_cars(bot: Bot) -> None:
    async with Session() as s:
        q = select(Car).where(Car.status == "approved", Car.expires_at < _now())
        expired = list((await s.execute(q)).scalars())
        for c in expired:
            c.status = "expired"
            c.publish_requested = False
        await s.commit()
    for c in expired:
        if config.delete_expired_from_group:
            await delete_car_messages(bot, c)
        try:
            kb = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="♻️ تجديد الإعلان", callback_data=f"cmrenew:{c.id}"),
                InlineKeyboardButton(text="🔒 انباعت", callback_data=f"cmclose:{c.id}"),
            ]])
            await bot.send_message(c.owner_id, f"⌛ انتهت مدة إعلان سيارتك رقم {c.id}. السيارة للحين متوفرة؟", reply_markup=kb)
        except TelegramAPIError:
            pass


# ---------------- الإحصائيات ----------------

async def stats_text() -> str:
    week = _now() - timedelta(days=7)
    async with Session() as s:
        by_status = dict((await s.execute(select(Car.status, func.count()).group_by(Car.status))).all())
        new_cars = await s.scalar(select(func.count(Car.id)).where(Car.created_at >= week))
        reqs = await s.scalar(select(func.count(CarRequest.id)).where(CarRequest.active.is_(True)))
        matches = await s.scalar(select(func.count(CarMatch.id)))
        showrooms = await s.scalar(select(func.count(Showroom.id)).where(Showroom.status == "approved"))
        searches = await s.scalar(select(func.count(CarSearchLog.id)).where(CarSearchLog.created_at >= week))

        async def top(col, model, where=None, n=5):
            q = select(col, func.count().label("c")).where(col.is_not(None))
            if where is not None:
                q = q.where(where)
            q = q.group_by(col).order_by(func.count().desc()).limit(n)
            return (await s.execute(q.select_from(model))).all()

        top_search_makes = await top(CarSearchLog.make, CarSearchLog)
        top_search_cities = await top(CarSearchLog.city, CarSearchLog)
        top_req_makes = await top(CarRequest.make, CarRequest)
        top_car_makes = await top(Car.make, Car, Car.status == "approved")
        top_car_cities = await top(Car.city, Car, Car.status == "approved")

    def fmt(rows):
        return "\n".join(f"  • {h(k)}: {c}" for k, c in rows) or "  • لا يوجد"

    return (
        "🚗 <b>إحصائيات قسم السيارات</b>\n\n"
        f"🚗 السيارات المنشورة: {by_status.get('approved', 0)}\n"
        f"⏳ قيد المراجعة: {by_status.get('pending', 0)}\n"
        f"❌ مرفوضة: {by_status.get('rejected', 0)} | ⌛ منتهية: {by_status.get('expired', 0)} | 🔒 مباعة: {by_status.get('closed', 0)}\n"
        f"🆕 سيارات جديدة هالأسبوع: {new_cars}\n"
        f"🔔 طلبات السيارات النشطة: {reqs}\n"
        f"🤝 مطابقات أرسلت: {matches}\n"
        f"🏬 معارض معتمدة: {showrooms}\n"
        f"🔎 عمليات بحث هالأسبوع: {searches}\n\n"
        f"🔎 <b>أكثر الماركات بحثاً:</b>\n{fmt(top_search_makes)}\n\n"
        f"📝 <b>أكثر الماركات في الطلبات:</b>\n{fmt(top_req_makes)}\n\n"
        f"📍 <b>أكثر المدن بحثاً:</b>\n{fmt(top_search_cities)}\n\n"
        f"🚗 <b>الماركات الأكثر عروضاً:</b>\n{fmt(top_car_makes)}\n\n"
        f"🏙 <b>المدن الأكثر عروضاً:</b>\n{fmt(top_car_cities)}"
    )
