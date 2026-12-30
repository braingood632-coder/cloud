"""
app_logic.py
------------
المنطق الأساسي لكل الدوال (مستقل عن Firebase Functions حتى يسهل اختباره):
- استقبال تحديثات تليجرام (Webhook)
- التحقق من دفع ميسر وتفعيل الاشتراك
- صفحة الرجوع بعد الدفع
- /config.js للموقع
- المهام المجدولة
"""

from __future__ import annotations

import datetime as dt
import hmac
import json
import logging
from typing import Optional

from telegram import Update
from telegram.ext import Application

import bot_handlers
import firebase_db as db
import moyasar_client
import re

from config import LOGIN_EMAIL_DOMAIN, PLANS, settings

logger = logging.getLogger(__name__)

_app: Optional[Application] = None
_app_token: str = ""

ALLOWED_UPDATES = ["message", "callback_query", "my_chat_member"]


async def get_application() -> Application:
    """تطبيق البوت (يُنشأ مرة واحدة لكل نسخة من الدالة)."""
    global _app, _app_token
    if _app is not None and _app_token == settings.BOT_TOKEN:
        return _app
    db.init_firebase()
    app = (
        Application.builder()
        .token(settings.BOT_TOKEN)
        .base_url(f"{settings.TELEGRAM_API_BASE}/bot")
        .base_file_url(f"{settings.TELEGRAM_API_BASE}/file/bot")
        .updater(None)
        .build()
    )
    bot_handlers.register_handlers(app)

    async def _on_error(update, context):
        logger.error("خطأ أثناء معالجة تحديث تليجرام", exc_info=context.error)

    app.add_error_handler(_on_error)
    await app.initialize()
    _app, _app_token = app, settings.BOT_TOKEN
    return app


# ---------------------------------------------------------------------------
# تليجرام
# ---------------------------------------------------------------------------

def telegram_secret_ok(header_value: Optional[str]) -> bool:
    return bool(settings.BOT_TOKEN) and hmac.compare_digest(header_value or "", settings.TELEGRAM_WEBHOOK_SECRET)


async def process_telegram_update(data: dict) -> None:
    app = await get_application()
    update = Update.de_json(data, app.bot)
    await app.process_update(update)


async def ensure_webhook() -> dict:
    """يضبط رابط الـ Webhook في تليجرام إن لم يكن مضبوطاً (يُستدعى كل ساعة وعند الإعداد)."""
    app = await get_application()
    url = f"{settings.API_BASE_URL}/telegram/webhook"
    info = await app.bot.get_webhook_info()
    if info.url != url:
        await app.bot.set_webhook(
            url=url,
            secret_token=settings.TELEGRAM_WEBHOOK_SECRET,
            allowed_updates=ALLOWED_UPDATES,
            max_connections=40,
        )
        logger.info("تم ضبط Webhook تليجرام على %s", url)
        return {"changed": True, "url": url}
    return {"changed": False, "url": url, "pending": info.pending_update_count, "last_error": info.last_error_message}


async def delete_message(chat_id: int, message_id: int) -> None:
    app = await get_application()
    try:
        await app.bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception as exc:  # غالباً حُذفت مسبقاً
        logger.info("لم تُحذف الرسالة %s في %s: %s", message_id, chat_id, exc)


# ---------------------------------------------------------------------------
# ميسر
# ---------------------------------------------------------------------------

