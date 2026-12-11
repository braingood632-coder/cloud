from aiogram import Bot, F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import func, select

from .. import constants as C
from ..db import BuyerRequest, Property, Session
from ..filters import SKIP, TEXT_INPUT
from ..keyboards import cancel_kb, city_kb, deal_kb, main_menu, ptype_kb
from ..services import property_filter, request_matches, request_summary, send_property
from ..utils import parse_number, parse_range

router = Router()
MAX_ACTIVE = 10


class Req(StatesGroup):
    deal = State()
    city = State()
    city_other = State()
    district = State()
    ptype = State()
    price = State()
    area = State()
    rooms = State()


async def _active_count(uid: int) -> int:
    async with Session() as s:
        return await s.scalar(
            select(func.count(BuyerRequest.id)).where(BuyerRequest.user_id == uid, BuyerRequest.active.is_(True))
        )


@router.message(StateFilter("*"), F.text == C.BTN_REQUEST)
async def start_req(message: Message, state: FSMContext):
    await state.clear()
    if await _active_count(message.from_user.id) >= MAX_ACTIVE:
        await message.answer(f"عندك {MAX_ACTIVE} طلبات نشطة، احذف واحد من «{C.BTN_MY_REQS}» أول.")
        return
    await state.set_state(Req.deal)
    await message.answer(
        "🔔 <b>سجّل طلبك العقاري</b>\nاكتب مواصفات العقار اللي تدور عليه، وأول ما ينزل عقار مطابق يوصلك تنبيه.",
        reply_markup=cancel_kb(),
    )
    await message.answer("تبي شراء ولا إيجار؟", reply_markup=deal_kb("rd"))


@router.callback_query(Req.deal, F.data.startswith("rd:"))
async def r_deal(cb: CallbackQuery, state: FSMContext):
    deal = cb.data.split(":")[1]
    await state.update_data(deal=deal)
    await state.set_state(Req.city)
    await cb.message.edit_text(f"✔️ {C.DEALS[deal]}\n\n📍 المدينة:", reply_markup=city_kb("rc"))
    await cb.answer()


@router.callback_query(Req.city, F.data.startswith("rc:"))
async def r_city(cb: CallbackQuery, state: FSMContext):
    v = cb.data.split(":")[1]
    if v == "other":
        await state.set_state(Req.city_other)
        await cb.message.edit_text("✍️ اكتب اسم المدينة:")
        await cb.answer()
        return
    await state.update_data(city=C.CITIES[int(v)])
    await cb.message.edit_text(f"✔️ {C.CITIES[int(v)]}")
    await ask_district(cb.message, state)
    await cb.answer()


@router.message(Req.city_other, TEXT_INPUT)
async def r_city_other(message: Message, state: FSMContext):
    await state.update_data(city=message.text.strip()[:60])
    await ask_district(message, state)


async def ask_district(message: Message, state: FSMContext):
    await state.set_state(Req.district)
    await message.answer("🏘 حي معين؟ اكتب اسمه (مثال: الملقا)، أو اضغط تخطي لكل الأحياء", reply_markup=cancel_kb(skip=True))


@router.message(Req.district, SKIP)
async def r_district_skip(message: Message, state: FSMContext):
    await state.update_data(district=None)
    await state.set_state(Req.ptype)
    await message.answer("🏘 نوع العقار:", reply_markup=ptype_kb("rt", allow_any=True))


@router.message(Req.district, TEXT_INPUT)
async def r_district(message: Message, state: FSMContext):
    await state.update_data(district=message.text.strip()[:100])
    await state.set_state(Req.ptype)
    await message.answer("🏘 نوع العقار:", reply_markup=ptype_kb("rt", allow_any=True))


@router.callback_query(Req.ptype, F.data.startswith("rt:"))
async def r_ptype(cb: CallbackQuery, state: FSMContext):
    v = cb.data.split(":")[1]
    ptype = None if v == "any" else C.PTYPES[int(v)]
    await state.update_data(ptype=ptype)
    await state.set_state(Req.price)
    await cb.message.edit_text(f"✔️ {ptype or 'أي نوع'}")
    await cb.message.answer(
        "💰 الميزانية؟ مثال: <code>حتى 900 ألف</code> أو <code>800 ألف - مليون</code>، أو تخطي",
        reply_markup=cancel_kb(skip=True),
    )
    await cb.answer()


@router.message(Req.price, SKIP)
async def r_price_skip(message: Message, state: FSMContext):
    await state.update_data(min_price=None, max_price=None)
    await ask_area(message, state)


@router.message(Req.price, TEXT_INPUT)
async def r_price(message: Message, state: FSMContext):
    r = parse_range(message.text)
    if not r:
        await message.answer("ما فهمت، اكتب مثل: حتى 900 ألف")
        return
    await state.update_data(min_price=r[0], max_price=r[1])
    await ask_area(message, state)


async def ask_area(message: Message, state: FSMContext):
    await state.set_state(Req.area)
    await message.answer("📐 المساحة؟ مثال: <code>400-500</code> أو <code>300+</code>، أو تخطي", reply_markup=cancel_kb(skip=True))


