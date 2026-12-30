"""
bot_handlers.py
----------------
منطق بوت Cloud (بوت واحد مركزي يخدم كل القروبات المربوطة):

1) /link CODE داخل القروب: يربط القروب بحساب صاحبه في الموقع
2) /start sub_<chatId> في الخاص: يعرض باقات الاشتراك لهذا القروب
3) اختيار باقة: فاتورة ميسر تُفتح داخل Telegram WebApp
4) حماية كل قروب مربوط: حذف رسائل غير المشتركين + تنبيه بزر الاشتراك
5) تذكير دوري داخل كل قروب مربوط بالباقات
6) مهام دورية: انتهاء الاشتراكات، تحديث عدد الأعضاء، صلاحيات الأدمن
7) متابعة حالة البوت في القروب (أُضيف/أُزيل/تغيرت صلاحياته)
"""

from __future__ import annotations

import asyncio
import datetime as dt
import html
import time
import logging
from typing import Callable, Optional
from urllib.parse import urlencode

from telegram import (
    Bot,
    ChatMemberAdministrator,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
    WebAppInfo,
)
from telegram.constants import ChatMemberStatus, ChatType, ParseMode
from telegram.error import BadRequest, RetryAfter, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    ChatMemberHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import firebase_db as db
import moyasar_client
from config import (
    INVOICE_EXPIRY_MINUTES,
    LINK_CODE_TTL_MINUTES,
    PLANS,
    WARNING_MESSAGE_AUTO_DELETE_SECONDS,
    settings,
)

logger = logging.getLogger(__name__)

ADMIN_STATUSES = (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)

# رقم وهمي للقروب في أزرار الباقات = شراء من البوت مباشرة (بدون قروب) -> كود بعد الدفع
CODE_GROUP_ID = 0

# عندما يوقف الأدمن الاشتراكات في قروب
SUBSCRIPTIONS_PAUSED_TEXT = "نعتذر! تم ايقاف الاشتراكات\n\nبامكانك التواصل مع مالك المجموعة"


def _subscribe_url(bot_username: str, chat_id: int) -> str:
    return f"https://t.me/{bot_username}?start=sub_{chat_id}"


def _subscribe_keyboard(bot_username: str, chat_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("✅ اشترك ✅", url=_subscribe_url(bot_username, chat_id))]]
    )


def _plans_keyboard(chat_id: int, group: Optional[dict] = None) -> InlineKeyboardMarkup:
    """أزرار الباقات بأسعار هذا القروب (يحددها الأدمن لكل قروب، وإلا السعر الافتراضي)."""
    rows = []
    for key, plan in db.group_plans(group).items():
        price = f"{plan['price']:.2f}".rstrip("0").rstrip(".")
        label = f"{plan['name']} -> {price} ريال -> {db.plan_label(plan)}"
        # الزر يفتح صفحة الدفع مباشرة (Telegram WebApp): الصفحة تنشئ الفاتورة وتحوّل لميسر فوراً
        url = f"{settings.API_BASE_URL}/pay?{urlencode({'g': chat_id, 'p': key})}"
        rows.append([InlineKeyboardButton(label, web_app=WebAppInfo(url=url))])
    return InlineKeyboardMarkup(rows)


def _fmt_datetime(value) -> str:
    """تاريخ ووقت بتوقيت السعودية (UTC+3)."""
    if not value:
        return "-"
    return (value + dt.timedelta(hours=3)).strftime("%Y-%m-%d %H:%M")


def _fmt_date(value) -> str:
    return value.strftime("%Y-%m-%d") if value else "-"


# ---------------------------------------------------------------------------
# 1) ربط القروب بحساب صاحبه: /link CODE
# ---------------------------------------------------------------------------

async def link_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    user = update.effective_user
    message = update.effective_message
    if chat is None or user is None or message is None:
        return

    if chat.type == ChatType.PRIVATE:
        await message.reply_text(
            "أمر /link يُرسل داخل القروب نفسه وليس هنا.\n\n"
            "1) أضفني إلى قروبك واجعلني مشرفاً مع صلاحية حذف الرسائل.\n"
            "2) انسخ كود الربط من لوحة التحكم في الموقع.\n"
            "3) أرسل داخل القروب: /link الكود"
        )
        return

    # قبل الربط البوت صامت تماماً في القروب: لا يرد على شيء إلا /link مع كود من مشرف
    if not context.args:
        return

    # فقط مشرفو القروب يستطيعون ربطه (غيرهم: تجاهل بصمت)
    try:
        member = await context.bot.get_chat_member(chat.id, user.id)
    except TelegramError:
        member = None
    if member is None or member.status not in ADMIN_STATUSES:
        return

    # البوت يجب أن يكون مشرفاً ويملك صلاحية حذف الرسائل
    try:
        me = await context.bot.get_chat_member(chat.id, context.bot.id)
    except TelegramError:
        me = None
    if not isinstance(me, ChatMemberAdministrator) or not me.can_delete_messages:
        await message.reply_text(
            "⚠️ قبل الربط: اجعلني مشرفاً (Admin) في القروب وفعّل لي صلاحية «حذف الرسائل»، ثم أعد إرسال الأمر."
        )
        return

    code = context.args[0]
    status, group = await db.consume_link_code(code, chat.id, chat.title or "", user.id)

    if status == db.LINK_OK:
        try:
            await message.delete()  # حتى لا يبقى الكود ظاهراً
        except TelegramError:
            pass
        await db.update_group(chat.id, botIsAdmin=True, canDelete=True)
        await refresh_group_stats(context.bot, chat.id)
        expires = group.get("linkExpiresAt")
        until = f"\n⏳ مدة التفعيل: حتى {_fmt_datetime(expires)}" if expires else ""
        shared = ""
        if group.get("bundleId"):
            others = await db.bundle_members(chat.id)
            if others:
                shared = "\n🔗 باشتراك واحد مع: " + "، ".join(g.get("title") or str(g["id"]) for g in others)
            left = group.get("codeUsesLeft") or 0
            if left:
                shared += f"\n➕ الكود نفسه يشتغل في {left} قروب ثاني بعد."
        await context.bot.send_message(
            chat.id,
            "✅ تم ربط القروب بنجاح بحساب «" + html.escape(group.get("ownerName") or "صاحب القروب") + "»." + until + shared + "\n\n"
            "من الآن: الكتابة هنا للمشتركين فقط. أي عضو غير مشترك تُحذف رسالته ويظهر له زر الاشتراك.",
            reply_markup=_subscribe_keyboard(context.bot.username, chat.id),
        )
        return

    messages = {
        db.LINK_INVALID: "❌ الكود غير صحيح أو مستخدم مسبقاً. ولّد كوداً جديداً من لوحة التحكم.",
        db.LINK_EXPIRED: f"⌛ انتهت صلاحية الكود (صالح {LINK_CODE_TTL_MINUTES} دقيقة). ولّد كوداً جديداً من لوحة التحكم.",
        db.LINK_TAKEN: "⛔ هذا القروب مربوط مسبقاً بحساب آخر. تواصل مع الدعم الفني @" + settings.SUPPORT_USERNAME,
        db.LINK_NO_OWNER: "❌ الحساب المرتبط بهذا الكود غير موجود. سجّل دخولك في الموقع وولّد كوداً جديداً.",
    }
    await message.reply_text(messages.get(status, "حدث خطأ غير متوقع، حاول مرة أخرى."))