async def verify_and_activate(invoice_id: str) -> str:
    """
    لا نثق بأي بيانات واردة: نجلب الفاتورة من ميسر مباشرة بمفتاحنا السري،
    ونتأكد أنها مدفوعة وأن المبلغ يطابق المبلغ المحفوظ عندنا.
    """
    db.init_firebase()
    sub = await db.get_subscription(invoice_id)
    if sub is None:
        # شراء من البوت مباشرة (بدون قروب): بعد الدفع نولّد كوداً ونرسله للمشتري
        status, _ = await verify_code_order(invoice_id)
        return status
    if sub.get("status") in ("active", "expired"):
        return "already"

    invoice = await moyasar_client.fetch_invoice(invoice_id)
    if invoice.get("status") != "paid":
        return "not_paid"
    expected = int(round(float(sub["amount"]) * 100))
    if int(invoice.get("amount", 0)) != expected or invoice.get("currency", "SAR") != "SAR":
        logger.error("مبلغ الفاتورة %s لا يطابق المتوقع (%s)", invoice_id, expected)
        return "amount_mismatch"

    payment = moyasar_client.paid_payment(invoice) or {}
    source = payment.get("source") if isinstance(payment.get("source"), dict) else {}
    status, data = await db.activate_subscription(invoice_id, payment.get("id"), source.get("phone"))

    if status == "ok":
        try:
            app = await get_application()
            await app.bot.send_message(
                chat_id=int(data["telegramUserId"]),
                text=(
                    "✅ تم تفعيل اشتراكك بنجاح!\n\n"
                    f"👥 المجموعة: {data.get('groupTitle', '')}\n"
                    f"📦 الباقة: {data.get('planName', '')}\n"
                    + (f"📢 عدد الإعلانات: {db.ads_label(data['planAds'])}\n\n" if data.get("planAds")
                       else f"📅 صالح حتى: {data['endDate'].strftime('%Y-%m-%d')}\n\n")
                    +
                    "يمكنك الآن النشر داخل المجموعة بكل حرية 🎉"
                ),
            )
        except Exception:
            logger.warning("تعذر إرسال رسالة التفعيل للمستخدم %s", data.get("telegramUserId"))
    return status


def code_message(order: dict) -> str:
    return (
        "✅ تم الدفع بنجاح!\n\n"
        f"📦 الباقة: {order.get('planName', '')} ({order.get('planDays', '')} يوم)\n"
        f"🔑 كود الاشتراك: {db.format_redeem_code(order['code'])}\n\n"
        "اكتب الكود داخل القروب اللي تبي تشترك فيه، ويتفعّل اشتراكك فوراً ولا تُحذف رسائلك.\n"
        "⚠️ الكود يُستخدم مرة واحدة فقط."
    )


async def verify_code_order(invoice_id: str) -> tuple[str, Optional[dict]]:
    """
    طلب شراء من البوت بدون قروب: نتحقق من ميسر مباشرة أن الفاتورة مدفوعة بالمبلغ الصحيح،
    ثم نولّد كوداً جديداً (مرة واحدة فقط لكل عملية دفع) ونرسله للمشتري في البوت.
    """
    order = await db.get_code_order(invoice_id)
    if order is None:
        return "not_found", None
    if order.get("code"):
        return "already", order

    invoice = await moyasar_client.fetch_invoice(invoice_id)
    if invoice.get("status") != "paid":
        return "not_paid", order
    expected = int(round(float(order["amount"]) * 100))
    if int(invoice.get("amount", 0)) != expected or invoice.get("currency", "SAR") != "SAR":
        logger.error("مبلغ الفاتورة %s لا يطابق المتوقع (%s)", invoice_id, expected)
        return "amount_mismatch", order

    payment = moyasar_client.paid_payment(invoice) or {}
    status, order = await db.mark_code_order_paid(invoice_id, payment.get("id"))
    if status == "new":
        try:
            app = await get_application()
            await app.bot.send_message(chat_id=int(order["buyerTelegramId"]), text=code_message(order))
        except Exception:
            logger.warning("تعذر إرسال كود الاشتراك للمستخدم %s", order.get("buyerTelegramId"))
        return "ok", order
    return "already", order


