"""
اختبار منطق البوت + قاعدة البيانات على Firebase Emulator (بدون تليجرام أو ميسر حقيقي).

التشغيل (من مجلد telegram_sub_bot):
  firebase emulators:start --only auth,firestore --project demo-cloud
  functions/venv/bin/python -m pytest tests/test_flow.py -q
"""

from __future__ import annotations

import datetime as dt
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

os.environ.setdefault("FIRESTORE_EMULATOR_HOST", "127.0.0.1:8080")
os.environ.setdefault("FIREBASE_AUTH_EMULATOR_HOST", "127.0.0.1:9099")
os.environ.update(
    FIREBASE_PROJECT_ID="demo-cloud",
    MOYASAR_WEBHOOK_SECRET="test-secret",
    MOYASAR_SECRET_KEY="sk_test",
    PLATFORM_COMMISSION_PERCENT="10",
    ADMIN_EMAILS="boss@example.com",
    BOT_USERNAME="CloudTestBot",
)
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "functions"))

import httpx  # noqa: E402
from telegram import ChatMemberAdministrator, ChatMemberMember, User  # noqa: E402
from telegram.constants import ChatType  # noqa: E402

import app_logic  # noqa: E402
import bot_handlers  # noqa: E402
import firebase_db as db  # noqa: E402
import moyasar_client  # noqa: E402

pytestmark = pytest.mark.asyncio

GROUP_ID = -1001234567890
ADMIN_TG = 111
MEMBER_TG = 222


def _clear_emulator():
    fs = os.environ["FIRESTORE_EMULATOR_HOST"]
    au = os.environ["FIREBASE_AUTH_EMULATOR_HOST"]
    httpx.delete(f"http://{fs}/emulator/v1/projects/demo-cloud/databases/(default)/documents")
    httpx.delete(f"http://{au}/emulator/v1/projects/demo-cloud/accounts")


@pytest.fixture(scope="module", autouse=True)
def setup_module():
    _clear_emulator()
    db.init_firebase()
    yield


@pytest.fixture(autouse=True)
def _fresh_cache():
    db.clear_caches()


def admin_member(can_delete=True):
    return ChatMemberAdministrator(
        user=User(999, "Cloud", True), can_be_edited=False, is_anonymous=False, can_manage_chat=True,
        can_delete_messages=can_delete, can_manage_video_chats=False, can_restrict_members=True,
        can_promote_members=False, can_change_info=False, can_invite_users=True,
        can_post_stories=False, can_edit_stories=False, can_delete_stories=False,
    )


def make_ctx(args=None, members=None):
    members = members or {}
    bot = MagicMock()
    bot.id = 999
    bot.username = "CloudTestBot"

    async def get_chat_member(chat_id, user_id):
        return members.get(user_id) or ChatMemberMember(user=User(user_id, "x", False))

    bot.get_chat_member = AsyncMock(side_effect=get_chat_member)
    bot.send_message = AsyncMock(return_value=SimpleNamespace(chat_id=GROUP_ID, message_id=5))
    bot.delete_message = AsyncMock()
    bot.pin_chat_message = AsyncMock()
    bot.unpin_chat_message = AsyncMock()
    bot.get_chat = AsyncMock(return_value=SimpleNamespace(title="قروب عقارات"))
    bot.get_chat_member_count = AsyncMock(return_value=350)
    return SimpleNamespace(bot=bot, args=args or [], job_queue=None)


def make_update(user_id, chat_type=ChatType.SUPERGROUP, chat_id=GROUP_ID):
    message = MagicMock()
    message.reply_text = AsyncMock()
    message.delete = AsyncMock()
    message.sender_chat = None
    message.is_automatic_forward = False
    message.text = None
    user = MagicMock(id=user_id, is_bot=False, full_name="عضو تجريبي", username="member1")
    user.mention_html.return_value = "<a>عضو</a>"
    chat = SimpleNamespace(id=chat_id, type=chat_type, title="قروب عقارات")
    return SimpleNamespace(effective_message=message, effective_user=user, effective_chat=chat, callback_query=None)


def create_owner(email="owner@example.com", name="صاحب القروب", verified=False):
    from firebase_admin import auth

    user = auth.create_user(email=email, password="secret123", email_verified=verified)
    db.db().collection("owners").document(user.uid).set(
        {"name": name, "email": email, "role": "owner", "createdAt": db.utcnow()}
    )
    return user.uid


def create_code(code, owner_uid, age_minutes=0):
    db.db().collection("linkCodes").document(code).set(
        {"ownerUid": owner_uid, "createdAt": db.utcnow() - dt.timedelta(minutes=age_minutes)}
    )


# ---------------------------------------------------------------------------

