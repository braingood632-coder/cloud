"""قسم السيارات: أضف سيارتك، ابحث، سجّل طلب، سياراتي، طلبات السيارات"""
from datetime import datetime, timedelta

from aiogram import Bot, F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import func, select

from .. import constants as C
from ..car_services import (
    car_filter, car_fingerprint, car_text, delete_car_messages, find_duplicate, get_showroom,
    request_matches, request_summary, send_car, send_for_review, year_range,
)
from ..config import config
from ..db import Car, CarRequest, CarSearchLog, Session, Showroom
from ..filters import SKIP, TEXT_INPUT
from ..keyboards import (
    cancel_kb, car_city_kb, condition_kb, contact_kb, main_menu, make_kb, owner_car_kb, photos_kb,
    remove_kb, transmission_kb,
)
from ..services import now
from ..utils import fmt_num, fmt_price, fmt_range, h, parse_number, parse_phone, parse_range

router = Router()

MAX_PENDING = 5
MAX_ACTIVE_REQ = 10
PAGE = 5


def _max_year() -> int:
    return datetime.utcnow().year + 1


# ======================== أضف سيارتك ========================

class CAdd(StatesGroup):
    city = State()
    city_other = State()
    make = State()
    make_other = State()
    model = State()
    year = State()
    mileage = State()
    transmission = State()
    condition = State()
    price = State()
    desc = State()
    photos = State()
    contact = State()
    confirm = State()


@router.message(StateFilter("*"), F.text == C.BTN_C_ADD)
async def start_add(message: Message, state: FSMContext):
    await state.clear()
    async with Session() as s:
        pending = await s.scalar(
            select(func.count(Car.id)).where(Car.owner_id == message.from_user.id, Car.status == "pending")
        )
    if pending >= MAX_PENDING:
        await message.answer("عندك إعلانات كثيرة قيد المراجعة، انتظر اعتمادها أول 🙏")
        return
    from .. import subscription
    if not await subscription.guard(message):
        return
    await state.set_state(CAdd.city)
    await message.answer("🚗 <b>إضافة سيارة للبيع</b>\n\nتقدر تلغي بأي وقت بـ /cancel", reply_markup=cancel_kb())
    await message.answer("📍 السيارة في أي مدينة؟", reply_markup=car_city_kb("cac"))


@router.callback_query(CAdd.city, F.data.startswith("cac:"))
async def a_city(cb: CallbackQuery, state: FSMContext):
    v = cb.data.split(":")[1]
    if v == "other":
        await state.set_state(CAdd.city_other)
        await cb.message.edit_text("✍️ اكتب اسم المدينة:")
    else:
        await state.update_data(city=C.CITIES[int(v)])
        await state.set_state(CAdd.make)
        await cb.message.edit_text(f"✔️ {C.CITIES[int(v)]}\n\n🚗 اختر الماركة:", reply_markup=make_kb("cam"))
    await cb.answer()


@router.message(CAdd.city_other, TEXT_INPUT)
async def a_city_other(message: Message, state: FSMContext):
    await state.update_data(city=message.text.strip()[:60])
    await state.set_state(CAdd.make)
    await message.answer("🚗 اختر الماركة:", reply_markup=make_kb("cam"))


@router.callback_query(CAdd.make, F.data.startswith("cam:"))
async def a_make(cb: CallbackQuery, state: FSMContext):
    v = cb.data.split(":")[1]
    if v == "other":
        await state.set_state(CAdd.make_other)
        await cb.message.edit_text("✍️ اكتب اسم الماركة:")
    else:
        make = C.MAKES[int(v)]
        await state.update_data(make=make)
        await state.set_state(CAdd.model)
        await cb.message.edit_text(f"✔️ {make}")
        await cb.message.answer("✍️ اكتب الموديل/الفئة (مثال: كامري GLX):", reply_markup=cancel_kb())
    await cb.answer()


@router.message(CAdd.make_other, TEXT_INPUT)
async def a_make_other(message: Message, state: FSMContext):
    await state.update_data(make=message.text.strip()[:60])
    await state.set_state(CAdd.model)
    await message.answer("✍️ اكتب الموديل/الفئة (مثال: كامري GLX):", reply_markup=cancel_kb())


