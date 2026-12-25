import asyncio
import logging
from datetime import datetime, timedelta

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto
from sqlalchemy import and_, func, or_, select

from . import constants as C
from .config import config
from .db import BuyerRequest, Match, Office, Property, SearchLog, Session, User
from .keyboards import property_buttons, review_kb
from .utils import contact_html, fmt_num, fmt_price, fmt_range, h, norm_text

log = logging.getLogger(__name__)


def now() -> datetime:
    return datetime.utcnow()


def is_featured(p: Property) -> bool:
    return bool(p.featured_until and p.featured_until > now())


def deep_link(payload: str) -> str:
    return f"https://t.me/{config.bot_username}?start={payload}"


def property_text(p: Property, office: Office | None = None, with_contact: bool = False,
                  for_group: bool = False) -> str:
    title = f"{C.DEAL_ICON[p.deal]} <b>{h(p.ptype)} {C.DEALS[p.deal]}</b>"
    if is_featured(p):
        title = "⭐ <b>عقار مميز</b>\n" + title
    lines = [
        title,
        "",
        f"📍 {h(p.city)}" + (f" - {h(p.district)}" if p.district else ""),
    ]
    if p.area:
        lines.append(f"📐 المساحة: {fmt_num(p.area)} م²")
    if p.price:
        lines.append(f"💰 السعر: {fmt_price(p.price)}" + (" (سنوي)" if p.deal == "rent" else ""))
    else:
        lines.append("💰 السعر: على السوم")
    if p.rooms:
        lines.append(f"🛏 الغرف: {p.rooms}")
    if p.facade:
        lines.append(f"🧭 الواجهة: {h(p.facade)}")
    if p.description:
        lines += ["", f"📝 {h(p.description)}"]
    if office:
        badge = "🏢 مكتب" if office.kind == "office" else "🤝 مسوق"
        lines += ["", f"{badge}: {h(office.name)} ✔️"]
    if p.ad_license:
        lines.append(f"🪪 رقم ترخيص الإعلان: {h(p.ad_license)}")
    if with_contact:
        lines.append(f"📞 التواصل: {contact_html(p.contact)}")
    lines.append(f"\n🔖 رقم الإعلان: {p.id}")
    if for_group and config.bot_username:
        lines.append(f'👈 <a href="{deep_link(f"p_{p.id}")}">التفاصيل والتواصل عبر البوت</a>')
    lines.append(f"#{h(p.city).replace(' ', '_')} #{h(p.ptype).replace(' ', '_')} #{C.DEALS[p.deal].replace(' ', '_')}")
    return "\n".join(lines)[:1024]


async def get_office(session, p: Property) -> Office | None:
    if not p.office_id:
        return None
    return await session.get(Office, p.office_id)


async def send_property(bot: Bot, chat_id: int, p: Property, office: Office | None = None,
                        reply_markup=None, header: str = "") -> None:
    text = (header + "\n\n" if header else "") + property_text(p, office)
    markup = reply_markup if reply_markup is not None else property_buttons(p)
    if p.photos:
        if len(p.photos) == 1:
            await bot.send_photo(chat_id, p.photos[0]["id"], caption=text[:1024], reply_markup=markup)
        else:
            media = [InputMediaPhoto(media=x["id"], caption=text[:1024] if i == 0 else None)
                     for i, x in enumerate(p.photos[:10])]
            await bot.send_media_group(chat_id, media)
            await bot.send_message(chat_id, f"⬆️ إعلان رقم {p.id}", reply_markup=markup)
    else:
        await bot.send_message(chat_id, text, reply_markup=markup)


# ---------------- المراجعة ----------------

