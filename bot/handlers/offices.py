from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import func, select

from .. import constants as C
from ..config import config
from ..db import Office, Property, Session
from ..filters import SKIP, TEXT_INPUT
from ..keyboards import ask_skip, cancel_kb, city_kb, contact_kb, grid, main_menu
from ..services import deep_link, send_property
from ..utils import h, parse_phone

router = Router()

KIND_AR = {"office": "🏢 مكتب عقاري", "marketer": "🤝 مسوق عقاري"}


class Reg(StatesGroup):
    kind = State()
    name = State()
    city = State()
    city_other = State()
    phone = State()
    license = State()
    bio = State()


def office_text(o: Office, count: int | None = None) -> str:
    lines = [
        f"{KIND_AR[o.kind]}: <b>{h(o.name)}</b>" + (" ✔️ معتمد" if o.status == "approved" else ""),
        f"📍 {h(o.city)}",
        f"📞 {h(o.phone)}",
    ]
    if o.license_no:
        lines.append(f"🪪 الترخيص: {h(o.license_no)}")
    if o.bio:
        lines.append(f"\n{h(o.bio)}")
    if count is not None:
        lines.append(f"\n🏠 العقارات المعروضة: {count}")
    if config.bot_username:
        lines.append(f"\n🔗 رابط الملف: {deep_link(f'o_{o.id}')}")
    return "\n".join(lines)


async def send_office(message: Message, oid: int):
    async with Session() as s:
        o = await s.get(Office, oid)
        if not o or o.status != "approved":
            await message.answer("الملف غير متاح")
            return
        count = await s.scalar(select(func.count(Property.id)).where(Property.office_id == oid, Property.status == "approved"))
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🏠 عقاراته", callback_data=f"ofp:{oid}"),
    ]])
    await message.answer(office_text(o, count), reply_markup=kb, disable_web_page_preview=True)


@router.message(StateFilter("*"), F.text == C.BTN_OFFICES)
async def offices_menu(message: Message, state: FSMContext):
    await state.clear()
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔎 تصفح المكاتب والمسوقين", callback_data="obrowse")],
        [InlineKeyboardButton(text="📝 سجّل مكتبك / سجّل كمسوق", callback_data="oreg")],
        [InlineKeyboardButton(text="👤 ملفي", callback_data="omine")],
    ])
    await message.answer(
        "🏢 <b>المكاتب والمسوقين العقاريين</b>\n\nالمكاتب والمسوقين المعتمدين من الإدارة يظهر لهم ملف خاص وعلامة ✔️ على إعلاناتهم.",
        reply_markup=kb,
    )


@router.callback_query(F.data == "obrowse")
async def browse(cb: CallbackQuery):
    async with Session() as s:
        rows = (await s.execute(
            select(Office.city, func.count()).where(Office.status == "approved").group_by(Office.city).order_by(func.count().desc())
        )).all()
    if not rows:
        await cb.answer("ما فيه مكاتب معتمدة للحين", show_alert=True)
        return
    items = [(f"{c} ({n})", f"ocity:{c[:25]}") for c, n in rows]
    await cb.message.answer("📍 اختر المدينة:", reply_markup=grid(items, 2))
    await cb.answer()


@router.callback_query(F.data.startswith("ocity:"))
async def by_city(cb: CallbackQuery):
    city = cb.data.split(":", 1)[1]
    async with Session() as s:
        offices = list((await s.execute(
            select(Office).where(Office.status == "approved", Office.city.startswith(city)).order_by(Office.plan_until.desc().nulls_last(), Office.id).limit(30)
        )).scalars())
    items = [(f"{'🏢' if o.kind == 'office' else '🤝'} {o.name[:30]}", f"of:{o.id}") for o in offices]
    await cb.message.answer(f"المكاتب والمسوقين في {h(city)}:", reply_markup=grid(items, 1))
    await cb.answer()


@router.callback_query(F.data.startswith("of:"))
async def show_office(cb: CallbackQuery):
    await send_office(cb.message, int(cb.data.split(":")[1]))
    await cb.answer()


@router.callback_query(F.data.startswith("ofp:"))
async def office_props(cb: CallbackQuery, bot: Bot):
    oid = int(cb.data.split(":")[1])
    async with Session() as s:
        o = await s.get(Office, oid)
        props = list((await s.execute(
            select(Property).where(Property.office_id == oid, Property.status == "approved").order_by(Property.approved_at.desc()).limit(10)
        )).scalars())
    if not props:
        await cb.answer("ما عنده عقارات معروضة حالياً", show_alert=True)
        return
    await cb.answer()
    for p in props:
        await send_property(bot, cb.message.chat.id, p, o)


@router.callback_query(F.data == "omine")
async def my_office(cb: CallbackQuery):
    async with Session() as s:
        o = await s.scalar(select(Office).where(Office.owner_id == cb.from_user.id).order_by(Office.id.desc()).limit(1))
    if not o:
        await cb.answer("ما عندك ملف مسجل", show_alert=True)
        return
    st = {"pending": "⏳ قيد المراجعة", "approved": "✅ معتمد", "rejected": "❌ مرفوض"}[o.status]
    extra = ""
    if o.plan and o.plan_until:
        extra = f"\n👑 الباقة: {h(o.plan)} حتى {o.plan_until:%Y-%m-%d}"
    await cb.message.answer(office_text(o) + f"\n\nالحالة: {st}{extra}", disable_web_page_preview=True)
    await cb.answer()