async def handle_moyasar_webhook(payload: dict, header_token: Optional[str]) -> tuple[int, dict]:
    token = header_token or payload.get("secret_token") or ""
    token_ok = bool(settings.MOYASAR_WEBHOOK_SECRET) and hmac.compare_digest(str(token), settings.MOYASAR_WEBHOOK_SECRET)

    # تأكيد الـ Webhook من لوحة ميسر: يرسل رمزاً من 6 أرقام يجب إدخاله في اللوحة، فنطبعه في السجلات
    if str(payload.get("type", "")) == "webhook_verification":
        code = (payload.get("data") or {}).get("verification_code")
        logger.warning("رمز تأكيد Webhook ميسر: %s (السر %s)", code, "مطابق" if token_ok else "غير مطابق")
        return 200, {"status": "verification_received"}

    if not token_ok:
        logger.warning("محاولة Webhook ميسر بتوكن غير صحيح")
        return 401, {"error": "invalid token"}

    event_type = str(payload.get("type", ""))
    data = payload.get("data") or {}
    invoice_id = data.get("id") if event_type.startswith("invoice") else data.get("invoice_id")

    if event_type not in ("invoice_paid", "invoice.paid", "payment_paid", "payment.paid") or not invoice_id:
        return 200, {"status": "ignored", "event": event_type}

    try:
        status = await verify_and_activate(invoice_id)
    except moyasar_client.MoyasarError:
        logger.exception("فشل التحقق من الفاتورة %s", invoice_id)
        return 502, {"error": "verification failed"}  # ميسر يعيد المحاولة
    return 200, {"status": status}


_RESULT_PAGE = """<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Cloud — نتيجة الدفع</title>
<link rel="stylesheet" href="{site}/assets/style.css"></head><body class="center-page">
<div class="card result-card"><div class="result-icon">{icon}</div><h1>{title}</h1><p>{text}</p>
{button}</div></body></html>"""


async def payment_callback_html(payment_id: Optional[str], invoice_id: Optional[str]) -> str:
    result = "not_found"
    try:
        if not invoice_id and payment_id:
            payment = await moyasar_client.fetch_payment(payment_id)
            invoice_id = payment.get("invoice_id")
        if invoice_id:
            result = await verify_and_activate(invoice_id)
    except Exception:
        logger.exception("فشل التحقق في صفحة الرجوع")
        result = "error"

    username = await bot_username()
    button = f'<a class="btn btn-primary" href="https://t.me/{username}">العودة إلى البوت</a>' if username else ""
    if result in ("ok", "already") and invoice_id:
        order = await db.get_code_order(invoice_id)
        if order and order.get("code"):
            return _RESULT_PAGE.format(
                site=settings.PUBLIC_BASE_URL, icon="✅", title="تم الدفع بنجاح",
                text=("كود الاشتراك الخاص بك (يُستخدم مرة واحدة):<br><b class=\"ltr\" style=\"font-size:1.8rem;letter-spacing:3px\">"
                      f"{db.format_redeem_code(order['code'])}</b><br>وصلك الكود في البوت أيضاً. اكتبه داخل القروب ليتفعّل اشتراكك."),
                button=button,
            )
    if result in ("ok", "already"):
        return _RESULT_PAGE.format(site=settings.PUBLIC_BASE_URL, icon="✅", title="تم الدفع بنجاح",
                                   text="تم تفعيل اشتراكك، ويمكنك الآن النشر في المجموعة. وصلتك رسالة تأكيد من البوت.", button=button)
    if result == "not_paid":
        return _RESULT_PAGE.format(site=settings.PUBLIC_BASE_URL, icon="⚠️", title="لم تكتمل عملية الدفع",
                                   text="لم يتم خصم أي مبلغ. يمكنك المحاولة مرة أخرى من البوت.", button=button)
    return _RESULT_PAGE.format(site=settings.PUBLIC_BASE_URL, icon="⏳", title="جارٍ التحقق من الدفع",
                               text="إذا تم الخصم فسيُفعَّل اشتراكك خلال دقائق وتصلك رسالة من البوت. لأي استفسار تواصل مع الدعم الفني @"
                               + settings.SUPPORT_USERNAME, button=button)


# ---------------------------------------------------------------------------
# الموقع
# ---------------------------------------------------------------------------

_cached_username = ""


async def bot_username() -> str:
    global _cached_username
    if settings.BOT_USERNAME:
        return settings.BOT_USERNAME
    if not _cached_username and settings.BOT_TOKEN:
        try:
            _cached_username = (await get_application()).bot.username or ""
        except Exception:
            logger.warning("تعذر جلب اسم مستخدم البوت")
    return _cached_username