async def find_duplicate(session, p: Property) -> Property | None:
    since = now() - timedelta(days=60)
    q = select(Property).where(
        Property.id != p.id,
        Property.status.in_(["pending", "approved"]),
        Property.created_at >= since,
        Property.fingerprint == p.fingerprint,
    ).limit(1)
    dup = (await session.execute(q)).scalar_one_or_none()
    if dup:
        return dup
    # نفس الصورة بالضبط مستخدمة في إعلان آخر
    uids = {x["u"] for x in (p.photos or [])}
    if uids:
        q = select(Property).where(
            Property.id != p.id,
            Property.status.in_(["pending", "approved"]),
            Property.created_at >= since,
            Property.city == p.city,
        ).order_by(Property.id.desc()).limit(500)
        for other in (await session.execute(q)).scalars():
            if uids & {x["u"] for x in (other.photos or [])}:
                return other
    return None


async def send_for_review(bot: Bot, p: Property) -> None:
    async with Session() as s:
        office = await get_office(s, p)
        owner = await s.get(User, p.owner_id)
    who = f"👤 المعلن: {h(owner.full_name if owner else '')} "
    if owner and owner.username:
        who += f"@{h(owner.username)} "
    who += f"(<code>{p.owner_id}</code>)"
    header = "🆕 <b>عقار جديد بانتظار المراجعة</b>\n" + who
    if p.duplicate_of:
        header += f"\n⚠️ <b>يحتمل أنه مكرر للإعلان رقم {p.duplicate_of}</b>"
    header += f"\n📞 {contact_html(p.contact)}"
    targets = [config.review_chat_id] if config.review_chat_id else list(config.admin_ids)
    for chat in targets:
        try:
            await send_property(bot, chat, p, office, reply_markup=review_kb(p.id), header=header)
            if p.lat is not None:
                await bot.send_location(chat, p.lat, p.lon)
        except TelegramAPIError as e:
            log.warning("review send failed to %s: %s", chat, e)


async def approve_property(bot: Bot, pid: int, featured: bool = False) -> Property | None:
    async with Session() as s:
        p = await s.get(Property, pid)
        if not p or p.status != "pending":
            return None
        p.status = "approved"
        p.approved_at = now()
        p.expires_at = now() + timedelta(days=config.listing_days)
        p.publish_requested = True
        if featured:
            p.featured_until = now() + timedelta(days=config.featured_days)
        await s.commit()
    try:
        await bot.send_message(
            p.owner_id,
            f"🎉 تم اعتماد إعلانك رقم {p.id} وبينشر في القروب خلال دقائق.\n"
            f"مدة الإعلان {config.listing_days} يوم، وتقدر تقفله من «{C.BTN_MY_PROPS}» إذا انباع.",
        )
    except TelegramAPIError:
        pass
    await match_property(bot, p)
    return p


async def reject_property(bot: Bot, pid: int, reason: str) -> Property | None:
    async with Session() as s:
        p = await s.get(Property, pid)
        if not p or p.status != "pending":
            return None
        p.status = "rejected"
        p.reject_reason = reason
        await s.commit()
    try:
        await bot.send_message(
            p.owner_id,
            f"❌ للأسف ما تم اعتماد إعلانك رقم {p.id}.\nالسبب: {h(reason)}\n\nتقدر تعدّل وتضيفه من جديد.",
        )
    except TelegramAPIError:
        pass
    return p


# ---------------- النشر في القروب ----------------

async def publish_to_group(bot: Bot, p: Property) -> list[int]:
    if not config.group_chat_id:
        return []
    async with Session() as s:
        office = await get_office(s, p)
    text = property_text(p, office, for_group=True)
    ids: list[int] = []
    if p.photos:
        if len(p.photos) == 1:
            m = await bot.send_photo(config.group_chat_id, p.photos[0]["id"], caption=text)
            ids = [m.message_id]
        else:
            media = [InputMediaPhoto(media=x["id"], caption=text if i == 0 else None)
                     for i, x in enumerate(p.photos[:10])]
            msgs = await bot.send_media_group(config.group_chat_id, media)
            ids = [m.message_id for m in msgs]
    else:
        m = await bot.send_message(config.group_chat_id, text, disable_web_page_preview=True)
        ids = [m.message_id]
    if p.pinned_until and p.pinned_until > now() and ids:
        try:
            await bot.pin_chat_message(config.group_chat_id, ids[0], disable_notification=True)
        except TelegramAPIError as e:
            log.warning("pin failed: %s", e)
    return ids