@router.message(CAdd.model, TEXT_INPUT)
async def a_model(message: Message, state: FSMContext):
    await state.update_data(model=message.text.strip()[:90])
    await state.set_state(CAdd.year)
    await message.answer("📅 سنة الصنع (مثال: 2020):", reply_markup=cancel_kb())


@router.message(CAdd.year, TEXT_INPUT)
async def a_year(message: Message, state: FSMContext):
    v = parse_number(message.text)
    if not v or not (1950 <= v <= _max_year()):
        await message.answer("اكتب سنة الصنع رقم، مثال: 2020")
        return
    await state.update_data(year=int(v))
    await state.set_state(CAdd.mileage)
    await message.answer("🛣 الممشى بالكيلو (مثال: 85000 أو 85 ألف)، أو اضغط تخطي:", reply_markup=cancel_kb(skip=True))


@router.message(CAdd.mileage, SKIP)
async def a_mileage_skip(message: Message, state: FSMContext):
    await state.update_data(mileage=None)
    await ask_transmission(message, state)


@router.message(CAdd.mileage, TEXT_INPUT)
async def a_mileage(message: Message, state: FSMContext):
    v = parse_number(message.text)
    if v is None or v < 0 or v > 3_000_000:
        await message.answer("اكتب الممشى رقم، مثال: 85000، أو اضغط تخطي")
        return
    await state.update_data(mileage=int(v))
    await ask_transmission(message, state)


async def ask_transmission(message: Message, state: FSMContext):
    await state.set_state(CAdd.transmission)
    await message.answer("⚙️ نوع القير:", reply_markup=transmission_kb("cat"))


@router.callback_query(CAdd.transmission, F.data.startswith("cat:"))
async def a_transmission(cb: CallbackQuery, state: FSMContext):
    t = C.TRANSMISSIONS[int(cb.data.split(":")[1])]
    await state.update_data(transmission=t)
    await state.set_state(CAdd.condition)
    await cb.message.edit_text(f"✔️ {t}\n\n✨ حالة السيارة:", reply_markup=condition_kb("cacd"))
    await cb.answer()


@router.callback_query(CAdd.condition, F.data.startswith("cacd:"))
async def a_condition(cb: CallbackQuery, state: FSMContext):
    cond = C.CONDITIONS[int(cb.data.split(":")[1])]
    await state.update_data(condition=cond)
    await state.set_state(CAdd.price)
    await cb.message.edit_text(f"✔️ {cond}")
    await cb.message.answer("💰 اكتب السعر\nمثال: 75 ألف ، 120000\nأو اضغط تخطي ويظهر «على السوم»",
                            reply_markup=cancel_kb(skip=True))
    await cb.answer()


@router.message(CAdd.price, SKIP)
async def a_price_skip(message: Message, state: FSMContext):
    await state.update_data(price=None)
    await ask_desc(message, state)


@router.message(CAdd.price, TEXT_INPUT)
async def a_price(message: Message, state: FSMContext):
    v = parse_number(message.text)
    if not v or v < 500:
        await message.answer("ما فهمت السعر، اكتبه مثل: 75 ألف أو 120000، أو اضغط تخطي")
        return
    await state.update_data(price=v)
    await ask_desc(message, state)


async def ask_desc(message: Message, state: FSMContext):
    await state.set_state(CAdd.desc)
    await message.answer(
        "📝 اكتب المواصفات والملاحظات باختصار\n(مثال: فل كامل، وكالة، صبغ الوكالة، الفحص ساري، تأمين)\nأو اضغط تخطي",
        reply_markup=cancel_kb(skip=True),
    )


@router.message(CAdd.desc, SKIP)
async def a_desc_skip(message: Message, state: FSMContext):
    await state.update_data(description=None)
    await ask_photos(message, state)


@router.message(CAdd.desc, TEXT_INPUT)
async def a_desc(message: Message, state: FSMContext):
    await state.update_data(description=message.text.strip()[:600])
    await ask_photos(message, state)