ADMIN_EXT_VERSION = "2"


async def config_js(emulators: dict) -> str:
    cfg = {
        # إعدادات Firebase للويب تُجلب تلقائياً من /__/firebase/init.json على Firebase Hosting
        "firebase": {"projectId": settings.FIREBASE_PROJECT_ID} if any(emulators.values()) else {},
        "emulators": emulators,
        "firestoreDatabase": "" if any(emulators.values()) else settings.FIRESTORE_DATABASE,
        # رابط سيرفر البوت إن كان منفصلاً عن الموقع (Render)، وإلا فارغ (نفس الموقع)
        "apiBase": settings.API_BASE_URL if settings.API_BASE_URL != settings.PUBLIC_BASE_URL else "",
        "botUsername": await bot_username(),
        "botName": settings.BOT_NAME,
        "supportUsername": settings.SUPPORT_USERNAME,
        "commissionPercent": settings.PLATFORM_COMMISSION_PERCENT,
        "plans": PLANS,
        "loginDomain": LOGIN_EMAIL_DOMAIN,
    }
    js = "window.CLOUD_CONFIG = " + json.dumps(cfg, ensure_ascii=False) + ";"
    # إضافات لوحة الأدمن اللي تنرفع مع السيرفر (بدون إعادة رفع الموقع على Firebase):
    # صفحة «الاشتراك المشترك» تنضاف للوحة الأدمن فقط
    if settings.API_BASE_URL and settings.API_BASE_URL != settings.PUBLIC_BASE_URL:
        ext = settings.API_BASE_URL.rstrip("/") + "/ext/bundles-admin.js?v=" + ADMIN_EXT_VERSION
        js += (
            "\n(function(){if(!/\\/admin(\\.html)?$/.test(location.pathname))return;"
            "var s=document.createElement('script');s.type='module';s.src=" + json.dumps(ext) + ";"
            "document.head.appendChild(s);})();"
        )
    return js


async def claim_admin(id_token: str) -> tuple[int, dict]:
    """يمنح صلاحية الأدمن فوراً لصاحب إيميل موجود في ADMIN_EMAILS (بشرط أن يكون الإيميل مؤكَّداً)."""
    from firebase_admin import auth as fb_auth

    db.init_firebase()
    try:
        decoded = fb_auth.verify_id_token(id_token)
    except Exception:
        return 401, {"error": "invalid token"}
    email = (decoded.get("email") or "").lower()
    if email not in settings.ADMIN_EMAILS:
        return 403, {"error": "not an admin email"}
    if not decoded.get("email_verified"):
        return 403, {"error": "email_not_verified"}
    ref = db.db().collection("owners").document(decoded["uid"])
    if not ref.get().exists:
        return 404, {"error": "no profile"}
    ref.update({"role": "admin"})
    return 200, {"status": "ok"}


_USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,29}$")
# الأرقام العربية/الفارسية -> إنجليزية (نفس ما تفعله صفحة الدخول) حتى لا تختلف كلمة المرور حسب لوحة المفاتيح
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


def _norm(value) -> str:
    return str(value or "").translate(_DIGITS)


