import asyncio
import logging

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, TelegramObject
from sqlalchemy import func, or_, select

from .. import constants as C
from ..config import config, is_admin
from ..db import BotGroup, BuyerRequest, Car, CarRequest, Office, Property, Session, Showroom, UpgradeOrder, User
from ..keyboards import admin_menu, cancel_kb, grid, main_menu, review_kb
from ..middlewares import refresh_user
from ..services import (
    apply_upgrade, approve_property, delete_group_messages, get_office, reject_property, request_summary,
    send_property, stats_text,
)
from ..utils import contact_html, h

log = logging.getLogger(__name__)
router = Router()


async def _admin_only(event: TelegramObject) -> bool:
    u = getattr(event, "from_user", None)
    return bool(u and is_admin(u.id))


router.message.filter(_admin_only)
router.callback_query.filter(_admin_only)


class Adm(StatesGroup):
    reject_reason = State()
    user_lookup = State()
    prop_lookup = State()
    broadcast = State()
    broadcast_confirm = State()


def _sub_line() -> str:
    from .. import subscription
    if subscription.enabled():
        return f"🔒 إضافة الإعلانات للمشتركين في @{subscription.SUB_BOT} فقط: ✅ شغال"
    return f"🔓 شرط الاشتراك في @{subscription.SUB_BOT}: ⛔️ موقف (يحتاج مفتاح FIREBASE_SERVICE_ACCOUNT في Render)"


@router.message(StateFilter("*"), Command("admin"))
@router.message(StateFilter("*"), F.text == C.BTN_ADMIN)
async def panel(message: Message, state: FSMContext):
    await state.clear()
    async with Session() as s:
        pending = await s.scalar(select(func.count(Property.id)).where(Property.status == "pending"))
        offices = await s.scalar(select(func.count(Office.id)).where(Office.status == "pending"))
        cars = await s.scalar(select(func.count(Car.id)).where(Car.status == "pending"))
        rooms = await s.scalar(select(func.count(Showroom.id)).where(Showroom.status == "pending"))
    await message.answer(
        f"⚙️ <b>لوحة الإدارة</b>\n\n"
        f"🏠 عقارات بانتظار المراجعة: {pending}\n🏢 مكاتب بانتظار الاعتماد: {offices}\n\n"
        f"🚗 سيارات بانتظار المراجعة: {cars}\n🏬 معارض بانتظار الاعتماد: {rooms}\n\n"
        + _sub_line(),
        reply_markup=admin_menu(),
    )


# ---------- مراجعة العقارات ----------

@router.callback_query(F.data == "adm:pending")
async def pending_list(cb: CallbackQuery, bot: Bot):
    async with Session() as s:
        props = list((await s.execute(select(Property).where(Property.status == "pending").order_by(Property.id).limit(10))).scalars())
        offices = {p.id: await get_office(s, p) for p in props}
    await cb.answer()
    if not props:
        await cb.message.answer("✅ ما فيه عقارات معلقة")
        return
    for p in props:
        header = f"⏳ مراجعة | المعلن <code>{p.owner_id}</code> | 📞 {contact_html(p.contact)}"
        if p.duplicate_of:
            header += f"\n⚠️ يحتمل مكرر للإعلان {p.duplicate_of}"
        await send_property(bot, cb.message.chat.id, p, offices[p.id], reply_markup=review_kb(p.id), header=header)


async def _mark(cb: CallbackQuery, text: str):
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except TelegramAPIError:
        pass
    await cb.message.reply(f"{text} — بواسطة {h(cb.from_user.full_name)}")


@router.callback_query(F.data.startswith("ap:") | F.data.startswith("apf:"))
async def approve(cb: CallbackQuery, bot: Bot):
    featured = cb.data.startswith("apf:")
    pid = int(cb.data.split(":")[1])
    await cb.answer("جاري الاعتماد...")
    p = await approve_property(bot, pid, featured=featured)
    if not p:
        await cb.message.reply("هذا الإعلان تمت مراجعته مسبقاً")
        return
    await _mark(cb, f"✅ تم اعتماد الإعلان {pid}" + (" كمميز ⭐" if featured else ""))


@router.callback_query(F.data.startswith("rj:"))
async def reject_menu(cb: CallbackQuery):
    pid = cb.data.split(":")[1]
    items = [(r, f"rjr:{pid}:{i}") for i, r in enumerate(C.REJECT_REASONS)]
    await cb.message.reply(f"سبب رفض الإعلان {pid}:", reply_markup=grid(items, 1, [("✍️ سبب آخر", f"rjo:{pid}")]))
    await cb.answer()