async def test_full_flow(monkeypatch):
    owner_uid = create_owner()
    other_uid = create_owner("other@example.com", "منافس")
    admins = {ADMIN_TG: admin_member(), 999: admin_member()}
    notify_ctx = make_ctx()
    monkeypatch.setattr(app_logic, "get_application", AsyncMock(return_value=SimpleNamespace(bot=notify_ctx.bot)))

    # --- عضو عادي لا يستطيع الربط ---
    create_code("AAAA2222", owner_uid)
    upd = make_update(MEMBER_TG)
    await bot_handlers.link_command(upd, make_ctx(["AAAA2222"], admins))
    upd.effective_message.reply_text.assert_not_awaited()  # قبل الربط: صمت تام
    # /link بدون كود: صمت أيضاً
    upd = make_update(ADMIN_TG)
    await bot_handlers.link_command(upd, make_ctx([], admins))
    upd.effective_message.reply_text.assert_not_awaited()

    # --- البوت بدون صلاحية حذف ---
    upd = make_update(ADMIN_TG)
    await bot_handlers.link_command(upd, make_ctx(["AAAA2222"], {ADMIN_TG: admin_member(), 999: admin_member(False)}))
    assert "حذف الرسائل" in upd.effective_message.reply_text.call_args.args[0]

    # --- كود منتهي ---
    create_code("OLDC0DE2", owner_uid, age_minutes=20)
    upd = make_update(ADMIN_TG)
    await bot_handlers.link_command(upd, make_ctx(["OLDC0DE2"], admins))
    assert "انتهت صلاحية" in upd.effective_message.reply_text.call_args.args[0]

    # --- الربط الناجح عبر /start CODE (زر أضف البوت) ---
    upd = make_update(ADMIN_TG)
    ctx = make_ctx(["aaaa2222"], admins)
    await bot_handlers.start_command(upd, ctx)
    group = db.db().collection("groups").document(str(GROUP_ID)).get().to_dict()
    assert group["ownerUid"] == owner_uid and group["active"] is True
    assert group["memberCount"] == 350 and group["canDelete"] is True
    assert not db.db().collection("linkCodes").document("AAAA2222").get().exists
    assert "تم ربط القروب بنجاح" in ctx.bot.send_message.call_args.args[1]

    # --- الكود لا يُستخدم مرتين / لا أحد يسرق القروب ---
    upd = make_update(ADMIN_TG)
    await bot_handlers.link_command(upd, make_ctx(["AAAA2222"], admins))
    assert "غير صحيح" in upd.effective_message.reply_text.call_args.args[0]
    create_code("BBBB3333", other_uid)
    upd = make_update(ADMIN_TG)
    await bot_handlers.link_command(upd, make_ctx(["BBBB3333"], admins))
    assert "مربوط مسبقاً" in upd.effective_message.reply_text.call_args.args[0]

    # --- غير المشترك تُحذف رسالته + يُجدول حذف التنبيه ---
    upd = make_update(MEMBER_TG)
    ctx = make_ctx(members=admins)
    await bot_handlers.guard_group_messages(upd, ctx)
    upd.effective_message.delete.assert_awaited_once()
    assert f"start=sub_{GROUP_ID}" in str(ctx.bot.send_message.call_args.kwargs["reply_markup"].to_dict())
    assert db.db().collection("groups").document(str(GROUP_ID)).get().to_dict()["blockedMessages"] == 1
    pending = db.db().collection("pendingDeletes").document(f"{GROUP_ID}_5").get().to_dict()
    assert pending and 0 < (pending["deleteAt"] - db.utcnow()).total_seconds() <= 5   # ينحذف بعد 5 ثواني
    # بعد مرور الوقت يُحذف التنبيه
    db.db().collection("pendingDeletes").document(f"{GROUP_ID}_5").update({"deleteAt": db.utcnow()})
    await bot_handlers.delete_due_warnings(ctx.bot)
    ctx.bot.delete_message.assert_awaited_once_with(chat_id=GROUP_ID, message_id=5)

    # --- مع المؤقّت: يُجدول الحذف بعد 5 ثواني + يبقى سجل احتياطي للتنظيف الدوري ---
    tasks = []
    monkeypatch.setattr(bot_handlers, "enqueue_delete_task", lambda c, m, d: tasks.append((c, m, d)))
    await bot_handlers.guard_group_messages(make_update(MEMBER_TG), make_ctx(members=admins))
    assert tasks == [(GROUP_ID, 5, 5)]
    assert db.db().collection("pendingDeletes").document(f"{GROUP_ID}_5").get().exists
    await db.remove_pending_delete(GROUP_ID, 5)
    assert not db.db().collection("pendingDeletes").document(f"{GROUP_ID}_5").get().exists
    monkeypatch.setattr(bot_handlers, "enqueue_delete_task", None)

    # --- المشرف لا تُحذف رسالته، والقروب غير المربوط لا يُلمس ---
    upd = make_update(ADMIN_TG)
    await bot_handlers.guard_group_messages(upd, make_ctx(members=admins))
    upd.effective_message.delete.assert_not_awaited()
    upd = make_update(MEMBER_TG, chat_id=-100555)
    await bot_handlers.guard_group_messages(upd, make_ctx(members=admins))
    upd.effective_message.delete.assert_not_awaited()

    # --- /start sub_<group> و /start بدون رابط ---
    upd = make_update(MEMBER_TG, chat_type=ChatType.PRIVATE, chat_id=MEMBER_TG)
    await bot_handlers.start_command(upd, make_ctx([f"sub_{GROUP_ID}"]))
    assert "قم باختيار إحدى باقات الاشتراك" in upd.effective_message.reply_text.call_args.kwargs["text"]
    kb = str(upd.effective_message.reply_text.call_args.kwargs["reply_markup"].to_dict())
    assert f"/pay?g={GROUP_ID}&p=plan_3m" in kb and "web_app" in kb and "50 ريال" in kb  # يفتح الدفع مباشرة
    assert "callback_data" not in kb
    # بدون زر القروب: لا اشتراك، يُطلب منه الدخول من القروب (حتى لو كان عضواً)
    upd = make_update(MEMBER_TG, chat_type=ChatType.PRIVATE, chat_id=MEMBER_TG)
    await bot_handlers.start_command(upd, make_ctx([], admins))
    args = upd.effective_message.reply_text.call_args
    assert "ارجع للمجموعة" in args.args[0] and "reply_markup" not in args.kwargs

    # --- اختيار الباقة -> فاتورة ---
    invoices = {}

    async def fake_create_invoice(amount_sar, description, telegram_user_id, group_id, plan_key):
        inv_id = f"inv_{len(invoices) + 1}"
        invoices[inv_id] = {"id": inv_id, "status": "initiated", "amount": int(amount_sar * 100), "currency": "SAR",
                            "url": f"https://checkout.moyasar.com/invoices/{inv_id}", "payments": []}
        return invoices[inv_id]

    async def fake_fetch_invoice(inv_id):
        return invoices[inv_id]

    monkeypatch.setattr(moyasar_client, "create_invoice", fake_create_invoice)
    monkeypatch.setattr(moyasar_client, "fetch_invoice", fake_fetch_invoice)

    async def choose(plan_key):
        query = MagicMock()
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        query.data = f"plan|{GROUP_ID}|{plan_key}"
        query.from_user = MagicMock(id=MEMBER_TG, full_name="عضو تجريبي", username="member1")
        await bot_handlers.choose_plan_callback(SimpleNamespace(callback_query=query), make_ctx())
        return query

    q = await choose("plan_3m")
    assert "checkout.moyasar.com" in str(q.edit_message_text.call_args.kwargs["reply_markup"].to_dict())
    sub = db.db().collection("subscriptions").document("inv_1").get().to_dict()
    assert sub["status"] == "pending" and sub["ownerUid"] == owner_uid
    assert sub["amount"] == 50.0 and sub["ownerShare"] == 45.0 and sub["commission"] == 5.0

    # --- Webhook ميسر ---
    hook = app_logic.handle_moyasar_webhook
    assert (await hook({"type": "invoice_paid", "data": {"id": "inv_1"}, "secret_token": "wrong"}, None))[0] == 401
    assert (await hook({"type": "invoice_paid", "data": {"id": "inv_1"}, "secret_token": "test-secret"}, None))[1]["status"] == "not_paid"
    invoices["inv_1"].update(status="paid", payments=[{"id": "pay_1", "status": "paid", "source": {}}])
    assert (await hook({"type": "payment_paid", "data": {"invoice_id": "inv_1"}, "secret_token": "test-secret"}, None))[1]["status"] == "ok"
    assert (await hook({"type": "invoice_paid", "data": {"id": "inv_1"}}, "test-secret"))[1]["status"] == "already"
    assert "تم تفعيل اشتراكك" in notify_ctx.bot.send_message.call_args.kwargs["text"]

    sub = db.db().collection("subscriptions").document("inv_1").get().to_dict()
    assert sub["status"] == "active" and sub["paymentId"] == "pay_1"
    first_end = sub["endDate"]
    assert 89 <= (first_end - db.utcnow()).days <= 90

    db.clear_caches()
    upd = make_update(MEMBER_TG)
    await bot_handlers.guard_group_messages(upd, make_ctx(members=admins))
    upd.effective_message.delete.assert_not_awaited()

    # --- التجديد يُضاف على نهاية الاشتراك الحالي (عبر صفحة الرجوع) ---
    await choose("plan_6m")
    invoices["inv_2"].update(status="paid", payments=[{"id": "pay_2", "status": "paid"}])
    assert "تم الدفع بنجاح" in await app_logic.payment_callback_html("pay_2", "inv_2")
    sub2 = db.db().collection("subscriptions").document("inv_2").get().to_dict()
    assert abs((sub2["startDate"] - first_end).total_seconds()) < 2
    assert (sub2["endDate"] - first_end).days == 180

    # --- مبلغ لا يطابق ---
    await choose("plan_6m")
    invoices["inv_3"].update(status="paid", amount=100)
    assert (await hook({"type": "invoice_paid", "data": {"id": "inv_3"}, "secret_token": "test-secret"}, None))[1]["status"] == "amount_mismatch"

    # --- الفاتورة غير المدفوعة تُلغى بعد انتهاء مهلة الـ 30 دقيقة ---
    assert await db.cancel_unpaid() == 0  # لسا داخل المهلة
    assert db.db().collection("subscriptions").document("inv_3").get().to_dict()["status"] == "pending"
    db.db().collection("subscriptions").document("inv_3").update({"createdAt": db.utcnow() - dt.timedelta(minutes=31)})
    assert await db.cancel_unpaid() == 1
    assert db.db().collection("subscriptions").document("inv_3").get().to_dict()["status"] == "canceled"
    assert db.db().collection("subscriptions").document("inv_1").get().to_dict()["status"] == "active"  # المدفوع لا يتأثر

    # --- الدخول للبوت مباشرة (ليس من زر القروب): لا اشتراك، يُطلب منه الدخول من القروب ---
    from telegram import ChatMemberLeft

    buyer = 444
    outsider = {buyer: ChatMemberLeft(user=User(buyer, "x", False))}
    upd = make_update(buyer, chat_type=ChatType.PRIVATE, chat_id=buyer)
    await bot_handlers.start_command(upd, make_ctx([], outsider))
    args = upd.effective_message.reply_text.call_args
    assert "ارجع للمجموعة" in args.args[0] and "reply_markup" not in args.kwargs
    # أزرار قديمة للشراء بدون قروب (plan|0|...) لا تنشئ فاتورة
    before = len(invoices)
    query = MagicMock()
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    query.data = "plan|0|plan_3m"
    query.from_user = MagicMock(id=buyer, full_name="مشتري", username="buyer1")
    await bot_handlers.choose_plan_callback(SimpleNamespace(callback_query=query), make_ctx())
    assert "ارجع للمجموعة" in query.edit_message_text.call_args.args[0] and len(invoices) == before

    # --- أكواد قديمة (اشتُريت قبل التعديل) ما زالت تُفعَّل في القروب ---
    async def legacy_code_order(inv, plan_key):
        await db.create_code_order(inv, {"id": buyer, "name": "مشتري", "username": "buyer1"}, plan_key)
        invoices[inv] = {"id": inv, "status": "paid", "amount": int(db.PLANS[plan_key]["price"] * 100), "currency": "SAR",
                         "payments": [{"id": "pay_" + inv, "status": "paid", "source": {}}]}
        notify_ctx.bot.send_message.reset_mock()
        assert (await hook({"type": "invoice_paid", "data": {"id": inv}, "secret_token": "test-secret"}, None))[1]["status"] == "ok"
        return db.db().collection("codeOrders").document(inv).get().to_dict()["code"]

    inv_code = "inv_code1"
    code1 = await legacy_code_order(inv_code, "plan_3m")
    sent = notify_ctx.bot.send_message.call_args.kwargs
    assert sent["chat_id"] == buyer and db.format_redeem_code(code1) in sent["text"] and "مرة واحدة" in sent["text"]
    notify_ctx.bot.send_message.reset_mock()
    assert (await hook({"type": "invoice_paid", "data": {"id": inv_code}, "secret_token": "test-secret"}, None))[1]["status"] == "already"
    notify_ctx.bot.send_message.assert_not_awaited()
    assert db.format_redeem_code(code1) in await app_logic.payment_callback_html(None, inv_code)
    code2 = await legacy_code_order("inv_code2", "plan_6m")
    assert code2 != code1

    # الكود الصحيح داخل القروب: لا تُحذف رسالته ويتفعّل اشتراكه بمدة الباقة
    upd = make_update(buyer)
    upd.effective_message.text = db.format_redeem_code(code1).lower()
    ctx = make_ctx(members=admins)
    await bot_handlers.guard_group_messages(upd, ctx)
    upd.effective_message.delete.assert_awaited_once()
    assert "تم تفعيل اشتراكك" in ctx.bot.send_message.call_args.kwargs["text"]
    sub = db.db().collection("subscriptions").document(inv_code).get().to_dict()
    assert sub["status"] == "active" and sub["groupId"] == GROUP_ID and sub["ownerUid"] == owner_uid
    assert sub["telegramUserId"] == buyer and sub["source"] == "code" and sub["amount"] == 50.0
    assert 89 <= (sub["endDate"] - db.utcnow()).days <= 90

    # بعدها يكتب عادي بدون حذف
    db.clear_caches()
    upd = make_update(buyer)
    upd.effective_message.text = "السلام عليكم"
    await bot_handlers.guard_group_messages(upd, make_ctx(members=admins))
    upd.effective_message.delete.assert_not_awaited()

    # نفس الكود مرة ثانية (من شخص آخر): يُحذف ويُرفض
    upd = make_update(555)
    upd.effective_message.text = db.format_redeem_code(code1)
    ctx = make_ctx(members=admins)
    await bot_handlers.guard_group_messages(upd, ctx)
    upd.effective_message.delete.assert_awaited_once()
    assert "مستخدم مسبقاً" in ctx.bot.send_message.call_args.kwargs["text"]
    # كود غير صحيح: يُحذف ويُرفض
    upd = make_update(555)
    upd.effective_message.text = "ABCD-EFGH"
    ctx = make_ctx(members=admins)
    await bot_handlers.guard_group_messages(upd, ctx)
    upd.effective_message.delete.assert_awaited_once()
    assert "غير صحيح" in ctx.bot.send_message.call_args.kwargs["text"]

    # --- أسعار مخصصة لكل قروب (يحددها الأدمن) ---
    db.db().collection("groups").document(str(GROUP_ID)).update({"prices": {"plan_3m": 90}})
    db.clear_caches()
    upd = make_update(MEMBER_TG, chat_type=ChatType.PRIVATE, chat_id=MEMBER_TG)
    await bot_handlers.start_command(upd, make_ctx([f"sub_{GROUP_ID}"]))
    kb = str(upd.effective_message.reply_text.call_args.kwargs["reply_markup"].to_dict())
    assert "90 ريال -> 90 يوم" in kb and "80 ريال -> 180 يوم" in kb  # المخصص + الافتراضي
    known = set(invoices)
    await choose("plan_3m")
    last = (set(invoices) - known).pop()
    assert invoices[last]["amount"] == 9000
    sub_p = db.db().collection("subscriptions").document(last).get().to_dict()
    assert sub_p["amount"] == 90.0 and sub_p["ownerShare"] == 81.0 and sub_p["commission"] == 9.0
    # كود الربط يحمل الأسعار فينسخها للقروب عند الربط
    create_code("PRIC2345", owner_uid)
    db.db().collection("linkCodes").document("PRIC2345").update({"prices": {"plan_6m": 150, "bad": 5}})
    status, linked = await db.consume_link_code("PRIC2345", -100888, "قروب الأسعار", ADMIN_TG)
    assert status == db.LINK_OK and linked["prices"] == {"plan_6m": 150.0}
    plans = db.group_plans(db.db().collection("groups").document("-100888").get().to_dict())
    assert plans["plan_6m"]["price"] == 150.0 and plans["plan_3m"]["price"] == 50.0
    db.db().collection("groups").document("-100888").update({"active": False})
    db.clear_caches()

    # --- مدة الربط: تنبيه يومي قبل الانتهاء ثم فك الربط تلقائياً ---
    create_code("TIME2345", owner_uid)
    db.db().collection("linkCodes").document("TIME2345").update({"durationMinutes": 4 * 24 * 60, "warnDays": 3})
    status, timed = await db.consume_link_code("TIME2345", -100444, "قروب بمدة", ADMIN_TG)
    assert status == db.LINK_OK and timed["linkWarnDays"] == 3
    assert 3.9 < (timed["linkExpiresAt"] - db.utcnow()).total_seconds() / 86400 <= 4
    ctx = make_ctx()
    now = db.utcnow()
    assert await bot_handlers.run_link_warnings(ctx.bot, now) == 0            # باقي 4 أيام > 3
    soon = now + dt.timedelta(days=1, hours=1)
    assert await bot_handlers.run_link_warnings(ctx.bot, soon) == 1           # دخلنا فترة التنبيه
    assert "ينتهي تفعيل بوت" in ctx.bot.send_message.call_args.kwargs["text"]
    db.clear_caches()
    assert await bot_handlers.run_link_warnings(ctx.bot, soon + dt.timedelta(hours=2)) == 0   # مرة في اليوم
    assert await bot_handlers.run_link_warnings(ctx.bot, soon + dt.timedelta(days=1)) == 1    # اليوم التالي
    # قروب بدون مدة لا يتأثر
    assert db.db().collection("groups").document(str(GROUP_ID)).get().to_dict().get("linkExpiresAt") is None
    assert await bot_handlers.run_link_expiry(ctx.bot, now) == 0
    after = timed["linkExpiresAt"] + dt.timedelta(minutes=1)
    assert await bot_handlers.run_link_expiry(ctx.bot, after) == 1
    assert "انتهت مدة تفعيل بوت" in ctx.bot.send_message.call_args.kwargs["text"]
    db.clear_caches()
    assert await db.get_linked_group(-100444) is None
    g444 = db.db().collection("groups").document("-100444").get().to_dict()
    assert g444["active"] is False and g444["unlinkReason"] == "expired"
    # إعادة إضافة البوت لا تعيد التفعيل؛ يلزم كود ربط جديد (حتى لو لحساب آخر)
    change = SimpleNamespace(chat=SimpleNamespace(id=-100444, type=ChatType.SUPERGROUP, title="قروب بمدة"),
                             new_chat_member=admin_member())
    await bot_handlers.my_chat_member_update(SimpleNamespace(my_chat_member=change), make_ctx())
    db.clear_caches()
    assert await db.get_linked_group(-100444) is None
    create_code("RELK2345", other_uid)
    assert (await db.consume_link_code("RELK2345", -100444, "قروب بمدة", ADMIN_TG))[0] == db.LINK_OK
    relinked = db.db().collection("groups").document("-100444").get().to_dict()
    assert relinked["ownerUid"] == other_uid and relinked["active"] is True and relinked["linkExpiresAt"] is None
    db.db().collection("groups").document("-100444").update({"active": False})
    db.clear_caches()

    # --- تثبيت رسائل التذكير: يبقى آخر 7 فقط مثبتة ---
    pin_ctx = make_ctx()
    pin_ctx.bot.pin_chat_message = AsyncMock()
    pin_ctx.bot.unpin_chat_message = AsyncMock()
    for mid in range(1, 10):
        await bot_handlers.pin_reminder(pin_ctx.bot, GROUP_ID, mid, db.db().collection("groups").document(str(GROUP_ID)).get().to_dict().get("pinnedReminders") or [])
    assert db.db().collection("groups").document(str(GROUP_ID)).get().to_dict()["pinnedReminders"] == [3, 4, 5, 6, 7, 8, 9]
    assert [c.kwargs["message_id"] for c in pin_ctx.bot.unpin_chat_message.call_args_list] == [1, 2]

    # --- باقات مخصصة لكل قروب: حذف/إضافة/تعديل ---
    custom = [{"key": "p1", "name": "باقة شهر", "days": 30, "price": 25},
              {"key": "p2", "name": "باقة سنة", "days": 365, "price": 200},
              {"key": "p3", "name": "VIP", "days": 90, "price": 99.5},
              {"key": "", "name": "ناقصة", "days": 5, "price": 5}]          # بدون مفتاح -> تُتجاهل
    assert [p["key"] for p in db.clean_plans(custom)] == ["p1", "p2", "p3"]
    db.db().collection("groups").document(str(GROUP_ID)).update({"plans": custom[:3]})
    db.clear_caches()
    upd = make_update(MEMBER_TG, chat_type=ChatType.PRIVATE, chat_id=MEMBER_TG)
    await bot_handlers.start_command(upd, make_ctx([f"sub_{GROUP_ID}"]))
    kb = str(upd.effective_message.reply_text.call_args.kwargs["reply_markup"].to_dict())
    assert "باقة شهر -> 25 ريال -> 30 يوم" in kb and "VIP -> 99.5 ريال -> 90 يوم" in kb and "plan_6m" not in kb
    known = set(invoices)
    await choose("p3")
    last = (set(invoices) - known).pop()
    assert invoices[last]["amount"] == 9950
    sub_c = db.db().collection("subscriptions").document(last).get().to_dict()
    assert sub_c["planName"] == "VIP" and sub_c["planDays"] == 90 and sub_c["amount"] == 99.5
    # باقة وحدة بس
    db.db().collection("groups").document(str(GROUP_ID)).update({"plans": [custom[0]]})
    db.clear_caches()
    upd = make_update(MEMBER_TG, chat_type=ChatType.PRIVATE, chat_id=MEMBER_TG)
    await bot_handlers.start_command(upd, make_ctx([f"sub_{GROUP_ID}"]))
    rows = upd.effective_message.reply_text.call_args.kwargs["reply_markup"].to_dict()["inline_keyboard"]
    assert len(rows) == 1
    # الباقات تنتقل مع كود الربط
    create_code("PLAN2345", owner_uid)
    db.db().collection("linkCodes").document("PLAN2345").update({"plans": custom[1:3]})
    status, g_pl = await db.consume_link_code("PLAN2345", -100333, "قروب باقات", ADMIN_TG)
    assert status == db.LINK_OK and [p["key"] for p in g_pl["plans"]] == ["p2", "p3"]
    db.db().collection("groups").document("-100333").update({"active": False})

    # --- إيقاف الاشتراكات في القروب ---
    db.db().collection("groups").document(str(GROUP_ID)).update({"subscriptionsPaused": True})
    db.clear_caches()
    upd = make_update(MEMBER_TG, chat_type=ChatType.PRIVATE, chat_id=MEMBER_TG)
    await bot_handlers.start_command(upd, make_ctx([f"sub_{GROUP_ID}"]))
    assert upd.effective_message.reply_text.call_args.args[0] == bot_handlers.SUBSCRIPTIONS_PAUSED_TEXT
    q = await choose("p1")
    assert q.edit_message_text.call_args.args[0] == bot_handlers.SUBSCRIPTIONS_PAUSED_TEXT
    db.clear_caches()
    # البوت موقوف كاملاً: غير المشترك يكتب بدون حذف
    db.clear_caches()
    upd = make_update(999001)
    upd.effective_message.text = "مرحبا"
    pctx = make_ctx(members=admins)
    await bot_handlers.guard_group_messages(upd, pctx)
    upd.effective_message.delete.assert_not_awaited()
    pctx.bot.send_message.assert_not_awaited()
    db.db().collection("groups").document(str(GROUP_ID)).update({"subscriptionsPaused": False})
    db.clear_caches()

    # --- كود اشتراك مؤقت مجاني من الأدمن: مرة واحدة، يمنع الحذف حتى ينتهي ---
    gift = "GFTA2345"
    db.db().collection("redeemCodes").document(gift).set({"kind": "gift", "days": 14, "used": False, "createdAt": db.utcnow(), "createdBy": "x"})
    upd = make_update(777)
    upd.effective_message.text = "gfta-2345"
    ctx = make_ctx(members=admins)
    await bot_handlers.guard_group_messages(upd, ctx)
    upd.effective_message.delete.assert_awaited_once()
    assert "تم تفعيل اشتراكك" in ctx.bot.send_message.call_args.kwargs["text"]
    gs = db.db().collection("subscriptions").document(f"gift_{gift}").get().to_dict()
    assert gs["amount"] == 0 and gs["planDays"] == 14 and gs["telegramUserId"] == 777 and 13 <= (gs["endDate"] - db.utcnow()).days <= 14
    db.clear_caches()
    upd = make_update(777)
    upd.effective_message.text = "مرحبا"
    await bot_handlers.guard_group_messages(upd, make_ctx(members=admins))
    upd.effective_message.delete.assert_not_awaited()
    upd = make_update(778)
    upd.effective_message.text = gift
    ctx = make_ctx(members=admins)
    await bot_handlers.guard_group_messages(upd, ctx)
    assert "مستخدم مسبقاً" in ctx.bot.send_message.call_args.kwargs["text"]

    # --- زر الباقة يفتح صفحة الدفع مباشرة (WebApp) مع توقيع تليجرام ---
    import hashlib, hmac as _hmac, json as _json, time as _time
    from urllib.parse import urlencode as _ue
    monkeypatch.setenv("BOT_TOKEN", "123456:TESTTOKEN")

    def signed(user, auth_date=None, token="123456:TESTTOKEN"):
        fields = {"auth_date": str(int(auth_date or _time.time())), "query_id": "AAE",
                  "user": _json.dumps(user, separators=(",", ":"), ensure_ascii=False)}
        check = "\n".join(f"{k}={fields[k]}" for k in sorted(fields))
        secret = _hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        fields["hash"] = _hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        return _ue(fields)

    buyer_u = {"id": 424242, "first_name": "مشتري", "username": "buyer42"}
    known = set(invoices)
    status, body = await app_logic.webapp_pay(signed(buyer_u), str(GROUP_ID), "p1")
    assert status == 200 and body["url"].startswith("https://checkout.moyasar.com/")
    new_inv = (set(invoices) - known).pop()
    ws = db.db().collection("subscriptions").document(new_inv).get().to_dict()
    assert ws["status"] == "pending" and ws["telegramUserId"] == 424242 and ws["planName"] == "باقة شهر" and ws["amount"] == 25
    # توقيع مزوّر / مستخدم آخر / بيانات قديمة / توكن مختلف -> مرفوض بدون فاتورة
    forged = signed(buyer_u).replace("424242", "999999")
    n = len(invoices)
    assert (await app_logic.webapp_pay(forged, str(GROUP_ID), "p1"))[0] == 403
    assert (await app_logic.webapp_pay(signed(buyer_u, auth_date=_time.time() - 3 * 86400), str(GROUP_ID), "p1"))[0] == 403
    assert (await app_logic.webapp_pay(signed(buyer_u, token="999:OTHER"), str(GROUP_ID), "p1"))[0] == 403
    assert (await app_logic.webapp_pay("", str(GROUP_ID), "p1"))[0] == 403
    # باقة غير موجودة / قروب غير مربوط / شراء بدون قروب
    assert (await app_logic.webapp_pay(signed(buyer_u), str(GROUP_ID), "plan_6m"))[0] == 400
    assert (await app_logic.webapp_pay(signed(buyer_u), "-100999999", "p1"))[0] == 400
    assert (await app_logic.webapp_pay(signed(buyer_u), "0", "p1"))[0] == 400
    # القروب موقوف -> رسالة الإيقاف
    db.db().collection("groups").document(str(GROUP_ID)).update({"subscriptionsPaused": True})
    db.clear_caches()
    st, b = await app_logic.webapp_pay(signed(buyer_u), str(GROUP_ID), "p1")
    assert st == 400 and b["error"] == bot_handlers.SUBSCRIPTIONS_PAUSED_TEXT
    db.db().collection("groups").document(str(GROUP_ID)).update({"subscriptionsPaused": False})
    db.clear_caches()
    assert len(invoices) == n
    assert "/api/pay" in app_logic.PAY_PAGE_HTML and "initData" in app_logic.PAY_PAGE_HTML

    # --- ملفات تواريخ الاشتراكات العامة ---
    ends = await app_logic.subscription_dates_file("end", None)
    starts = await app_logic.subscription_dates_file("start", str(GROUP_ID))
    assert ends and all(list(r) == ["Subscription End: Day"] for r in ends)
    assert starts and all(list(r) == ["Subscription Start: Day"] for r in starts)
    assert ", 20" in ends[0]["Subscription End: Day"]

    # --- config.js ---
    js = await app_logic.config_js({"firestore": "", "auth": ""})
    assert "window.CLOUD_CONFIG" in js and "CloudTestBot" in js and "plan_3m" in js

    # --- نص تذكير الاشتراك: فيه باقات القروب ---
    t_default = bot_handlers.build_reminder_text({})
    assert t_default.startswith("⚠️ الاشتراك إلزامي للجميع")
    assert "- الباقة الذهبية: 50 ريال لمدة 90 يوم" in t_default and "- باقة 6 أشهر: 80 ريال لمدة 180 يوم" in t_default
    t_custom = bot_handlers.build_reminder_text({"plans": [
        {"key": "p1", "name": "باقة شهر", "days": 30, "price": 25},
        {"key": "p2", "name": "VIP", "days": 90, "price": 99.5}]}, header="نص معدّل")
    assert t_custom.startswith("نص معدّل\n\nباقات الاشتراك:")
    assert t_custom.endswith("- باقة شهر: 25 ريال لمدة 30 يوم\n- VIP: 99.5 ريال لمدة 90 يوم")
    assert "- الباقة الذهبية: 10 ريال لمدة 90 يوم" in bot_handlers.build_reminder_text({"prices": {"plan_3m": 10}})
    ctx = make_ctx()
    assert await bot_handlers.run_reminders(ctx.bot) == 0  # التذكير صار من صفحة التنبيهات
    ctx.bot.send_message.assert_not_awaited()

    # --- صفحة التنبيهات: نقل القديم، التكرار، التعديل الفوري، الإضافة، الإيقاف، الحذف ---
    gid, sg = GROUP_ID, str(GROUP_ID)
    g_ref = db.db().collection("groups").document(sg)
    n_col = db.db().collection("notices")
    for d in n_col.stream():
        d.reference.delete()
    db.db().collection("meta").document("notices").delete()
    T = bot_handlers.TEMP_NOTICE_UNTIL - dt.timedelta(hours=2)
    g_ref.update({"pinnedReminders": [40, 41], "rulesNoticeId": 50, "rulesNoticeAt": T - dt.timedelta(hours=1), "tempNoticeId": 60})

    async def tick(now):
        bot_handlers._notice_groups_cache["at"] = 0
        db.clear_caches()
        c = make_ctx()
        count = await bot_handlers.run_notices(c.bot, now=now)
        return c, count

    assert await bot_handlers.seed_notices(now=T) is True
    assert await bot_handlers.seed_notices(now=T) is False  # مرة وحدة بس
    notices = {n["id"]: n for n in await db.list_notices()}
    assert set(notices) == {"subscribe", "rules", "temp"}
    assert notices["rules"]["everyHours"] == 8 and notices["rules"]["sent"][sg]["msg"] == 50
    assert notices["rules"]["text"] == bot_handlers.RULES_NOTICE_TEXT
    assert notices["subscribe"]["pin"] is True and notices["subscribe"]["sent"][sg]["msg"] == 41
    assert notices["temp"]["sent"][sg]["msg"] == 60

    c, count = await tick(T + dt.timedelta(minutes=10))  # بعد النقل ما يتكرر شيء قبل وقته
    assert count == 0
    c.bot.send_message.assert_not_awaited()

    c, count = await tick(T + dt.timedelta(minutes=59))  # الاشتراك والمؤقت كل ساعة، التعليمات لا
    texts = [x.kwargs["text"] for x in c.bot.send_message.call_args_list]
    assert count == 2 and len(texts) == 2
    assert texts[0].startswith(bot_handlers.SUBSCRIBE_NOTICE_TEXT) and "باقات الاشتراك:" in texts[0]
    assert "reply_markup" in c.bot.send_message.call_args_list[0].kwargs
    assert texts[1] == bot_handlers.TEMP_NOTICE_TEXT
    c.bot.pin_chat_message.assert_awaited_once()  # تنبيه الاشتراك يتثبّت
    c.bot.delete_message.assert_awaited_once_with(chat_id=gid, message_id=60)  # نسخة المؤقت السابقة
    assert g_ref.get().to_dict()["pinnedReminders"] == [40, 41, 5]  # الاشتراك يبقي آخر 7 مثبتة

    c, count = await tick(bot_handlers.TEMP_NOTICE_UNTIL + dt.timedelta(minutes=1))  # انتهى المؤقت
    assert {x.kwargs["message_id"] for x in c.bot.delete_message.call_args_list} == {5}
    assert sg not in (n_col.document("temp").get().to_dict().get("sent") or {})

    # تعديل نص التعليمات من الصفحة: ينرسل فوراً ويحذف السابق
    later = bot_handlers.TEMP_NOTICE_UNTIL + dt.timedelta(minutes=5)
    n_col.document("rules").update({"text": "تعليمات جديدة", "updatedAt": later})
    c, count = await tick(later + dt.timedelta(minutes=1))
    assert [x.kwargs["text"] for x in c.bot.send_message.call_args_list] == ["تعليمات جديدة"]
    c.bot.delete_message.assert_awaited_once_with(chat_id=gid, message_id=50)

    # تنبيه جديد لقروب محدد كل ساعتين ومثبّت: ينرسل على طول
    n_col.document("n1").set({"kind": "custom", "text": "تنبيه جديد", "everyHours": 2, "groups": [sg], "pin": True,
                              "enabled": True, "order": 10, "createdAt": later, "updatedAt": later})
    c, count = await tick(later + dt.timedelta(minutes=2))
    assert [x.kwargs["text"] for x in c.bot.send_message.call_args_list] == ["تنبيه جديد"]
    c.bot.pin_chat_message.assert_awaited_once_with(chat_id=gid, message_id=5, disable_notification=True)
    c, count = await tick(later + dt.timedelta(hours=1, minutes=2))   # قبل الساعتين ما يتكرر
    assert "تنبيه جديد" not in [x.kwargs["text"] for x in c.bot.send_message.call_args_list]
    c, count = await tick(later + dt.timedelta(hours=2, minutes=2))
    assert "تنبيه جديد" in [x.kwargs["text"] for x in c.bot.send_message.call_args_list]

    # إيقاف التنبيه: تنحذف نسخته من القروب وما يتكرر
    n_col.document("n1").update({"enabled": False, "updatedAt": later})
    c, _ = await tick(later + dt.timedelta(hours=2, minutes=3))
    c.bot.delete_message.assert_awaited_once_with(chat_id=gid, message_id=5)
    c.bot.send_message.assert_not_awaited()
    # الحذف: البوت يحذف المستند بعد ما ينظف
    n_col.document("n1").update({"deleted": True})
    await tick(later + dt.timedelta(hours=2, minutes=4))
    assert not n_col.document("n1").get().exists

    # القروب الموقوف: تنحذف التنبيهات منه ويلغى تثبيت تذكيرات الاشتراك
    g_ref.update({"subscriptionsPaused": True})
    c, count = await tick(later + dt.timedelta(hours=3))
    assert count == 0
    c.bot.send_message.assert_not_awaited()
    assert g_ref.get().to_dict()["pinnedReminders"] == []
    assert {n["id"]: n.get("sent") or {} for n in await db.list_notices()} == {"subscribe": {}, "rules": {}, "temp": {}}
    g_ref.update({"subscriptionsPaused": False})
    db.clear_caches()

    # --- الانتهاء ---
    for doc in db.db().collection("subscriptions").where("status", "==", "active").stream():
        doc.reference.update({"endDate": db.utcnow() - dt.timedelta(minutes=1)})
    ctx = make_ctx()
    assert await bot_handlers.run_expiry(ctx.bot) == 4  # 3 مدفوعة + كود مجاني
    statuses = {d.id: d.to_dict()["status"] for d in db.db().collection("subscriptions").stream()}
    assert statuses["inv_1"] == "expired" and statuses["inv_2"] == "expired"
    upd = make_update(MEMBER_TG)
    await bot_handlers.guard_group_messages(upd, make_ctx(members=admins))
    upd.effective_message.delete.assert_awaited_once()

    # --- إزالة البوت من القروب تعطّل الحماية ---
    change = SimpleNamespace(
        chat=SimpleNamespace(id=GROUP_ID, type=ChatType.SUPERGROUP, title="قروب عقارات"),
        new_chat_member=SimpleNamespace(status="left"),
    )
    await bot_handlers.my_chat_member_update(SimpleNamespace(my_chat_member=change), make_ctx())
    assert await db.get_linked_group(GROUP_ID) is None

    # --- تحويل القروب لـ supergroup ينقل البيانات ---
    await db.migrate_group(GROUP_ID, -100999)
    assert db.db().collection("groups").document("-100999").get().exists
    assert all(d.to_dict()["groupId"] == -100999 for d in db.db().collection("subscriptions").stream())