def admin_users_sync(id_token: str, payload: dict) -> tuple[int, dict]:
    """
    الأدمن فقط: إنشاء حساب لصاحب قروب (اسم مستخدم + كلمة مرور) أو تغيير كلمة مروره.
    التسجيل العام مغلق، فهذه هي الطريقة الوحيدة لإنشاء حسابات جديدة.
    """
    from firebase_admin import auth as fb_auth

    db.init_firebase()
    try:
        decoded = fb_auth.verify_id_token(id_token)
    except Exception:
        return 401, {"error": "invalid token"}
    me = db.db().collection("owners").document(decoded["uid"]).get()
    if not me.exists or me.to_dict().get("role") != "admin":
        return 403, {"error": "admin only"}

    action = str(payload.get("action") or "")

    if action == "email":
        # تغيير إيميل الدخول (أو اسم المستخدم) لحساب موجود
        uid = str(payload.get("uid") or "")
        ref = db.db().collection("owners").document(uid) if uid else None
        if ref is None or not ref.get().exists:
            return 404, {"error": "not_found"}
        login = "".join(_norm(payload.get("login")).split()).lower()
        if "@" in login:
            if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", login):
                return 400, {"error": "bad_email"}
            new_email, update = login, {"email": login, "username": db.firestore.DELETE_FIELD}
        elif _USERNAME_RE.match(login):
            new_email, update = f"{login}@{LOGIN_EMAIL_DOMAIN}", {"email": f"{login}@{LOGIN_EMAIL_DOMAIN}", "username": login}
        else:
            return 400, {"error": "bad_username"}
        try:
            fb_auth.update_user(uid, email=new_email, email_verified=True)
        except fb_auth.EmailAlreadyExistsError:
            return 409, {"error": "username_taken"}
        ref.update(update)
        return 200, {"status": "ok", "email": new_email}

    password = _norm(payload.get("password"))
    if len(password) < 6:
        return 400, {"error": "weak_password"}

    if action == "create":
        username = "".join(_norm(payload.get("username")).split()).lower()
        name = str(payload.get("name") or "").strip()[:80]
        phone = str(payload.get("phone") or "").strip()[:20]
        if not _USERNAME_RE.match(username):
            return 400, {"error": "bad_username"}
        if len(name) < 2:
            return 400, {"error": "bad_name"}
        email = f"{username}@{LOGIN_EMAIL_DOMAIN}"
        try:
            user = fb_auth.create_user(email=email, password=password, display_name=name, email_verified=True)
        except fb_auth.EmailAlreadyExistsError:
            return 409, {"error": "username_taken"}
        db.db().collection("owners").document(user.uid).set({
            "name": name, "email": email, "username": username, "phone": phone,
            "role": "owner", "createdAt": db.utcnow(), "createdBy": decoded["uid"],
        })
        return 200, {"status": "ok", "uid": user.uid, "username": username}

    if action == "password":
        uid = str(payload.get("uid") or "")
        if not uid or not db.db().collection("owners").document(uid).get().exists:
            return 404, {"error": "not_found"}
        fb_auth.update_user(uid, password=password)
        return 200, {"status": "ok"}

    return 400, {"error": "bad_action"}


def _admin_uid(id_token: str) -> Optional[str]:
    from firebase_admin import auth as fb_auth

    db.init_firebase()
    try:
        decoded = fb_auth.verify_id_token(id_token)
    except Exception:
        return None
    me = db.db().collection("owners").document(decoded["uid"]).get()
    if not me.exists or me.to_dict().get("role") != "admin":
        return ""
    return decoded["uid"]


def admin_bundles_sync(id_token: str, payload: dict) -> tuple[int, dict]:
    """
    الأدمن فقط: الاشتراك المشترك بين القروبات (اللي يشترك في قروب يكتب في كل قروبات نفس الربط).
    save: {bundleId (اختياري), groupIds: [...]} يخلي الربط فيه هذي القروبات بالضبط.
    delete: {bundleId} يفصل كل قروباته.
    """
    uid = _admin_uid(id_token)
    if uid is None:
        return 401, {"error": "invalid token"}
    if not uid:
        return 403, {"error": "admin only"}

    action = str(payload.get("action") or "")
    bundle_id = str(payload.get("bundleId") or "") or None
    if action == "multi_code":
        # كود ربط واحد لعدة قروبات (العدد يحدده الأدمن)، وكلها باشتراك واحد
        code = "".join(ch for ch in str(payload.get("code") or "").upper() if ch.isalnum())[:8]
        try:
            groups = int(payload.get("groups"))
        except (TypeError, ValueError):
            return 400, {"error": "bad_groups"}
        if len(code) != 8 or not (1 <= groups <= db.MAX_MULTI_LINK_GROUPS):
            return 400, {"error": "bad_request"}
        status = db._make_multi_link_code_sync(code, groups)
        if status != "ok":
            return 400, {"error": status}
        return 200, {"status": "ok", "groups": groups}
    if action == "delete":
        if not bundle_id:
            return 400, {"error": "bad_bundle"}
        status, _ = db._save_bundle_sync(bundle_id, [])
    elif action == "save":
        try:
            ids = [int(x) for x in (payload.get("groupIds") or [])]
        except (TypeError, ValueError):
            return 400, {"error": "bad_groups"}
        if len(ids) < 2 and not bundle_id:
            return 400, {"error": "need_two"}
        status, bundle_id = db._save_bundle_sync(bundle_id, ids)
    else:
        return 400, {"error": "bad_action"}
    db.clear_bundle_cache()
    if status != db.SHARE_OK:
        return 400, {"error": status}
    return 200, {"status": "ok", "bundleId": bundle_id}