# ---------------------------------------------------------------------------
# 1ب) الاشتراك المشترك: /share يربط قروبين (أو أكثر) باشتراك واحد
#   في القروب الأول: /share  -> البوت يعطيك كود
#   في القروب الثاني: /share الكود  -> القروبين صاروا باشتراك واحد (وتقدر تضيف ثالث ورابع بنفس الطريقة)
#   /unshare داخل القروب يفصله عن الاشتراك المشترك
# ---------------------------------------------------------------------------

async def _can_manage_share(context: ContextTypes.DEFAULT_TYPE, chat_id: int, user_id: int) -> bool:
    if settings.OWNER_TELEGRAM_ID and user_id == settings.OWNER_TELEGRAM_ID:
        return True
    try:
        member = await context.bot.get_chat_member(chat_id, user_id)
    except TelegramError:
        return False
    return member.status in ADMIN_STATUSES


def _titles(groups: list[dict]) -> str:
    return "\n".join(f"• {g.get('title') or g.get('id')}" for g in groups)


async def share_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    user = update.effective_user
    message = update.effective_message
    if chat is None or user is None or message is None:
        return
    if chat.type == ChatType.PRIVATE:
        await message.reply_text(
            "🔗 ربط القروبات باشتراك واحد:\n"
            "1) اكتب /share داخل القروب الأول، ويعطيك البوت كود.\n"
            "2) اكتب /share الكود داخل القروب الثاني.\n"
            "بعدها اللي يشترك في أي قروب منهم يكتب في الكل. وتقدر تضيف قروب ثالث ورابع بنفس الطريقة.\n"
            "لفصل قروب: اكتب /unshare داخله."
        )
        return

    group = await db.get_linked_group(chat.id)
    if group is None:
        return  # القروب غير مربوط: البوت صامت
    if not await _can_manage_share(context, chat.id, user.id):
        return
    is_platform_owner = bool(settings.OWNER_TELEGRAM_ID and user.id == settings.OWNER_TELEGRAM_ID)

    if not context.args:
        code = await db.create_share_code(chat.id, user.id, group.get("ownerUid") or "")
        others = await db.bundle_members(chat.id)
        current = ("\n\nهذا القروب يتشارك الاشتراك حالياً مع:\n" + _titles(others)) if others else ""
        await message.reply_text(
            "🔗 عشان تربط قروب ثاني بنفس اشتراك هذا القروب، اكتب داخل القروب الثاني:\n"
            f"/share {code}\n\n"
            f"⏳ الكود صالح {LINK_CODE_TTL_MINUTES} دقيقة، ولازم تكتبه أنت بنفسك." + current
        )
        return

    status, data = await db.use_share_code(context.args[0], chat.id, user.id, group.get("ownerUid") or "",
                                           is_platform_owner)
    if status == db.SHARE_OK:
        try:
            await message.delete()
        except TelegramError:
            pass
        members = [group | {"id": chat.id}] + await db.bundle_members(chat.id)
        await context.bot.send_message(
            chat.id,
            "✅ تم ربط الاشتراك. اللي يشترك في أي قروب من هذي القروبات يكتب في الكل باشتراك واحد:\n"
            + _titles(members),
            reply_markup=_subscribe_keyboard(context.bot.username, chat.id),
        )
        return
    messages = {
        db.SHARE_INVALID: "❌ الكود غير صحيح أو مستخدم. اكتب /share في القروب الأول عشان تاخذ كود جديد.",
        db.SHARE_EXPIRED: f"⌛ انتهت صلاحية الكود ({LINK_CODE_TTL_MINUTES} دقيقة). اكتب /share في القروب الأول من جديد.",
        db.SHARE_SAME: "ℹ️ هذا نفس القروب اللي أخذت منه الكود. اكتب الكود في قروب ثاني.",
        db.SHARE_NOT_ALLOWED: "⛔ الكود لازم يكتبه نفس الشخص اللي طلبه.",
        db.SHARE_OTHER_OWNER: "⛔ القروبين تابعين لحسابين مختلفين، فما يمدي يكون لهم اشتراك واحد. تواصل مع الدعم @"
                              + settings.SUPPORT_USERNAME,
        db.SHARE_NOT_LINKED: "❌ القروب الأول ما عاد مربوط بالبوت.",
    }
    await message.reply_text(messages.get(status, "حدث خطأ غير متوقع، حاول مرة أخرى."))


async def unshare_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    user = update.effective_user
    message = update.effective_message
    if chat is None or user is None or message is None or chat.type == ChatType.PRIVATE:
        return
    if await db.get_linked_group(chat.id) is None or not await _can_manage_share(context, chat.id, user.id):
        return
    if await db.leave_bundle(chat.id):
        await message.reply_text("✅ فصلت هذا القروب عن الاشتراك المشترك. من الحين يحتاج اشتراك خاص فيه.")
    else:
        await message.reply_text("ℹ️ هذا القروب مو مربوط باشتراك مشترك مع أي قروب.")


# ---------------------------------------------------------------------------
# 2) /start في الخاص
# ---------------------------------------------------------------------------