async def test_admin_requires_verified_email():
    from firebase_admin import auth

    uid = create_owner("boss@example.com", "Boss", verified=False)
    await db.sync_admin_roles()
    assert db.db().collection("owners").document(uid).get().to_dict()["role"] == "owner"
    auth.update_user(uid, email_verified=True)
    await db.sync_admin_roles()
    assert db.db().collection("owners").document(uid).get().to_dict()["role"] == "admin"


def _emulator_sign_in(email, password):
    au = os.environ["FIREBASE_AUTH_EMULATOR_HOST"]
    r = httpx.post(f"http://{au}/identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key=fake",
                   json={"email": email, "password": password, "returnSecureToken": True})
    return r.json().get("idToken")


async def test_admin_creates_accounts():
    from config import LOGIN_EMAIL_DOMAIN

    admin_uid = create_owner("chief@example.com", "Chief", verified=True)
    db.db().collection("owners").document(admin_uid).update({"role": "admin"})
    admin_token = _emulator_sign_in("chief@example.com", "secret123")
    normal_uid = create_owner("normal@example.com", "Normal")
    normal_token = _emulator_sign_in("normal@example.com", "secret123")
    assert admin_token and normal_token

    new = {"action": "create", "name": "أحمد", "username": "Ahmed_1", "password": "pass123", "phone": "0500000000"}
    # غير الأدمن ممنوع
    assert app_logic.admin_users_sync(normal_token, new)[0] == 403
    assert app_logic.admin_users_sync("bad-token", new)[0] == 401
    # تحقق من المدخلات
    assert app_logic.admin_users_sync(admin_token, {**new, "username": "a!"})[1]["error"] == "bad_username"
    assert app_logic.admin_users_sync(admin_token, {**new, "password": "123"})[1]["error"] == "weak_password"
    # إنشاء الحساب
    status, body = app_logic.admin_users_sync(admin_token, new)
    assert status == 200 and body["username"] == "ahmed_1"
    owner = db.db().collection("owners").document(body["uid"]).get().to_dict()
    assert owner["role"] == "owner" and owner["username"] == "ahmed_1" and owner["email"] == f"ahmed_1@{LOGIN_EMAIL_DOMAIN}"
    assert _emulator_sign_in(f"ahmed_1@{LOGIN_EMAIL_DOMAIN}", "pass123")
    # اسم مستخدم مكرر
    assert app_logic.admin_users_sync(admin_token, new)[0] == 409
    # تغيير كلمة المرور
    assert app_logic.admin_users_sync(admin_token, {"action": "password", "uid": body["uid"], "password": "newpass9"})[0] == 200
    assert _emulator_sign_in(f"ahmed_1@{LOGIN_EMAIL_DOMAIN}", "newpass9")
    assert not _emulator_sign_in(f"ahmed_1@{LOGIN_EMAIL_DOMAIN}", "pass123")
    assert app_logic.admin_users_sync(admin_token, {"action": "password", "uid": "nope", "password": "newpass9"})[0] == 404
    # تغيير الإيميل/اسم المستخدم
    assert app_logic.admin_users_sync(admin_token, {"action": "email", "uid": body["uid"], "login": "bad!name"})[1]["error"] == "bad_username"
    status, r = app_logic.admin_users_sync(admin_token, {"action": "email", "uid": body["uid"], "login": "New.Mail@Example.com"})
    assert status == 200 and r["email"] == "new.mail@example.com"
    assert _emulator_sign_in("new.mail@example.com", "newpass9")
    owner = db.db().collection("owners").document(body["uid"]).get().to_dict()
    assert owner["email"] == "new.mail@example.com" and "username" not in owner
    assert app_logic.admin_users_sync(admin_token, {"action": "email", "uid": body["uid"], "login": "normal@example.com"})[0] == 409
    assert app_logic.admin_users_sync(normal_token, {"action": "email", "uid": body["uid"], "login": "x@y.com"})[0] == 403
    assert normal_uid
    # الأرقام العربية في كلمة المرور تتحول لإنجليزية
    status, b2 = app_logic.admin_users_sync(admin_token, {"action": "create", "name": "سارة", "username": "sara ٢", "password": "pass١٢٣"})
    assert status == 200 and b2["username"] == "sara2"
    assert _emulator_sign_in(f"sara2@{LOGIN_EMAIL_DOMAIN}", "pass123")