async def ask_photos(message: Message, state: FSMContext):
    await state.set_state(CAdd.photos)
    await state.update_data(photos=[])
    await message.answer(
        f"📸 أرسل صور السيارة (حتى {C.MAX_PHOTOS} صور)، وبعد ما تخلص اضغط «{C.BTN_DONE}».\nأو اضغط «{C.BTN_SKIP}» إذا ما عندك صور.",
        reply_markup=photos_kb(),
    )


@router.message(CAdd.photos, F.photo)
async def a_photo(message: Message, state: FSMContext):
    data = await state.get_data()
    photos = data.get("photos", [])
    if len(photos) >= C.MAX_PHOTOS:
        return
    ph = message.photo[-1]
    photos.append({"id": ph.file_id, "u": ph.file_unique_id})
    await state.update_data(photos=photos)
    if len(photos) == 1 and not message.media_group_id:
        await message.answer(f"✔️ وصلت الصورة. أرسل باقي الصور أو اضغط «{C.BTN_DONE}».")
    if len(photos) == C.MAX_PHOTOS:
        await message.answer(f"وصلت {C.MAX_PHOTOS} صور (الحد الأقصى). اضغط «{C.BTN_DONE}».")


@router.message(CAdd.photos, F.document)
async def a_photo_file(message: Message):
    await message.answer("أرسل الصور كصورة (مو ملف) لو سمحت 🙏")


@router.message(CAdd.photos, F.text.in_({C.BTN_DONE, C.BTN_SKIP}))
async def a_photos_done(message: Message, state: FSMContext):
    data = await state.get_data()
    if not data.get("photos") and message.text == C.BTN_DONE:
        await message.answer(f"ما وصلتني صور. أرسل صورة أو اضغط «{C.BTN_SKIP}»")
        return
    await state.set_state(CAdd.contact)
    await message.answer(
        f"✔️ {len(data.get('photos', []))} صور\n\n"
        "📞 وسيلة التواصل: اضغط «أرسل رقمي» أو اكتب رقم الجوال (مثال: 0501234567)\n"
        "أو اضغط تخطي ويتواصلون معك على تيليجرام",
        reply_markup=contact_kb(skip=True),
    )


@router.message(CAdd.contact, SKIP)
async def a_contact_skip(message: Message, state: FSMContext, bot: Bot):
    u = message.from_user
    await state.update_data(contact=f"@{u.username}" if u.username else f"tg:{u.id}")
    await show_preview(message, state, bot)


@router.message(CAdd.contact, F.contact)
async def a_contact_share(message: Message, state: FSMContext, bot: Bot):
    await state.update_data(contact=parse_phone(message.contact.phone_number) or message.contact.phone_number)
    await show_preview(message, state, bot)


@router.message(CAdd.contact, TEXT_INPUT)
async def a_contact_text(message: Message, state: FSMContext, bot: Bot):
    phone = parse_phone(message.text)
    if not phone:
        await message.answer("الرقم غير صحيح، اكتبه مثل: 0501234567")
        return
    await state.update_data(contact=phone)
    await show_preview(message, state, bot)


def _build(data: dict, owner_id: int) -> Car:
    return Car(
        owner_id=owner_id, city=data["city"], make=data["make"], model=data["model"], year=data["year"],
        mileage=data.get("mileage"), transmission=data.get("transmission"), condition=data.get("condition"),
        price=data.get("price"), description=data.get("description"), photos=data.get("photos", []),
        contact=data["contact"],
    )


async def show_preview(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    c = _build(data, message.from_user.id)
    c.id = 0
    await state.set_state(CAdd.confirm)
    text = "👀 <b>معاينة الإعلان</b>\n\n" + car_text(c, with_contact=True).replace("🔖 رقم إعلان السيارة: 0", "")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📤 إرسال للمراجعة", callback_data="casub:yes")],
        [InlineKeyboardButton(text="❌ إلغاء", callback_data="casub:no")],
    ])
    await message.answer("آخر خطوة 👇", reply_markup=remove_kb)
    if data.get("photos"):
        await bot.send_photo(message.chat.id, data["photos"][0]["id"], caption=text[:1024], reply_markup=kb)
    else:
        await message.answer(text, reply_markup=kb)


