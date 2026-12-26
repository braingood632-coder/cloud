from aiogram.types import (
    InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)

from . import constants as C
from .config import config, is_admin


def main_menu(user_id: int) -> ReplyKeyboardMarkup:
    """قائمة القسم اللي اختاره المستخدم آخر مرة"""
    from . import sections
    if sections.get(user_id) == sections.CAR:
        return cars_menu(user_id)
    return re_menu(user_id)


def section_chooser() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🏠 عقارات", callback_data="sec:re"),
        InlineKeyboardButton(text="🚗 سيارات", callback_data="sec:car"),
    ]])


def re_menu(user_id: int) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text=C.BTN_ADD), KeyboardButton(text=C.BTN_SEARCH)],
        [KeyboardButton(text=C.BTN_REQUEST), KeyboardButton(text=C.BTN_OFFICES)],
        [KeyboardButton(text=C.BTN_MY_PROPS), KeyboardButton(text=C.BTN_MY_REQS)],
        [KeyboardButton(text=C.BTN_ABOUT), KeyboardButton(text=C.BTN_SWITCH)],
    ]
    if is_admin(user_id):
        rows.append([KeyboardButton(text=C.BTN_ADMIN)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True, input_field_placeholder="اختر من القائمة")


def cars_menu(user_id: int) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text=C.BTN_C_ADD), KeyboardButton(text=C.BTN_C_SEARCH)],
        [KeyboardButton(text=C.BTN_C_REQUEST), KeyboardButton(text=C.BTN_C_SHOWROOMS)],
        [KeyboardButton(text=C.BTN_C_MY), KeyboardButton(text=C.BTN_C_MY_REQS)],
        [KeyboardButton(text=C.BTN_ABOUT), KeyboardButton(text=C.BTN_SWITCH)],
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
        [InlineKeyboardButton(text="⏳ العقارات المعلقة", callback_data="adm:pending"),
         InlineKeyboardButton(text="⏳ السيارات المعلقة", callback_data="cadm:pending")],
        [InlineKeyboardButton(text="🏢 المكاتب المعلقة", callback_data="adm:offices"),
         InlineKeyboardButton(text="🏬 المعارض المعلقة", callback_data="cadm:showrooms")],
        [InlineKeyboardButton(text="📊 الإحصائيات", callback_data="adm:stats")],
        [InlineKeyboardButton(text="🔎 طلبات العقار", callback_data="adm:requests"),
         InlineKeyboardButton(text="🔎 طلبات السيارات", callback_data="cadm:requests")],
        [InlineKeyboardButton(text="👥 القروبات المربوطة", callback_data="adm:groups")],
        [InlineKeyboardButton(text="👤 إدارة مستخدم", callback_data="adm:user")],
        [InlineKeyboardButton(text="🔎 إدارة عقار برقمه", callback_data="adm:prop"),
         InlineKeyboardButton(text="🔎 إدارة سيارة برقمها", callback_data="cadm:car")],
        [InlineKeyboardButton(text="💳 طلبات التمييز والدفع", callback_data="adm:orders")],
        [InlineKeyboardButton(text="📢 رسالة لكل المستخدمين", callback_data="adm:broadcast")],
    ])


remove_kb = ReplyKeyboardRemove()


# ---------------- قسم السيارات ----------------

def car_city_kb(prefix: str, allow_other: bool = True, allow_any: bool = False) -> InlineKeyboardMarkup:
    items = [(c, f"{prefix}:{i}") for i, c in enumerate(C.CITIES)]
    extra = []
    if allow_any:
        extra.append(("🇸🇦 كل المدن", f"{prefix}:any"))
    if allow_other:
        extra.append(("✍️ مدينة أخرى", f"{prefix}:other"))
    return grid(items, 3, extra)


def make_kb(prefix: str, allow_any: bool = False, allow_other: bool = True) -> InlineKeyboardMarkup:
    items = [(m, f"{prefix}:{i}") for i, m in enumerate(C.MAKES)]
    extra = []
    if allow_any:
        extra.append(("🔄 أي ماركة", f"{prefix}:any"))
    if allow_other:
        extra.append(("✍️ ماركة أخرى", f"{prefix}:other"))
    return grid(items, 3, extra)


def transmission_kb(prefix: str, allow_any: bool = False) -> InlineKeyboardMarkup:
    items = [(t, f"{prefix}:{i}") for i, t in enumerate(C.TRANSMISSIONS)]
    extra = [("🔄 أي قير", f"{prefix}:any")] if allow_any else None
    return grid(items, 2, extra)


def condition_kb(prefix: str) -> InlineKeyboardMarkup:
    items = [(t, f"{prefix}:{i}") for i, t in enumerate(C.CONDITIONS)]
    return grid(items, 2)


def car_buttons(c) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text="📞 عرض التواصل", callback_data=f"cpc:{c.id}")]]
    if c.showroom_id:
        rows.append([InlineKeyboardButton(text="🏬 ملف المعرض", callback_data=f"sr:{c.showroom_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def owner_car_kb(c) -> InlineKeyboardMarkup:
    rows = []
    if c.status == "approved":
        rows.append([InlineKeyboardButton(text="🔒 تم البيع (إغلاق)", callback_data=f"cmclose:{c.id}")])
    if c.status == "expired":
        rows.append([InlineKeyboardButton(text="♻️ تجديد الإعلان", callback_data=f"cmrenew:{c.id}")])
    if c.status in ("pending", "rejected", "expired", "closed"):
        rows.append([InlineKeyboardButton(text="🗑 حذف", callback_data=f"cmdel:{c.id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def car_review_kb(cid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ قبول ونشر", callback_data=f"cap:{cid}"),
            InlineKeyboardButton(text="❌ رفض", callback_data=f"crj:{cid}"),
        ],
        [InlineKeyboardButton(text="⭐ قبول كمميز", callback_data=f"capf:{cid}")],
    ])