async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    if chat is None:
        return
    if chat.type != ChatType.PRIVATE:
        # عند إضافة البوت عبر زر «أضف البوت إلى قروبك» يرسل تليجرام /start CODE داخل القروب
        if context.args:
            await link_command(update, context)
        return
    message = update.effective_message

    user_id = update.effective_user.id
    arg = context.args[0] if context.args else ""
    if arg.startswith("sub_"):
        try:
            group_id = int(arg[4:])
        except ValueError:
            group_id = 0
        group = await db.get_linked_group(group_id) if group_id else None
        if group is None:
            await message.reply_text("عذراً، هذه المجموعة غير مفعّلة حالياً على البوت.")
            return
        if group.get("subscriptionsPaused"):
            await message.reply_text(SUBSCRIPTIONS_PAUSED_TEXT)
            return
        await message.reply_text(**await _plans_message(group_id, group, user_id))
        return

    # دخل البوت مباشرة (مو من زر القروب): لا نعرض اشتراك؛ الأسعار تختلف حسب القروب
    await message.reply_text(_ENTER_VIA_GROUP)


_ENTER_VIA_GROUP = (
    f"أهلاً وسهلاً بك في بوت {settings.BOT_NAME} 🤖☁️\n\n"
    "🔒 الكتابة في المجموعة متاحة للمشتركين فقط.\n\n"
    "✅ للاشتراك: ارجع للمجموعة اللي تبي تكتب فيها واضغط زر «اشترك» الموجود داخلها، "
    "ويفتح لك البوت باقات هذي المجموعة وأسعارها.\n\n"
    "📋 لعرض اشتراكاتك: /mysubs\n"
    f"🛟 الدعم الفني: @{settings.SUPPORT_USERNAME}"
)


async def _plans_message(group_id: int, group: dict, user_id: int) -> dict:
    """رسالة عرض الباقات (نفس أسلوب: 📦 قم باختيار إحدى باقات الاشتراك التالية)."""
    end = await db.get_active_end_date(user_id, group_id)
    current = (
        f"✅ اشتراكك الحالي ساري حتى {_fmt_date(end)}، ويمكنك التجديد مسبقاً وتُضاف المدة الجديدة إليه.\n\n"
        if end else ""
    )
    return {
        "text": f"{current}📦 قم باختيار إحدى باقات الاشتراك التالية 📦",
        "reply_markup": _plans_keyboard(group_id, group),
    }


async def _user_groups(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> list[tuple[int, dict]]:
    found = []
    for group in (await db.list_active_groups())[:50]:
        gid = int(group["id"])
        try:
            member = await context.bot.get_chat_member(gid, user_id)
        except TelegramError:
            continue
        if member.status in (ChatMemberStatus.MEMBER, ChatMemberStatus.RESTRICTED, *ADMIN_STATUSES):
            found.append((gid, group))
    return found


async def choose_group_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    try:
        group_id = int(query.data.split("|", 1)[1])
    except ValueError:
        return
    group = await db.get_linked_group(group_id)
    if group is None:
        await query.edit_message_text("عذراً، هذه المجموعة غير مفعّلة حالياً على البوت.")
        return
    await query.edit_message_text(**await _plans_message(group_id, group, query.from_user.id))


async def mysubs_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_chat is None or update.effective_chat.type != ChatType.PRIVATE:
        return
    subs = await db.list_user_active_subscriptions(update.effective_user.id)
    if not subs:
        await update.effective_message.reply_text("لا يوجد لديك أي اشتراك نشط حالياً.")
        return
    lines = ["📋 اشتراكاتك النشطة:\n"]
    for s in sorted(subs, key=lambda x: (x.get("endDate") is None, x.get("endDate") or dt.datetime.min.replace(tzinfo=dt.timezone.utc))):
        if s.get("planAds"):
            left = f"باقي لك {db.ads_label(s.get('adsLeft') or 0)}"
        else:
            left = f"حتى {_fmt_date(s.get('endDate'))}"
        lines.append(f"• {s.get('groupTitle', '')} — {s.get('planName', '')} — {left}")
        try:
            shared = await db.bundle_members(int(s.get("groupId") or 0))
        except Exception:
            shared = []
        if shared:
            lines.append("   يشمل بعد: " + "، ".join(g.get("title") or str(g["id"]) for g in shared))
    await update.effective_message.reply_text("\n".join(lines))


# ---------------------------------------------------------------------------
# 3) اختيار باقة -> فاتورة ميسر
# ---------------------------------------------------------------------------

async def create_payment(group_id: int, plan_key: str, tg_user: dict) -> tuple[bool, str]:
    """
    ينشئ فاتورة ميسر + اشتراك «بانتظار الدفع» لهذا العضو وهذه الباقة (بسعر القروب).
    يرجع (True, رابط صفحة الدفع) أو (False, رسالة الخطأ للعضو).
    """
    group = await db.get_linked_group(group_id)
    plan = db.group_plans(group).get(plan_key) if group else None  # بسعر هذا القروب
    if plan is None:
        return False, "عذراً، هذه الباقة أو هذا القروب لم يعد متاحاً."
    if group.get("subscriptionsPaused"):
        return False, SUBSCRIPTIONS_PAUSED_TEXT

    try:
        invoice = await moyasar_client.create_invoice(
            amount_sar=plan["price"],
            description=f"اشتراك {plan['name']} - {group.get('title', '')}",
            telegram_user_id=tg_user["id"],
            group_id=group_id,
            plan_key=plan_key,
        )
    except Exception:
        logger.exception("فشل إنشاء فاتورة ميسر للمستخدم %s", tg_user["id"])
        return False, "حدث خطأ أثناء إنشاء فاتورة الدفع، حاول لاحقاً 🙏"

    hosted_url = invoice.get("url") or invoice.get("hosted_url") or invoice.get("hosted_page_url")
    if not hosted_url:
        logger.error("لم يُرجع ميسر رابط فاتورة صالح: %s", invoice)
        return False, "تعذر الحصول على رابط الدفع، تواصل مع الدعم."

    await db.create_pending_subscription(
        invoice_id=invoice["id"],
        telegram_user=tg_user,
        group=group,
        group_id=group_id,
        plan_key=plan_key,
    )
    return True, hosted_url


async def choose_plan_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()

    try:
        _, group_id_str, plan_key = query.data.split("|", 2)
        group_id = int(group_id_str)
    except ValueError:
        await query.edit_message_text("طلب غير صالح، أعد المحاولة من زر الاشتراك في القروب.")
        return

    if group_id == CODE_GROUP_ID:
        # أزرار قديمة للشراء بدون قروب: الاشتراك الآن من زر القروب فقط (الأسعار حسب القروب)
        await query.edit_message_text(_ENTER_VIA_GROUP)
        return

    user = query.from_user
    ok, result = await create_payment(
        group_id, plan_key, {"id": user.id, "name": user.full_name, "username": user.username}
    )
    if not ok:
        await query.edit_message_text(result)
        return
    hosted_url = result

    # أزرار قديمة فقط (الأزرار الجديدة تفتح صفحة الدفع مباشرة بدون هذه الرسالة)
    await query.edit_message_text(
        text=f"اضغط للاشتراك. تنتهي العملية خلال {INVOICE_EXPIRY_MINUTES} دقيقة",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("✅ اشترك ✅", web_app=WebAppInfo(url=hosted_url))]]
        ),
    )