@router.callback_query(F.data.startswith("rjr:"))
async def reject_preset(cb: CallbackQuery, bot: Bot):
    _, pid, i = cb.data.split(":")
    p = await reject_property(bot, int(pid), C.REJECT_REASONS[int(i)])
    await cb.message.edit_text(f"❌ تم رفض الإعلان {pid}: {C.REJECT_REASONS[int(i)]}" if p else "تمت مراجعته مسبقاً")
    await cb.answer()


@router.callback_query(F.data.startswith("rjo:"))
async def reject_other(cb: CallbackQuery, state: FSMContext):
    await state.set_state(Adm.reject_reason)
    await state.update_data(pid=int(cb.data.split(":")[1]))
    await cb.message.answer("✍️ اكتب سبب الرفض:")
    await cb.answer()


@router.message(Adm.reject_reason, F.text)
async def reject_text(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    await state.clear()
    p = await reject_property(bot, data["pid"], message.text.strip()[:280])
    await message.answer(f"❌ تم رفض الإعلان {data['pid']}" if p else "تمت مراجعته مسبقاً")


# ---------- المكاتب ----------

@router.callback_query(F.data == "adm:offices")
async def pending_offices(cb: CallbackQuery):
    from .offices import office_text
    async with Session() as s:
        offices = list((await s.execute(select(Office).where(Office.status == "pending").limit(10))).scalars())
    await cb.answer()
    if not offices:
        await cb.message.answer("✅ ما فيه طلبات مكاتب معلقة")
        return
    for o in offices:
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ اعتماد", callback_data=f"oap:{o.id}"),
            InlineKeyboardButton(text="❌ رفض", callback_data=f"orj:{o.id}"),
        ]])
        await cb.message.answer(office_text(o) + f"\n👤 <code>{o.owner_id}</code>", reply_markup=kb, disable_web_page_preview=True)


@router.callback_query(F.data.startswith("oap:") | F.data.startswith("orj:"))
async def office_decide(cb: CallbackQuery, bot: Bot):
    ok = cb.data.startswith("oap:")
    oid = int(cb.data.split(":")[1])
    async with Session() as s:
        o = await s.get(Office, oid)
        if not o or o.status != "pending":
            await cb.answer("تمت مراجعته مسبقاً", show_alert=True)
            return
        o.status = "approved" if ok else "rejected"
        await s.commit()
    try:
        await bot.send_message(
            o.owner_id,
            "🎉 تم اعتماد ملفك! إعلاناتك الجديدة بتظهر باسمك مع علامة ✔️" if ok else "❌ للأسف ما تم اعتماد ملفك. تواصل مع الإدارة للتفاصيل.",
        )
    except TelegramAPIError:
        pass
    await _mark(cb, ("✅ تم اعتماد " if ok else "❌ تم رفض ") + h(o.name))
    await cb.answer()


# ---------- الإحصائيات والطلبات ----------

@router.callback_query(F.data == "adm:stats")
async def stats(cb: CallbackQuery):
    from ..car_services import stats_text as car_stats_text
    await cb.message.answer(await stats_text())
    await cb.message.answer(await car_stats_text())
    await cb.answer()


@router.callback_query(F.data == "adm:requests")
async def requests_list(cb: CallbackQuery):
    async with Session() as s:
        total = await s.scalar(select(func.count(BuyerRequest.id)).where(BuyerRequest.active.is_(True)))
        reqs = list((await s.execute(select(BuyerRequest).where(BuyerRequest.active.is_(True)).order_by(BuyerRequest.id.desc()).limit(15))).scalars())
    text = f"🔎 <b>طلبات الباحثين النشطة: {total}</b>\nأحدث 15:\n\n" + "\n\n".join(
        request_summary(r) + f"\n👤 <code>{r.user_id}</code>" for r in reqs
    )
    await cb.message.answer(text[:4000] if reqs else "ما فيه طلبات")
    await cb.answer()


# ---------- المستخدمين ----------

@router.callback_query(F.data == "adm:user")
async def user_ask(cb: CallbackQuery, state: FSMContext):
    await state.set_state(Adm.user_lookup)
    await cb.message.answer("اكتب رقم المستخدم (ID) أو @اليوزر:", reply_markup=cancel_kb())
    await cb.answer()