def test_group_guard_runs_on_commands():
    """أي رسالة في القروب (حتى الأوامر مثل /link و /start) تمر على الحماية؛ /start و /mysubs بالخاص فقط."""
    from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler
    app = ApplicationBuilder().token("123456:TEST").build()
    bot_handlers.register_handlers(app)
    guards = [h for h in app.handlers.get(1, []) if isinstance(h, MessageHandler) and h.callback is bot_handlers.guard_group_messages]
    assert len(guards) == 1
    assert not any(isinstance(h, MessageHandler) and h.callback is bot_handlers.guard_group_messages for h in app.handlers[0])
    cmds = {next(iter(h.commands)): h for h in app.handlers[0] if isinstance(h, CommandHandler)}
    assert {"start", "mysubs", "link"} <= set(cmds)


async def test_ad_plans():
    """باقة بعدد إعلانات: كل رسالة تخصم إعلان (الألبوم = إعلان واحد)، ولما يخلص يرجع غير مشترك."""
    gid, member = -100777, 333
    owner = create_owner(email="ads-owner@example.com")
    plans = [
        {"key": "pa", "name": "باقة إعلانات", "ads": 3, "price": 20},
        {"key": "pd", "name": "شهر", "days": 30, "price": 40},
        {"key": "bad", "name": "غلط", "ads": 5000, "price": 20},
    ]
    assert [p["key"] for p in db.clean_plans(plans)] == ["pa", "pd"]
    db.db().collection("groups").document(str(gid)).set(
        {"ownerUid": owner, "title": "قروب إعلانات", "active": True, "plans": plans})
    group = await db.get_linked_group(gid)
    gp = db.group_plans(group)
    assert gp["pa"]["ads"] == 3 and gp["pa"]["label"] == "3 إعلانات" and gp["pd"]["label"] == "30 يوم"
    text = bot_handlers.build_reminder_text(group)
    assert "- باقة إعلانات: 20 ريال مقابل 3 إعلانات" in text and "- شهر: 40 ريال لمدة 30 يوم" in text
    assert "-> 3 إعلانات" in str(bot_handlers._plans_keyboard(gid, group).to_dict())
    assert [db.ads_label(n) for n in (1, 2, 3, 11)] == ["إعلان واحد", "إعلانين", "3 إعلانات", "11 إعلان"]

    await db.create_pending_subscription("ads_1", {"id": member, "name": "معلن"}, group, gid, "pa")
    status, data = await db.activate_subscription("ads_1", "pay_ads")
    assert status == "ok" and data["adsLeft"] == 3 and data["endDate"] is None
    assert not await db.is_user_active(member, gid)  # ما هي باقة مدة

    async def post(album=None):
        upd = make_update(member, chat_id=gid)
        upd.effective_message.media_group_id = album
        ctx = make_ctx()
        await bot_handlers.guard_group_messages(upd, ctx)
        return upd, ctx

    left = lambda: db.db().collection("subscriptions").document("ads_1").get().to_dict()  # noqa: E731
    upd, _ = await post()
    upd.effective_message.delete.assert_not_awaited()
    assert left()["adsLeft"] == 2

    pm = make_update(member, chat_type=ChatType.PRIVATE, chat_id=member)
    await bot_handlers.mysubs_command(pm, make_ctx())
    assert "باقي لك إعلانين" in pm.effective_message.reply_text.call_args.args[0]

    for _ in range(3):  # ألبوم من 3 صور = إعلان واحد
        upd, _ = await post(album="A1")
        upd.effective_message.delete.assert_not_awaited()
    assert left()["adsLeft"] == 1

    upd, ctx = await post()  # آخر إعلان: ينشر وينبّه إن إعلاناته خلصت
    upd.effective_message.delete.assert_not_awaited()
    assert left()["adsLeft"] == 0 and left()["status"] == "expired"
    assert "خلصت إعلاناتك" in ctx.bot.send_message.call_args.kwargs["text"]
    assert ctx.bot.send_message.call_args.kwargs["chat_id"] == member

    upd, ctx = await post()  # بعدها يرجع غير مشترك: تنحذف رسالته
    upd.effective_message.delete.assert_awaited()
    assert "الاشتراك إلزامي" in ctx.bot.send_message.call_args.kwargs["text"]