@router.callback_query(CAdd.confirm, F.data.startswith("casub:"))
async def a_submit(cb: CallbackQuery, state: FSMContext, bot: Bot):
    if cb.data.endswith("no"):
        await state.clear()
        if cb.message.photo:
            await cb.message.edit_caption(caption="تم إلغاء الإعلان.")
        else:
            await cb.message.edit_text("تم إلغاء الإعلان.")
        await cb.message.answer("القائمة 👇", reply_markup=main_menu(cb.from_user.id))
        await cb.answer()
        return
    from .. import subscription
    if not await subscription.guard(cb.message, cb.from_user.id):
        await state.clear()
        await cb.message.edit_reply_markup(reply_markup=None)
        await cb.answer()
        return
    data = await state.get_data()
    await state.clear()
    async with Session() as s:
        c = _build(data, cb.from_user.id)
        showroom = await s.scalar(
            select(Showroom).where(Showroom.owner_id == cb.from_user.id, Showroom.status == "approved").limit(1)
        )
        if showroom:
            c.showroom_id = showroom.id
        c.fingerprint = car_fingerprint(c)
        s.add(c)
        await s.flush()
        dup = await find_duplicate(s, c)
        if dup:
            c.duplicate_of = dup.id
        await s.commit()
    await cb.message.edit_reply_markup(reply_markup=None)
    await cb.message.answer(
        f"✅ وصل إعلان سيارتك (رقم {c.id}) للإدارة للمراجعة.\nبنبلغك أول ما يعتمد وينشر 🙏",
        reply_markup=main_menu(cb.from_user.id),
    )
    await cb.answer()
    await send_for_review(bot, c)


# ======================== ابحث عن سيارة ========================

class CSearch(StatesGroup):
    city = State()
    make = State()
    price = State()
    year = State()


@router.message(StateFilter("*"), F.text == C.BTN_C_SEARCH)
async def start_search(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(CSearch.city)
    await message.answer("🔎 <b>البحث عن سيارة</b>", reply_markup=cancel_kb())
    await message.answer("📍 المدينة:", reply_markup=car_city_kb("csc", allow_other=False, allow_any=True))


@router.callback_query(CSearch.city, F.data.startswith("csc:"))
async def s_city(cb: CallbackQuery, state: FSMContext):
    v = cb.data.split(":")[1]
    city = None if v == "any" else C.CITIES[int(v)]
    await state.update_data(city=city)
    await state.set_state(CSearch.make)
    await cb.message.edit_text(f"✔️ {city or 'كل المدن'}\n\n🚗 الماركة:",
                               reply_markup=make_kb("csm", allow_any=True, allow_other=False))
    await cb.answer()


@router.callback_query(CSearch.make, F.data.startswith("csm:"))
async def s_make(cb: CallbackQuery, state: FSMContext):
    v = cb.data.split(":")[1]
    make = None if v == "any" else C.MAKES[int(v)]
    await state.update_data(make=make)
    await state.set_state(CSearch.price)
    await cb.message.edit_text(f"✔️ {make or 'أي ماركة'}")
    await cb.message.answer(
        "💰 اكتب نطاق السعر\nمثال: <code>50 - 80 ألف</code> أو <code>حتى 100 ألف</code>\nأو اضغط تخطي",
        reply_markup=cancel_kb(skip=True),
    )
    await cb.answer()


@router.message(CSearch.price, SKIP)
async def s_price_skip(message: Message, state: FSMContext):
    await state.update_data(min_price=None, max_price=None)
    await ask_year(message, state)


@router.message(CSearch.price, TEXT_INPUT)
async def s_price(message: Message, state: FSMContext):
    r = parse_range(message.text)
    if not r:
        await message.answer("ما فهمت، اكتب مثل: 50 - 80 ألف")
        return
    await state.update_data(min_price=r[0], max_price=r[1])
    await ask_year(message, state)


async def ask_year(message: Message, state: FSMContext):
    await state.set_state(CSearch.year)
    await message.answer(
        "📅 سنة الصنع؟\nمثال: <code>2018+</code> (2018 فأحدث) أو <code>2015-2020</code>\nأو اضغط تخطي",
        reply_markup=cancel_kb(skip=True),
    )


def _years(text: str) -> tuple[int | None, int | None] | None:
    r = parse_range(text)
    if not r:
        return None
    a, b = (int(x) if x else None for x in r)
    for y in (a, b):
        if y is not None and not (1950 <= y <= _max_year()):
            return None
    return a, b


@router.message(CSearch.year, SKIP)
async def s_year_skip(message: Message, state: FSMContext, bot: Bot):
    await state.update_data(min_year=None, max_year=None)
    await run_search(message, state, bot)


@router.message(CSearch.year, TEXT_INPUT)
async def s_year(message: Message, state: FSMContext, bot: Bot):
    r = _years(message.text)
    if not r:
        await message.answer("ما فهمت، اكتب مثل: 2018+ أو 2015-2020")
        return
    await state.update_data(min_year=r[0], max_year=r[1])
    await run_search(message, state, bot)


async def run_search(message: Message, state: FSMContext, bot: Bot):
    f = await state.get_data()
    await state.clear()
    filters = {k: f.get(k) for k in ("city", "make", "min_price", "max_price", "min_year", "max_year")}
    async with Session() as s:
        total = await s.scalar(select(func.count(Car.id)).where(car_filter(**filters)))
        s.add(CarSearchLog(user_id=message.from_user.id, city=f.get("city"), make=f.get("make"), results=total or 0))
        await s.commit()
    yr = f.get("min_year"), f.get("max_year")
    summary = (
        f"🔎 {h(f.get('make') or 'أي ماركة')} في {h(f.get('city') or 'كل المدن')}\n"
        f"💰 {fmt_range(f.get('min_price'), f.get('max_price'), money=True)} | "
        f"📅 {year_range(*yr)}"
    )
    await message.answer(f"{summary}\n\nالنتائج: <b>{total}</b>", reply_markup=main_menu(message.from_user.id))
    await state.update_data(last_car_search=filters)
    if not total:
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🔔 سجّل طلبك ونبلغك أول ما تنزل", callback_data="creq_from_search"),
        ]])
        await message.answer("ما فيه سيارة مطابقة حالياً 😔", reply_markup=kb)
        return
    await send_page(message.chat.id, bot, filters, 0, total)