# ---------- التسجيل ----------

@router.callback_query(F.data == "oreg")
async def reg_start(cb: CallbackQuery, state: FSMContext):
    async with Session() as s:
        existing = await s.scalar(select(Office).where(Office.owner_id == cb.from_user.id, Office.status.in_(["pending", "approved"])).limit(1))
    if existing:
        await cb.answer("عندك ملف مسجل مسبقاً", show_alert=True)
        return
    await state.set_state(Reg.kind)
    kb = grid([("🏢 مكتب عقاري", "rk:office"), ("🤝 مسوق عقاري", "rk:marketer")], 2)
    await cb.message.answer("تسجل كـ:", reply_markup=kb)
    await cb.answer()


@router.callback_query(Reg.kind, F.data.startswith("rk:"))
async def reg_kind(cb: CallbackQuery, state: FSMContext):
    kind = cb.data.split(":")[1]
    await state.update_data(kind=kind)
    await state.set_state(Reg.name)
    await cb.message.edit_text(f"✔️ {KIND_AR[kind]}")
    await cb.message.answer("✍️ اكتب الاسم (اسم المكتب أو اسمك كمسوق):", reply_markup=cancel_kb())
    await cb.answer()


@router.message(Reg.name, TEXT_INPUT)
async def reg_name(message: Message, state: FSMContext):
    await state.update_data(name=message.text.strip()[:150])
    await state.set_state(Reg.city)
    await message.answer("📍 المدينة:", reply_markup=city_kb("oc"))


@router.callback_query(Reg.city, F.data.startswith("oc:"))
async def reg_city(cb: CallbackQuery, state: FSMContext):
    v = cb.data.split(":")[1]
    if v == "other":
        await state.set_state(Reg.city_other)
        await cb.message.edit_text("✍️ اكتب اسم المدينة:")
    else:
        await state.update_data(city=C.CITIES[int(v)])
        await state.set_state(Reg.phone)
        await cb.message.edit_text(f"✔️ {C.CITIES[int(v)]}")
        await cb.message.answer("📞 رقم التواصل:", reply_markup=contact_kb())
    await cb.answer()


@router.message(Reg.city_other, TEXT_INPUT)
async def reg_city_other(message: Message, state: FSMContext):
    await state.update_data(city=message.text.strip()[:60])
    await state.set_state(Reg.phone)
    await message.answer("📞 رقم التواصل:", reply_markup=contact_kb())


@router.message(Reg.phone, F.contact)
async def reg_phone_c(message: Message, state: FSMContext):
    await state.update_data(phone=parse_phone(message.contact.phone_number) or message.contact.phone_number)
    await ask_license(message, state)


@router.message(Reg.phone, TEXT_INPUT)
async def reg_phone(message: Message, state: FSMContext):
    p = parse_phone(message.text)
    if not p:
        await message.answer("الرقم غير صحيح، مثال: 0501234567")
        return
    await state.update_data(phone=p)
    await ask_license(message, state)


async def ask_license(message: Message, state: FSMContext):
    await state.set_state(Reg.license)
    await message.answer("🪪 رقم رخصة فال أو السجل التجاري (مطلوب للاعتماد):", reply_markup=cancel_kb())


@router.message(Reg.license, TEXT_INPUT)
async def reg_license(message: Message, state: FSMContext):
    await state.update_data(license_no=message.text.strip()[:60])
    await state.set_state(Reg.bio)
    await ask_skip(message, "📝 نبذة قصيرة (خدماتك، المناطق اللي تغطيها) أو تخطي:", set_kb=cancel_kb(skip=True))


@router.message(Reg.bio, SKIP)
@router.message(Reg.bio, TEXT_INPUT)
async def reg_bio(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    await state.clear()
    bio = None if message.text == C.BTN_SKIP else message.text.strip()[:500]
    async with Session() as s:
        o = Office(owner_id=message.from_user.id, kind=data["kind"], name=data["name"], city=data["city"],
                   phone=data["phone"], license_no=data["license_no"], bio=bio)
        s.add(o)
        await s.commit()
    await message.answer("✅ وصل طلبك للإدارة للمراجعة، وبنبلغك أول ما يعتمد.", reply_markup=main_menu(message.from_user.id))
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ اعتماد", callback_data=f"oap:{o.id}"),
        InlineKeyboardButton(text="❌ رفض", callback_data=f"orj:{o.id}"),
    ]])
    targets = [config.review_chat_id] if config.review_chat_id else list(config.admin_ids)
    for chat in targets:
        try:
            await bot.send_message(chat, "🆕 <b>طلب تسجيل جديد</b>\n\n" + office_text(o) + f"\n\n👤 <code>{o.owner_id}</code>",
                                   reply_markup=kb, disable_web_page_preview=True)
        except TelegramAPIError:
            pass


@router.message(StateFilter(Reg), ~F.text.in_(C.MENU_BUTTONS))
async def fallback(message: Message):
    if message.text == C.BTN_SKIP:
        await message.answer("هذي الخطوة ما فيها تخطي، لازم تعبيها 🙏")
        return
    await message.answer("استخدم الأزرار أو اكتب المطلوب، وللإلغاء /cancel")