# ---------------------------------------------------------------------------
# 4) حماية القروبات المربوطة
# ---------------------------------------------------------------------------

async def _is_exempt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user

    # رسائل المشرف المجهول، أو القناة المرتبطة بالقروب
    if message.sender_chat is not None and (
        message.sender_chat.id == chat.id or message.is_automatic_forward
    ):
        return True

    if settings.OWNER_TELEGRAM_ID and user.id == settings.OWNER_TELEGRAM_ID:
        return True

    try:
        member = await context.bot.get_chat_member(chat_id=chat.id, user_id=user.id)
        return member.status in ADMIN_STATUSES
    except TelegramError:
        return False


# يضبطها main.py لإرسال مهمة Cloud Tasks تحذف التنبيه بعد 20 ثانية.
# إن لم تتوفر (أو فشلت) نسجّل التنبيه في Firestore ويُحذف في أقرب فرصة.
enqueue_delete_task: Optional[Callable[[int, int, int], None]] = None


async def schedule_warning_delete(chat_id: int, message_id: int) -> None:
    # نسجّل التنبيه في قاعدة البيانات دائماً (احتياط): لو ضاع المؤقّت (إعادة تشغيل السيرفر
    # أو فشل طلب الحذف) تحذفه عملية التنظيف اللي تشتغل كل دقيقة، فما يبقى أي تنبيه في القروب.
    await db.add_pending_delete(
        chat_id, message_id, db.utcnow() + dt.timedelta(seconds=WARNING_MESSAGE_AUTO_DELETE_SECONDS)
    )
    if enqueue_delete_task is not None:
        try:
            await asyncio.to_thread(enqueue_delete_task, chat_id, message_id, WARNING_MESSAGE_AUTO_DELETE_SECONDS)
        except Exception as exc:  # صلاحيات Cloud Tasks غير مضبوطة مثلاً
            logger.warning("تعذر جدولة حذف التنبيه (%s)، سيُحذف في التنظيف الدوري", exc)


async def delete_due_warnings(bot: Bot, chat_id: Optional[int] = None) -> None:
    for item in await db.pop_due_deletes(chat_id):
        try:
            await bot.delete_message(chat_id=item["chatId"], message_id=item["messageId"])
        except TelegramError:
            pass


# ألبوم الصور (عدة صور بنفس media_group_id) يُحسب إعلاناً واحداً: نتذكر آخر ألبوم انخصم لكل عضو
_ad_albums: dict[tuple[int, int], tuple[str, float]] = {}
AD_ALBUM_WINDOW = 120  # ثانية


async def _use_ad_if_any(bot: Bot, message, user, chat, group: dict) -> bool:
    """
    باقة الإعلانات: كل رسالة من المشترك تخصم إعلاناً من رصيده (الألبوم = إعلان واحد).
    يرجع True لو الرسالة مسموحة. لما يخلص رصيده نبلّغه مرة وحدة إنه يشترك من جديد.
    """
    key = (chat.id, user.id)
    album = message.media_group_id
    now = time.monotonic()
    if album:
        last = _ad_albums.get(key)
        if last and last[0] == album and now - last[1] < AD_ALBUM_WINDOW:
            return True  # بقية صور نفس الإعلان
    used, remaining = await db.consume_ad(user.id, chat.id)
    if not used:
        return False
    if album:
        _ad_albums[key] = (album, now)
    if remaining <= 0:
        text = (
            f"⚠️ خلصت إعلاناتك في «{group.get('title', '')}».\n"
            "للنشر مرة ثانية اشترك من جديد بالضغط على الزر 👇"
        )
        try:
            await bot.send_message(chat_id=user.id, text=text,
                                   reply_markup=_subscribe_keyboard(bot.username, chat.id))
        except TelegramError:
            # العضو ما فتح البوت في الخاص: نبلّغه داخل القروب وتنحذف الرسالة بعد ثواني
            try:
                note = await bot.send_message(
                    chat_id=chat.id,
                    text=f"{user.mention_html()}\n{html.escape(text)}",
                    parse_mode=ParseMode.HTML,
                    reply_markup=_subscribe_keyboard(bot.username, chat.id),
                )
                await schedule_warning_delete(note.chat_id, note.message_id)
            except TelegramError:
                logger.info("تعذر إبلاغ العضو %s بانتهاء إعلاناته", user.id)
    return True