async def send_page(chat_id: int, bot: Bot, filters: dict, offset: int, total: int):
    async with Session() as s:
        q = (select(Car).where(car_filter(**filters))
             .order_by(Car.featured_until.desc().nulls_last(), Car.approved_at.desc())
             .offset(offset).limit(PAGE))
        cars = list((await s.execute(q)).scalars())
        rooms = {}
        for c in cars:
            if c.showroom_id and c.showroom_id not in rooms:
                rooms[c.showroom_id] = await s.get(Showroom, c.showroom_id)
    for c in cars:
        await send_car(bot, chat_id, c, rooms.get(c.showroom_id))
    nxt = offset + PAGE
    if nxt < total:
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text=f"⬇️ المزيد ({total - nxt})", callback_data=f"csmore:{nxt}"),
        ]])
        await bot.send_message(chat_id, f"عرض {nxt} من {total}", reply_markup=kb)
    else:
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🔔 نبهني بالجديد المطابق", callback_data="creq_from_search"),
        ]])
        await bot.send_message(chat_id, "هذي كل النتائج ✅", reply_markup=kb)


@router.callback_query(F.data.startswith("csmore:"))
async def s_more(cb: CallbackQuery, state: FSMContext, bot: Bot):
    filters = (await state.get_data()).get("last_car_search")
    if not filters:
        await cb.answer("ابدأ بحث جديد", show_alert=True)
        return
    offset = int(cb.data.split(":")[1])
    async with Session() as s:
        total = await s.scalar(select(func.count(Car.id)).where(car_filter(**filters)))
    await cb.message.edit_reply_markup(reply_markup=None)
    await cb.answer()
    await send_page(cb.message.chat.id, bot, filters, offset, total)


# ======================== سجّل طلب سيارة ========================

class CReq(StatesGroup):
    city = State()
    city_other = State()
    make = State()
    make_other = State()
    model = State()
    year = State()
    price = State()
    transmission = State()


async def _active_reqs(uid: int) -> int:
    async with Session() as s:
        return await s.scalar(
            select(func.count(CarRequest.id)).where(CarRequest.user_id == uid, CarRequest.active.is_(True))
        )