@router.message(Adm.user_lookup, F.text)
async def user_lookup(message: Message, state: FSMContext):
    await state.clear()
    t = message.text.strip().lstrip("@")
    async with Session() as s:
        u = await s.get(User, int(t)) if t.isdigit() else await s.scalar(select(User).where(func.lower(User.username) == t.lower()))
        if not u:
            await message.answer("ما لقيت المستخدم", reply_markup=main_menu(message.from_user.id))
            return
        props = dict((await s.execute(select(Property.status, func.count()).where(Property.owner_id == u.id).group_by(Property.status))).all())
        reqs = await s.scalar(select(func.count(BuyerRequest.id)).where(BuyerRequest.user_id == u.id, BuyerRequest.active.is_(True)))
        cars = dict((await s.execute(select(Car.status, func.count()).where(Car.owner_id == u.id).group_by(Car.status))).all())
        creqs = await s.scalar(select(func.count(CarRequest.id)).where(CarRequest.user_id == u.id, CarRequest.active.is_(True)))
    await message.answer("👇", reply_markup=main_menu(message.from_user.id))
    await message.answer(_user_text(u, props, reqs, cars, creqs), reply_markup=_user_kb(u))


def _user_text(u: User, props: dict, reqs: int, cars: dict | None = None, creqs: int = 0) -> str:
    cars = cars or {}
    return (
        f"👤 <b>{h(u.full_name)}</b> {('@' + h(u.username)) if u.username else ''}\n"
        f"🆔 <code>{u.id}</code>\n📅 التسجيل: {u.created_at:%Y-%m-%d}\n"
        f"🏠 إعلانات العقار: منشور {props.get('approved', 0)} | معلق {props.get('pending', 0)} | مرفوض {props.get('rejected', 0)}\n"
        f"🚗 إعلانات السيارات: منشور {cars.get('approved', 0)} | معلق {cars.get('pending', 0)} | مرفوض {cars.get('rejected', 0)}\n"
        f"🔔 الطلبات النشطة: عقار {reqs} | سيارات {creqs}\n"
        f"الحالة: {'🚫 محظور' if u.is_banned else '✅ نشط'}"
    )


def _user_kb(u: User) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ فك الحظر" if u.is_banned else "🚫 حظر", callback_data=f"uban:{u.id}"),
    ]])


@router.callback_query(F.data.startswith("uban:"))
async def toggle_ban(cb: CallbackQuery, bot: Bot):
    uid = int(cb.data.split(":")[1])
    async with Session() as s:
        u = await s.get(User, uid)
        u.is_banned = not u.is_banned
        banned = u.is_banned
        if banned:  # نوقف طلباته ونرفض إعلاناته المعلقة
            for r in (await s.execute(select(BuyerRequest).where(BuyerRequest.user_id == uid))).scalars():
                r.active = False
            for r in (await s.execute(select(CarRequest).where(CarRequest.user_id == uid))).scalars():
                r.active = False
        await s.commit()
    refresh_user(uid)
    await cb.message.edit_reply_markup(reply_markup=_user_kb(u))
    await cb.answer("تم الحظر" if banned else "تم فك الحظر", show_alert=True)


# ---------- إدارة عقار ----------

@router.callback_query(F.data == "adm:prop")
async def prop_ask(cb: CallbackQuery, state: FSMContext):
    await state.set_state(Adm.prop_lookup)
    await cb.message.answer("اكتب رقم الإعلان:", reply_markup=cancel_kb())
    await cb.answer()