async def guard_group_messages(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if message is None or user is None or chat is None or user.is_bot and message.sender_chat is None:
        return

    group = await db.get_linked_group(chat.id)
    if group is None:
        return  # القروب غير مربوط: البوت لا يتدخل
    if group.get("subscriptionsPaused"):
        return  # صاحب القروب أوقف البوت: لا حذف ولا أي تدخل، والكل يكتب عادي

    # كود اشتراك (لمن اشترى من البوت مباشرة) مكتوب في القروب
    if message.text and db.looks_like_redeem_code(message.text):
        status, data = await db.redeem_code(
            message.text, {"id": user.id, "name": user.full_name, "username": user.username}, chat.id
        )
        if status == db.REDEEM_OK:
            # الكود صحيح: نفعّل الباقة ونحذف رسالة الكود، ونؤكد التفعيل
            try:
                await message.delete()
            except TelegramError:
                pass
            reply = await context.bot.send_message(
                chat_id=chat.id,
                text=(
                    f"✅ {user.mention_html()} تم تفعيل اشتراكك بنجاح!\n"
                    f"📦 الباقة: {html.escape(data.get('planName') or '')}\n"
                    f"📅 صالح حتى: {_fmt_date(data.get('endDate'))}\n"
                    "يمكنك الآن الكتابة في المجموعة بكل حرية 🎉"
                ),
                parse_mode=ParseMode.HTML,
            )
            await schedule_warning_delete(reply.chat_id, reply.message_id)
            return
        if not await _is_exempt(update, context) and not await db.is_user_active(user.id, chat.id):
            try:
                await message.delete()
            except TelegramError:
                pass
        reason = "⛔ هذا الكود مستخدم مسبقاً، كل كود يُستخدم مرة واحدة فقط." if status == db.REDEEM_USED \
            else "❌ الكود غير صحيح، تأكد منه وأعد كتابته."
        reply = await context.bot.send_message(
            chat_id=chat.id,
            text=f"{user.mention_html()}\n{reason}",
            parse_mode=ParseMode.HTML,
            reply_markup=_subscribe_keyboard(context.bot.username, chat.id),
        )
        await schedule_warning_delete(reply.chat_id, reply.message_id)
        return

    if await _is_exempt(update, context):
        return

    if await db.is_user_active(user.id, chat.id):
        return

    if await _use_ad_if_any(context.bot, message, user, chat, group):
        return

    try:
        await message.delete()
    except TelegramError:
        logger.warning("تعذر حذف رسالة في القروب %s (تأكد من صلاحية حذف الرسائل)", chat.id)
        return

    await db.increment_blocked_messages(chat.id)

    warning = await context.bot.send_message(
        chat_id=chat.id,
        text=(
            f"{user.mention_html()}\n"
            "⚠️ الاشتراك إلزامي للجميع لمنع الأرقام الوهمية والمحتالين ⚠️\n"
            "الكتابة هنا للمشتركين فقط، اضغط «اشترك» 👇"
        ),
        parse_mode=ParseMode.HTML,
        reply_markup=_subscribe_keyboard(context.bot.username, chat.id),
    )

    await schedule_warning_delete(warning.chat_id, warning.message_id)
    await delete_due_warnings(context.bot, chat.id)  # تنظيف أي تنبيهات قديمة متأخرة


# ---------------------------------------------------------------------------
# 5) تذكير دوري داخل كل قروب مربوط
# ---------------------------------------------------------------------------

SUBSCRIBE_NOTICE_TEXT = "⚠️ الاشتراك إلزامي للجميع لمنع الأرقام الوهمية والمحتالين ⚠️"


def build_reminder_text(group: Optional[dict] = None, header: Optional[str] = None) -> str:
    """تذكير الاشتراك + باقات هذا القروب (الاسم والسعر والمدة) كما حددها الأدمن له."""
    lines = [(header or SUBSCRIBE_NOTICE_TEXT).strip(), "", "باقات الاشتراك:"]
    for plan in db.group_plans(group).values():
        price = f"{plan['price']:.2f}".rstrip("0").rstrip(".")
        if plan.get("ads"):
            lines.append(f"- {plan['name']}: {price} ريال مقابل {db.ads_label(plan['ads'])}")
        else:
            lines.append(f"- {plan['name']}: {price} ريال لمدة {plan['days']} يوم")
    return "\n".join(lines)


async def run_reminders(bot: Bot) -> int:
    """
    كل ساعة: صيانة التنبيهات فقط. التنبيهات نفسها (الاشتراك، التعليمات، وأي تنبيه جديد)
    تُرسل من run_notices كل دقيقة حسب مدة كل تنبيه في صفحة «التنبيهات».
    """
    await delete_due_warnings(bot)
    return 0


# تنبيه مؤقت قديم (4 أيام) — يُضاف لصفحة التنبيهات بتاريخ انتهائه لو لسه ما انتهى
TEMP_NOTICE_TEXT = "📢 الأعضاء المشتركين بالمجموعة التواصل مع مالك المجموعة للضرورة"
TEMP_NOTICE_UNTIL = dt.datetime(2026, 12, 10, 17, 0, tzinfo=dt.timezone.utc)  # 4 أيام (8:00 مساءً بتوقيت السعودية)

# تعليمات القروب: رسالة عادية مرتبة بدون إيموجي (تتعدل من صفحة التنبيهات)
RULES_NOTICE_TEXT = (
    "مرحباً بكم اعضاء المجموعه الكرام\n\n"
    "تعليمات القروب:\n\n"
    "1- مالك ومشرفي المجموعه غير مسؤولين عن اي عمليات ماليه تتم بين العارض والبائع والمشتري.\n\n"
    "2- اذا تم بيع اي عقار عن طريق المجموعة:\n"
    "- المجموعه احد السعاه في حال السعي كان به اكثر من شخص.\n"
    "- السعي كامل 2،5٪ اذا كانت المجموعه فقط هي الرابط بين المشتري والبائع.\n"
    "- نص بالميه من قيمة السعي اذا كان الساعي شخص واحد بين البائع والمشتري.\n"
    "- سعي المجموعة في ذمة جميع اطراف عملية البيع ويجب الافصاح لنا عنه.\n\n"
    "3- عدم الاعلان عن مجموعات اخرى عقاريه بالمجموعه وفي حال تم ذلك سيتم الغاء اشتراك العضو فوراً.\n\n"
    "4- المجموعه مجالها عقاري او اي مجال له ارتباط بالعقار ونتمنى عدم الاعلان عن اي شيء اخر "
    "وعدم التطرق للامور السياسيه او الشرعيه ومن يخالف ذلك سنظطر اسفين الى الغاء اشتراكه.\n\n"
    "تقبلوا تحياتنا"
)

# ---------------------------------------------------------------------------
# التنبيهات الدورية: كل تنبيه له نص ومدة تكرار (1-48 ساعة) وقروباته وتثبيت.
# الجديد أو المعدَّل ينرسل فوراً، والنسخة السابقة تنحذف (تنبيه الاشتراك يبقي آخر 7 مثبتة).
# ---------------------------------------------------------------------------
NOTICE_MAX_HOURS = 48
NOTICE_SLACK = dt.timedelta(minutes=2)
_notice_groups_cache: dict = {"at": 0.0, "groups": []}
NOTICE_GROUPS_TTL = 300  # ثانية


def _top_of_hour(now: dt.datetime) -> dt.datetime:
    return now.replace(minute=0, second=0, microsecond=0)


async def seed_notices(now: Optional[dt.datetime] = None) -> bool:
    """أول تشغيل: ننقل التنبيهات القديمة للصفحة مع آخر نسخها في القروبات (عشان ما تتكرر)."""
    now = now or db.utcnow()
    hour = _top_of_hour(now)
    groups = await db.list_active_groups()

    def state(gid_msgs: dict) -> dict:
        return {gid: {"msg": msg, "at": hour, "v": _version_of(now)} for gid, msg in gid_msgs.items() if msg}

    subscribe = {gid: (g.get("pinnedReminders") or [None])[-1] for gid, g in ((str(g["id"]), g) for g in groups)}
    rules = {str(g["id"]): g.get("rulesNoticeId") for g in groups}
    temp = {str(g["id"]): g.get("tempNoticeId") for g in groups}
    notices = [
        {"id": "subscribe", "kind": "subscribe", "text": SUBSCRIBE_NOTICE_TEXT, "everyHours": 1, "pin": True,
         "groups": "all", "enabled": True, "order": 1, "createdAt": now, "updatedAt": now, "sent": state(subscribe)},
        {"id": "rules", "kind": "custom", "text": RULES_NOTICE_TEXT, "everyHours": 8, "pin": False,
         "groups": "all", "enabled": True, "order": 2, "createdAt": now, "updatedAt": now,
         "sent": {gid: {"msg": msg, "at": next((g.get("rulesNoticeAt") for g in groups if str(g["id"]) == gid), hour) or hour,
                        "v": _version_of(now)} for gid, msg in rules.items() if msg}},
    ]
    if now < TEMP_NOTICE_UNTIL:
        notices.append({"id": "temp", "kind": "custom", "text": TEMP_NOTICE_TEXT, "everyHours": 1, "pin": False,
                        "groups": "all", "enabled": True, "order": 3, "until": TEMP_NOTICE_UNTIL,
                        "createdAt": now, "updatedAt": now, "sent": state(temp)})
    return await db.seed_notices_once(notices)


def _version_of(value) -> str:
    return value.isoformat() if hasattr(value, "isoformat") else str(value or "")


async def _notice_groups() -> list[dict]:
    if not _notice_groups_cache["at"] or time.monotonic() - _notice_groups_cache["at"] > NOTICE_GROUPS_TTL:
        _notice_groups_cache["groups"] = await db.list_active_groups()
        _notice_groups_cache["at"] = time.monotonic()
    return _notice_groups_cache["groups"]


def _notice_targets(notice: dict, groups: list[dict], now: dt.datetime) -> set[str]:
    if not notice.get("enabled", True) or notice.get("deleted"):
        return set()
    until = notice.get("until")
    if until and now >= until:
        return set()
    wanted = notice.get("groups", "all")
    picked = None
    if wanted != "all":
        picked = {str(x) for x in (wanted or [])}
        # القروبات المربوطة مع قروب مختار تاخذ نفس التنبيه
        bundles = {g.get("bundleId") for g in groups if str(g["id"]) in picked and g.get("bundleId")}
        picked |= {str(g["id"]) for g in groups if g.get("bundleId") and g.get("bundleId") in bundles}
    out = set()
    for g in groups:
        gid = str(g["id"])
        if g.get("subscriptionsPaused") or not g.get("remindersEnabled", True):
            continue
        if picked is not None and gid not in picked:
            continue
        out.add(gid)
    return out


async def _remove_notice_copy(bot: Bot, notice: dict, gid: str, st: dict) -> None:
    chat_id = int(gid)
    if st and st.get("msg"):
        try:
            await bot.delete_message(chat_id=chat_id, message_id=int(st["msg"]))
        except TelegramError:
            pass
    if notice.get("kind") == "subscribe":
        group = await db.get_group_fresh(chat_id) or {}
        if group.get("pinnedReminders"):
            await unpin_reminders(bot, chat_id, group["pinnedReminders"])
            await db.update_group(chat_id, pinnedReminders=[])


async def _send_notice(bot: Bot, notice: dict, gid: str, prev: Optional[dict], now: dt.datetime) -> dict:
    chat_id = int(gid)
    version = _version_of(notice.get("updatedAt"))
    subscribe = notice.get("kind") == "subscribe"
    group = await db.get_group_fresh(chat_id) or {} if subscribe else {}
    try:
        if subscribe:
            msg = await bot.send_message(chat_id=chat_id, text=build_reminder_text(group, notice.get("text")),
                                         reply_markup=_subscribe_keyboard(bot.username, chat_id))
        else:
            msg = await bot.send_message(chat_id=chat_id, text=str(notice.get("text") or "")[:4000])
    except TelegramError as exc:
        logger.warning("تعذر إرسال التنبيه %s في القروب %s: %s", notice.get("id"), chat_id, exc)
        # نسجّل المحاولة حتى ما نعيدها كل دقيقة، ونحاول بعد مدة التنبيه
        return {"msg": (prev or {}).get("msg"), "at": now, "v": version}
    if subscribe:
        if notice.get("pin", True):
            await pin_reminder(bot, chat_id, msg.message_id, group.get("pinnedReminders") or [])
    else:
        if notice.get("pin"):
            try:
                await bot.pin_chat_message(chat_id=chat_id, message_id=msg.message_id, disable_notification=True)
            except TelegramError as exc:
                logger.info("تعذر تثبيت التنبيه في %s: %s", chat_id, exc)
        if prev and prev.get("msg"):
            try:
                await bot.delete_message(chat_id=chat_id, message_id=int(prev["msg"]))
            except TelegramError:
                pass
    return {"msg": msg.message_id, "at": now, "v": version}


async def run_notices(bot: Bot, now: Optional[dt.datetime] = None) -> int:
    """كل دقيقة: يرسل التنبيهات اللي حان وقتها أو انضافت/تعدلت، ويحذف نسخ المحذوف أو الموقوف."""
    now = now or db.utcnow()
    notices = await db.list_notices()
    if not notices:
        return 0
    groups = await _notice_groups()
    sent_count = 0
    for notice in sorted(notices, key=lambda n: (n.get("order") or 99, _version_of(n.get("createdAt")))):
        sent = notice.get("sent") or {}
        targets = _notice_targets(notice, groups, now)
        changes: dict = {}
        for gid, st in sent.items():
            if gid not in targets:
                await _remove_notice_copy(bot, notice, gid, st or {})
                changes[gid] = None
        version = _version_of(notice.get("updatedAt"))
        every = dt.timedelta(hours=max(1, min(NOTICE_MAX_HOURS, int(notice.get("everyHours") or 1))))
        for gid in sorted(targets):
            st = sent.get(gid)
            due = (not st or st.get("v") != version or not st.get("at") or now - st["at"] >= every - NOTICE_SLACK)
            if not due:
                continue
            changes[gid] = await _send_notice(bot, notice, gid, st, now)
            if changes[gid].get("at") == now and changes[gid].get("msg") != (st or {}).get("msg"):
                sent_count += 1
        if notice.get("deleted"):
            await db.delete_notice(notice["id"])
        elif changes:
            await db.set_notice_sent(notice["id"], changes)
    return sent_count


PINNED_REMINDERS_KEEP = 7  # البوت يبقي آخر 7 رسائل «الاشتراك إلزامي» مثبتة


async def pin_reminder(bot: Bot, chat_id: int, message_id: int, pinned: list) -> None:
    """يثبّت رسالة التذكير (بدون إشعار) ويلغي تثبيت الأقدم حتى يبقى آخر 7 فقط."""
    try:
        await bot.pin_chat_message(chat_id=chat_id, message_id=message_id, disable_notification=True)
    except TelegramError as exc:
        logger.info("تعذر تثبيت التذكير في القروب %s (صلاحية التثبيت؟): %s", chat_id, exc)
        return
    pinned = [int(m) for m in pinned if int(m) != message_id] + [message_id]
    while len(pinned) > PINNED_REMINDERS_KEEP:
        old = pinned.pop(0)
        try:
            await bot.unpin_chat_message(chat_id=chat_id, message_id=old)
        except TelegramError:
            pass  # حُذفت أو أُلغي تثبيتها يدوياً
    await db.update_group(chat_id, pinnedReminders=pinned)


async def unpin_reminders(bot: Bot, chat_id: int, pinned: list) -> None:
    for m in pinned or []:
        try:
            await bot.unpin_chat_message(chat_id=chat_id, message_id=int(m))
        except TelegramError:
            pass


# ---------------------------------------------------------------------------
# 6) مهام دورية
# ---------------------------------------------------------------------------

def _support_line() -> str:
    return f"\nللتجديد تواصل مع الدعم الفني @{settings.SUPPORT_USERNAME}" if settings.SUPPORT_USERNAME else ""


async def run_link_expiry(bot: Bot, now: Optional[dt.datetime] = None) -> int:
    """كل دقيقة: يفك ربط القروبات التي انتهت مدة تفعيل البوت فيها، ويبلغ القروب."""
    now = now or db.utcnow()
    expired = await db.groups_expiring_before(now)
    for group in expired:
        chat_id = int(group["id"])
        await db.expire_group_link(chat_id)
        await unpin_reminders(bot, chat_id, group.get("pinnedReminders"))
        try:
            await bot.send_message(
                chat_id=chat_id,
                text="⛔ انتهت مدة تفعيل بوت " + settings.BOT_NAME + " في هذه المجموعة، وتوقفت الحماية." + _support_line(),
            )
        except TelegramError:
            pass
    return len(expired)


async def run_link_warnings(bot: Bot, now: Optional[dt.datetime] = None) -> int:
    """
    تنبيه يومي داخل القروب قبل انتهاء مدة الربط بعدد الأيام الذي حدده الأدمن (linkWarnDays).
    يُرسل مرة كل يوم تقريباً حتى تنتهي المدة.
    """
    now = now or db.utcnow()
    sent = 0
    for group in await db.groups_expiring_before(now + dt.timedelta(days=30)):
        warn_days = int(group.get("linkWarnDays") or 0)
        expires = group.get("linkExpiresAt")
        if not warn_days or not expires or expires <= now or expires - now > dt.timedelta(days=warn_days):
            continue
        last = group.get("lastLinkWarnAt")
        if last and now - last < dt.timedelta(hours=23, minutes=30):
            continue
        left = expires - now
        when = f"بعد {left.days} يوم" if left.days >= 1 else "خلال ساعات"
        try:
            await bot.send_message(
                chat_id=int(group["id"]),
                text=(
                    f"⚠️ تنبيه: ينتهي تفعيل بوت {settings.BOT_NAME} في هذه المجموعة {when} "
                    f"({_fmt_datetime(expires)}).\nبعد انتهاء المدة سيتوقف البوت عن حماية المجموعة." + _support_line()
                ),
            )
            sent += 1
        except TelegramError as exc:
            logger.info("تعذر إرسال تنبيه انتهاء الربط للقروب %s: %s", group["id"], exc)
        await db.update_group(int(group["id"]), lastLinkWarnAt=now)
    return sent


async def run_expiry(bot: Bot) -> int:
    expired = await db.expire_outdated_subscriptions()
    for sub in expired:
        try:
            await bot.send_message(
                chat_id=sub["telegramUserId"],
                text=f"⚠️ انتهى اشتراكك في «{sub.get('groupTitle', '')}». يمكنك التجديد بالضغط على الزر أدناه 👇",
                reply_markup=_subscribe_keyboard(bot.username, sub["groupId"]),
            )
        except TelegramError:
            logger.info("تعذر إبلاغ المستخدم %s بانتهاء الاشتراك", sub["telegramUserId"])
    return len(expired)


async def refresh_group_stats(bot: Bot, chat_id: int) -> None:
    try:
        chat = await bot.get_chat(chat_id)
        count = await bot.get_chat_member_count(chat_id)
        await db.update_group(chat_id, title=chat.title or "", memberCount=count)
    except Exception as exc:  # الإحصائيات ثانوية: لا توقف الربط أو الصيانة
        logger.info("تعذر تحديث إحصائيات القروب %s: %s", chat_id, exc)


async def run_group_stats(bot: Bot) -> None:
    for group in await db.list_active_groups():
        await refresh_group_stats(bot, int(group["id"]))


# ---------------------------------------------------------------------------
# 7) متابعة حالة البوت في القروب + تحويل القروب لـ Supergroup
# ---------------------------------------------------------------------------

async def my_chat_member_update(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    change = update.my_chat_member
    if change is None or change.chat.type == ChatType.PRIVATE:
        return
    chat_id = change.chat.id
    new = change.new_chat_member

    if new.status in (ChatMemberStatus.LEFT, ChatMemberStatus.BANNED):
        await db.update_group(chat_id, active=False, botIsAdmin=False, canDelete=False)
        return

    is_admin = isinstance(new, ChatMemberAdministrator)
    can_delete = bool(is_admin and new.can_delete_messages)
    fields = {"botIsAdmin": is_admin, "canDelete": can_delete, "title": change.chat.title or ""}
    group = await db.get_linked_group(chat_id)
    if group is None:
        # ربما كان القروب معطلاً (أُزيل البوت سابقاً) وأُعيدت إضافته
        raw = await db._run(db._get_group_sync, chat_id)
        # إعادة إضافة البوت تعيد التفعيل، إلا إذا انتهت مدة الربط (يحتاج كود ربط جديد من الأدمن)
        if raw is not None and raw.get("unlinkReason") != "expired":
            fields["active"] = True
    await db.update_group(chat_id, **fields)


async def migrate_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message and message.migrate_to_chat_id:
        await db.migrate_group(message.chat_id, message.migrate_to_chat_id)


# ---------------------------------------------------------------------------
# تنظيف لمرة واحدة: حذف تنبيهات «الاشتراك إلزامي» القديمة اللي بقيت في القروب
# ---------------------------------------------------------------------------

CLEANUP_SPAN = 3000   # كم رسالة نرجع للخلف من آخر رسالة معروفة


async def cleanup_old_warnings(bot: Bot, group: dict, span: int = CLEANUP_SPAN) -> int:
    """
    تليجرام ما يسمح للبوت يتصفح الرسائل القديمة، فنفحص أرقام الرسائل الأخيرة واحدة واحدة:
    نحاول نعدّل زر الرسالة لنفس زر «اشترك». لو ردّ تليجرام «لم يتغير شيء» فهذي رسالة البوت
    وفيها زر «اشترك» (تنبيه قديم) فنحذفها. رسائل الأعضاء والمشرفين ما يقدر البوت يعدّلها أصلاً
    فما تنلمس. ونستثني آخر 7 تذكيرات مثبتة والتنبيه المؤقت الحالي.
    """
    chat_id = int(group["id"])
    keep = {int(x) for x in (group.get("pinnedReminders") or [])}
    if group.get("tempNoticeId"):
        keep.add(int(group["tempNoticeId"]))
    if group.get("rulesNoticeId"):
        keep.add(int(group["rulesNoticeId"]))
    if not keep:
        return 0
    top = max(keep) + 300
    keyboard = _subscribe_keyboard(bot.username, chat_id)
    found: list[int] = []
    mid = top
    while mid > max(0, top - span):
        if mid in keep:
            mid -= 1
            continue
        try:
            await bot.edit_message_reply_markup(chat_id=chat_id, message_id=mid, reply_markup=keyboard)
            # تعدّلت = رسالة للبوت بدون نفس الزر (مثل تأكيد الربط): نرجّعها بدون زر كما كانت
            try:
                await bot.edit_message_reply_markup(chat_id=chat_id, message_id=mid, reply_markup=None)
            except TelegramError:
                pass
        except RetryAfter as exc:
            await asyncio.sleep(float(getattr(exc, "retry_after", 5)) + 1)
            continue  # نعيد نفس الرسالة
        except BadRequest as exc:
            if "not modified" in str(exc).lower():
                found.append(mid)
        except TelegramError:
            pass
        mid -= 1
    deleted = 0
    for i in range(0, len(found), 100):
        chunk = found[i:i + 100]
        try:
            await bot.delete_messages(chat_id=chat_id, message_ids=chunk)
            deleted += len(chunk)
        except TelegramError as exc:
            logger.warning("تعذر حذف تنبيهات قديمة في %s: %s", chat_id, exc)
    return deleted


async def run_warnings_cleanup(bot: Bot) -> dict:
    """يشتغل مرة واحدة لكل قروب (علامة warningsCleanupDone) عند تشغيل السيرفر."""
    result = {}
    for group in await db.list_active_groups():
        if group.get("warningsCleanupDone"):
            continue
        try:
            result[group["id"]] = await cleanup_old_warnings(bot, group)
        except Exception:
            logger.exception("فشل تنظيف التنبيهات القديمة في %s", group.get("id"))
            continue
        await db.update_group(int(group["id"]), warningsCleanupDone=True)
    return result


# ---------------------------------------------------------------------------
# تسجيل الـ Handlers
# ---------------------------------------------------------------------------

def register_handlers(application: Application) -> None:
    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("mysubs", mysubs_command))
    application.add_handler(CommandHandler("link", link_command))
    application.add_handler(CommandHandler("share", share_command))
    application.add_handler(CommandHandler("unshare", unshare_command))
    application.add_handler(CallbackQueryHandler(choose_plan_callback, pattern=r"^plan\|"))
    application.add_handler(CallbackQueryHandler(choose_group_callback, pattern=r"^grp\|"))
    application.add_handler(ChatMemberHandler(my_chat_member_update, ChatMemberHandler.MY_CHAT_MEMBER))
    application.add_handler(MessageHandler(filters.StatusUpdate.MIGRATE, migrate_handler))
    # مجموعة handlers منفصلة (1): حماية القروب تشتغل على كل رسالة حتى لو كانت أمراً مثل /link
    # (غير المشترك اللي يكتب أمر تنحذف رسالته؛ المشرفون مستثنون)
    application.add_handler(
        MessageHandler(filters.ChatType.GROUPS & ~filters.StatusUpdate.ALL, guard_group_messages),
        group=1,
    )
