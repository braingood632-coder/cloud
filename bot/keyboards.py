from aiogram.types import (
    InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)

from . import constants as C
from .config import config, is_admin


def main_menu(user_id: int) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text=C.BTN_ADD), KeyboardButton(text=C.BTN_SEARCH)],
        [KeyboardButton(text=C.BTN_REQUEST), KeyboardButton(text=C.BTN_OFFICES)],
        [KeyboardButton(text=C.BTN_MY_PROPS), KeyboardButton(text=C.BTN_MY_REQS)],
        [KeyboardButton(text=C.BTN_ABOUT)],
    ]
    if is_admin(user_id):
        rows.append([KeyboardButton(text=C.BTN_ADMIN)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True, input_field_placeholder="اختر من القائمة")


def cancel_kb(skip: bool = False, extra: list[str] | None = None) -> ReplyKeyboardMarkup:
    rows = []
    if extra:
        rows += [[KeyboardButton(text=x)] for x in extra]
    last = [KeyboardButton(text=C.BTN_CANCEL)]
    if skip:
        last.insert(0, KeyboardButton(text=C.BTN_SKIP))
    rows.append(last)
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def grid(items: list[tuple[str, str]], cols: int = 2, extra: list[tuple[str, str]] | None = None) -> InlineKeyboardMarkup:
    """items = [(text, callback_data)]"""
    rows, row = [], []
    for text, data in items:
        row.append(InlineKeyboardButton(text=text, callback_data=data))
        if len(row) == cols:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    for text, data in extra or []:
        rows.append([InlineKeyboardButton(text=text, callback_data=data)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def deal_kb(prefix: str, allow_any: bool = False) -> InlineKeyboardMarkup:
    items = [(f"{C.DEAL_ICON[k]} {v}", f"{prefix}:{k}") for k, v in C.DEALS.items()]
    return grid(items, 2)


def city_kb(prefix: str, allow_other: bool = True) -> InlineKeyboardMarkup:
    items = [(c, f"{prefix}:{i}") for i, c in enumerate(C.CITIES)]
    extra = [("✍️ مدينة أخرى", f"{prefix}:other")] if allow_other else None
    return grid(items, 3, extra)


def ptype_kb(prefix: str, allow_any: bool = False) -> InlineKeyboardMarkup:
    items = [(t, f"{prefix}:{i}") for i, t in enumerate(C.PTYPES)]
    extra = [("🔄 أي نوع", f"{prefix}:any")] if allow_any else None
    return grid(items, 3, extra)


def facade_kb() -> InlineKeyboardMarkup:
    items = [(f, f"fac:{i}") for i, f in enumerate(C.FACADES)]
    return grid(items, 2, [("⏭ تخطي", "fac:skip")])


def contact_kb(skip: bool = False) -> ReplyKeyboardMarkup:
    last = [KeyboardButton(text=C.BTN_CANCEL)]
    if skip:
        last.insert(0, KeyboardButton(text=C.BTN_SKIP))
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📱 أرسل رقمي", request_contact=True)],
            last,
        ],
        resize_keyboard=True,
    )


def location_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📍 أرسل موقعي الحالي", request_location=True)],
            [KeyboardButton(text=C.BTN_SKIP), KeyboardButton(text=C.BTN_CANCEL)],
        ],
        resize_keyboard=True,
    )


def photos_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=C.BTN_DONE)], [KeyboardButton(text=C.BTN_SKIP), KeyboardButton(text=C.BTN_CANCEL)]],
        resize_keyboard=True,
    )


def property_buttons(p, for_owner: bool = False) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text="📞 عرض التواصل", callback_data=f"pc:{p.id}")]]
    if p.lat is not None or p.location_url:
        rows[0].append(InlineKeyboardButton(text="📍 الموقع", callback_data=f"pl:{p.id}"))
    if p.office_id:
        rows.append([InlineKeyboardButton(text="🏢 ملف المعلن", callback_data=f"of:{p.office_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def owner_prop_kb(p) -> InlineKeyboardMarkup:
    rows = []
    if p.status == "approved":
        rows.append([InlineKeyboardButton(text="🔒 تم البيع/التأجير (إغلاق)", callback_data=f"mclose:{p.id}")])
        if config.monetization:
            rows.append([
                InlineKeyboardButton(text="⭐ تمييز", callback_data=f"up:featured:{p.id}"),
                InlineKeyboardButton(text="📌 تثبيت", callback_data=f"up:pinned:{p.id}"),
                InlineKeyboardButton(text="🚀 رفع", callback_data=f"up:bump:{p.id}"),
            ])
    if p.status == "expired":
        rows.append([InlineKeyboardButton(text="♻️ تجديد الإعلان", callback_data=f"mrenew:{p.id}")])
    if p.status in ("pending", "rejected", "expired", "closed"):
        rows.append([InlineKeyboardButton(text="🗑 حذف", callback_data=f"mdel:{p.id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def review_kb(pid: int) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text="✅ قبول ونشر", callback_data=f"ap:{pid}"),
            InlineKeyboardButton(text="❌ رفض", callback_data=f"rj:{pid}"),
        ],
        [InlineKeyboardButton(text="⭐ قبول كمميز", callback_data=f"apf:{pid}")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⏳ العقارات المعلقة", callback_data="adm:pending")],
        [InlineKeyboardButton(text="🏢 المكاتب المعلقة", callback_data="adm:offices")],
        [InlineKeyboardButton(text="📊 الإحصائيات", callback_data="adm:stats")],
        [InlineKeyboardButton(text="🔎 طلبات الباحثين", callback_data="adm:requests")],
        [InlineKeyboardButton(text="👥 إدارة مستخدم", callback_data="adm:user")],
        [InlineKeyboardButton(text="🔎 إدارة عقار برقمه", callback_data="adm:prop")],
        [InlineKeyboardButton(text="💳 طلبات التمييز والدفع", callback_data="adm:orders")],
        [InlineKeyboardButton(text="📢 رسالة لكل المستخدمين", callback_data="adm:broadcast")],
    ])


remove_kb = ReplyKeyboardRemove()


def skip_inline() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=C.BTN_SKIP, callback_data="skip")]])


async def ask_skip(message, text: str, set_kb: ReplyKeyboardMarkup | None = None):
    """سؤال يقبل التخطي: زر تخطي تحت الرسالة + في لوحة الأزرار"""
    if set_kb is not None:
        await message.answer(text, reply_markup=set_kb)
        return await message.answer("أو اضغط 👇", reply_markup=skip_inline())
    return await message.answer(text, reply_markup=skip_inline())
