from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from .. import constants as C
from ..config import config
from ..db import Office, Property, Session
from ..keyboards import main_menu
from ..services import get_office, send_property
from ..utils import contact_html, h
from .offices import send_office

router = Router()


def welcome() -> str:
    return (
        f"أهلاً بك في بوت <b>{h(config.brand_name)}</b> 🇸🇦🏠\n\n"
        "هنا تقدر:\n"
        f"• {C.BTN_ADD} للبيع أو الإيجار\n"
        f"• {C.BTN_SEARCH} بالمدينة والنوع والسعر والمساحة\n"
        f"• {C.BTN_REQUEST} ونرسل لك تنبيه أول ما ينزل عقار يطابقه 🔔\n"
        f"• تتصفح {C.BTN_OFFICES} المعتمدين\n\n"
        "اختر من القائمة 👇"
    )


@router.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject, state: FSMContext, bot: Bot):
    await state.clear()
    arg = command.args or ""
    if arg.startswith("p_") and arg[2:].isdigit():
        async with Session() as s:
            p = await s.get(Property, int(arg[2:]))
            if p and p.status == "approved":
                p.views += 1
                await s.commit()
                office = await get_office(s, p)
            else:
                office = None
        await message.answer("أهلاً 👋", reply_markup=main_menu(message.from_user.id))
        if p and p.status == "approved":
            await send_property(bot, message.chat.id, p, office)
        else:
            await message.answer("هذا الإعلان غير متاح حالياً (انباع أو انتهى).")
        return
    if arg.startswith("o_") and arg[2:].isdigit():
        await message.answer("أهلاً 👋", reply_markup=main_menu(message.from_user.id))
        await send_office(message, int(arg[2:]))
        return
    await message.answer(welcome(), reply_markup=main_menu(message.from_user.id))


@router.message(Command("cancel"))
@router.message(F.text == C.BTN_CANCEL)
async def cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("تم الإلغاء ✅", reply_markup=main_menu(message.from_user.id))


@router.callback_query(F.data == "skip")
async def inline_skip(cb: CallbackQuery, state: FSMContext, bot: Bot, dispatcher):
    """زر التخطي تحت الرسالة = نفس ضغط «⏭ تخطي» من لوحة الأزرار"""
    import asyncio
    from aiogram.types import Message as TMessage, Update
    await cb.answer()
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    if await state.get_state() is None:
        return
    msg = TMessage(message_id=cb.message.message_id, date=cb.message.date, chat=cb.message.chat,
                   from_user=cb.from_user, text=C.BTN_SKIP).as_(bot)
    # بعد ما يخلص هذا الطلب (عشان قفل المستخدم)
    asyncio.create_task(dispatcher.feed_update(bot, Update(update_id=0, message=msg)))


@router.message(Command("menu"))
async def menu(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("القائمة الرئيسية 👇", reply_markup=main_menu(message.from_user.id))


@router.message(F.text == C.BTN_ABOUT)
async def about(message: Message):
    await message.answer(
        f"🤖 بوت <b>{h(config.brand_name)}</b>\n\n"
        "منصة عقارية داخل تيليجرام تربط الملاك والباحثين والمكاتب والمسوقين.\n\n"
        "📌 <b>طريقة النشر:</b> تضيف عقارك ← تراجعه الإدارة ← ينشر في القروب ويوصل تنبيه لكل من عنده طلب مطابق.\n"
        f"⏳ مدة الإعلان {config.listing_days} يوم وتقدر تجدده.\n\n"
        "الأوامر: /start القائمة ، /cancel إلغاء العملية الحالية"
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
