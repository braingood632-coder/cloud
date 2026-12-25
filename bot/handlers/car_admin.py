"""لوحة الإدارة لقسم السيارات (نفس اللوحة، أزرار إضافية)"""
from datetime import timedelta

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, TelegramObject
from sqlalchemy import func, select

from .. import constants as C
from ..car_services import (
    approve_car, delete_car_messages, get_showroom, reject_car, request_summary, send_car,
)
from ..config import config, is_admin
from ..db import Car, CarRequest, Session, Showroom
from ..keyboards import cancel_kb, car_review_kb, grid, main_menu
from ..services import now
from ..utils import contact_html, h
from .showrooms import decide_kb, showroom_text

router = Router()


async def _admin_only(event: TelegramObject) -> bool:
    u = getattr(event, "from_user", None)
    return bool(u and is_admin(u.id))


router.message.filter(_admin_only)
router.callback_query.filter(_admin_only)


class CAdm(StatesGroup):
    reject_reason = State()
    car_lookup = State()


async def _mark(cb: CallbackQuery, text: str):
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except TelegramAPIError:
        pass
    await cb.message.reply(f"{text} — بواسطة {h(cb.from_user.full_name)}")


@router.callback_query(F.data == "cadm:pending")
async def pending_list(cb: CallbackQuery, bot: Bot):
    async with Session() as s:
        cars = list((await s.execute(select(Car).where(Car.status == "pending").order_by(Car.id).limit(10))).scalars())
        rooms = {c.id: await get_showroom(s, c) for c in cars}
    await cb.answer()
    if not cars:
        await cb.message.answer("✅ ما فيه سيارات معلقة")
        return
    for c in cars:
        header = f"⏳ مراجعة سيارة | المعلن <code>{c.owner_id}</code> | 📞 {contact_html(c.contact)}"
        if c.duplicate_of:
            header += f"\n⚠️ يحتمل مكرر لإعلان السيارة {c.duplicate_of}"
        await send_car(bot, cb.message.chat.id, c, rooms[c.id], reply_markup=car_review_kb(c.id), header=header)


@router.callback_query(F.data.startswith("cap:") | F.data.startswith("capf:"))
async def approve(cb: CallbackQuery, bot: Bot):
    featured = cb.data.startswith("capf:")
    cid = int(cb.data.split(":")[1])
    await cb.answer("جاري الاعتماد...")
    c = await approve_car(bot, cid, featured=featured)
    if not c:
        await cb.message.reply("هذا الإعلان تمت مراجعته مسبقاً")
        return
    await _mark(cb, f"✅ تم اعتماد إعلان السيارة {cid}" + (" كمميز ⭐" if featured else ""))


@router.callback_query(F.data.startswith("crj:"))
async def reject_menu(cb: CallbackQuery):
    cid = cb.data.split(":")[1]
    items = [(r, f"crjr:{cid}:{i}") for i, r in enumerate(C.REJECT_REASONS)]
    await cb.message.reply(f"سبب رفض إعلان السيارة {cid}:", reply_markup=grid(items, 1, [("✍️ سبب آخر", f"crjo:{cid}")]))
    await cb.answer()


@router.callback_query(F.data.startswith("crjr:"))
async def reject_preset(cb: CallbackQuery, bot: Bot):
    _, cid, i = cb.data.split(":")
    c = await reject_car(bot, int(cid), C.REJECT_REASONS[int(i)])
    await cb.message.edit_text(f"❌ تم رفض إعلان السيارة {cid}: {C.REJECT_REASONS[int(i)]}" if c else "تمت مراجعته مسبقاً")
    await cb.answer()


@router.callback_query(F.data.startswith("crjo:"))
async def reject_other(cb: CallbackQuery, state: FSMContext):
    await state.set_state(CAdm.reject_reason)
    await state.update_data(cid=int(cb.data.split(":")[1]))
    await cb.message.answer("✍️ اكتب سبب الرفض:")
    await cb.answer()


