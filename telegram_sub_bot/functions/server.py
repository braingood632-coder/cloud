"""
server.py — تشغيل البوت كسيرفر ويب عادي (Render أو أي استضافة) بدل Cloud Functions.

نفس منطق main.py تماماً (app_logic)، مع:
  - المهام المجدولة داخل السيرفر: التذكير والصيانة كل ساعة، وإلغاء الفواتير غير المدفوعة كل 30 دقيقة.
  - حذف تنبيه «يجب الاشتراك» بعد 20 ثانية بمؤقّت داخلي (بدل Cloud Tasks).
  - ضبط Webhook تليجرام تلقائياً عند التشغيل.

التشغيل:
  uvicorn server:app --host 0.0.0.0 --port $PORT --workers 1
(نسخة واحدة فقط: المهام المجدولة تعمل داخل السيرفر)

المسارات:
  POST /telegram/webhook      تليجرام
  POST /moyasar/webhook       إشعارات الدفع من ميسر
  GET  /payment/callback      صفحة الرجوع بعد الدفع
  GET  /config.js             إعدادات الموقع (الموقع على Firebase Hosting يحوّل إليها)
  POST /api/claim-admin       تفعيل لوحة الأدمن
  GET  /api/setup-webhook     ضبط Webhook تليجرام يدوياً
  GET  /healthz               فحص الحالة
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import logging
import os
import time

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

import app_logic
import bot_handlers
import firebase_db as db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("server")

TICK_PERIOD = 30 * 60  # ثانية (التذكير نفسه كل ساعة عند :00)

_loop: asyncio.AbstractEventLoop | None = None
_background: set[asyncio.Task] = set()


def _spawn(coro) -> None:
    task = asyncio.ensure_future(coro)
    _background.add(task)
    task.add_done_callback(_background.discard)


def _emulators() -> dict:
    return {
        "firestore": os.environ.get("FIRESTORE_EMULATOR_HOST", ""),
        "auth": os.environ.get("FIREBASE_AUTH_EMULATOR_HOST", ""),
    }


# ---------------------------------------------------------------------------
# حذف التنبيه بعد 20 ثانية (يُستدعى من خيط عبر asyncio.to_thread في bot_handlers)
# ---------------------------------------------------------------------------

def _enqueue_delete(chat_id: int, message_id: int, delay: int) -> None:
    if _loop is None:
        raise RuntimeError("السيرفر لم يبدأ بعد")

    async def _delete() -> None:
        await app_logic.delete_message(chat_id, message_id)
        with contextlib.suppress(Exception):  # انحذف: نشيله من سجل التنظيف الاحتياطي
            await db.remove_pending_delete(chat_id, message_id)

    def _schedule() -> None:
        _loop.call_later(delay, lambda: _spawn(_delete()))

    _loop.call_soon_threadsafe(_schedule)


# ---------------------------------------------------------------------------
# المهام المجدولة
# ---------------------------------------------------------------------------

async def _run_job(name: str, coro) -> None:
    try:
        logger.info("%s: %s", name, await coro)
    except Exception:
        logger.exception("فشلت المهمة المجدولة %s", name)


async def _scheduler() -> None:
    """كل ساعة (عند :00): التذكير + الصيانة. عند :30 فقط إلغاء الفواتير غير المدفوعة."""
    while True:
        now = time.time()
        slot = (int(now // TICK_PERIOD) + 1) * TICK_PERIOD
        await asyncio.sleep(slot - now)
        at = dt.datetime.fromtimestamp(slot, dt.timezone.utc)
        if at.minute == 0:
            await _run_job("التذكير", app_logic.scheduled_reminders())
            await _run_job("الصيانة", app_logic.scheduled_maintenance(at))
        else:
            await _run_job("إلغاء الفواتير", app_logic.scheduled_cancel_unpaid())


async def _link_expiry_loop() -> None:
    """كل دقيقة: فك ربط القروبات المنتهية مدتها (حتى مدة «ساعة» تنتهي في وقتها)."""
    while True:
        await asyncio.sleep(60)
        try:
            count = await app_logic.scheduled_link_expiry()
            if count:
                logger.info("انتهت مدة الربط وتم فك %s قروب", count)
        except Exception:
            logger.exception("فشل فحص انتهاء مدة الربط")
        try:
            count = await app_logic.scheduled_notices()
            if count:
                logger.info("التنبيهات: انرسلت %s", count)
        except Exception:
            logger.exception("فشل إرسال التنبيهات")


async def _startup_webhook() -> None:
    try:
        logger.info("Webhook تليجرام: %s", await app_logic.ensure_webhook())
    except Exception:
        logger.exception("تعذر ضبط Webhook تليجرام عند التشغيل (يُعاد كل ساعة، أو افتح /api/setup-webhook)")


async def _startup_temp_notice() -> None:
    """بعد الرفع: ننقل التنبيهات القديمة لصفحة «التنبيهات» (مرة وحدة) ونرسل المستحق منها."""
    try:
        logger.info("نقل التنبيهات القديمة للصفحة: %s", await bot_handlers.seed_notices())
        logger.info("التنبيهات عند التشغيل: %s", await app_logic.scheduled_notices())
    except Exception:
        logger.exception("تعذر تجهيز التنبيهات عند التشغيل")
    try:
        app = await app_logic.get_application()
        logger.info("تنظيف التنبيهات القديمة: %s", await bot_handlers.run_warnings_cleanup(app.bot))
    except Exception:
        logger.exception("تعذر تنظيف التنبيهات القديمة")


@contextlib.asynccontextmanager
async def lifespan(_app):
    global _loop
    _loop = asyncio.get_running_loop()
    bot_handlers.enqueue_delete_task = _enqueue_delete
    db.init_firebase()
    _spawn(_startup_webhook())
    _spawn(_startup_temp_notice())
    scheduler = asyncio.ensure_future(_scheduler())
    link_expiry = asyncio.ensure_future(_link_expiry_loop())
    try:
        yield
    finally:
        scheduler.cancel()
        link_expiry.cancel()
        if app_logic._app is not None:
            with contextlib.suppress(Exception):
                await app_logic._app.shutdown()


# ---------------------------------------------------------------------------
# المسارات
# ---------------------------------------------------------------------------

def _cors(response: Response) -> Response:
    # الطلب يحمل توكن Firebase في الترويسة (لا كوكيز)، فالسماح لأي أصل آمن هنا
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type"
    response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
    response.headers["Access-Control-Max-Age"] = "3600"
    return response


async def health(_req: Request) -> Response:
    return PlainTextResponse("ok")


async def telegram_webhook(req: Request) -> Response:
    if req.method != "POST":
        return PlainTextResponse("ok")
    if not app_logic.telegram_secret_ok(req.headers.get("X-Telegram-Bot-Api-Secret-Token")):
        return PlainTextResponse("forbidden", status_code=403)
    try:
        data = await req.json()
    except Exception:
        data = None
    if data:
        try:
            await app_logic.process_telegram_update(data)
        except Exception:
            logger.exception("فشل معالجة تحديث تليجرام")
    # نرجع 200 دائماً حتى لا يعيد تليجرام إرسال نفس التحديث مراراً
    return PlainTextResponse("ok")


async def moyasar_webhook(req: Request) -> Response:
    try:
        payload = await req.json()
    except Exception:
        payload = None
    if not isinstance(payload, dict):
        return JSONResponse({"error": "invalid json"}, status_code=400)
    status, body = await app_logic.handle_moyasar_webhook(payload, req.headers.get("x-moyasar-token"))
    return JSONResponse(body, status_code=status)


async def payment_callback(req: Request) -> Response:
    html = await app_logic.payment_callback_html(req.query_params.get("id"), req.query_params.get("invoice_id"))
    return HTMLResponse(html)


async def web_config(_req: Request) -> Response:
    body = await app_logic.config_js(_emulators())
    return Response(body, media_type="application/javascript; charset=utf-8", headers={"Cache-Control": "no-store"})


async def claim_admin(req: Request) -> Response:
    if req.method == "OPTIONS":
        return _cors(Response(status_code=204))
    auth_header = req.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return _cors(JSONResponse({"error": "bad request"}, status_code=400))
    # verify_id_token و Firestore عمليات متزامنة: نشغّلها في خيط حتى لا توقف البوت
    status, body = await asyncio.to_thread(lambda: asyncio.run(app_logic.claim_admin(auth_header[7:])))
    return _cors(JSONResponse(body, status_code=status))


async def admin_users(req: Request) -> Response:
    if req.method == "OPTIONS":
        return _cors(Response(status_code=204))
    auth_header = req.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return _cors(JSONResponse({"error": "bad request"}, status_code=400))
    try:
        payload = await req.json()
    except Exception:
        payload = None
    if not isinstance(payload, dict):
        return _cors(JSONResponse({"error": "invalid json"}, status_code=400))
    status, body = await asyncio.to_thread(app_logic.admin_users_sync, auth_header[7:], payload)
    return _cors(JSONResponse(body, status_code=status))


async def admin_bundles(req: Request) -> Response:
    """الأدمن: الاشتراك المشترك بين القروبات (يستخدمها لوحة الأدمن في الموقع)."""
    if req.method == "OPTIONS":
        return _cors(Response(status_code=204))
    auth_header = req.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return _cors(JSONResponse({"error": "bad request"}, status_code=400))
    try:
        payload = await req.json()
    except Exception:
        payload = None
    if not isinstance(payload, dict):
        return _cors(JSONResponse({"error": "invalid json"}, status_code=400))
    status, body = await asyncio.to_thread(app_logic.admin_bundles_sync, auth_header[7:], payload)
    return _cors(JSONResponse(body, status_code=status))


_EXT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


async def admin_extension(req: Request) -> Response:
    """إضافات لوحة الأدمن (تنحمّل من /config.js داخل صفحة الأدمن في الموقع)."""
    name = req.path_params["name"]
    if name not in ("bundles-admin",):
        return PlainTextResponse("not found", status_code=404)
    with open(os.path.join(_EXT_DIR, name + ".js"), encoding="utf-8") as f:
        body = f.read()
    return Response(body, media_type="text/javascript; charset=utf-8", headers={
        "Access-Control-Allow-Origin": "*",
        "Cache-Control": "no-cache",
    })


async def subscription_dates(req: Request) -> Response:
    """ملفات عامة للتحميل بضغطة: تواريخ انتهاء/بداية الاشتراكات (بدون أسماء أو أي بيانات شخصية)."""
    name = req.path_params["kind"]
    if name not in ("subscription-end-dates", "subscription-start-dates"):
        return PlainTextResponse("not found", status_code=404)
    kind = "end" if name == "subscription-end-dates" else "start"
    rows = await app_logic.subscription_dates_file(kind, req.query_params.get("g"))
    # نفس الشكل المعتاد: سطر لكل اشتراك {"Subscription End: Day":"Sunday, January 10, 2027"}
    body = "[\n" + ",\n".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in rows) + "\n]"
    return Response(body, media_type="application/json; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="{req.path_params["kind"]}.json"',
        "Access-Control-Allow-Origin": "*",
        "Cache-Control": "no-store",
    })


async def pay_page(_req: Request) -> Response:
    """صفحة تُفتح داخل تليجرام عند الضغط على أي باقة: تنشئ الفاتورة وتحوّل لميسر مباشرة."""
    return HTMLResponse(app_logic.PAY_PAGE_HTML, headers={"Cache-Control": "no-store"})


async def pay_api(req: Request) -> Response:
    try:
        payload = await req.json()
    except Exception:
        payload = None
    if not isinstance(payload, dict) or not isinstance(payload.get("initData"), str):
        return JSONResponse({"error": "طلب غير صالح"}, status_code=400)
    status, body = await app_logic.webapp_pay(payload["initData"], payload.get("g"), payload.get("p"))
    return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


async def setup_webhook(_req: Request) -> Response:
    try:
        return JSONResponse(await app_logic.ensure_webhook())
    except Exception as exc:
        logger.exception("فشل ضبط Webhook")
        return JSONResponse({"error": str(exc)[:200]}, status_code=500)


app = Starlette(
    routes=[
        Route("/", health),
        Route("/healthz", health),
        Route("/telegram/webhook", telegram_webhook, methods=["GET", "POST"]),
        Route("/moyasar/webhook", moyasar_webhook, methods=["POST"]),
        Route("/payment/callback", payment_callback),
        Route("/config.js", web_config),
        Route("/api/claim-admin", claim_admin, methods=["POST", "OPTIONS"]),
        Route("/api/setup-webhook", setup_webhook),
        Route("/api/admin/users", admin_users, methods=["POST", "OPTIONS"]),
        Route("/api/admin/bundles", admin_bundles, methods=["POST", "OPTIONS"]),
        Route("/ext/{name:str}.js", admin_extension, methods=["GET"]),
        Route("/files/{kind:str}.json", subscription_dates, methods=["GET"]),
        Route("/pay", pay_page, methods=["GET"]),
        Route("/api/pay", pay_api, methods=["POST"]),
    ],
    lifespan=lifespan,
)