@router.message(StateFilter("*"), F.text == C.BTN_C_REQUEST)
async def start_req(message: Message, state: FSMContext):
    await state.clear()
    if await _active_reqs(message.from_user.id) >= MAX_ACTIVE_REQ:
        await message.answer(f"عندك {MAX_ACTIVE_REQ} طلبات نشطة، احذف واحد من «{C.BTN_C_MY_REQS}» أول.")
        return
    await state.set_state(CReq.city)
    await message.answer(
        "🔔 <b>سجّل طلب سيارة</b>\nحدد السيارة اللي تدور عليها، وأول ما تنزل سيارة مطابقة يوصلك تنبيه.",
        reply_markup=cancel_kb(),
    )
    await message.answer("📍 المدينة:", reply_markup=car_city_kb("crc", allow_any=True))


@router.callback_query(CReq.city, F.data.startswith("crc:"))
async def r_city(cb: CallbackQuery, state: FSMContext):
    v = cb.data.split(":")[1]
    if v == "other":
        await state.set_state(CReq.city_other)
        await cb.message.edit_text("✍️ اكتب اسم المدينة:")
        await cb.answer()
        return
    city = None if v == "any" else C.CITIES[int(v)]
    await state.update_data(city=city)
    await state.set_state(CReq.make)
    await cb.message.edit_text(f"✔️ {city or 'كل المدن'}\n\n🚗 الماركة:", reply_markup=make_kb("crm", allow_any=True))
    await cb.answer()


@router.message(CReq.city_other, TEXT_INPUT)
async def r_city_other(message: Message, state: FSMContext):
    await state.update_data(city=message.text.strip()[:60])
    await state.set_state(CReq.make)
    await message.answer("🚗 الماركة:", reply_markup=make_kb("crm", allow_any=True))


@router.callback_query(CReq.make, F.data.startswith("crm:"))
async def r_make(cb: CallbackQuery, state: FSMContext):
    v = cb.data.split(":")[1]
    if v == "other":
        await state.set_state(CReq.make_other)
        await cb.message.edit_text("✍️ اكتب اسم الماركة:")
        await cb.answer()
        return
    make = None if v == "any" else C.MAKES[int(v)]
    await state.update_data(make=make)
    await cb.message.edit_text(f"✔️ {make or 'أي ماركة'}")
    await ask_model(cb.message, state)
    await cb.answer()


@router.message(CReq.make_other, TEXT_INPUT)
async def r_make_other(message: Message, state: FSMContext):
    await state.update_data(make=message.text.strip()[:60])
    await ask_model(message, state)


async def ask_model(message: Message, state: FSMContext):
    await state.set_state(CReq.model)
    await message.answer("✍️ موديل معين؟ اكتبه (مثال: كامري)، أو اضغط تخطي", reply_markup=cancel_kb(skip=True))


@router.message(CReq.model, SKIP)
@router.message(CReq.model, TEXT_INPUT)
async def r_model(message: Message, state: FSMContext):
    await state.update_data(model=None if message.text == C.BTN_SKIP else message.text.strip()[:90])
    await state.set_state(CReq.year)
    await message.answer("📅 سنة الصنع؟ مثال: <code>2018+</code> أو <code>2015-2020</code>، أو تخطي",
                         reply_markup=cancel_kb(skip=True))


@router.message(CReq.year, SKIP)
async def r_year_skip(message: Message, state: FSMContext):
    await state.update_data(min_year=None, max_year=None)
    await ask_budget(message, state)


@router.message(CReq.year, TEXT_INPUT)
async def r_year(message: Message, state: FSMContext):
    r = _years(message.text)
    if not r:
        await message.answer("ما فهمت، اكتب مثل: 2018+ أو 2015-2020")
        return
    await state.update_data(min_year=r[0], max_year=r[1])
    await ask_budget(message, state)


async def ask_budget(message: Message, state: FSMContext):
    await state.set_state(CReq.price)
    await message.answer("💰 الميزانية؟ مثال: <code>حتى 90 ألف</code> أو <code>60 - 90 ألف</code>، أو تخطي",
                         reply_markup=cancel_kb(skip=True))