# ---------------------------------------------------------------------------
# المهام المجدولة
# ---------------------------------------------------------------------------

async def scheduled_cancel_unpaid() -> int:
    """كل نصف ساعة: إلغاء الفواتير التي انتهت مهلة دفعها (30 دقيقة) ولم تُدفع."""
    try:
        canceled = await db.cancel_unpaid()
        if canceled:
            logger.info("تم إلغاء %s فاتورة غير مدفوعة بعد انتهاء المهلة", canceled)
        return canceled
    except Exception:
        logger.exception("تعذر إلغاء الفواتير غير المدفوعة")
        return 0


async def scheduled_reminders() -> int:
    """كل ساعة: رسالة «الاشتراك إلزامي» في القروبات (+ إلغاء الفواتير المنتهية)."""
    app = await get_application()
    await scheduled_cancel_unpaid()
    return await bot_handlers.run_reminders(app.bot)


_SA_TZ = dt.timedelta(hours=3)  # توقيت السعودية


def _day_label(value: dt.datetime) -> str:
    local = value + _SA_TZ
    return f"{local:%A}, {local:%B} {local.day}, {local.year}"


async def subscription_dates_file(kind: str, group_raw: Optional[str]) -> list[dict]:
    """
    ملف عام للتحميل: تواريخ انتهاء (أو بداية) الاشتراكات النشطة مرتبة،
    بالشكل: [{"Subscription End: Day": "Sunday, January 10, 2027"}, ...]
    """
    db.init_firebase()
    group_id = None
    if group_raw:
        try:
            group_id = int(group_raw)
        except ValueError:
            group_id = None
    pairs = await db.active_subscription_dates(group_id)
    index, label = (1, "Subscription End: Day") if kind == "end" else (0, "Subscription Start: Day")
    return [{label: _day_label(d)} for d in sorted(p[index] for p in pairs)]


async def scheduled_notices() -> int:
    """كل دقيقة: التنبيهات الدورية من صفحة «التنبيهات»."""
    app = await get_application()
    return await bot_handlers.run_notices(app.bot)


async def scheduled_link_expiry() -> int:
    """كل دقيقة: فك ربط القروبات التي انتهت مدة تفعيل البوت فيها."""
    app = await get_application()
    # تنظيف احتياطي: أي تنبيه «الاشتراك إلزامي» فات وقت حذفه ولسه موجود
    try:
        await bot_handlers.delete_due_warnings(app.bot)
    except Exception:
        logger.exception("فشل التنظيف الدوري للتنبيهات")
    return await bot_handlers.run_link_expiry(app.bot)


async def scheduled_maintenance(now: Optional[dt.datetime] = None) -> dict:
    now = now or db.utcnow()
    app = await get_application()
    result = {"expired": await bot_handlers.run_expiry(app.bot)}
    result["linkWarnings"] = await bot_handlers.run_link_warnings(app.bot, now)
    await db.sync_admin_roles()
    await bot_handlers.delete_due_warnings(app.bot)
    if now.hour % 6 == 0:
        await bot_handlers.run_group_stats(app.bot)
        result["stats"] = True
    try:
        result["webhook"] = await ensure_webhook()
    except Exception as exc:
        logger.warning("تعذر التحقق من Webhook تليجرام: %s", exc)
    return result


# ---------------------------------------------------------------------------
# صفحة الدفع المباشر (Telegram WebApp): زر الباقة يفتحها -> فاتورة -> ميسر فوراً
# ---------------------------------------------------------------------------