async def delete_group_messages(bot: Bot, p: Property) -> None:
    if not config.group_chat_id or not p.group_message_ids:
        return
    for mid in p.group_message_ids:
        try:
            await bot.delete_message(config.group_chat_id, mid)
        except TelegramAPIError:
            pass


def _queue_key(x) -> tuple:
    featured = bool(x.featured_until and x.featured_until > now())
    return (0 if featured else 1, x.approved_at or now())


async def publish_loop(bot: Bot) -> None:
    """طابور النشر: ينشر إعلان واحد كل PUBLISH_INTERVAL_SECONDS، والمميز أولاً"""
    while True:
        try:
            async with Session() as s:
                q = (
                    select(Property)
                    .where(Property.status == "approved", Property.publish_requested.is_(True))
                    .order_by(Property.featured_until.desc().nulls_last(), Property.approved_at)
                    .limit(1)
                )
                p = (await s.execute(q)).scalar_one_or_none()
            # السيارات تنزل في نفس القروب وبنفس الطابور: المميز أولاً ثم الأقدم اعتماداً
            from . import car_services
            c = await car_services.next_car_to_publish()
            if c and (not p or _queue_key(c) < _queue_key(p)):
                await car_services.publish_one(bot, c)
                await asyncio.sleep(max(config.publish_interval, 3))
                continue
            if p:
                if p.group_message_ids and config.delete_expired_from_group:
                    await delete_group_messages(bot, p)  # عند الرفع نحذف القديم
                ids = await publish_to_group(bot, p)
                async with Session() as s:
                    p2 = await s.get(Property, p.id)
                    p2.publish_requested = False
                    p2.published_at = now()
                    if ids:
                        p2.group_message_ids = ids
                    await s.commit()
                await asyncio.sleep(max(config.publish_interval, 3))
                continue
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
        except Exception:
            log.exception("publish loop error")
        await asyncio.sleep(10)


# ---------------- المطابقة والتنبيهات ----------------

def request_matches(r: BuyerRequest, p: Property) -> bool:
    if r.deal != p.deal or r.city != p.city:
        return False
    if r.ptype and r.ptype != p.ptype:
        return False
    if r.district:
        a, b = norm_text(r.district), norm_text(p.district)
        if a not in b and b not in a:
            return False
    # السعر أو المساحة الغير محددة ما تستبعد العقار
    if p.price and r.min_price and p.price < r.min_price:
        return False
    if p.price and r.max_price and p.price > r.max_price:
        return False
    if p.area and r.min_area and p.area < r.min_area:
        return False
    if p.area and r.max_area and p.area > r.max_area:
        return False
    if r.min_rooms and (p.rooms or 0) < r.min_rooms:
        return False
    return True


async def match_property(bot: Bot, p: Property) -> int:
    """عند اعتماد عقار: نبحث عن الطلبات المطابقة ونرسل تنبيه"""
    sent = 0
    async with Session() as s:
        q = select(BuyerRequest).where(
            BuyerRequest.active.is_(True),
            BuyerRequest.deal == p.deal,
            BuyerRequest.city == p.city,
            BuyerRequest.user_id != p.owner_id,
        )
        reqs = [r for r in (await s.execute(q)).scalars() if request_matches(r, p)]
        office = await get_office(s, p)
        for r in reqs:
            exists = await s.scalar(select(Match.id).where(Match.request_id == r.id, Match.property_id == p.id))
            if exists:
                continue
            s.add(Match(request_id=r.id, property_id=p.id))
            await s.commit()
            try:
                await send_property(bot, r.user_id, p, office,
                                    header=f"🔔 <b>عقار جديد يطابق طلبك رقم {r.id}</b>")
                sent += 1
            except TelegramForbiddenError:
                pass
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
            except TelegramAPIError as e:
                log.warning("match alert failed: %s", e)
            await asyncio.sleep(0.05)
    if sent:
        try:
            await bot.send_message(p.owner_id, f"🔔 إعلانك رقم {p.id} وصل لـ {sent} شخص عندهم طلب مطابق.")
        except TelegramAPIError:
            pass
    return sent


