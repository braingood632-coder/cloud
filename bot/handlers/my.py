from datetime import timedelta

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import select

from .. import constants as C
from ..config import config
from ..db import Property, Session, UpgradeOrder
from ..keyboards import owner_prop_kb
from ..services import delete_group_messages, now
from ..utils import fmt_price, h

router = Router()

UP_AR = {"featured": "⭐ تمييز الإعلان", "pinned": "📌 تثبيت في القروب", "bump": "🚀 رفع وإعادة نشر"}


def short(p: Property) -> str:
    exp = f"\n⏳ ينتهي: {p.expires_at:%Y-%m-%d}" if p.status == "approved" and p.expires_at else ""
    rr = f"\nالسبب: {h(p.reject_reason)}" if p.status == "rejected" and p.reject_reason else ""
    feat = "\n⭐ مميز" if p.featured_until and p.featured_until > now() else ""
    return (
        f"🔖 <b>إعلان {p.id}</b> | {C.STATUS_AR[p.status]}\n"
        f"{h(p.ptype)} {C.DEALS[p.deal]} - {h(p.city)}" + (f"، {h(p.district)}" if p.district else "") + "\n"
        f"📐 {(str(int(p.area)) + ' م²') if p.area else '-'} | 💰 {fmt_price(p.price) if p.price else 'على السوم'}\n👁 المشاهدات: {p.views}{exp}{rr}{feat}"
    )


@router.message(StateFilter("*"), F.text == C.BTN_MY_PROPS)
async def my_props(message: Message, state: FSMContext):
    await state.clear()
    async with Session() as s:
        q = select(Property).where(Property.owner_id == message.from_user.id, Property.status != "deleted").order_by(Property.id.desc()).limit(20)
        props = list((await s.execute(q)).scalars())
    if not props:
        await message.answer(f"ما عندك إعلانات. أضف عقارك من «{C.BTN_ADD}».")
        return
    for p in props:
        await message.answer(short(p), reply_markup=owner_prop_kb(p))


async def _own(cb: CallbackQuery, s) -> Property | None:
    p = await s.get(Property, int(cb.data.split(":")[-1]))
    if not p or p.owner_id != cb.from_user.id:
        await cb.answer("غير متاح", show_alert=True)
        return None
    return p


@router.callback_query(F.data.startswith("mclose:"))
async def close_prop(cb: CallbackQuery, bot: Bot):
    async with Session() as s:
        p = await _own(cb, s)
        if not p:
            return
        if p.status not in ("approved", "expired"):
            await cb.answer("ما يمديك تقفله الحين", show_alert=True)
            return
        p.status = "closed"
        p.publish_requested = False
        await s.commit()
    await delete_group_messages(bot, p)
    await cb.message.edit_text(short(p) + "\n\n🎉 مبروك! تم إغلاق الإعلان.")
    await cb.answer()


@router.callback_query(F.data.startswith("mrenew:"))
async def renew_prop(cb: CallbackQuery):
    async with Session() as s:
        p = await _own(cb, s)
        if not p:
            return
        if p.status != "expired":
            await cb.answer("الإعلان مو منتهي", show_alert=True)
            return
        p.status = "approved"
        p.expires_at = now() + timedelta(days=config.listing_days)
        p.publish_requested = True
        await s.commit()
    await cb.message.edit_text(short(p) + f"\n\n♻️ تم التجديد {config.listing_days} يوم وبيعاد نشره في القروب.")
    await cb.answer()


@router.callback_query(F.data.startswith("mdel:"))
async def del_prop(cb: CallbackQuery):
    async with Session() as s:
        p = await _own(cb, s)
        if not p:
            return
        if p.status == "approved":
            await cb.answer("أقفل الإعلان أول", show_alert=True)
            return
        p.status = "deleted"
        await s.commit()
    await cb.message.edit_text(f"🗑 تم حذف الإعلان {p.id}")
    await cb.answer()


# ---------- ميزات الدخل ----------

def price_of(kind: str) -> int:
    return {"featured": config.price_featured, "pinned": config.price_pinned, "bump": config.price_bump}[kind]


@router.callback_query(F.data.startswith("up:"))
async def upgrade(cb: CallbackQuery):
    if not config.monetization:
        await cb.answer("الخدمة غير مفعلة حالياً", show_alert=True)
        return
    _, kind, pid = cb.data.split(":")
    amount = price_of(kind)
    days = {"featured": f" لمدة {config.featured_days} أيام", "pinned": f" لمدة {config.pinned_days} أيام", "bump": ""}[kind]
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=f"✅ أطلب ({amount} ريال)", callback_data=f"upok:{kind}:{pid}"),
    ]])
    await cb.message.answer(f"{UP_AR[kind]}{days} للإعلان {pid}\n💰 السعر: {amount} ريال", reply_markup=kb)
    await cb.answer()


@router.callback_query(F.data.startswith("upok:"))
async def upgrade_ok(cb: CallbackQuery, bot: Bot):
    _, kind, pid = cb.data.split(":")
    async with Session() as s:
        p = await s.get(Property, int(pid))
        if not p or p.owner_id != cb.from_user.id or p.status != "approved":
            await cb.answer("غير متاح", show_alert=True)
            return
        o = UpgradeOrder(property_id=p.id, user_id=cb.from_user.id, kind=kind, amount=price_of(kind))
        s.add(o)
        await s.commit()
    await cb.message.edit_text(
        f"🧾 طلب رقم {o.id}: {UP_AR[kind]} للإعلان {pid} بمبلغ {o.amount} ريال.\n\n"
        f"💳 طريقة الدفع:\n{h(config.payment_info)}\n\nبعد تأكيد الإدارة للدفع يتفعل تلقائياً."
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ تم الدفع - فعّل", callback_data=f"opaid:{o.id}"),
        InlineKeyboardButton(text="❌ إلغاء", callback_data=f"ocan:{o.id}"),
    ]])
    targets = [config.review_chat_id] if config.review_chat_id else list(config.admin_ids)
    for chat in targets:
        try:
            await bot.send_message(chat, f"💳 طلب {UP_AR[kind]} رقم {o.id}\nالإعلان {pid} | المبلغ {o.amount} ريال\nالمستخدم <code>{o.user_id}</code>", reply_markup=kb)
        except TelegramAPIError:
            pass
    await cb.answer()
