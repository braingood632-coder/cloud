from aiogram import Bot, F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import func, select

from .. import constants as C
from ..db import Office, Property, SearchLog, Session
from ..filters import SKIP, TEXT_INPUT
from ..keyboards import ask_skip, cancel_kb, city_kb, deal_kb, main_menu, ptype_kb
from ..services import property_filter, send_property
from ..utils import fmt_range, h, parse_range

router = Router()
PAGE = 5


class Search(StatesGroup):
    deal = State()
    city = State()
    ptype = State()
    price = State()
    area = State()


@router.message(StateFilter("*"), F.text == C.BTN_SEARCH)
async def start_search(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(Search.deal)
    await message.answer("🔎 <b>البحث عن عقار</b>", reply_markup=cancel_kb(skip=True))
    await message.answer("تبي شراء ولا إيجار؟", reply_markup=deal_kb("sd"))


@router.callback_query(Search.deal, F.data.startswith("sd:"))
async def s_deal(cb: CallbackQuery, state: FSMContext):
    deal = cb.data.split(":")[1]
    await state.update_data(deal=deal)
    await state.set_state(Search.city)
    await cb.message.edit_text(f"✔️ {C.DEALS[deal]}\n\n📍 اختر المدينة:", reply_markup=city_kb("sc", allow_other=False))
    await cb.answer()


@router.callback_query(Search.city, F.data.startswith("sc:"))
async def s_city(cb: CallbackQuery, state: FSMContext):
    city = C.CITIES[int(cb.data.split(":")[1])]
    await state.update_data(city=city)
    await state.set_state(Search.ptype)
    await cb.message.edit_text(f"✔️ {city}\n\n🏘 نوع العقار:", reply_markup=ptype_kb("st", allow_any=True))
    await cb.answer()


@router.callback_query(Search.ptype, F.data.startswith("st:"))
async def s_ptype(cb: CallbackQuery, state: FSMContext):
    v = cb.data.split(":")[1]
    ptype = None if v == "any" else C.PTYPES[int(v)]
    await state.update_data(ptype=ptype)
    await state.set_state(Search.price)
    await cb.message.edit_text(f"✔️ {ptype or 'أي نوع'}")
    await ask_skip(cb.message, "💰 اكتب نطاق السعر\nمثال: <code>800 ألف - مليون</code> أو <code>حتى 900 ألف</code>\nأو اضغط تخطي")
    await cb.answer()


@router.message(Search.price, SKIP)
async def s_price_skip(message: Message, state: FSMContext):
    await state.update_data(min_price=None, max_price=None)
    await ask_area(message, state)


@router.message(Search.price, TEXT_INPUT)
async def s_price(message: Message, state: FSMContext):
    r = parse_range(message.text)
    if not r:
        await message.answer("ما فهمت، اكتب مثل: 800 ألف - مليون")
        return
    await state.update_data(min_price=r[0], max_price=r[1])
    await ask_area(message, state)


async def ask_area(message: Message, state: FSMContext):
    await state.set_state(Search.area)
    await ask_skip(message, "📐 المساحة؟\nمثال: <code>300+</code> (300 فأكثر) أو <code>400-500</code>\nأو اضغط تخطي")


@router.message(Search.area, SKIP)
async def s_area_skip(message: Message, state: FSMContext, bot: Bot):
    await state.update_data(min_area=None, max_area=None)
    await run_search(message, state, bot)


@router.message(Search.area, TEXT_INPUT)
async def s_area(message: Message, state: FSMContext, bot: Bot):
    r = parse_range(message.text)
    if not r:
        await message.answer("ما فهمت، اكتب مثل: 300+ أو 400-500")
        return
    # رقم لحاله = الحد الأدنى
    await state.update_data(min_area=r[0], max_area=r[1])
    await run_search(message, state, bot)


async def run_search(message: Message, state: FSMContext, bot: Bot):
    f = await state.get_data()
    await state.clear()
    filters = {k: f.get(k) for k in ("deal", "city", "ptype", "min_price", "max_price", "min_area", "max_area")}
    async with Session() as s:
        total = await s.scalar(select(func.count(Property.id)).where(property_filter(**filters)))
        s.add(SearchLog(user_id=message.from_user.id, deal=f.get("deal"), city=f.get("city"),
                        ptype=f.get("ptype"), results=total or 0))
        await s.commit()
    summary = (
        f"🔎 {h(f.get('ptype') or 'أي نوع')} {C.DEALS[f['deal']]} في {h(f['city'])}\n"
        f"💰 {fmt_range(f.get('min_price'), f.get('max_price'), money=True)} | "
        f"📐 {fmt_range(f.get('min_area'), f.get('max_area'), unit=' م²')}"
    )
    await message.answer(f"{summary}\n\nالنتائج: <b>{total}</b>", reply_markup=main_menu(message.from_user.id))
    if not total:
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🔔 سجّل طلبك ونبلغك أول ما ينزل", callback_data="req_from_search"),
        ]])
        await state.update_data(last_search=filters)
        await message.answer("ما فيه عقار مطابق حالياً 😔", reply_markup=kb)
        return
    await state.update_data(last_search=filters)
    await send_page(message.chat.id, bot, filters, 0, total, state)


async def send_page(chat_id: int, bot: Bot, filters: dict, offset: int, total: int, state: FSMContext):
    async with Session() as s:
        q = (
            select(Property)
            .where(property_filter(**filters))
            .order_by(Property.featured_until.desc().nulls_last(), Property.approved_at.desc())
            .offset(offset).limit(PAGE)
        )
        props = list((await s.execute(q)).scalars())
        offices = {}
        for p in props:
            if p.office_id and p.office_id not in offices:
                offices[p.office_id] = await s.get(Office, p.office_id)
    for p in props:
        await send_property(bot, chat_id, p, offices.get(p.office_id))
    nxt = offset + PAGE
    if nxt < total:
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text=f"⬇️ المزيد ({total - nxt})", callback_data=f"smore:{nxt}"),
        ]])
        await bot.send_message(chat_id, f"عرض {nxt} من {total}", reply_markup=kb)
    else:
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🔔 نبهني بالجديد المطابق", callback_data="req_from_search"),
        ]])
        await bot.send_message(chat_id, "هذي كل النتائج ✅", reply_markup=kb)


@router.callback_query(F.data.startswith("smore:"))
async def more(cb: CallbackQuery, state: FSMContext, bot: Bot):
    data = await state.get_data()
    filters = data.get("last_search")
    if not filters:
        await cb.answer("ابدأ بحث جديد", show_alert=True)
        return
    offset = int(cb.data.split(":")[1])
    async with Session() as s:
        total = await s.scalar(select(func.count(Property.id)).where(property_filter(**filters)))
    await cb.message.edit_reply_markup(reply_markup=None)
    await cb.answer()
    await send_page(cb.message.chat.id, bot, filters, offset, total, state)


@router.message(StateFilter(Search), ~F.text.in_(C.MENU_BUTTONS))
async def fallback(message: Message):
    if message.text == C.BTN_SKIP:
        await message.answer("اختر من الأزرار فوق 👆")
        return
    await message.answer("استخدم الأزرار أو اكتب المطلوب، وللإلغاء /cancel")