def _prop_admin_kb(p: Property) -> InlineKeyboardMarkup:
    rows = []
    if p.status == "pending":
        return review_kb(p.id)
    if p.status == "approved":
        rows += [
            [InlineKeyboardButton(text="⭐ تمييز", callback_data=f"aup:featured:{p.id}"),
             InlineKeyboardButton(text="📌 تثبيت", callback_data=f"aup:pinned:{p.id}"),
             InlineKeyboardButton(text="🚀 رفع", callback_data=f"aup:bump:{p.id}")],
            [InlineKeyboardButton(text="🔒 إغلاق وحذف من القروب", callback_data=f"aclose:{p.id}")],
        ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(Adm.prop_lookup, F.text)
async def prop_lookup(message: Message, state: FSMContext, bot: Bot):
    await state.clear()
    t = message.text.strip()
    await message.answer("👇", reply_markup=main_menu(message.from_user.id))
    if not t.isdigit():
        await message.answer("رقم غير صحيح")
        return
    async with Session() as s:
        p = await s.get(Property, int(t))
        office = await get_office(s, p) if p else None
    if not p:
        await message.answer("ما لقيت الإعلان")
        return
    header = f"الحالة: {C.STATUS_AR.get(p.status, p.status)} | المعلن <code>{p.owner_id}</code> | 📞 {contact_html(p.contact)}"
    await send_property(bot, message.chat.id, p, office, reply_markup=_prop_admin_kb(p), header=header)


@router.callback_query(F.data.startswith("aup:"))
async def admin_upgrade(cb: CallbackQuery, bot: Bot):
    _, kind, pid = cb.data.split(":")
    p = await apply_upgrade(bot, int(pid), kind)
    await cb.answer("تم ✅" if p else "الإعلان غير منشور", show_alert=True)


@router.callback_query(F.data.startswith("aclose:"))
async def admin_close(cb: CallbackQuery, bot: Bot):
    pid = int(cb.data.split(":")[1])
    async with Session() as s:
        p = await s.get(Property, pid)
        p.status = "closed"
        p.publish_requested = False
        await s.commit()
    await delete_group_messages(bot, p)
    await _mark(cb, f"🔒 تم إغلاق الإعلان {pid}")
    await cb.answer()


# ---------- طلبات الدفع ----------

@router.callback_query(F.data == "adm:orders")
async def orders(cb: CallbackQuery):
    async with Session() as s:
        os_ = list((await s.execute(select(UpgradeOrder).where(UpgradeOrder.status == "pending").order_by(UpgradeOrder.id).limit(20))).scalars())
    await cb.answer()
    if not os_:
        await cb.message.answer("ما فيه طلبات دفع معلقة" + ("" if config.monetization else "\n(ميزات الدخل غير مفعلة: MONETIZATION_ENABLED=false)"))
        return
    for o in os_:
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ تم الدفع - فعّل", callback_data=f"opaid:{o.id}"),
            InlineKeyboardButton(text="❌ إلغاء", callback_data=f"ocan:{o.id}"),
        ]])
        await cb.message.answer(f"💳 طلب {o.id}: {o.kind} للإعلان {o.property_id} | {o.amount} ريال | <code>{o.user_id}</code>", reply_markup=kb)


@router.callback_query(F.data.startswith("opaid:") | F.data.startswith("ocan:"))
async def order_decide(cb: CallbackQuery, bot: Bot):
    paid = cb.data.startswith("opaid:")
    oid = int(cb.data.split(":")[1])
    async with Session() as s:
        o = await s.get(UpgradeOrder, oid)
        if not o or o.status != "pending":
            await cb.answer("تمت معالجته مسبقاً", show_alert=True)
            return
        o.status = "paid" if paid else "cancelled"
        await s.commit()
    if paid:
        await apply_upgrade(bot, o.property_id, o.kind)
    try:
        await bot.send_message(o.user_id, f"✅ تم تفعيل طلبك رقم {o.id} للإعلان {o.property_id}" if paid else f"❌ تم إلغاء الطلب رقم {o.id}")
    except TelegramAPIError:
        pass
    await _mark(cb, "✅ تم التفعيل" if paid else "❌ تم الإلغاء")
    await cb.answer()


# ---------- رسالة جماعية ----------

@router.callback_query(F.data == "adm:broadcast")
async def bc_ask(cb: CallbackQuery, state: FSMContext):
    await state.set_state(Adm.broadcast)
    await cb.message.answer("📢 أرسل الرسالة اللي تبي توصل لكل مستخدمي البوت (نص أو صورة مع وصف):", reply_markup=cancel_kb())
    await cb.answer()


@router.message(Adm.broadcast, ~F.text.in_(C.MENU_BUTTONS))
async def bc_got(message: Message, state: FSMContext):
    await state.update_data(src_chat=message.chat.id, src_msg=message.message_id)
    await state.set_state(Adm.broadcast_confirm)
    async with Session() as s:
        n = await s.scalar(select(func.count(User.id)).where(User.is_banned.is_(False)))
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=f"✅ أرسل لـ {n} مستخدم", callback_data="bc:yes"),
        InlineKeyboardButton(text="❌ إلغاء", callback_data="bc:no"),
    ]])
    await message.answer("تأكيد الإرسال؟", reply_markup=kb)


@router.callback_query(Adm.broadcast_confirm, F.data.startswith("bc:"))
async def bc_confirm(cb: CallbackQuery, state: FSMContext, bot: Bot):
    data = await state.get_data()
    await state.clear()
    if cb.data == "bc:no":
        await cb.message.edit_text("تم الإلغاء")
        await cb.message.answer("👇", reply_markup=main_menu(cb.from_user.id))
        return
    await cb.message.edit_text("📢 جاري الإرسال بالخلفية، وبنبلغك إذا خلص.")
    await cb.message.answer("👇", reply_markup=main_menu(cb.from_user.id))
    asyncio.create_task(_broadcast(bot, cb.from_user.id, data["src_chat"], data["src_msg"]))
    await cb.answer()


