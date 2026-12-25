"""معارض السيارات: تصفح، تسجيل، ملفي"""
from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import func, select

from .. import constants as C
from ..car_services import review_targets, send_car
from ..config import config
from ..db import Car, Session, Showroom
from ..filters import SKIP, TEXT_INPUT
from ..keyboards import cancel_kb, car_city_kb, contact_kb, grid, main_menu
from ..services import deep_link
from ..utils import h, parse_phone

router = Router()

SR_STATUS = {"pending": "⏳ قيد المراجعة", "approved": "✅ معتمد", "rejected": "❌ مرفوض"}


class SReg(StatesGroup):
    name = State()
    city = State()
    city_other = State()
    phone = State()
    cr = State()
    bio = State()


def showroom_text(o: Showroom, count: int | None = None) -> str:
    lines = [
        f"🏬 معرض: <b>{h(o.name)}</b>" + (" ✔️ معتمد" if o.status == "approved" else ""),
        f"📍 {h(o.city)}",
        f"📞 {h(o.phone)}",
    ]
    if o.cr_no:
        lines.append(f"🪪 السجل التجاري: {h(o.cr_no)}")
    if o.bio:
        lines.append(f"\n{h(o.bio)}")
    if count is not None:
        lines.append(f"\n🚗 السيارات المعروضة: {count}")
    if config.bot_username:
        lines.append(f"\n🔗 رابط المعرض: {deep_link(f's_{o.id}')}")
    return "\n".join(lines)


def decide_kb(sid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ اعتماد", callback_data=f"srap:{sid}"),
        InlineKeyboardButton(text="❌ رفض", callback_data=f"srrj:{sid}"),
    ]])


async def send_showroom(message: Message, sid: int):
    async with Session() as s:
        o = await s.get(Showroom, sid)
        if not o or o.status != "approved":
            await message.answer("المعرض غير متاح")
            return
        count = await s.scalar(select(func.count(Car.id)).where(Car.showroom_id == sid, Car.status == "approved"))
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🚗 سياراته", callback_data=f"srp:{sid}"),
    ]])
    await message.answer(showroom_text(o, count), reply_markup=kb, disable_web_page_preview=True)


@router.message(StateFilter("*"), F.text == C.BTN_C_SHOWROOMS)
async def showrooms_menu(message: Message, state: FSMContext):
    await state.clear()
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔎 تصفح المعارض", callback_data="srbrowse")],
        [InlineKeyboardButton(text="📝 سجّل معرضك", callback_data="srreg")],
        [InlineKeyboardButton(text="👤 معرضي", callback_data="srmine")],
    ])
    await message.answer(
        "🏬 <b>معارض السيارات</b>\n\nالمعارض المعتمدة من الإدارة يظهر لها ملف خاص وعلامة ✔️ على إعلاناتها.",
        reply_markup=kb,
    )


@router.callback_query(F.data == "srbrowse")
async def browse(cb: CallbackQuery):
    async with Session() as s:
        rows = (await s.execute(
            select(Showroom.city, func.count()).where(Showroom.status == "approved")
            .group_by(Showroom.city).order_by(func.count().desc())
        )).all()
    if not rows:
        await cb.answer("ما فيه معارض معتمدة للحين", show_alert=True)
        return
    items = [(f"{c} ({n})", f"srcity:{c[:25]}") for c, n in rows]
    await cb.message.answer("📍 اختر المدينة:", reply_markup=grid(items, 2))
    await cb.answer()


@router.callback_query(F.data.startswith("srcity:"))
async def by_city(cb: CallbackQuery):
    city = cb.data.split(":", 1)[1]
    async with Session() as s:
        rooms = list((await s.execute(
            select(Showroom).where(Showroom.status == "approved", Showroom.city.startswith(city))
            .order_by(Showroom.id).limit(30)
        )).scalars())
    items = [(f"🏬 {o.name[:30]}", f"sr:{o.id}") for o in rooms]
    await cb.message.answer(f"المعارض في {h(city)}:", reply_markup=grid(items, 1))
    await cb.answer()


@router.callback_query(F.data.startswith("sr:"))
async def show(cb: CallbackQuery):
    await send_showroom(cb.message, int(cb.data.split(":")[1]))
    await cb.answer()


@router.callback_query(F.data.startswith("srp:"))
async def showroom_cars(cb: CallbackQuery, bot: Bot):
    sid = int(cb.data.split(":")[1])
    async with Session() as s:
        o = await s.get(Showroom, sid)
        cars = list((await s.execute(
            select(Car).where(Car.showroom_id == sid, Car.status == "approved").order_by(Car.approved_at.desc()).limit(10)
        )).scalars())
    if not cars:
        await cb.answer("ما عنده سيارات معروضة حالياً", show_alert=True)
        return
    await cb.answer()
    for c in cars:
        await send_car(bot, cb.message.chat.id, c, o)


