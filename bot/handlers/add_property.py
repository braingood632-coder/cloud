from datetime import timedelta

from aiogram import Bot, F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import func, select

from .. import constants as C
from ..config import config
from ..db import Office, Property, Session
from ..filters import SKIP, TEXT_INPUT
from ..keyboards import (
    cancel_kb, city_kb, contact_kb, deal_kb, facade_kb, location_kb, main_menu, photos_kb, ptype_kb,
    remove_kb,
)
from ..services import find_duplicate, now, property_text, send_for_review
from ..utils import fingerprint, fmt_price, h, parse_location_link, parse_number, parse_phone

router = Router()

MAX_PENDING = 5


class Add(StatesGroup):
    deal = State()
    city = State()
    city_other = State()
    district = State()
    ptype = State()
    area = State()
    price = State()
    rooms = State()
    facade = State()
    desc = State()
    photos = State()
    location = State()
    contact = State()
    license = State()
    confirm = State()


@router.message(StateFilter("*"), F.text == C.BTN_ADD)
async def start_add(message: Message, state: FSMContext):
    await state.clear()
    async with Session() as s:
        pending = await s.scalar(
            select(func.count(Property.id)).where(Property.owner_id == message.from_user.id, Property.status == "pending")
        )
    if pending >= MAX_PENDING:
        await message.answer("عندك إعلانات كثيرة قيد المراجعة، انتظر اعتمادها أول 🙏")
        return
    from .. import subscription
    if not await subscription.guard(message):
        return
    await state.set_state(Add.deal)
    await message.answer("🏠 <b>إضافة عقار جديد</b>\n\nتقدر تلغي بأي وقت بـ /cancel", reply_markup=cancel_kb())
    await message.answer("العقار للبيع ولا للإيجار؟", reply_markup=deal_kb("ad"))


@router.callback_query(Add.deal, F.data.startswith("ad:"))
async def got_deal(cb: CallbackQuery, state: FSMContext):
    deal = cb.data.split(":")[1]
    await state.update_data(deal=deal)
    await state.set_state(Add.city)
    await cb.message.edit_text(f"✔️ {C.DEALS[deal]}\n\n📍 اختر المدينة:", reply_markup=city_kb("ac"))
    await cb.answer()


@router.callback_query(Add.city, F.data.startswith("ac:"))
async def got_city(cb: CallbackQuery, state: FSMContext):
    v = cb.data.split(":")[1]
    if v == "other":
        await state.set_state(Add.city_other)
        await cb.message.edit_text("✍️ اكتب اسم المدينة:")
    else:
        city = C.CITIES[int(v)]
        await state.update_data(city=city)
        await state.set_state(Add.district)
        await cb.message.edit_text(f"✔️ {city}")
        await cb.message.answer("🏘 اكتب اسم الحي (مثال: النرجس) أو اضغط تخطي:", reply_markup=cancel_kb(skip=True))
    await cb.answer()


@router.message(Add.city_other, TEXT_INPUT)
async def got_city_other(message: Message, state: FSMContext):
    await state.update_data(city=message.text.strip()[:60])
    await state.set_state(Add.district)
    await message.answer("🏘 اكتب اسم الحي أو اضغط تخطي:", reply_markup=cancel_kb(skip=True))


@router.message(Add.district, SKIP)
@router.message(Add.district, TEXT_INPUT)
async def got_district(message: Message, state: FSMContext):
    await state.update_data(district="" if message.text == C.BTN_SKIP else message.text.strip()[:100])
    await state.set_state(Add.ptype)
    await message.answer("🏘 نوع العقار:", reply_markup=ptype_kb("at"))


@router.callback_query(Add.ptype, F.data.startswith("at:"))
async def got_ptype(cb: CallbackQuery, state: FSMContext):
    ptype = C.PTYPES[int(cb.data.split(":")[1])]
    await state.update_data(ptype=ptype)
    await state.set_state(Add.area)
    await cb.message.edit_text(f"✔️ {ptype}")
    await cb.message.answer("📐 اكتب المساحة بالمتر المربع (مثال: 375) أو اضغط تخطي:", reply_markup=cancel_kb(skip=True))
    await cb.answer()


@router.message(Add.area, SKIP)
async def skip_area(message: Message, state: FSMContext):
    await state.update_data(area=None)
    await ask_price(message, state)


@router.message(Add.area, TEXT_INPUT)
async def got_area(message: Message, state: FSMContext):
    v = parse_number(message.text)
    if not v or v < 10 or v > 10_000_000:
        await message.answer("اكتب المساحة رقم فقط، مثال: 375، أو اضغط تخطي")
        return
    await state.update_data(area=v)
    await ask_price(message, state)


async def ask_price(message: Message, state: FSMContext):
    await state.set_state(Add.price)
    data = await state.get_data()
    hint = " (الإيجار السنوي)" if data["deal"] == "rent" else ""
    await message.answer(f"💰 اكتب السعر{hint}\nمثال: 950 ألف ، 1.2 مليون ، 45000\nأو اضغط تخطي ويظهر «على السوم»",
                         reply_markup=cancel_kb(skip=True))