@router.message(CReq.price, SKIP)
async def r_price_skip(message: Message, state: FSMContext):
    await state.update_data(min_price=None, max_price=None)
    await ask_req_transmission(message, state)


@router.message(CReq.price, TEXT_INPUT)
async def r_price(message: Message, state: FSMContext):
    r = parse_range(message.text)
    if not r:
        await message.answer("ما فهمت، اكتب مثل: حتى 90 ألف")
        return
    await state.update_data(min_price=r[0], max_price=r[1])
    await ask_req_transmission(message, state)


async def ask_req_transmission(message: Message, state: FSMContext):
    await state.set_state(CReq.transmission)
    await message.answer("⚙️ نوع القير:", reply_markup=transmission_kb("crt", allow_any=True))


@router.callback_query(CReq.transmission, F.data.startswith("crt:"))
async def r_transmission(cb: CallbackQuery, state: FSMContext, bot: Bot):
    v = cb.data.split(":")[1]
    t = None if v == "any" else C.TRANSMISSIONS[int(v)]
    await cb.message.edit_text(f"✔️ {t or 'أي قير'}")
    await cb.answer()
    data = await state.get_data()
    await state.clear()
    uid = cb.from_user.id
    async with Session() as s:
        r = CarRequest(
            user_id=uid, city=data.get("city"), make=data.get("make"), model=data.get("model"),
            min_year=data.get("min_year"), max_year=data.get("max_year"),
            min_price=data.get("min_price"), max_price=data.get("max_price"), transmission=t,
        )
        s.add(r)
        await s.commit()
        q = select(Car).where(car_filter(city=r.city)).order_by(Car.approved_at.desc()).limit(300)
        existing = [c for c in (await s.execute(q)).scalars() if request_matches(r, c)]
    await cb.message.answer(
        "✅ <b>تم حفظ طلبك</b> 🔔 بنرسل لك تنبيه أول ما تنزل سيارة مطابقة.\n\n" + request_summary(r),
        reply_markup=main_menu(uid),
    )
    if existing:
        await cb.message.answer(f"👀 وفيه حالياً <b>{len(existing)}</b> سيارة مطابقة، هذي أحدثها:")
        for c in existing[:5]:
            await send_car(bot, cb.message.chat.id, c)


@router.callback_query(F.data == "creq_from_search")
async def req_from_search(cb: CallbackQuery, state: FSMContext):
    f = (await state.get_data()).get("last_car_search")
    if not f:
        await cb.answer(f"ابدأ من «{C.BTN_C_REQUEST}»", show_alert=True)
        return
    if await _active_reqs(cb.from_user.id) >= MAX_ACTIVE_REQ:
        await cb.answer("وصلت الحد الأقصى للطلبات النشطة", show_alert=True)
        return
    async with Session() as s:
        r = CarRequest(user_id=cb.from_user.id, city=f.get("city"), make=f.get("make"),
                       min_price=f.get("min_price"), max_price=f.get("max_price"),
                       min_year=f.get("min_year"), max_year=f.get("max_year"))
        s.add(r)
        await s.commit()
    await cb.message.edit_reply_markup(reply_markup=None)
    await cb.message.answer("✅ تم حفظ طلبك 🔔 بنبلغك أول ما تنزل سيارة مطابقة.\n\n" + request_summary(r))
    await cb.answer()


@router.message(StateFilter("*"), F.text == C.BTN_C_MY_REQS)
async def my_requests(message: Message, state: FSMContext):
    await state.clear()
    async with Session() as s:
        q = (select(CarRequest).where(CarRequest.user_id == message.from_user.id, CarRequest.active.is_(True))
             .order_by(CarRequest.id.desc()))
        reqs = list((await s.execute(q)).scalars())
    if not reqs:
        await message.answer(f"ما عندك طلبات سيارات محفوظة. سجل طلب من «{C.BTN_C_REQUEST}».")
        return
    for r in reqs:
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🗑 حذف الطلب", callback_data=f"crdel:{r.id}"),
        ]])
        await message.answer(request_summary(r), reply_markup=kb)