def _client_write(token, doc_path, fields, mask=None, create=False):
    """كتابة من المتصفح عبر قواعد الحماية (Firestore REST على المحاكي) مع updatedAt = وقت الطلب."""
    fs = os.environ["FIRESTORE_EMULATOR_HOST"]
    name = f"projects/demo-cloud/databases/(default)/documents/{doc_path}"
    transforms = [{"fieldPath": "updatedAt", "setToServerValue": "REQUEST_TIME"}]
    if create:
        transforms.append({"fieldPath": "createdAt", "setToServerValue": "REQUEST_TIME"})
    write = {"update": {"name": name, "fields": fields}, "updateTransforms": transforms}
    if mask is not None:
        write["updateMask"] = {"fieldPaths": mask}
        write["currentDocument"] = {"exists": True}
    else:
        write["currentDocument"] = {"exists": False}
    r = httpx.post(f"http://{fs}/v1/projects/demo-cloud/databases/(default)/documents:commit",
                   headers={"Authorization": f"Bearer {token}"}, json={"writes": [write]})
    return r.status_code


async def test_notice_rules():
    """قواعد الحماية: الأدمن بس يضيف/يعدّل التنبيهات، وبقيم منطقية."""
    admin_uid = create_owner("notices-admin@example.com", "Admin", verified=True)
    db.db().collection("owners").document(admin_uid).update({"role": "admin"})
    admin = _emulator_sign_in("notices-admin@example.com", "secret123")
    create_owner("notices-owner@example.com", "Owner")
    owner = _emulator_sign_in("notices-owner@example.com", "secret123")
    S = lambda v: {"stringValue": v}  # noqa: E731
    I = lambda v: {"integerValue": str(v)}  # noqa: E731
    B = lambda v: {"booleanValue": v}  # noqa: E731
    new = {"kind": S("custom"), "text": S("تنبيه"), "everyHours": I(3), "groups": S("all"), "pin": B(True),
           "enabled": B(True), "order": I(11)}
    assert _client_write(owner, "notices/x1", new, create=True) == 403   # صاحب قروب عادي ممنوع
    assert _client_write(admin, "notices/x1", {**new, "everyHours": I(49)}, create=True) == 403  # أكثر من يومين
    assert _client_write(admin, "notices/x1", {**new, "kind": S("subscribe")}, create=True) == 403
    assert _client_write(admin, "notices/x1", new, create=True) == 200
    groups = {"arrayValue": {"values": [S("-100777")]}}
    assert _client_write(admin, "notices/x1", {"text": S("معدّل"), "everyHours": I(48), "groups": groups, "pin": B(False)},
                         mask=["text", "everyHours", "groups", "pin"]) == 200
    assert _client_write(admin, "notices/x1", {"enabled": B(False)}, mask=["enabled"]) == 200
    assert _client_write(admin, "notices/x1", {"sent": {"mapValue": {"fields": {}}}}, mask=["sent"]) == 403  # للسيرفر بس
    assert _client_write(owner, "notices/x1", {"deleted": B(True)}, mask=["deleted"]) == 403
    assert _client_write(admin, "notices/x1", {"deleted": B(True)}, mask=["deleted"]) == 200
    d = db.db().collection("notices").document("x1").get().to_dict()
    assert d["text"] == "معدّل" and d["everyHours"] == 48 and d["groups"] == ["-100777"] and d["deleted"] is True


