"""محاكاة كاملة بدون تيليجرام: إضافة عقار ← طلب مطابق ← اعتماد ← تنبيه ← نشر ← بحث ← إحصائيات"""
import asyncio, os, sys, itertools
if os.path.exists("/tmp/realestate_sim.db"): os.remove("/tmp/realestate_sim.db")
os.environ.update(BOT_TOKEN="1:TEST", ADMIN_IDS="999", GROUP_CHAT_ID="-100500",
                  DATABASE_URL="sqlite+aiosqlite:////tmp/realestate_sim.db", PUBLISH_INTERVAL_SECONDS="0",
                  MONETIZATION_ENABLED="true", REQUIRE_AD_LICENSE="true")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from datetime import datetime
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.methods import *
from aiogram.types import Update, User as TUser, Message as TMessage, Chat, MessageId
from bot.main import build_dispatcher, on_startup
from bot import services
from bot.db import Session, Property
from sqlalchemy import select

log = []
mid = itertools.count(1000)

def fake_msg(chat_id, text=None):
    return TMessage(message_id=next(mid), date=datetime.now(), chat=Chat(id=chat_id, type="private"), text=text)

class Fake(BaseSession):
    async def make_request(self, bot, method, timeout=None):
        log.append(method)
        if isinstance(method, GetMe):
            return TUser(id=1, is_bot=True, first_name="b", username="test_bot")
        if isinstance(method, SendMediaGroup):
            return [fake_msg(method.chat_id) for _ in method.media]
        if isinstance(method, (SendMessage, SendPhoto, SendLocation)):
            return fake_msg(method.chat_id, getattr(method, "text", None) or getattr(method, "caption", None))
        if isinstance(method, CopyMessage):
            return MessageId(message_id=1)
        if isinstance(method, (EditMessageText, EditMessageReplyMarkup, EditMessageCaption)):
            return True
        return True
    async def close(self): pass
    async def stream_content(self, *a, **k): yield b""

uid_counter = itertools.count(1)
def msg_update(uid, text=None, **extra):
    m = {"message_id": next(mid), "date": int(datetime.now().timestamp()),
         "chat": {"id": uid, "type": "private"}, "from": {"id": uid, "is_bot": False, "first_name": f"u{uid}"}}
    if text is not None: m["text"] = text
    m.update(extra)
    return Update(update_id=next(uid_counter), message=m)

def cb_update(uid, data):
    return Update(update_id=next(uid_counter), callback_query={
        "id": str(next(mid)), "chat_instance": "x", "data": data,
        "from": {"id": uid, "is_bot": False, "first_name": f"u{uid}"},
        "message": {"message_id": next(mid), "date": int(datetime.now().timestamp()), "chat": {"id": uid, "type": "private"}, "text": "x"}})

def sent_to(chat, since=0):
    return [m for m in log[since:] if getattr(m, "chat_id", None) == chat and isinstance(m, (SendMessage, SendPhoto, SendMediaGroup))]

def texts(ms):
    out=[]
    for m in ms:
        if isinstance(m, SendMediaGroup): out.append(m.media[0].caption)
        else: out.append(getattr(m,"text",None) or getattr(m,"caption",None))
    return out