@router.message(Add.price, SKIP)
async def skip_price(message: Message, state: FSMContext):
    await state.update_data(price=None)
    await after_price(message, state)


@router.message(Add.price, TEXT_INPUT)
async def got_price(message: Message, state: FSMContext):
    v = parse_number(message.text)
    if not v or v < 500:
        await message.answer("ما فهمت السعر، اكتبه مثل: 950 ألف أو 1.2 مليون، أو اضغط تخطي")
        return
    await state.update_data(price=v)
    await after_price(message, state)


async def after_price(message: Message, state: FSMContext):
    data = await state.get_data()
    if data["ptype"] in C.NO_ROOMS:
        await state.update_data(rooms=None)
        await ask_facade(message, state)
    else:
        await state.set_state(Add.rooms)
        await message.answer("🛏 كم عدد الغرف؟ أو اضغط تخطي", reply_markup=cancel_kb(skip=True))


@router.message(Add.rooms, SKIP)
async def skip_rooms(message: Message, state: FSMContext):
    await state.update_data(rooms=None)
    await ask_facade(message, state)


@router.message(Add.rooms, TEXT_INPUT)
async def got_rooms(message: Message, state: FSMContext):
    v = parse_number(message.text)
    if v is None or v < 0 or v > 200:
        await message.answer("اكتب عدد الغرف رقم، أو اضغط تخطي")
        return
    await state.update_data(rooms=int(v))
    await ask_facade(message, state)


async def ask_facade(message: Message, state: FSMContext):
    await state.set_state(Add.facade)
    await message.answer("🧭 الواجهة:", reply_markup=facade_kb())


@router.callback_query(Add.facade, F.data.startswith("fac:"))
async def got_facade(cb: CallbackQuery, state: FSMContext):
    v = cb.data.split(":")[1]
    await state.update_data(facade=None if v == "skip" else C.FACADES[int(v)])
    await state.set_state(Add.desc)
    await cb.message.edit_text("✔️ تم")
    await cb.message.answer(
        "📝 اكتب المواصفات باختصار\n(مثال: مدخلين، مطبخ راكب، شارع 20، قريبة من الخدمات، عمر العقار 3 سنوات)",
        reply_markup=cancel_kb(skip=True),
    )
    await cb.answer()


@router.message(Add.desc, SKIP)
async def skip_desc(message: Message, state: FSMContext):
    await state.update_data(description=None)
    await ask_photos(message, state)


@router.message(Add.desc, TEXT_INPUT)
async def got_desc(message: Message, state: FSMContext):
    await state.update_data(description=message.text.strip()[:600])
    await ask_photos(message, state)


async def ask_photos(message: Message, state: FSMContext):
    await state.set_state(Add.photos)
    await state.update_data(photos=[])
    await message.answer(
        f"📸 أرسل صور العقار (حتى {C.MAX_PHOTOS} صور)، وبعد ما تخلص اضغط «{C.BTN_DONE}».\nأو اضغط «{C.BTN_SKIP}» إذا ما عندك صور.",
        reply_markup=photos_kb(),
    )


@router.message(Add.photos, F.photo)
async def got_photo(message: Message, state: FSMContext):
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


@router.message(Add.photos, F.text.in_({C.BTN_DONE, C.BTN_SKIP}))
async def photos_done(message: Message, state: FSMContext):
    data = await state.get_data()
    if not data.get("photos") and message.text == C.BTN_DONE:
        await message.answer(f"ما وصلتني صور. أرسل صورة أو اضغط «{C.BTN_SKIP}»")
        return
    await state.set_state(Add.location)
    await message.answer(
        f"✔️ {len(data.get('photos', []))} صور\n\n📍 أرسل موقع العقار: من 📎 ← الموقع، أو الصق رابط قوقل ماب، أو اضغط تخطي.",
        reply_markup=location_kb(),
    )


@router.message(Add.photos, F.document)
async def photo_as_file(message: Message):
    await message.answer("أرسل الصور كصورة (مو ملف) لو سمحت 🙏")


@router.message(Add.location, F.location)
async def got_location(message: Message, state: FSMContext):
    await state.update_data(lat=message.location.latitude, lon=message.location.longitude, location_url=None)
    await ask_contact(message, state)


@router.message(Add.location, SKIP)
async def skip_location(message: Message, state: FSMContext):
    await state.update_data(lat=None, lon=None, location_url=None)
    await ask_contact(message, state)


@router.message(Add.location, TEXT_INPUT)
async def got_location_text(message: Message, state: FSMContext):
    t = message.text.strip()
    coords = parse_location_link(t)
    if coords:
        await state.update_data(lat=coords[0], lon=coords[1], location_url=None)
    elif t.startswith("http"):
        await state.update_data(lat=None, lon=None, location_url=t[:490])
    else:
        await message.answer("أرسل الموقع من 📎 أو رابط قوقل ماب، أو اضغط تخطي")
        return
    await ask_contact(message, state)