WEBAPP_INIT_MAX_AGE = 24 * 3600  # ثانية: بيانات تليجرام أقدم من كذا مرفوضة


def verify_webapp_init_data(init_data: str, bot_token: Optional[str] = None,
                            now: Optional[float] = None) -> Optional[dict]:
    """
    يتحقق من توقيع تليجرام على initData (حسب توثيق Telegram WebApps) ويرجع بيانات المستخدم،
    أو None إن كان التوقيع خاطئاً/منتهياً. بدون هذا يقدر أي أحد ينشئ فواتير باسم غيره.
    """
    import hashlib
    import time
    from urllib.parse import parse_qsl

    token = bot_token or settings.BOT_TOKEN
    if not init_data or not token or len(init_data) > 4096:
        return None
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
    except ValueError:
        return None
    received = pairs.pop("hash", "")
    if not received:
        return None
    check = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received):
        return None
    try:
        auth_date = int(pairs.get("auth_date", "0"))
        user = json.loads(pairs.get("user", ""))
    except (ValueError, TypeError):
        return None
    if (now or time.time()) - auth_date > WEBAPP_INIT_MAX_AGE or not isinstance(user, dict):
        return None
    if not isinstance(user.get("id"), int) or user.get("is_bot"):
        return None
    return user


async def webapp_pay(init_data: str, group_raw, plan_key) -> tuple[int, dict]:
    user = verify_webapp_init_data(init_data)
    if user is None:
        return 403, {"error": "افتح الاشتراك من زر الباقة داخل البوت."}
    try:
        group_id = int(str(group_raw))
    except (TypeError, ValueError):
        return 400, {"error": "طلب غير صالح، أعد المحاولة من زر الاشتراك في القروب."}
    if group_id == bot_handlers.CODE_GROUP_ID or not isinstance(plan_key, str) or not 0 < len(plan_key) <= 40:
        return 400, {"error": "طلب غير صالح، أعد المحاولة من زر الاشتراك في القروب."}
    name = " ".join(x for x in (user.get("first_name"), user.get("last_name")) if x)[:100]
    ok, result = await bot_handlers.create_payment(
        group_id, plan_key, {"id": user["id"], "name": name, "username": user.get("username")}
    )
    if not ok:
        return 400, {"error": result}
    return 200, {"url": result}


PAY_PAGE_HTML = """<!DOCTYPE html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>الدفع</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
font-family:system-ui,-apple-system,"Segoe UI",Tahoma,sans-serif;background:var(--tg-theme-bg-color,#17212b);
color:var(--tg-theme-text-color,#fff);text-align:center;padding:24px;box-sizing:border-box}
.spin{width:42px;height:42px;border:4px solid rgba(127,127,127,.3);border-top-color:#3b82f6;border-radius:50%;
margin:0 auto 18px;animation:s 1s linear infinite}@keyframes s{to{transform:rotate(360deg)}}
#msg{font-size:17px;line-height:1.7;white-space:pre-line}
</style></head><body><div><div class="spin" id="sp"></div><div id="msg">جاري فتح صفحة الدفع…</div></div>
<script>
(function(){
  var tg = window.Telegram && Telegram.WebApp;
  var msg = document.getElementById("msg"), sp = document.getElementById("sp");
  function fail(t){ sp.style.display = "none"; msg.textContent = t; }
  if (tg) { tg.ready(); tg.expand(); }
  if (!tg || !tg.initData) { fail("افتح الاشتراك من زر الباقة داخل البوت."); return; }
  var q = new URLSearchParams(location.search);
  fetch("/api/pay", {method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({initData: tg.initData, g: q.get("g"), p: q.get("p")})})
    .then(function(r){ return r.json(); })
    .then(function(d){
      if (d && d.url && d.url.indexOf("https://") === 0) { location.replace(d.url); }
      else { fail((d && d.error) || "حدث خطأ، حاول مرة ثانية."); }
    })
    .catch(function(){ fail("تعذر الاتصال، تأكد من الإنترنت وحاول مرة ثانية."); });
})();
</script></body></html>
"""