# ---------------------------------------------------------------------------
# الاشتراك المشترك: اشتراك واحد يفتح أكثر من قروب
# ---------------------------------------------------------------------------

def _make_group(chat_id, owner_uid, title):
    db.db().collection("groups").document(str(chat_id)).set({
        "chatId": chat_id, "ownerUid": owner_uid, "ownerName": "x", "title": title,
        "active": True, "remindersEnabled": True, "linkedAt": db.utcnow(),
    })


def _make_sub(sub_id, user_id, group_id, days=30, ads=None):
    now = db.utcnow()
    data = {"telegramUserId": user_id, "groupId": group_id, "status": "active", "planKey": "plan_3m",
            "planName": "باقة", "startDate": now, "paidAt": now, "ownerUid": "o", "groupTitle": "t"}
    if ads:
        data.update({"planAds": ads, "adsLeft": ads, "endDate": None})
    else:
        data["endDate"] = now + dt.timedelta(days=days)
    db.db().collection("subscriptions").document(sub_id).set(data)


async def test_shared_subscription(monkeypatch):
    owner = create_owner("bundle@example.com", "صاحب القروبات")
    other = create_owner("bundle2@example.com", "شخص ثاني")
    g1, g2, g3, g4, g5 = -100500001, -100500002, -100500003, -100500004, -100500005
    for gid, title in ((g1, "قروب 1"), (g2, "قروب 2"), (g3, "قروب 3"), (g4, "قروب 4")):
        _make_group(gid, owner, title)
    _make_group(g5, other, "قروب لحساب ثاني")
    user = 70001
    _make_sub("bundle_sub_1", user, g1, days=10)

    # قبل الربط: الاشتراك يفتح قروبه بس
    assert await db.is_user_active(user, g1)
    assert not await db.is_user_active(user, g2)

    admins = {ADMIN_TG: admin_member(), 999: admin_member()}

    # /share في القروب الأول -> كود
    upd = make_update(ADMIN_TG, chat_id=g1)
    await bot_handlers.share_command(upd, make_ctx([], admins))
    text = upd.effective_message.reply_text.call_args.args[0]
    code = text.split("/share ")[1].split()[0]
    assert len(code) == 6

    # عضو عادي ما يقدر يستخدم الأوامر
    upd = make_update(MEMBER_TG, chat_id=g2)
    await bot_handlers.share_command(upd, make_ctx([code], admins))
    upd.effective_message.reply_text.assert_not_awaited()
    assert not await db.is_user_active(user, g2)

    # شخص ثاني (مشرف) ما يقدر يستخدم كود غيره
    other_admin = {555: admin_member(), 999: admin_member()}
    upd = make_update(555, chat_id=g2)
    await bot_handlers.share_command(upd, make_ctx([code], other_admin))
    assert "نفس الشخص" in upd.effective_message.reply_text.call_args.args[0]

    # نفس القروب
    upd = make_update(ADMIN_TG, chat_id=g1)
    await bot_handlers.share_command(upd, make_ctx([code], admins))
    assert "نفس القروب" in upd.effective_message.reply_text.call_args.args[0]

    # قروب لحساب ثاني: مرفوض
    upd = make_update(ADMIN_TG, chat_id=g5)
    await bot_handlers.share_command(upd, make_ctx([code], admins))
    assert "حسابين مختلفين" in upd.effective_message.reply_text.call_args.args[0]

    # /share الكود في القروب الثاني -> اشتراك واحد للقروبين
    upd = make_update(ADMIN_TG, chat_id=g2)
    ctx = make_ctx([code.lower()], admins)
    await bot_handlers.share_command(upd, ctx)
    assert "تم ربط الاشتراك" in ctx.bot.send_message.call_args.args[1]
    assert await db.is_user_active(user, g2)
    assert not await db.is_user_active(user, g3)
    b = db.db().collection("groups").document(str(g1)).get().to_dict()["bundleId"]
    assert db.db().collection("groups").document(str(g2)).get().to_dict()["bundleId"] == b
    # الكود ما يُستخدم مرتين
    upd = make_update(ADMIN_TG, chat_id=g3)
    await bot_handlers.share_command(upd, make_ctx([code], admins))
    assert "غير صحيح" in upd.effective_message.reply_text.call_args.args[0]

    # قروب ثالث بنفس الطريقة (من القروب الثاني)
    upd = make_update(ADMIN_TG, chat_id=g2)
    await bot_handlers.share_command(upd, make_ctx([], admins))
    code2 = upd.effective_message.reply_text.call_args.args[0].split("/share ")[1].split()[0]
    assert "قروب 1" in upd.effective_message.reply_text.call_args.args[0]
    await bot_handlers.share_command(make_update(ADMIN_TG, chat_id=g3), make_ctx([code2], admins))
    db.clear_caches()
    assert await db.is_user_active(user, g3)
    assert sorted(await db.bundle_group_ids(g3)) == sorted([g1, g2, g3])

    # حماية القروب: المشترك في القروب 1 يكتب في القروب 3، وغير المشترك تنحذف رسالته
    upd = make_update(user, chat_id=g3)
    await bot_handlers.guard_group_messages(upd, make_ctx(members=admins))
    upd.effective_message.delete.assert_not_awaited()
    upd = make_update(70002, chat_id=g3)
    await bot_handlers.guard_group_messages(upd, make_ctx(members=admins))
    upd.effective_message.delete.assert_awaited_once()

    # التجديد في قروب ثاني يكمّل من نهاية الاشتراك المشترك
    end_before = await db.get_active_end_date(user, g1)
    db.db().collection("subscriptions").document("bundle_inv_2").set({
        "invoiceId": "bundle_inv_2", "telegramUserId": user, "groupId": g2, "planKey": "plan_3m",
        "planName": "3 أشهر", "planDays": 90, "amount": 50, "status": "pending", "createdAt": db.utcnow(),
    })
    status, data = await db.activate_subscription("bundle_inv_2")
    assert status == "ok"
    assert abs((data["startDate"] - end_before).total_seconds()) < 2

    # /mysubs يوضح القروبات اللي يشملها
    upd = make_update(user, chat_type=ChatType.PRIVATE, chat_id=user)
    await bot_handlers.mysubs_command(upd, make_ctx())
    assert "يشمل بعد" in upd.effective_message.reply_text.call_args.args[0]

    # باقة إعلانات مشتركة: إعلان من القروب 1 ينخصم وهو يكتب في القروب 3
    _make_sub("bundle_ads", 70003, g1, ads=2)
    assert (await db.consume_ad(70003, g3)) == (True, 1)
    assert (await db.consume_ad(70003, g2)) == (True, 0)
    assert (await db.consume_ad(70003, g3)) == (False, 0)

    # /unshare: القروب 3 ينفصل، والباقي يبقون مربوطين
    upd = make_update(ADMIN_TG, chat_id=g3)
    await bot_handlers.unshare_command(upd, make_ctx([], admins))
    assert "فصلت" in upd.effective_message.reply_text.call_args.args[0]
    assert not await db.is_user_active(user, g3)
    assert await db.is_user_active(user, g2)
    # لما يبقى قروبين وينفصل واحد، ينفك الربط كله
    await bot_handlers.unshare_command(make_update(ADMIN_TG, chat_id=g2), make_ctx([], admins))
    assert "bundleId" not in db.db().collection("groups").document(str(g1)).get().to_dict()
    assert await db.bundle_group_ids(g1) == [g1]

    # --- من الموقع (لوحة الأدمن): حفظ ربط بالضبط، نقل قروب من ربط لربط، والحذف ---
    status, b1 = await db.save_bundle(None, [g1, g2, g3, g4])
    assert status == db.SHARE_OK and sorted(await db.bundle_group_ids(g4)) == sorted([g1, g2, g3, g4])
    status, b1 = await db.save_bundle(b1, [g1, g2])
    assert status == db.SHARE_OK
    assert await db.bundle_group_ids(g3) == [g3]
    assert sorted(await db.bundle_group_ids(g2)) == sorted([g1, g2])
    assert "bundleId" not in db.db().collection("groups").document(str(g3)).get().to_dict()
    status, b2 = await db.save_bundle(None, [g3, g4])
    # نقل القروب 2 للربط الثاني: الربط الأول يبقى فيه قروب واحد فينفك
    status, b2 = await db.save_bundle(b2, [g2, g3, g4])
    assert "bundleId" not in db.db().collection("groups").document(str(g1)).get().to_dict()
    assert sorted(await db.bundle_group_ids(g2)) == sorted([g2, g3, g4])
    status, _ = await db.save_bundle(b2, [])
    assert status == db.SHARE_OK
    for gid in (g2, g3, g4):
        assert "bundleId" not in db.db().collection("groups").document(str(gid)).get().to_dict()
    assert (await db.save_bundle(None, [g1, -999]))[0] == db.SHARE_NOT_LINKED