@router.callback_query(F.data.startswith("crdel:"))
async def del_request(cb: CallbackQuery):
    rid = int(cb.data.split(":")[1])
    async with Session() as s:
        r = await s.get(CarRequest, rid)
        if r and r.user_id == cb.from_user.id:
            r.active = False
            await s.commit()
    await cb.message.edit_text("🗑 تم حذف الطلب")
    await cb.answer()


# ======================== سياراتي ========================

def short(c: Car) -> str:
    exp = f"\n⏳ ينتهي: {c.expires_at:%Y-%m-%d}" if c.status == "approved" and c.expires_at else ""
    rr = f"\nالسبب: {h(c.reject_reason)}" if c.status == "rejected" and c.reject_reason else ""
    feat = "\n⭐ مميز" if c.featured_until and c.featured_until > now() else ""
    st = "🔒 مباعة" if c.status == "closed" else C.CAR_STATUS_AR.get(c.status, c.status)
    km = f"{fmt_num(c.mileage)} كم" if c.mileage is not None else "-"
    return (
        f"🔖 <b>سيارة {c.id}</b> | {st}\n"
        f"🚗 {h(c.make)} {h(c.model)} {c.year} - {h(c.city)}\n"
        f"🛣 {km} | 💰 {fmt_price(c.price) if c.price else 'على السوم'}\n"
        f"👁 المشاهدات: {c.views}{exp}{rr}{feat}"
    )


@router.message(StateFilter("*"), F.text == C.BTN_C_MY)
async def my_cars(message: Message, state: FSMContext):
    await state.clear()
    async with Session() as s:
        q = (select(Car).where(Car.owner_id == message.from_user.id, Car.status != "deleted")
             .order_by(Car.id.desc()).limit(20))
        cars = list((await s.execute(q)).scalars())
    if not cars:
        await message.answer(f"ما عندك إعلانات سيارات. أضف سيارتك من «{C.BTN_C_ADD}».")
        return
    for c in cars:
        await message.answer(short(c), reply_markup=owner_car_kb(c))


async def _own(cb: CallbackQuery, s) -> Car | None:
    c = await s.get(Car, int(cb.data.split(":")[-1]))
    if not c or c.owner_id != cb.from_user.id:
        await cb.answer("غير متاح", show_alert=True)
        return None
    return c


@router.callback_query(F.data.startswith("cmclose:"))
async def close_car(cb: CallbackQuery, bot: Bot):
    async with Session() as s:
        c = await _own(cb, s)
        if not c:
            return
        if c.status not in ("approved", "expired"):
            await cb.answer("ما يمديك تقفله الحين", show_alert=True)
            return
        c.status = "closed"
        c.publish_requested = False
        await s.commit()
    await delete_car_messages(bot, c)
    await cb.message.edit_text(short(c) + "\n\n🎉 مبروك! تم إغلاق الإعلان.")
    await cb.answer()


@router.callback_query(F.data.startswith("cmrenew:"))
async def renew_car(cb: CallbackQuery):
    async with Session() as s:
        c = await _own(cb, s)
        if not c:
            return
        if c.status != "expired":
            await cb.answer("الإعلان مو منتهي", show_alert=True)
            return
        c.status = "approved"
        c.expires_at = now() + timedelta(days=config.listing_days)
        c.publish_requested = True
        await s.commit()
    await cb.message.edit_text(short(c) + f"\n\n♻️ تم التجديد {config.listing_days} يوم وبيعاد نشره في القروب.")
    await cb.answer()


@router.callback_query(F.data.startswith("cmdel:"))
async def del_car(cb: CallbackQuery):
    async with Session() as s:
        c = await _own(cb, s)
        if not c:
            return
        if c.status == "approved":
            await cb.answer("أقفل الإعلان أول", show_alert=True)
            return
        c.status = "deleted"
        await s.commit()
    await cb.message.edit_text(f"🗑 تم حذف إعلان السيارة {c.id}")
    await cb.answer()


@router.message(StateFilter(CAdd, CSearch, CReq), ~F.text.in_(C.MENU_BUTTONS))
async def fallback(message: Message):
    await message.answer("استخدم الأزرار أو اكتب المطلوب، وللإلغاء /cancel")