async def main():
    bot = Bot("1:TEST", session=Fake())
    dp = build_dispatcher()
    await on_startup(bot)
    feed = lambda u: dp.feed_update(bot, u)
    SELLER, BUYER, ADMIN = 10, 20, 999

    # المشتري يسجل طلب: أرض للبيع بالرياض، حي الملقا، حتى 900 ألف، 400-500 متر
    for u in [msg_update(BUYER, "/start"), msg_update(BUYER, "🔔 سجّل طلبك العقاري"), cb_update(BUYER, "rd:sale"),
              cb_update(BUYER, "rc:0"), msg_update(BUYER, "الملقا"), cb_update(BUYER, "rt:3"),
              msg_update(BUYER, "حتى 900 ألف"), msg_update(BUYER, "400-500")]:
        await feed(u)
    print("BUYER:", texts(sent_to(BUYER))[-1][:80].replace("\n"," | "))

    # البائع يضيف أرض بحي الملقا 450م بسعر 850 ألف
    steps = [msg_update(SELLER, "🏠 أضف عقارك"), cb_update(SELLER, "ad:sale"), cb_update(SELLER, "ac:0"),
             msg_update(SELLER, "حي الملقا"), cb_update(SELLER, "at:3"), msg_update(SELLER, "450"),
             msg_update(SELLER, "850 ألف"), cb_update(SELLER, "fac:0"), msg_update(SELLER, "شارع 20، قريبة من الخدمات"),
             msg_update(SELLER, photo=[{"file_id": "PH1", "file_unique_id": "U1", "width": 1, "height": 1}]),
             msg_update(SELLER, photo=[{"file_id": "PH2", "file_unique_id": "U2", "width": 1, "height": 1}]),
             msg_update(SELLER, "✅ تم"), msg_update(SELLER, location={"latitude": 24.8, "longitude": 46.6}),
             msg_update(SELLER, "0501234567"), msg_update(SELLER, "7100099999"), cb_update(SELLER, "asub:yes")]
    for u in steps:
        await feed(u)
    print("SELLER:", texts(sent_to(SELLER))[-1][:80].replace("\n"," | "))
    async with Session() as s:
        p = (await s.execute(select(Property))).scalar_one()
    print("PROPERTY:", p.id, p.status, p.district, p.area, p.price, len(p.photos), p.lat)
    print("ADMIN got review:", bool(sent_to(ADMIN)))

    # نفس العقار مرة ثانية = مكرر
    for u in steps: await feed(u)
    async with Session() as s:
        p2 = (await s.execute(select(Property).where(Property.id == 2))).scalar_one()
    print("DUPLICATE detected:", p2.duplicate_of)

    # الإدارة تعتمد الأول
    n = len(log)
    await feed(msg_update(ADMIN, "⚙️ لوحة الإدارة"))
    await feed(cb_update(ADMIN, "ap:1"))
    alerts = texts(sent_to(BUYER, n))
    print("BUYER alert:", [a[:40].replace("\n"," ") for a in alerts])
    await feed(cb_update(ADMIN, "rj:2")); await feed(cb_update(ADMIN, "rjr:2:2"))
    print("SELLER reject msg:", texts(sent_to(SELLER))[-1][:60].replace("\n"," "))

    # النشر في القروب
    task = asyncio.create_task(services.publish_loop(bot)); await asyncio.sleep(0.5); task.cancel()
    print("GROUP posts:", len(sent_to(-100500)), texts(sent_to(-100500))[0][:50].replace("\n"," ") if sent_to(-100500) else None)

    # بحث
    n = len(log)
    for u in [msg_update(BUYER, "🔎 ابحث عن عقار"), cb_update(BUYER, "sd:sale"), cb_update(BUYER, "sc:0"),
              cb_update(BUYER, "st:any"), msg_update(BUYER, "800 ألف - مليون"), msg_update(BUYER, "300+")]:
        await feed(u)
    print("SEARCH:", [t[:30].replace("\n"," ") for t in texts(sent_to(BUYER, n))])

    # عرض التواصل + إعلاناتي + تمييز
    await feed(cb_update(BUYER, "pc:1"))
    print("CONTACT:", texts(sent_to(BUYER))[-1][:45].replace("\n"," "))
    await feed(msg_update(SELLER, "📋 إعلاناتي"))
    await feed(cb_update(SELLER, "up:featured:1")); await feed(cb_update(SELLER, "upok:featured:1"))
    await feed(cb_update(ADMIN, "opaid:1"))
    async with Session() as s:
        print("FEATURED:", (await s.get(Property, 1)).featured_until is not None)

    # مكتب
    for u in [msg_update(SELLER, "🏢 المكاتب والمسوقين"), cb_update(SELLER, "oreg"), cb_update(SELLER, "rk:office"),
              msg_update(SELLER, "مكتب الأفق"), cb_update(SELLER, "oc:0"), msg_update(SELLER, "0551112222"),
              msg_update(SELLER, "1100223344"), msg_update(SELLER, "⏭ تخطي"), cb_update(ADMIN, "oap:1")]:
        await feed(u)
    print("OFFICE:", texts(sent_to(SELLER))[-1][:40])

    # حظر
    await feed(cb_update(ADMIN, "uban:20"))
    n = len(log); await feed(msg_update(BUYER, "🔎 ابحث عن عقار"))
    print("BANNED reply:", texts(sent_to(BUYER, n)))

    # إعلان بتخطي كل شيء اختياري (الحي، المساحة، السعر، الغرف، الواجهة، الوصف، الصور، الموقع، التواصل) مع ترخيص إلزامي
    S2 = 30
    for u in [msg_update(S2, "🏠 أضف عقارك"), cb_update(S2, "ad:rent"), cb_update(S2, "ac:1"),
              msg_update(S2, "⏭ تخطي"), cb_update(S2, "at:1"), msg_update(S2, "⏭ تخطي"),
              msg_update(S2, "⏭ تخطي"), msg_update(S2, "⏭ تخطي"), cb_update(S2, "fac:skip"),
              msg_update(S2, "⏭ تخطي"), msg_update(S2, "⏭ تخطي"), msg_update(S2, "⏭ تخطي"),
              msg_update(S2, "⏭ تخطي"), msg_update(S2, "⏭ تخطي")]:
        await feed(u)
    print("LICENSE skip blocked:", texts(sent_to(S2))[-1][:40])
    await feed(msg_update(S2, "7200012345")); await feed(cb_update(S2, "asub:yes"))
    async with Session() as s:
        p3 = (await s.execute(select(Property).where(Property.owner_id == S2))).scalar_one()
    print("SKIPPED PROP:", p3.status, repr(p3.district), p3.area, p3.price, p3.rooms, p3.photos, p3.contact, p3.ad_license)
    await feed(cb_update(ADMIN, f"ap:{p3.id}"))
    task = asyncio.create_task(services.publish_loop(bot)); await asyncio.sleep(0.5); task.cancel()
    print("GROUP post 2:", texts(sent_to(-100500))[-1][:120].replace("\n"," | "))
    await feed(cb_update(BUYER, f"pc:{p3.id}"))

    # التخطي من قائمة Menu (/skip)
    S3 = 40
    for u in [msg_update(S3, "🏠 أضف عقارك"), cb_update(S3, "ad:sale"), cb_update(S3, "ac:0")]:
        await feed(u)
    await feed(msg_update(S3, "/skip")); await asyncio.sleep(0.05)
    await feed(cb_update(S3, "at:0"))
    await feed(msg_update(S3, "/skip")); await asyncio.sleep(0.05)
    await feed(msg_update(S3, "/skip")); await asyncio.sleep(0.05)
    print("S3 after /skip x3:", texts(sent_to(S3))[-1][:50].replace("\n"," "))
    print("COMMANDS:", [c.command for m in log if isinstance(m, SetMyCommands) for c in m.commands])
    print("\n" + (await services.stats_text())[:200])
    errs = [m for m in log if False]
asyncio.run(main())