def property_filter(deal=None, city=None, ptype=None, district=None, min_price=None, max_price=None,
                    min_area=None, max_area=None, min_rooms=None):
    conds = [Property.status == "approved"]
    if deal:
        conds.append(Property.deal == deal)
    if city:
        conds.append(Property.city == city)
    if ptype:
        conds.append(Property.ptype == ptype)
    if district:
        conds.append(Property.district.contains(district.strip()))
    if min_price:
        conds.append(Property.price >= min_price)
    if max_price:
        conds.append(Property.price <= max_price)
    if min_area:
        conds.append(Property.area >= min_area)
    if max_area:
        conds.append(Property.area <= max_area)
    if min_rooms:
        conds.append(Property.rooms >= min_rooms)
    return and_(*conds)


def request_summary(r: BuyerRequest) -> str:
    return (
        f"🔖 طلب رقم {r.id} {'🟢' if r.active else '⚪️'}\n"
        f"{C.DEAL_ICON[r.deal]} {h(r.ptype or 'أي نوع')} {C.DEALS[r.deal]}\n"
        f"📍 {h(r.city)}" + (f" - {h(r.district)}" if r.district else "") + "\n"
        f"💰 {fmt_range(r.min_price, r.max_price, money=True)}\n"
        f"📐 {fmt_range(r.min_area, r.max_area, unit=' م²')}"
        + (f"\n🛏 {r.min_rooms} غرف فأكثر" if r.min_rooms else "")
    )


# ---------------- الانتهاء التلقائي ----------------

async def expiry_loop(bot: Bot) -> None:
    while True:
        try:
            async with Session() as s:
                q = select(Property).where(Property.status == "approved", Property.expires_at < now())
                expired = list((await s.execute(q)).scalars())
                for p in expired:
                    p.status = "expired"
                    p.publish_requested = False
                await s.commit()
            for p in expired:
                if config.delete_expired_from_group:
                    await delete_group_messages(bot, p)
                try:
                    kb = InlineKeyboardMarkup(inline_keyboard=[[
                        InlineKeyboardButton(text="♻️ تجديد الإعلان", callback_data=f"mrenew:{p.id}"),
                        InlineKeyboardButton(text="🔒 انباع/تأجر", callback_data=f"mclose:{p.id}"),
                    ]])
                    await bot.send_message(p.owner_id, f"⌛ انتهت مدة إعلانك رقم {p.id}. العقار للحين متوفر؟", reply_markup=kb)
                except TelegramAPIError:
                    pass
            from . import car_services
            await car_services.expire_cars(bot)
            # انتهاء التمييز والتثبيت
            async with Session() as s:
                q = select(Property).where(Property.pinned_until.is_not(None), Property.pinned_until < now())
                for p in list((await s.execute(q)).scalars()):
                    p.pinned_until = None
                    if config.group_chat_id and p.group_message_ids:
                        try:
                            await bot.unpin_chat_message(config.group_chat_id, message_id=p.group_message_ids[0])
                        except TelegramAPIError:
                            pass
                await s.commit()
        except Exception:
            log.exception("expiry loop error")
        await asyncio.sleep(1800)


# ---------------- الإحصائيات ----------------