@router.callback_query(F.data == "srmine")
async def mine(cb: CallbackQuery):
    async with Session() as s:
        o = await s.scalar(select(Showroom).where(Showroom.owner_id == cb.from_user.id).order_by(Showroom.id.desc()).limit(1))
    if not o:
        await cb.answer("ما عندك معرض مسجل", show_alert=True)
        return
    await cb.message.answer(showroom_text(o) + f"\n\nالحالة: {SR_STATUS[o.status]}", disable_web_page_preview=True)
    await cb.answer()


# ---------- التسجيل ----------

@router.callback_query(F.data == "srreg")
async def reg_start(cb: CallbackQuery, state: FSMContext):
    async with Session() as s:
        existing = await s.scalar(select(Showroom).where(
            Showroom.owner_id == cb.from_user.id, Showroom.status.in_(["pending", "approved"])).limit(1))
    if existing:
        await cb.answer("عندك معرض مسجل مسبقاً", show_alert=True)
        return
    await state.set_state(SReg.name)
    await cb.message.answer("✍️ اكتب اسم المعرض:", reply_markup=cancel_kb())
    await cb.answer()


@router.message(SReg.name, TEXT_INPUT)
async def reg_name(message: Message, state: FSMContext):
    await state.update_data(name=message.text.strip()[:150])
    await state.set_state(SReg.city)
    await message.answer("📍 المدينة:", reply_markup=car_city_kb("src"))


@router.callback_query(SReg.city, F.data.startswith("src:"))
async def reg_city(cb: CallbackQuery, state: FSMContext):
    v = cb.data.split(":")[1]
    if v == "other":
        await state.set_state(SReg.city_other)
        await cb.message.edit_text("✍️ اكتب اسم المدينة:")
    else:
        await state.update_data(city=C.CITIES[int(v)])
        await state.set_state(SReg.phone)
        await cb.message.edit_text(f"✔️ {C.CITIES[int(v)]}")
        await cb.message.answer("📞 رقم التواصل:", reply_markup=contact_kb())
    await cb.answer()


@router.message(SReg.city_other, TEXT_INPUT)
async def reg_city_other(message: Message, state: FSMContext):
    await state.update_data(city=message.text.strip()[:60])
    await state.set_state(SReg.phone)
    await message.answer("📞 رقم التواصل:", reply_markup=contact_kb())


@router.message(SReg.phone, F.contact)
async def reg_phone_c(message: Message, state: FSMContext):
    await state.update_data(phone=parse_phone(message.contact.phone_number) or message.contact.phone_number)
    await ask_cr(message, state)


@router.message(SReg.phone, TEXT_INPUT)
async def reg_phone(message: Message, state: FSMContext):
    p = parse_phone(message.text)
    if not p:
        await message.answer("الرقم غير صحيح، مثال: 0501234567")
        return
    await state.update_data(phone=p)
    await ask_cr(message, state)


async def ask_cr(message: Message, state: FSMContext):
    await state.set_state(SReg.cr)
    await message.answer("🪪 رقم السجل التجاري للمعرض (مطلوب للاعتماد):", reply_markup=cancel_kb())


@router.message(SReg.cr, TEXT_INPUT)
async def reg_cr(message: Message, state: FSMContext):
    await state.update_data(cr_no=message.text.strip()[:60])
    await state.set_state(SReg.bio)
    await message.answer("📝 نبذة قصيرة (نوع السيارات، الخدمات، التمويل...) أو تخطي:", reply_markup=cancel_kb(skip=True))


@router.message(SReg.bio, SKIP)
@router.message(SReg.bio, TEXT_INPUT)
async def reg_bio(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    await state.clear()
    bio = None if message.text == C.BTN_SKIP else message.text.strip()[:500]
    async with Session() as s:
        o = Showroom(owner_id=message.from_user.id, name=data["name"], city=data["city"],
                     phone=data["phone"], cr_no=data["cr_no"], bio=bio)
        s.add(o)
        await s.commit()
    await message.answer("✅ وصل طلب تسجيل معرضك للإدارة للمراجعة، وبنبلغك أول ما يعتمد.",
                         reply_markup=main_menu(message.from_user.id))
    for chat in review_targets():
        try:
            await bot.send_message(chat, "🆕 <b>طلب تسجيل معرض سيارات</b>\n\n" + showroom_text(o) + f"\n\n👤 <code>{o.owner_id}</code>",
                                   reply_markup=decide_kb(o.id), disable_web_page_preview=True)
        except TelegramAPIError:
            pass


@router.message(StateFilter(SReg), ~F.text.in_(C.MENU_BUTTONS))
async def fallback(message: Message):
    await message.answer("استخدم الأزرار أو اكتب المطلوب، وللإلغاء /cancel")