async def ask_contact(message: Message, state: FSMContext):
    await state.set_state(Add.contact)
    await message.answer(
        "📞 وسيلة التواصل: اضغط «أرسل رقمي» أو اكتب رقم الجوال (مثال: 0501234567)\n"
        "أو اضغط تخطي ويتواصلون معك على تيليجرام",
        reply_markup=contact_kb(skip=True),
    )


@router.message(Add.contact, SKIP)
async def skip_contact(message: Message, state: FSMContext):
    u = message.from_user
    await state.update_data(contact=f"@{u.username}" if u.username else f"tg:{u.id}")
    await ask_license(message, state)


@router.message(Add.contact, F.contact)
async def got_contact_share(message: Message, state: FSMContext):
    phone = parse_phone(message.contact.phone_number) or message.contact.phone_number
    await state.update_data(contact=phone)
    await ask_license(message, state)


@router.message(Add.contact, TEXT_INPUT)
async def got_contact_text(message: Message, state: FSMContext):
    phone = parse_phone(message.text)
    if not phone:
        await message.answer("الرقم غير صحيح، اكتبه مثل: 0501234567")
        return
    await state.update_data(contact=phone)
    await ask_license(message, state)


async def ask_license(message: Message, state: FSMContext):
    await state.set_state(Add.license)
    if config.require_ad_license:
        await message.answer("🪪 اكتب رقم ترخيص الإعلان العقاري (من الهيئة العامة للعقار):", reply_markup=cancel_kb())
    else:
        await message.answer("🪪 رقم ترخيص الإعلان العقاري إن وجد (أو اضغط تخطي):", reply_markup=cancel_kb(skip=True))


@router.message(Add.license, SKIP)
async def skip_license(message: Message, state: FSMContext, bot: Bot):
    if config.require_ad_license:
        await message.answer("رقم الترخيص مطلوب لنشر الإعلان.")
        return
    await state.update_data(ad_license=None)
    await show_preview(message, state, bot)


@router.message(Add.license, TEXT_INPUT)
async def got_license(message: Message, state: FSMContext, bot: Bot):
    await state.update_data(ad_license=message.text.strip()[:60])
    await show_preview(message, state, bot)


def _build(data: dict, owner_id: int) -> Property:
    return Property(
        owner_id=owner_id,
        deal=data["deal"], city=data["city"], district=data["district"], ptype=data["ptype"],
        area=data["area"], price=data["price"], rooms=data.get("rooms"), facade=data.get("facade"),
        description=data.get("description"), photos=data.get("photos", []),
        lat=data.get("lat"), lon=data.get("lon"), location_url=data.get("location_url"),
        contact=data["contact"], ad_license=data.get("ad_license"),
    )


async def show_preview(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    p = _build(data, message.from_user.id)
    p.id = 0
    await state.set_state(Add.confirm)
    text = "👀 <b>معاينة الإعلان</b>\n\n" + property_text(p, with_contact=True).replace("🔖 رقم الإعلان: 0", "")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📤 إرسال للمراجعة", callback_data="asub:yes")],
        [InlineKeyboardButton(text="❌ إلغاء", callback_data="asub:no")],
    ])
    await message.answer("آخر خطوة 👇", reply_markup=remove_kb)
    if data.get("photos"):
        await bot.send_photo(message.chat.id, data["photos"][0]["id"], caption=text[:1024], reply_markup=kb)
    else:
        await message.answer(text, reply_markup=kb)


@router.callback_query(Add.confirm, F.data.startswith("asub:"))
async def submit(cb: CallbackQuery, state: FSMContext, bot: Bot):
    if cb.data.endswith("no"):
        await state.clear()
        if cb.message.photo:
            await cb.message.edit_caption(caption="تم إلغاء الإعلان.")
        else:
            await cb.message.edit_text("تم إلغاء الإعلان.")
        await cb.message.answer("القائمة الرئيسية 👇", reply_markup=main_menu(cb.from_user.id))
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
        p = _build(data, cb.from_user.id)
        office = await s.scalar(
            select(Office).where(Office.owner_id == cb.from_user.id, Office.status == "approved").limit(1)
        )
        if office:
            p.office_id = office.id
        p.fingerprint = fingerprint(p.deal, p.city, p.district, p.ptype, p.area, p.price)
        s.add(p)
        await s.flush()
        dup = await find_duplicate(s, p)
        if dup:
            p.duplicate_of = dup.id
        await s.commit()
    await cb.message.edit_reply_markup(reply_markup=None)
    await cb.message.answer(
        f"✅ وصل إعلانك (رقم {p.id}) للإدارة للمراجعة.\nبنبلغك أول ما يعتمد وينشر 🙏",
        reply_markup=main_menu(cb.from_user.id),
    )
    await cb.answer()
    await send_for_review(bot, p)


@router.message(StateFilter(Add), ~F.text.in_(C.MENU_BUTTONS))
async def fallback(message: Message):
    await message.answer("استخدم الأزرار أو اكتب المطلوب، وللإلغاء /cancel")