async def _broadcast(bot: Bot, admin_id: int, src_chat: int, src_msg: int):
    async with Session() as s:
        ids = list((await s.execute(select(User.id).where(User.is_banned.is_(False)))).scalars())
    ok = fail = 0
    for uid in ids:
        try:
            await bot.copy_message(uid, src_chat, src_msg)
            ok += 1
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
            try:
                await bot.copy_message(uid, src_chat, src_msg)
                ok += 1
            except TelegramAPIError:
                fail += 1
        except (TelegramForbiddenError, TelegramAPIError):
            fail += 1
        await asyncio.sleep(0.05)  # حدود تيليجرام ~30 رسالة بالثانية
    try:
        await bot.send_message(admin_id, f"📢 انتهى الإرسال: وصل {ok}، فشل {fail}")
    except TelegramAPIError:
        pass


# ---------- القروبات المربوطة ----------

def _group_text(g: BotGroup) -> str:
    on = lambda v: "✅ شغال" if v else "⛔️ موقف"
    state = "" if g.active else "\n⚠️ البوت مو موجود في القروب حالياً"
    linked = "🔗 مربوط" if (g.publish or g.notice) else "🔌 مفصول"
    return (
        f"👥 <b>{h(g.title or 'قروب')}</b> | {linked}\n<code>{g.chat_id}</code>\n"
        f"📢 نشر الإعلانات: {on(g.publish)}\n"
        f"🔔 تنبيه «الإعلان عن طريق البوت»: {on(g.notice)}{state}"
    )


def _group_kb(g: BotGroup) -> InlineKeyboardMarkup:
    cid = g.chat_id
    rows = [
        [InlineKeyboardButton(text=("⛔️ أوقف النشر" if g.publish else "📢 شغّل النشر"), callback_data=f"grp:pub:{cid}"),
         InlineKeyboardButton(text=("🔕 أوقف التنبيه" if g.notice else "🔔 شغّل التنبيه"), callback_data=f"grp:ntc:{cid}")],
    ]
    if g.publish or g.notice:
        rows.append([InlineKeyboardButton(text="🔌 فصل القروب (يوقف الكل)", callback_data=f"grp:unl:{cid}")])
    else:
        rows.append([InlineKeyboardButton(text="🔗 ربط القروب (نشر + تنبيه)", callback_data=f"grp:link:{cid}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "adm:groups")
async def groups_list(cb: CallbackQuery):
    async with Session() as s:
        groups = list((await s.execute(select(BotGroup).order_by(BotGroup.active.desc(), BotGroup.created_at))).scalars())
    await cb.answer()
    await cb.message.answer(
        "👥 <b>القروبات</b>\n\nلربط قروب جديد: أضف البوت للقروب كمشرف، ويوصلك إشعار هنا تربطه بضغطة.\n"
        "المربوط ينشر فيه البوت الإعلانات المعتمدة، والتنبيه يرد على اللي ينزل إعلان بنفسه ويوجهه للبوت."
    )
    if not groups:
        await cb.message.answer("ما فيه قروبات مسجلة للحين.")
        return
    for g in groups:
        await cb.message.answer(_group_text(g), reply_markup=_group_kb(g))


@router.callback_query(F.data.startswith("grp:"))
async def group_toggle(cb: CallbackQuery):
    _, action, cid = cb.data.split(":", 2)
    async with Session() as s:
        g = await s.get(BotGroup, int(cid))
        if not g:
            await cb.answer("القروب غير موجود", show_alert=True)
            return
        if action == "pub":
            g.publish = not g.publish
        elif action == "ntc":
            g.notice = not g.notice
        elif action == "link":
            g.publish = g.notice = True
        elif action == "unl":
            g.publish = g.notice = False
        await s.commit()
    if action == "show":
        try:
            await cb.message.edit_reply_markup(reply_markup=None)
        except TelegramAPIError:
            pass
        await cb.answer("تقدر تربطه بعدين من «👥 القروبات المربوطة»", show_alert=True)
        return
    try:
        await cb.message.edit_text(_group_text(g), reply_markup=_group_kb(g))
    except TelegramAPIError:
        await cb.message.answer(_group_text(g), reply_markup=_group_kb(g))
    await cb.answer("تم ✅")