async def stats_text() -> str:
    async with Session() as s:
        users = await s.scalar(select(func.count(User.id)))
        week = now() - timedelta(days=7)
        new_users = await s.scalar(select(func.count(User.id)).where(User.created_at >= week))
        by_status = dict((await s.execute(select(Property.status, func.count()).group_by(Property.status))).all())
        new_props = await s.scalar(select(func.count(Property.id)).where(Property.created_at >= week))
        reqs = await s.scalar(select(func.count(BuyerRequest.id)).where(BuyerRequest.active.is_(True)))
        matches = await s.scalar(select(func.count(Match.id)))
        offices = await s.scalar(select(func.count(Office.id)).where(Office.status == "approved"))
        searches = await s.scalar(select(func.count(SearchLog.id)).where(SearchLog.created_at >= week))

        async def top(col, model, where=None, n=5):
            q = select(col, func.count().label("c")).where(col.is_not(None))
            if where is not None:
                q = q.where(where)
            q = q.group_by(col).order_by(func.count().desc()).limit(n)
            return (await s.execute(q.select_from(model))).all()

        top_req_cities = await top(BuyerRequest.city, BuyerRequest)
        top_search_cities = await top(SearchLog.city, SearchLog)
        top_search_types = await top(SearchLog.ptype, SearchLog)
        top_req_types = await top(BuyerRequest.ptype, BuyerRequest)
        top_districts = await top(BuyerRequest.district, BuyerRequest)
        top_prop_cities = await top(Property.city, Property, Property.status == "approved")

    def fmt(rows):
        return "\n".join(f"  • {h(k)}: {c}" for k, c in rows) or "  • لا يوجد"

    return (
        f"📊 <b>إحصائيات {h(config.brand_name)}</b>\n🏠 <b>قسم العقار</b>\n\n"
        f"👥 المستخدمين: {users} (جديد هالأسبوع: {new_users})\n"
        f"🏠 العقارات المنشورة: {by_status.get('approved', 0)}\n"
        f"⏳ قيد المراجعة: {by_status.get('pending', 0)}\n"
        f"❌ مرفوضة: {by_status.get('rejected', 0)} | ⌛ منتهية: {by_status.get('expired', 0)} | 🔒 مغلقة: {by_status.get('closed', 0)}\n"
        f"🆕 عقارات جديدة هالأسبوع: {new_props}\n"
        f"🔔 طلبات الباحثين النشطة: {reqs}\n"
        f"🤝 مطابقات أرسلت: {matches}\n"
        f"🏢 مكاتب ومسوقين معتمدين: {offices}\n"
        f"🔎 عمليات بحث هالأسبوع: {searches}\n\n"
        f"📍 <b>أكثر المدن طلباً (الطلبات المسجلة):</b>\n{fmt(top_req_cities)}\n\n"
        f"🔎 <b>أكثر المدن بحثاً:</b>\n{fmt(top_search_cities)}\n\n"
        f"🏘 <b>أكثر الأحياء طلباً:</b>\n{fmt(top_districts)}\n\n"
        f"🏠 <b>أكثر الأنواع بحثاً:</b>\n{fmt(top_search_types)}\n\n"
        f"📝 <b>أكثر الأنواع في الطلبات:</b>\n{fmt(top_req_types)}\n\n"
        f"🏙 <b>المدن الأكثر عروضاً:</b>\n{fmt(top_prop_cities)}"
    )


async def apply_upgrade(bot: Bot, pid: int, kind: str) -> Property | None:
    """تفعيل تمييز/تثبيت/رفع على إعلان"""
    async with Session() as s:
        p = await s.get(Property, pid)
        if not p or p.status != "approved":
            return None
        base = max(now(), p.featured_until or now())
        if kind == "featured":
            p.featured_until = base + timedelta(days=config.featured_days)
        elif kind == "pinned":
            p.pinned_until = max(now(), p.pinned_until or now()) + timedelta(days=config.pinned_days)
            if config.group_chat_id and p.group_message_ids and not p.publish_requested:
                try:
                    await bot.pin_chat_message(config.group_chat_id, p.group_message_ids[0], disable_notification=True)
                except TelegramAPIError as e:
                    log.warning("pin failed: %s", e)
        elif kind == "bump":
            p.publish_requested = True
        await s.commit()
    return p