async def test_admin_bundles_api():
    from firebase_admin import auth as fb_auth

    owner = create_owner("bapi_owner@example.com", "صاحب")
    g1, g2 = -100600001, -100600002
    _make_group(g1, owner, "أ")
    _make_group(g2, owner, "ب")
    admin_uid = create_owner("bapi_admin@example.com", "أدمن", verified=True)
    db.db().collection("owners").document(admin_uid).update({"role": "admin"})
    admin_token = _emulator_sign_in("bapi_admin@example.com", "secret123")
    owner_token = _emulator_sign_in("bapi_owner@example.com", "secret123")

    assert app_logic.admin_bundles_sync("bad", {"action": "save"})[0] == 401
    assert app_logic.admin_bundles_sync(owner_token, {"action": "save", "groupIds": [g1, g2]})[0] == 403
    assert app_logic.admin_bundles_sync(admin_token, {"action": "save", "groupIds": [g1]})[1]["error"] == "need_two"
    status, body = app_logic.admin_bundles_sync(admin_token, {"action": "save", "groupIds": [str(g1), str(g2)]})
    assert status == 200 and body["bundleId"]
    assert db.db().collection("groups").document(str(g2)).get().to_dict()["bundleId"] == body["bundleId"]
    status, _ = app_logic.admin_bundles_sync(admin_token, {"action": "delete", "bundleId": body["bundleId"]})
    assert status == 200
    assert "bundleId" not in db.db().collection("groups").document(str(g1)).get().to_dict()