@router.message(CAdm.reject_reason, F.text)
async def reject_text(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    await state.clear()
    c = await reject_car(bot, data["cid"], message.text.strip()[:280])
    await message.answer(f"❌ تم رفض إعلان السيارة {data['cid']}" if c else "تمت مراجعته مسبقاً")


# ---------- المعارض ----------

@router.callback_query(F.data == "cadm:showrooms")
async def pending_showrooms(cb: CallbackQuery):
    async with Session() as s:
        rooms = list((await s.execute(select(Showroom).where(Showroom.status == "pending").limit(10))).scalars())
    await cb.answer()
    if not rooms:
        await cb.message.answer("✅ ما فيه طلبات معارض معلقة")
        return
    for o in rooms:
        await cb.message.answer(showroom_text(o) + f"\n👤 <code>{o.owner_id}</code>", reply_markup=decide_kb(o.id),
                                disable_web_page_preview=True)


@router.callback_query(F.data.startswith("srap:") | F.data.startswith("srrj:"))
async def showroom_decide(cb: CallbackQuery, bot: Bot):
    ok = cb.data.startswith("srap:")
    sid = int(cb.data.split(":")[1])
    async with Session() as s:
        o = await s.get(Showroom, sid)
        if not o or o.status != "pending":
            await cb.answer("تمت مراجعته مسبقاً", show_alert=True)
            return
        o.status = "approved" if ok else "rejected"
        await s.commit()
    try:
        await bot.send_message(
            o.owner_id,
            "🎉 تم اعتماد معرضك! إعلانات سياراتك الجديدة بتظهر باسم المعرض مع علامة ✔️" if ok
            else "❌ للأسف ما تم اعتماد معرضك. تواصل مع الإدارة للتفاصيل.",
        )
    except TelegramAPIError:
        pass
    await _mark(cb, ("✅ تم اعتماد معرض " if ok else "❌ تم رفض معرض ") + h(o.name))
    await cb.answer()


# ---------- طلبات السيارات ----------

@router.callback_query(F.data == "cadm:requests")
async def requests_list(cb: CallbackQuery):
    async with Session() as s:
        total = await s.scalar(select(func.count(CarRequest.id)).where(CarRequest.active.is_(True)))
        reqs = list((await s.execute(select(CarRequest).where(CarRequest.active.is_(True))
                                     .order_by(CarRequest.id.desc()).limit(15))).scalars())
    text = f"🔎 <b>طلبات السيارات النشطة: {total}</b>\nأحدث 15:\n\n" + "\n\n".join(
        request_summary(r) + f"\n👤 <code>{r.user_id}</code>" for r in reqs
    )
    await cb.message.answer(text[:4000] if reqs else "ما فيه طلبات سيارات")
    await cb.answer()


# ---------- إدارة سيارة برقمها ----------

@router.callback_query(F.data == "cadm:car")
async def car_ask(cb: CallbackQuery, state: FSMContext):
    await state.set_state(CAdm.car_lookup)
    await cb.message.answer("اكتب رقم إعلان السيارة:", reply_markup=cancel_kb())
    await cb.answer()


def _car_admin_kb(c: Car) -> InlineKeyboardMarkup:
    if c.status == "pending":
        return car_review_kb(c.id)
    rows = []
    if c.status == "approved":
        rows += [
            [InlineKeyboardButton(text="⭐ تمييز", callback_data=f"caup:featured:{c.id}"),
             InlineKeyboardButton(text="🚀 رفع", callback_data=f"caup:bump:{c.id}")],
            [InlineKeyboardButton(text="🔒 إغلاق وحذف من القروب", callback_data=f"caclose:{c.id}")],
        ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(CAdm.car_lookup, F.text)
async def car_lookup(message: Message, state: FSMContext, bot: Bot):
    await state.clear()
    t = message.text.strip()
    await message.answer("👇", reply_markup=main_menu(message.from_user.id))
    if not t.isdigit():
        await message.answer("رقم غير صحيح")
        return
    async with Session() as s:
        c = await s.get(Car, int(t))
        room = await get_showroom(s, c) if c else None
    if not c:
        await message.answer("ما لقيت إعلان السيارة")
        return
    header = f"الحالة: {C.CAR_STATUS_AR.get(c.status, c.status)} | المعلن <code>{c.owner_id}</code> | 📞 {contact_html(c.contact)}"
    await send_car(bot, message.chat.id, c, room, reply_markup=_car_admin_kb(c), header=header)


@router.callback_query(F.data.startswith("caup:"))
async def admin_upgrade(cb: CallbackQuery):
    _, kind, cid = cb.data.split(":")
    async with Session() as s:
        c = await s.get(Car, int(cid))
        if not c or c.status != "approved":
            await cb.answer("الإعلان غير منشور", show_alert=True)
            return
        if kind == "featured":
            c.featured_until = max(now(), c.featured_until or now()) + timedelta(days=config.featured_days)
        else:
            c.publish_requested = True
        await s.commit()
    await cb.answer("تم ✅", show_alert=True)


@router.callback_query(F.data.startswith("caclose:"))
async def admin_close(cb: CallbackQuery, bot: Bot):
    cid = int(cb.data.split(":")[1])
    async with Session() as s:
        c = await s.get(Car, cid)
        if not c:
            await cb.answer("غير موجود", show_alert=True)
            return
        c.status = "closed"
        c.publish_requested = False
        await s.commit()
    await delete_car_messages(bot, c)
    await _mark(cb, f"🔒 تم إغلاق إعلان السيارة {cid}")
    await cb.answer()
