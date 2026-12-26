from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from .. import constants as C
from ..config import config
from .. import sections
from ..db import Car, Office, Property, Session
from ..keyboards import cars_menu, main_menu, re_menu, section_chooser
from ..services import get_office, send_property
from ..utils import contact_html, h
from .offices import send_office

router = Router()


CHOOSER_TEXT = "أهلاً بك 👋 🇸🇦\n\n<b>وش تبي؟</b>"


def cars_welcome() -> str:
    return (
        "🚗 <b>قسم السيارات</b>\n\n"
        "هنا تقدر:\n"
        f"• {C.BTN_C_ADD} للبيع\n"
        f"• {C.BTN_C_SEARCH} بالمدينة والماركة والسعر والموديل\n"
        f"• {C.BTN_C_REQUEST} ونرسل لك تنبيه أول ما تنزل سيارة تطابقه 🔔\n"
        f"• تتصفح {C.BTN_C_SHOWROOMS} المعتمدة\n\n"
        f"وتقدر ترجع للعقارات من «{C.BTN_SWITCH}».\n"
        "اختر من القائمة 👇"
    )


def welcome() -> str:
    return (
        f"🏠 <b>قسم العقارات</b> - <b>{h(config.brand_name)}</b>\n\n"
        "هنا تقدر:\n"
        f"• {C.BTN_ADD} للبيع أو الإيجار\n"
        f"• {C.BTN_SEARCH} بالمدينة والنوع والسعر والمساحة\n"
        f"• {C.BTN_REQUEST} ونرسل لك تنبيه أول ما ينزل عقار يطابقه 🔔\n"
        f"• تتصفح {C.BTN_OFFICES} المعتمدين\n\n"
        f"وتقدر تروح للسيارات من «{C.BTN_SWITCH}».\n"
        "اختر من القائمة 👇"
    )


@router.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject, state: FSMContext, bot: Bot):
    await state.clear()
    arg = command.args or ""
    uid = message.from_user.id
    if arg.startswith("p_") and arg[2:].isdigit():
        await sections.set_section(uid, sections.RE)
        async with Session() as s:
            p = await s.get(Property, int(arg[2:]))
            if p and p.status == "approved":
                p.views += 1
                await s.commit()
                office = await get_office(s, p)
            else:
                office = None
        await message.answer("أهلاً 👋", reply_markup=main_menu(uid))
        if p and p.status == "approved":
            await send_property(bot, message.chat.id, p, office)
        else:
            await message.answer("هذا الإعلان غير متاح حالياً (انباع أو انتهى).")
        return
    if arg.startswith("c_") and arg[2:].isdigit():
        from ..car_services import get_showroom, send_car
        await sections.set_section(uid, sections.CAR)
        async with Session() as s:
            c = await s.get(Car, int(arg[2:]))
            ok = bool(c and c.status == "approved")
            if ok:
                c.views += 1
                await s.commit()
            showroom = await get_showroom(s, c) if ok else None
        await message.answer("أهلاً 👋", reply_markup=main_menu(uid))
        if ok:
            await send_car(bot, message.chat.id, c, showroom)
        else:
            await message.answer("هذا الإعلان غير متاح حالياً (انباعت أو انتهى).")
        return
    if arg.startswith("o_") and arg[2:].isdigit():
        await sections.set_section(uid, sections.RE)
        await message.answer("أهلاً 👋", reply_markup=main_menu(uid))
        await send_office(message, int(arg[2:]))
        return
    if arg.startswith("s_") and arg[2:].isdigit():
        from .showrooms import send_showroom
        await sections.set_section(uid, sections.CAR)
        await message.answer("أهلاً 👋", reply_markup=main_menu(uid))
        await send_showroom(message, int(arg[2:]))
        return
    if arg in ("add_re", "add_car"):  # من زر تنبيه القروب
        if arg == "add_car":
            from .cars import start_add as add_car
            await sections.set_section(uid, sections.CAR)
            await add_car(message, state)
        else:
            from .add_property import start_add as add_re
            await sections.set_section(uid, sections.RE)
            await add_re(message, state)
        return
    await message.answer(CHOOSER_TEXT, reply_markup=section_chooser())