async def test_config_js_loads_admin_extension(monkeypatch):
    monkeypatch.setenv("API_BASE_URL", "https://cloud-bot.example.com")
    js = await app_logic.config_js({})
    assert "https://cloud-bot.example.com/ext/bundles-admin.js" in js
    monkeypatch.setenv("API_BASE_URL", app_logic.settings.PUBLIC_BASE_URL)
    assert "bundles-admin" not in await app_logic.config_js({})


async def test_multi_group_link_code():
    """كود ربط واحد لعدد محدد من القروبات، وكلها باشتراك واحد ونفس الإعدادات."""
    owner = create_owner("multi_owner@example.com", "صاحب عدة قروبات")
    admin_uid = create_owner("multi_admin@example.com", "أدمن", verified=True)
    db.db().collection("owners").document(admin_uid).update({"role": "admin"})
    token = _emulator_sign_in("multi_admin@example.com", "secret123")
    db.db().collection("linkCodes").document("MULTI234").set({
        "ownerUid": owner, "createdAt": db.utcnow(), "durationMinutes": 0, "warnDays": 3,
        "plans": [{"key": "m1", "name": "شهر", "days": 30, "price": 20}],
    })
    assert app_logic.admin_bundles_sync(token, {"action": "multi_code", "code": "MULTI234", "groups": 11})[0] == 400
    assert app_logic.admin_bundles_sync(token, {"action": "multi_code", "code": "NOPE2345", "groups": 3})[1]["error"] == "not_found"
    assert app_logic.admin_bundles_sync(token, {"action": "multi_code", "code": "multi234", "groups": 3})[0] == 200

    admins = {ADMIN_TG: admin_member(), 999: admin_member()}
    g1, g2, g3, g4 = -100700001, -100700002, -100700003, -100700004
    for i, gid in enumerate((g1, g2, g3)):
        ctx = make_ctx(["MULTI234"], admins)
        await bot_handlers.link_command(make_update(ADMIN_TG, chat_id=gid), ctx)
        text = ctx.bot.send_message.call_args.args[1]
        assert "تم ربط القروب بنجاح" in text
        if i == 0:
            assert "يشتغل في 2 قروب" in text
        if i == 2:
            assert "باشتراك واحد مع" in text
        # نفس القروب ما ينحسب مرتين
        if i == 0:
            await bot_handlers.link_command(make_update(ADMIN_TG, chat_id=g1), make_ctx(["MULTI234"], admins))
            assert db.db().collection("linkCodes").document("MULTI234").get().to_dict()["usedGroups"] == [g1]
    # بعد 3 قروبات الكود انتهى
    assert not db.db().collection("linkCodes").document("MULTI234").get().exists
    upd = make_update(ADMIN_TG, chat_id=g4)
    await bot_handlers.link_command(upd, make_ctx(["MULTI234"], admins))
    assert "غير صحيح" in upd.effective_message.reply_text.call_args.args[0]

    gs = [db.db().collection("groups").document(str(g)).get().to_dict() for g in (g1, g2, g3)]
    assert len({g["bundleId"] for g in gs}) == 1
    assert all(g["plans"][0]["price"] == 20 and g["linkWarnDays"] == 3 and g["ownerUid"] == owner for g in gs)
    # اشتراك في أي قروب يفتح الثلاثة
    _make_sub("multi_sub", 70101, g2)
    db.clear_caches()
    assert await db.is_user_active(70101, g1) and await db.is_user_active(70101, g3)
    assert not await db.is_user_active(70102, g1)

    # كود عادي (قروب واحد) يبقى زي ما هو
    create_code("SINGLE23", owner)
    await bot_handlers.link_command(make_update(ADMIN_TG, chat_id=g4), make_ctx(["SINGLE23"], admins))
    assert not db.db().collection("linkCodes").document("SINGLE23").get().exists
    assert "bundleId" not in db.db().collection("groups").document(str(g4)).get().to_dict()

    # كود متعدد صالح 60 دقيقة (مو 15)
    db.db().collection("linkCodes").document("LONGER23").set({"ownerUid": owner, "createdAt": db.utcnow() - dt.timedelta(minutes=30)})
    app_logic.admin_bundles_sync(token, {"action": "multi_code", "code": "LONGER23", "groups": 2})
    ctx = make_ctx(["LONGER23"], admins)
    await bot_handlers.link_command(make_update(ADMIN_TG, chat_id=-100700005), ctx)
    assert "تم ربط القروب بنجاح" in ctx.bot.send_message.call_args.args[1]


def test_notice_targets_follow_bundle():
    import datetime as _dt
    bh = bot_handlers
    now = _dt.datetime(2026, 12, 30, tzinfo=_dt.timezone.utc)
    groups = [{"id": "1", "bundleId": "bA"}, {"id": "2", "bundleId": "bA"}, {"id": "3"},
              {"id": "4", "bundleId": "bB"}]
    assert bh._notice_targets({"groups": "all"}, groups, now) == {"1", "2", "3", "4"}
    assert bh._notice_targets({"groups": ["1"]}, groups, now) == {"1", "2"}
    assert bh._notice_targets({"groups": ["3"]}, groups, now) == {"3"}
    assert bh._notice_targets({"groups": []}, groups, now) == set()
