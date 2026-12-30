"""محاكاة كاملة بدون تيليجرام: إضافة عقار ← طلب مطابق ← اعتماد ← تنبيه ← نشر ← بحث ← إحصائيات"""
import asyncio, os, sys, itertools
if os.path.exists("/tmp/realestate_sim.db"): os.remove("/tmp/realestate_sim.db")
os.environ.update(BOT_TOKEN="1:TEST", ADMIN_IDS="999", GROUP_CHAT_ID="-100500",
                  DATABASE_URL="sqlite+aiosqlite:////tmp/realestate_sim.db", PUBLISH_INTERVAL_SECONDS="0",
                  MONETIZATION_ENABLED="true", REQUIRE_AD_LICENSE="true",
                  NOTICE_GROUP_COOLDOWN_SECONDS="0", NOTICE_DELETE_AFTER_SECONDS="0")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from datetime import datetime
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.methods import *
from aiogram.types import Update, User as TUser, Message as TMessage, Chat, MessageId
from bot.main import build_dispatcher, on_startup
from bot import services
from bot.db import Session, Property, Car, Showroom, CarRequest, UserSection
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
        if isinstance(method, GetChatAdministrators):
            return []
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

    # ===================== قسم السيارات =====================
    CS, CB = 50, 60   # بايع سيارة، مشتري
    from bot.sections import get as sections_get
    def kb_texts(m):
        rm = getattr(m, "reply_markup", None)
        if rm is None: return []
        rows = getattr(rm, "keyboard", None) or getattr(rm, "inline_keyboard", None) or []
        return [b.text for r in rows for b in r]
    n = len(log); await feed(msg_update(CB, "/start"))
    first = sent_to(CB, n)[-1]
    print("CHOOSER:", first.text.replace("\n", " "), kb_texts(first))
    await feed(cb_update(CB, "sec:car"))
    print("CAR MENU:", kb_texts(sent_to(CB)[-1]))
    # المشتري يسجل طلب: تويوتا كامري بالرياض 2018+ حتى 90 ألف أوتوماتيك
    for u in [msg_update(CB, "🔔 سجّل طلب سيارة"), cb_update(CB, "crc:0"), cb_update(CB, "crm:0"),
              msg_update(CB, "كامري"), msg_update(CB, "2018+"), msg_update(CB, "حتى 90 ألف"), cb_update(CB, "crt:0")]:
        await feed(u)
    print("CAR REQ:", texts(sent_to(CB))[-1][:120].replace("\n", " | "))
    # البايع يسجل معرض ويعتمده المشرف
    for u in [msg_update(CS, "/start"), cb_update(CS, "sec:car"), msg_update(CS, "🏬 المعارض"), cb_update(CS, "srreg"),
              msg_update(CS, "معرض النخبة"), cb_update(CS, "src:0"), msg_update(CS, "0559998888"),
              msg_update(CS, "1010101010"), msg_update(CS, "⏭ تخطي")]:
        await feed(u)
    print("SHOWROOM review to admin:", texts(sent_to(ADMIN))[-1][:40].replace("\n", " "))
    await feed(msg_update(ADMIN, "⚙️ لوحة الإدارة"))
    print("ADMIN PANEL:", texts(sent_to(ADMIN))[-1].replace("\n", " | "))
    await feed(cb_update(ADMIN, "srap:1"))
    print("SHOWROOM approved msg:", texts(sent_to(CS))[-1][:40])
    # البايع يضيف سيارة
    csteps = [msg_update(CS, "🚗 أضف سيارتك"), cb_update(CS, "cac:0"), cb_update(CS, "cam:0"),
              msg_update(CS, "كامري GLX"), msg_update(CS, "2020"), msg_update(CS, "85 ألف"),
              cb_update(CS, "cat:0"), cb_update(CS, "cacd:1"), msg_update(CS, "75 ألف"),
              msg_update(CS, "فل كامل، وكالة"),
              msg_update(CS, photo=[{"file_id": "CPH1", "file_unique_id": "CU1", "width": 1, "height": 1}]),
              msg_update(CS, "✅ تم"), msg_update(CS, "0501112233")]
    for u in csteps: await feed(u)
    print("CAR PREVIEW:", texts(sent_to(CS))[-1][:200].replace("\n", " | "))
    await feed(cb_update(CS, "casub:yes"))
    async with Session() as s:
        c = (await s.execute(select(Car))).scalar_one()
    print("CAR:", c.id, c.status, c.make, c.model, c.year, c.mileage, c.transmission, c.condition, c.price, len(c.photos), c.showroom_id)
    print("ADMIN got car review:", texts(sent_to(ADMIN))[-1][:40].replace("\n", " "))
    # تكرار
    for u in csteps: await feed(u)
    await feed(cb_update(CS, "casub:yes"))
    async with Session() as s:
        c2 = await s.get(Car, 2)
    print("CAR DUPLICATE:", c2.duplicate_of)
    n = len(log)
    await feed(cb_update(ADMIN, "cap:1"))
    print("CAR BUYER alert:", [a[:45].replace("\n", " ") for a in texts(sent_to(CB, n))])
    await feed(cb_update(ADMIN, "crj:2")); await feed(cb_update(ADMIN, "crjr:2:2"))
    print("CAR reject:", texts(sent_to(CS))[-1][:50].replace("\n", " "))
    g0 = len(sent_to(-100500))
    task = asyncio.create_task(services.publish_loop(bot)); await asyncio.sleep(0.5); task.cancel()
    gp = sent_to(-100500)[g0:]
    print("CAR GROUP posts:", len(gp), texts(gp)[0][:300].replace("\n", " | ") if gp else None)
    # بحث
    n = len(log)
    for u in [msg_update(CB, "🔎 ابحث عن سيارة"), cb_update(CB, "csc:0"), cb_update(CB, "csm:any"),
              msg_update(CB, "50 - 80 ألف"), msg_update(CB, "2018+")]:
        await feed(u)
    print("CAR SEARCH:", [t[:40].replace("\n", " ") for t in texts(sent_to(CB, n))])
    n = len(log)
    for u in [msg_update(CB, "🔎 ابحث عن سيارة"), cb_update(CB, "csc:any"), cb_update(CB, "csm:1"),
              msg_update(CB, "⏭ تخطي"), msg_update(CB, "⏭ تخطي")]:
        await feed(u)
    print("CAR SEARCH none:", [t[:40].replace("\n", " ") for t in texts(sent_to(CB, n))][-2:])
    await feed(cb_update(CB, "cpc:1"))
    print("CAR CONTACT:", texts(sent_to(CB))[-1][:50].replace("\n", " "))
    # deep link من القروب
    n = len(log); await feed(msg_update(CB, "/start c_1"))
    print("DEEP LINK car:", [t[:30].replace("\n", " ") for t in texts(sent_to(CB, n))])
    # سياراتي + إغلاق
    n = len(log); await feed(msg_update(CS, "📋 سياراتي"))
    print("MY CARS:", [t[:30].replace("\n", " ") for t in texts(sent_to(CS, n))])
    await feed(cb_update(CS, "cmclose:1"))
    async with Session() as s:
        print("CAR closed:", (await s.get(Car, 1)).status)
    n = len(log); await feed(msg_update(CB, "📝 طلبات السيارات"))
    print("MY CAR REQS:", len(sent_to(CB, n)))
    # القائمة تتبع القسم: إلغاء من قسم السيارات يرجع قائمة السيارات
    await feed(msg_update(CB, "❌ إلغاء"))
    print("CANCEL menu (car):", kb_texts(sent_to(CB)[-1])[:2])
    await feed(msg_update(CB, "🔄 تغيير القسم")); await feed(cb_update(CB, "sec:re"))
    print("SWITCH to RE menu:", kb_texts(sent_to(CB)[-1])[:2])
    await feed(msg_update(CB, "❌ إلغاء"))
    print("CANCEL menu (re):", kb_texts(sent_to(CB)[-1])[:2])
    # التحويل من قائمة Menu حتى وسط عملية
    await feed(msg_update(CB, "🔎 ابحث عن عقار"))
    await feed(msg_update(CB, "/cars"))
    print("MENU /cars:", kb_texts(sent_to(CB)[-1])[:2], sections_get(CB))
    await feed(msg_update(CB, "/realestate"))
    print("MENU /realestate:", kb_texts(sent_to(CB)[-1])[:2], sections_get(CB))
    # ===================== القروبات =====================
    def grp_msg(chat, uid, text=None, **extra):
        m = {"message_id": next(mid), "date": int(datetime.now().timestamp()),
             "chat": {"id": chat, "type": "supergroup", "title": f"g{chat}"},
             "from": {"id": uid, "is_bot": False, "first_name": f"u{uid}"}}
        if text is not None: m["text"] = text
        m.update(extra)
        return Update(update_id=next(uid_counter), message=m)
    G1, G2, MEM = -100500, -100600, 70
    n = len(log); await feed(grp_msg(G1, MEM, "للبيع فيلا بالرياض 0501234567"))
    nt = sent_to(G1, n)
    print("GROUP notice:", len(nt), nt[0].text[:60].replace("\n", " ") if nt else None, kb_texts(nt[0]) if nt else None,
          [b.url for r in nt[0].reply_markup.inline_keyboard for b in r] if nt else None)
    n = len(log); await feed(grp_msg(G1, MEM, "ثاني رسالة")); print("GROUP notice cooldown (0 expected):", len(sent_to(G1, n)))
    n = len(log); await feed(grp_msg(G1, ADMIN, "رسالة مشرف")); print("GROUP admin no notice (0):", len(sent_to(G1, n)))
    n = len(log); await feed(grp_msg(G1, 71, "🏠 أضف عقارك"))
    print("GROUP menu text -> only notice, no flow:", [t[:20] for t in texts(sent_to(G1, n))], len(sent_to(71, n)))
    # البوت ينضاف لقروب جديد
    bot_user = {"id": 1, "is_bot": True, "first_name": "b", "username": "test_bot"}
    n = len(log)
    await feed(Update(update_id=next(uid_counter), my_chat_member={
        "chat": {"id": G2, "type": "supergroup", "title": "قروب جدة"}, "from": {"id": ADMIN, "is_bot": False, "first_name": "a"},
        "date": int(datetime.now().timestamp()),
        "old_chat_member": {"status": "left", "user": bot_user}, "new_chat_member": {"status": "member", "user": bot_user}}))
    print("ADMIN told about new group:", [t[:40].replace("\n", " ") for t in texts(sent_to(ADMIN, n))])
    n = len(log); await feed(grp_msg(G2, MEM, "اعلان")); print("G2 not linked, no notice (0):", len(sent_to(G2, n)))
    await feed(cb_update(ADMIN, f"grp:link:{G2}"))
    n = len(log); await feed(msg_update(ADMIN, "⚙️ لوحة الإدارة")); await feed(cb_update(ADMIN, "adm:groups"))
    print("ADMIN groups:", [t.replace("\n", " | ")[:110] for t in texts(sent_to(ADMIN, n))[2:]])
    # إعلان جديد ينشر في القروبين
    csteps2 = [msg_update(CS, "🚗 أضف سيارتك"), cb_update(CS, "cac:1"), cb_update(CS, "cam:1"),
               msg_update(CS, "النترا"), msg_update(CS, "2022"), msg_update(CS, "⏭ تخطي"),
               cb_update(CS, "cat:0"), cb_update(CS, "cacd:0"), msg_update(CS, "60 ألف"),
               msg_update(CS, "⏭ تخطي"), msg_update(CS, "⏭ تخطي"), msg_update(CS, "⏭ تخطي"), cb_update(CS, "casub:yes")]
    for u in csteps2: await feed(u)
    await feed(cb_update(ADMIN, "cap:3"))
    a, b = len(sent_to(G1)), len(sent_to(G2))
    task = asyncio.create_task(services.publish_loop(bot)); await asyncio.sleep(0.5); task.cancel()
    print("POSTED to G1, G2:", len(sent_to(G1)) - a, len(sent_to(G2)) - b)
    async with Session() as s:
        print("msg ids:", (await s.get(Car, 3)).group_message_ids)
    n = len(log); await feed(cb_update(CS, "cmclose:3"))
    print("DELETED in:", sorted({m.chat_id for m in log[n:] if isinstance(m, DeleteMessage)}))
    # فصل القروب الأساسي
    await feed(cb_update(ADMIN, f"grp:unl:{G1}"))
    n = len(log); await feed(grp_msg(G1, 72, "اعلان")); print("G1 unlinked, no notice (0):", len(sent_to(G1, n)))
    async with Session() as s:
        c4 = await s.get(Car, 3); c4.status = "approved"; c4.publish_requested = True; await s.commit()
    a, b = len(sent_to(G1)), len(sent_to(G2))
    task = asyncio.create_task(services.publish_loop(bot)); await asyncio.sleep(0.5); task.cancel()
    print("AFTER unlink G1, G2:", len(sent_to(G1)) - a, len(sent_to(G2)) - b)
    # إعلانات قديمة بأرقام رسائل بالصيغة القديمة تنحذف من القروب الأساسي
    async with Session() as s:
        old = await s.get(Property, 1); old.group_message_ids = [111, 112]; await s.commit()
    n = len(log); await services.delete_group_messages(bot, old)
    print("LEGACY delete:", [(m.chat_id, m.message_id) for m in log[n:] if isinstance(m, DeleteMessage)])
    # زر «أضف سيارتك» من التنبيه
    n = len(log); await feed(msg_update(73, "/start add_car"))
    print("DEEP add_car:", [t[:30].replace("\n", " ") for t in texts(sent_to(73, n))])
    n = len(log); await feed(msg_update(74, "/start add_re"))
    print("DEEP add_re:", [t[:30].replace("\n", " ") for t in texts(sent_to(74, n))])
    # ===================== الاشتراك الإلزامي (Cloud) =====================
    from bot import subscription
    print("SUB enabled before:", subscription.enabled())
    import datetime as _dt
    future = _dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(days=5)
    FAKE = {(80, G2): [{"status": "active", "endDate": future}],             # اشتراك مدة
            (81, G2): [{"status": "active", "endDate": None, "planAds": 1, "adsLeft": 1, "paidAt": future}]}  # باقة إعلان واحد
    def fake(uid, gid):
        return [(None, d) for d in FAKE.get((uid, gid), []) if d["status"] == "active"]
    subscription._fake_fetch = fake
    subscription._cache.clear()
    print("SUB enabled:", subscription.enabled(), await subscription.groups())
    n = len(log); await feed(msg_update(82, "🏠 أضف عقارك"))
    m = sent_to(82, n)[-1]
    print("NON-SUB add RE:", m.text[:40].replace("\n", " "), [b.url for r in m.reply_markup.inline_keyboard for b in r])
    n = len(log); await feed(msg_update(82, "/start add_car"))
    print("NON-SUB add car:", texts(sent_to(82, n))[-1][:40].replace("\n", " "))
    n = len(log); await feed(msg_update(82, "🔎 ابحث عن سيارة"))
    print("NON-SUB search allowed:", texts(sent_to(82, n))[0][:30])
    n = len(log); await feed(msg_update(80, "🚗 أضف سيارتك"))
    print("SUB(time) add car:", texts(sent_to(80, n))[-1][:30])
    n = len(log); await feed(msg_update(ADMIN, "🚗 أضف سيارتك"))
    print("ADMIN exempt:", texts(sent_to(ADMIN, n))[-1][:30])
    # باقة إعلان واحد: يضيف، ينعتمد، ينخصم، وبعدها ما يقدر
    s81 = [msg_update(81, "🚗 أضف سيارتك"), cb_update(81, "cac:2"), cb_update(81, "cam:2"),
           msg_update(81, "صني"), msg_update(81, "2019"), msg_update(81, "⏭ تخطي"),
           cb_update(81, "cat:0"), cb_update(81, "cacd:2"), msg_update(81, "⏭ تخطي"),
           msg_update(81, "⏭ تخطي"), msg_update(81, "⏭ تخطي"), msg_update(81, "⏭ تخطي"), cb_update(81, "casub:yes")]
    for u in s81: await feed(u)
    async with Session() as s:
        c81 = (await s.execute(select(Car).where(Car.owner_id == 81))).scalar_one()
    print("ADS-plan car submitted:", c81.id, c81.status)
    await feed(cb_update(ADMIN, f"cap:{c81.id}"))
    print("ads left after approval:", FAKE[(81, G2)][0]["adsLeft"], FAKE[(81, G2)][0]["status"])
    n = len(log); await feed(msg_update(81, "🚗 أضف سيارتك"))
    print("ADS used up -> blocked:", texts(sent_to(81, n))[-1][:30].replace("\n", " "))
    # الاشتراك ينتهي وسط الإضافة: يتوقف عند الإرسال
    for u in s81[:-1]: await feed(msg_update(80, u.message.text) if u.message else cb_update(80, u.callback_query.data))
    FAKE[(80, G2)][0]["endDate"] = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=1); subscription._cache.clear()
    n = len(log); await feed(cb_update(80, "casub:yes"))
    print("EXPIRED at submit:", texts(sent_to(80, n))[-1][:30].replace("\n", " "))
    # تنبيه القروب: غير المشترك يتركه لـ Cloud، والمشترك يجيه التنبيه
    n = len(log); await feed(grp_msg(G2, 82, "اعلان")); print("GROUP non-sub notice (0):", len(sent_to(G2, n)))
    FAKE[(83, G2)] = [{"status": "active", "endDate": future}]
    n = len(log); await feed(grp_msg(G2, 83, "اعلان")); print("GROUP sub notice (1):", len(sent_to(G2, n)))
    # الاشتراك المشترك: مشترك في قروب ثاني مربوط بقروب النشر باشتراك واحد
    OTHER = -100777
    FAKE[(85, OTHER)] = [{"status": "active", "endDate": future}]
    n = len(log); await feed(msg_update(85, "🏠 أضف عقارك"))
    print("SHARED sub before link (blocked):", texts(sent_to(85, n))[-1][:30].replace("\n", " "))
    subscription._fake_bundles = {G2: [G2, OTHER]}; subscription._cache.clear()
    n = len(log); await feed(msg_update(85, "🏠 أضف عقارك"))
    print("SHARED sub after link (allowed):", texts(sent_to(85, n))[-1][:30].replace("\n", " "))
    subscription._fake_bundles = None; subscription._cache.clear()
    # فشل الاتصال بـ Firestore
    def broken(uid, gid): raise RuntimeError("down")
    subscription._fake_fetch = broken; subscription._cache.clear()
    n = len(log); await feed(msg_update(84, "🏠 أضف عقارك"))
    print("CHECK failed:", texts(sent_to(84, n))[-1][:30])
    n = len(log); await feed(msg_update(ADMIN, "⚙️ لوحة الإدارة"))
    print("ADMIN sub line:", texts(sent_to(ADMIN, n))[-1].split("\n")[-1])
    subscription._fake_fetch = None
    # إدارة سيارة برقمها والإحصائيات
    await feed(cb_update(ADMIN, "cadm:car")); n = len(log); await feed(msg_update(ADMIN, "1"))
    print("ADMIN car lookup:", [t[:40].replace("\n", " ") for t in texts(sent_to(ADMIN, n))])
    n = len(log); await feed(cb_update(ADMIN, "adm:stats"))
    print("STATS msgs:", len(sent_to(ADMIN, n)))
    print("\n" + texts(sent_to(ADMIN))[-1])
    # انتهاء تلقائي
    async with Session() as s:
        c3 = await s.get(Car, 2); c3.status = "approved"; c3.expires_at = datetime(2000, 1, 1); await s.commit()
    from bot import car_services
    await car_services.expire_cars(bot)
    async with Session() as s:
        print("CAR expired:", (await s.get(Car, 2)).status)
    # إعادة التشغيل تحفظ القسم
    from bot import sections
    sections._cache.clear(); await sections.load()
    print("SECTIONS persisted:", sections.get(CB), sections.get(CS))
    # كل استدعاءات تيليجرام فيها نص مقبول (HTML سليم بدون وسوم ناقصة)
    import re as _re
    bad = [t for t in texts([m for m in log if isinstance(m, (SendMessage, SendPhoto, SendMediaGroup))]) if t and len(_re.findall("<b>", t)) != len(_re.findall("</b>", t))]
    print("UNBALANCED <b>:", len(bad))
    print("\n" + (await services.stats_text())[:200])
    errs = [m for m in log if False]
asyncio.run(main())