@router.message(StateFilter("*"), F.text == C.BTN_SWITCH)
async def switch_section(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(CHOOSER_TEXT, reply_markup=section_chooser())


async def open_section(message: Message, uid: int, section: str):
    await sections.set_section(uid, section)
    if section == sections.CAR:
        await message.answer(cars_welcome(), reply_markup=cars_menu(uid))
    else:
        await message.answer(welcome(), reply_markup=re_menu(uid))


@router.callback_query(F.data.startswith("sec:"))
async def choose_section(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    car = cb.data == "sec:car"
    await cb.message.edit_text("✔️ 🚗 سيارات" if car else "✔️ 🏠 عقارات")
    await open_section(cb.message, cb.from_user.id, sections.CAR if car else sections.RE)
    await cb.answer()


# من قائمة Menu: /cars و /realestate (يشتغلون حتى وسط أي عملية)
@router.message(StateFilter("*"), Command("cars"))
async def cmd_cars(message: Message, state: FSMContext):
    await state.clear()
    await open_section(message, message.from_user.id, sections.CAR)


@router.message(StateFilter("*"), Command("realestate"))
async def cmd_realestate(message: Message, state: FSMContext):
    await state.clear()
    await open_section(message, message.from_user.id, sections.RE)


@router.message(Command("cancel"))
@router.message(F.text == C.BTN_CANCEL)
async def cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("تم الإلغاء ✅", reply_markup=main_menu(message.from_user.id))


@router.message(Command("skip"))
async def cmd_skip(message: Message, state: FSMContext, bot: Bot, dispatcher):
    """/skip من قائمة Menu = نفس ضغط «⏭ تخطي»"""
    import asyncio
    from aiogram.types import Update
    if await state.get_state() is None:
        await message.answer("ما فيه خطوة حالية تتخطاها.", reply_markup=main_menu(message.from_user.id))
        return
    msg = message.model_copy(update={"text": C.BTN_SKIP, "entities": None}).as_(bot)
    # بعد ما يخلص هذا الطلب (عشان قفل المستخدم)
    asyncio.create_task(dispatcher.feed_update(bot, Update(update_id=0, message=msg)))


@router.message(Command("menu"))
async def menu(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("القائمة الرئيسية 👇", reply_markup=main_menu(message.from_user.id))


@router.message(F.text == C.BTN_ABOUT)
async def about(message: Message):
    if sections.get(message.from_user.id) == sections.CAR:
        await message.answer(
            "🤖 <b>قسم السيارات</b>\n\n"
            "يربط البايعين والمشترين ومعارض السيارات داخل تيليجرام.\n\n"
            "📌 <b>طريقة النشر:</b> تضيف سيارتك ← تراجعها الإدارة ← تنشر في القروب ويوصل تنبيه لكل من عنده طلب مطابق.\n"
            f"⏳ مدة الإعلان {config.listing_days} يوم وتقدر تجدده.\n\n"
            f"الأوامر: /start تغيير القسم ، /cancel إلغاء العملية الحالية"
        )
        return
    await message.answer(
        f"🤖 بوت <b>{h(config.brand_name)}</b>\n\n"
        "منصة عقارية داخل تيليجرام تربط الملاك والباحثين والمكاتب والمسوقين.\n\n"
        "📌 <b>طريقة النشر:</b> تضيف عقارك ← تراجعه الإدارة ← ينشر في القروب ويوصل تنبيه لكل من عنده طلب مطابق.\n"
        f"⏳ مدة الإعلان {config.listing_days} يوم وتقدر تجدده.\n\n"
        "الأوامر: /start تغيير القسم ، /cancel إلغاء العملية الحالية"
    )


@router.callback_query(F.data.startswith("pc:"))
async def show_contact(cb: CallbackQuery):
    pid = int(cb.data.split(":")[1])
    async with Session() as s:
        p = await s.get(Property, pid)
    if not p or p.status != "approved":
        await cb.answer("الإعلان غير متاح حالياً", show_alert=True)
        return
    await cb.message.answer(
        f"📞 التواصل لإعلان رقم {p.id}:\n<b>{contact_html(p.contact)}</b>\n\n"
        "⚠️ نصيحة: لا تحول أي مبلغ قبل معاينة العقار والتأكد من الصك."
    )
    await cb.answer()


@router.callback_query(F.data.startswith("pl:"))
async def show_location(cb: CallbackQuery, bot: Bot):
    pid = int(cb.data.split(":")[1])
    async with Session() as s:
        p = await s.get(Property, pid)
    if not p:
        await cb.answer("غير متاح", show_alert=True)
        return
    if p.lat is not None:
        await bot.send_location(cb.message.chat.id, p.lat, p.lon)
    elif p.location_url:
        await cb.message.answer(f"📍 {h(p.location_url)}")
    await cb.answer()


@router.callback_query(F.data.startswith("cpc:"))
async def show_car_contact(cb: CallbackQuery):
    cid = int(cb.data.split(":")[1])
    async with Session() as s:
        c = await s.get(Car, cid)
    if not c or c.status != "approved":
        await cb.answer("الإعلان غير متاح حالياً", show_alert=True)
        return
    await cb.message.answer(
        f"📞 التواصل لإعلان السيارة رقم {c.id}:\n<b>{contact_html(c.contact)}</b>\n\n"
        "⚠️ نصيحة: لا تحول أي مبلغ قبل معاينة السيارة وفحصها والتأكد من الاستمارة."
    )
    await cb.answer()