@router.message(Req.area, SKIP)
async def r_area_skip(message: Message, state: FSMContext, bot: Bot):
    await state.update_data(min_area=None, max_area=None)
    await after_area(message, state, bot)


@router.message(Req.area, TEXT_INPUT)
async def r_area(message: Message, state: FSMContext, bot: Bot):
    r = parse_range(message.text)
    if not r:
        await message.answer("ما فهمت، اكتب مثل: 400-500")
        return
    await state.update_data(min_area=r[0], max_area=r[1])
    await after_area(message, state, bot)


async def after_area(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    if data.get("ptype") in C.NO_ROOMS:
        await save_request(message, state, bot, None)
        return
    await state.set_state(Req.rooms)
    await message.answer("🛏 أقل عدد غرف تبيه؟ (رقم) أو تخطي", reply_markup=cancel_kb(skip=True))


@router.message(Req.rooms, SKIP)
async def r_rooms_skip(message: Message, state: FSMContext, bot: Bot):
    await save_request(message, state, bot, None)


@router.message(Req.rooms, TEXT_INPUT)
async def r_rooms(message: Message, state: FSMContext, bot: Bot):
    v = parse_number(message.text)
    if v is None:
        await message.answer("اكتب رقم أو اضغط تخطي")
        return
    await save_request(message, state, bot, int(v))


async def save_request(message: Message, state: FSMContext, bot: Bot, rooms: int | None, uid: int | None = None):
    data = await state.get_data()
    await state.clear()
    uid = uid or message.from_user.id
    async with Session() as s:
        r = BuyerRequest(
            user_id=uid, deal=data["deal"], city=data["city"], district=data.get("district"),
            ptype=data.get("ptype"), min_price=data.get("min_price"), max_price=data.get("max_price"),
            min_area=data.get("min_area"), max_area=data.get("max_area"), min_rooms=rooms,
        )
        s.add(r)
        await s.commit()
        # العقارات الموجودة حالياً المطابقة
        q = select(Property).where(property_filter(deal=r.deal, city=r.city, ptype=r.ptype)).order_by(Property.approved_at.desc()).limit(300)
        existing = [p for p in (await s.execute(q)).scalars() if request_matches(r, p)]
    await message.answer(
        "✅ <b>تم حفظ طلبك</b> 🔔 بنرسل لك تنبيه أول ما ينزل عقار مطابق.\n\n" + request_summary(r),
        reply_markup=main_menu(uid),
    )
    if existing:
        await message.answer(f"👀 وفيه حالياً <b>{len(existing)}</b> عقار مطابق، هذي أحدثها:")
        for p in existing[:5]:
            await send_property(bot, message.chat.id, p)


@router.callback_query(F.data == "req_from_search")
async def req_from_search(cb: CallbackQuery, state: FSMContext, bot: Bot):
    data = await state.get_data()
    f = data.get("last_search")
    if not f:
        await cb.answer("ابدأ من «سجّل طلبك العقاري»", show_alert=True)
        return
    if await _active_count(cb.from_user.id) >= MAX_ACTIVE:
        await cb.answer("وصلت الحد الأقصى للطلبات النشطة", show_alert=True)
        return
    async with Session() as s:
        r = BuyerRequest(
            user_id=cb.from_user.id, deal=f["deal"], city=f["city"], ptype=f.get("ptype"),
            min_price=f.get("min_price"), max_price=f.get("max_price"),
            min_area=f.get("min_area"), max_area=f.get("max_area"),
        )
        s.add(r)
        await s.commit()
    await cb.message.edit_reply_markup(reply_markup=None)
    await cb.message.answer("✅ تم حفظ طلبك 🔔 بنبلغك أول ما ينزل عقار مطابق.\n\n" + request_summary(r))
    await cb.answer()


@router.message(StateFilter("*"), F.text == C.BTN_MY_REQS)
async def my_requests(message: Message, state: FSMContext):
    await state.clear()
    async with Session() as s:
        q = select(BuyerRequest).where(BuyerRequest.user_id == message.from_user.id, BuyerRequest.active.is_(True)).order_by(BuyerRequest.id.desc())
        reqs = list((await s.execute(q)).scalars())
    if not reqs:
        await message.answer(f"ما عندك طلبات محفوظة. سجل طلب من «{C.BTN_REQUEST}».")
        return
    for r in reqs:
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🗑 حذف الطلب", callback_data=f"rdel:{r.id}"),
        ]])
        await message.answer(request_summary(r), reply_markup=kb)


@router.callback_query(F.data.startswith("rdel:"))
async def del_request(cb: CallbackQuery):
    rid = int(cb.data.split(":")[1])
    async with Session() as s:
        r = await s.get(BuyerRequest, rid)
        if r and r.user_id == cb.from_user.id:
            r.active = False
            await s.commit()
    await cb.message.edit_text("🗑 تم حذف الطلب")
    await cb.answer()


@router.message(StateFilter(Req), ~F.text.in_(C.MENU_BUTTONS))
async def fallback(message: Message):
    await message.answer("استخدم الأزرار أو اكتب المطلوب، وللإلغاء /cancel")
