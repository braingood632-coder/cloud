"""الاشتراك الإلزامي عن طريق بوت Cloud (@Cloude3bot)

Cloud يحفظ الاشتراكات في Firestore (مجموعة subscriptions) لكل عضو في كل قروب.
هنا نقرأ نفس البيانات: إذا العضو عنده اشتراك نشط في قروب من قروبات النشر يقدر يضيف إعلان.
- باقة مدة: status=active و endDate بعد الحين.
- باقة عدد إعلانات: status=active و adsLeft > 0، وكل إعلان ينعتمد من هنا يخصم إعلان واحد (نفس منطق Cloud).

يتفعل بس إذا FIREBASE_SERVICE_ACCOUNT موجود (نفس قيمة خدمة Cloud في Render).
"""
import asyncio
import datetime as dt
import json
import logging
import os
import time

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from .config import _bool, config, is_admin

log = logging.getLogger(__name__)

SUB_BOT = (os.getenv("SUB_BOT_USERNAME") or "Cloude3bot").lstrip("@")
_REQUIRED = _bool("SUBSCRIPTION_REQUIRED", True)
_CACHE_TTL = 600

_client = None
_client_failed = False
_cache: dict[tuple[int, int], float] = {}

# للاختبار: دالة بديلة ترجع اشتراكات العضو بدون Firestore
_fake_fetch = None


def _service_account() -> dict | None:
    raw = (os.getenv("FIREBASE_SERVICE_ACCOUNT") or "").strip()
    if not raw:
        return None
    if not raw.startswith("{"):
        with open(raw, encoding="utf-8") as f:
            raw = f.read()
    return json.loads(raw)


def enabled() -> bool:
    if not _REQUIRED:
        return False
    return _fake_fetch is not None or bool((os.getenv("FIREBASE_SERVICE_ACCOUNT") or "").strip())


def _db():
    global _client, _client_failed
    if _client is not None or _client_failed:
        return _client
    try:
        from google.cloud import firestore
        from google.oauth2 import service_account
        info = _service_account()
        creds = service_account.Credentials.from_service_account_info(info)
        project = os.getenv("FIREBASE_PROJECT_ID") or info.get("project_id")
        database = (os.getenv("FIRESTORE_DATABASE") or "").strip() or "(default)"
        _client = firestore.Client(project=project, credentials=creds, database=database)
    except Exception:
        _client_failed = True
        log.exception("تعذر الاتصال بـ Firestore حق Cloud")
    return _client


def _subs_sync(user_id: int, group_id: int) -> list[tuple[object, dict]]:
    from google.cloud.firestore_v1.base_query import FieldFilter
    client = _db()
    if client is None:
        raise RuntimeError("firestore unavailable")
    docs = (client.collection("subscriptions")
            .where(filter=FieldFilter("telegramUserId", "==", user_id))
            .where(filter=FieldFilter("groupId", "==", group_id))
            .where(filter=FieldFilter("status", "==", "active"))
            .stream(timeout=10))
    return [(d.reference, d.to_dict() or {}) for d in docs]


async def _subs(user_id: int, group_id: int) -> list[tuple[object, dict]]:
    if _fake_fetch is not None:
        return _fake_fetch(user_id, group_id)
    return await asyncio.wait_for(asyncio.to_thread(_subs_sync, user_id, group_id), 15)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _time_active(d: dict) -> bool:
    end = d.get("endDate")
    if end is None:
        return False
    if isinstance(end, dt.datetime) and end.tzinfo is None:
        end = end.replace(tzinfo=dt.timezone.utc)
    return end >= _now()


def _ads_left(d: dict) -> int:
    return int(d.get("adsLeft") or 0) if (d.get("planAds") or 0) > 0 else 0


async def groups() -> list[int]:
    """قروبات الاشتراك: SUB_GROUP_IDS إذا محددة، وإلا قروبات النشر المربوطة"""
    raw = (os.getenv("SUB_GROUP_IDS") or "").replace(" ", "")
    if raw:
        return [int(x) for x in raw.split(",") if x]
    from .groups import publish_targets
    ids = await publish_targets()
    return ids or ([config.group_chat_id] if config.group_chat_id else [])


# الاشتراك المشترك في Cloud: القروبات اللي لها نفس bundleId تتشارك الاشتراك،
# فالمشترك في أي قروب منها يقدر يضيف إعلان هنا بعد.
_bundle_cache: dict[int, tuple[float, list[int]]] = {}
_fake_bundles = None  # للاختبار: {group_id: [قروبات الربط المشترك]}


def _bundle_sync(group_id: int) -> list[int]:
    from google.cloud.firestore_v1.base_query import FieldFilter
    client = _db()
    if client is None:
        return [group_id]
    snap = client.collection("groups").document(str(group_id)).get(timeout=10)
    bundle = (snap.to_dict() or {}).get("bundleId") if snap.exists else None
    ids = [group_id]
    if bundle:
        for d in client.collection("groups").where(filter=FieldFilter("bundleId", "==", bundle)).stream(timeout=10):
            try:
                gid = int((d.to_dict() or {}).get("chatId") or d.id)
            except (TypeError, ValueError):
                continue
            if gid not in ids:
                ids.append(gid)
    return ids


async def check_groups() -> list[int]:
    """قروبات النشر + كل قروب يتشارك معها الاشتراك في Cloud"""
    out: list[int] = []
    now = time.monotonic()
    for gid in await groups():
        if _fake_bundles is not None or _fake_fetch is not None:
            ids = (_fake_bundles or {}).get(gid, [gid])
        else:
            cached = _bundle_cache.get(gid)
            if cached and now - cached[0] < _CACHE_TTL:
                ids = cached[1]
            else:
                try:
                    ids = await asyncio.wait_for(asyncio.to_thread(_bundle_sync, gid), 15)
                except Exception as e:  # ما نوقف التحقق بسبب الربط المشترك
                    log.warning("bundle lookup failed: %s", e)
                    ids = [gid]
                _bundle_cache[gid] = (now, ids)
        for i in ids:
            if i not in out:
                out.append(i)
    return out


class CheckFailed(Exception):
    pass


async def status(user_id: int) -> str:
    """'time' اشتراك مدة | 'ads' باقة إعلانات فيها رصيد | 'none' | 'off' (الشرط مو مفعّل أو مشرف)"""
    if not enabled() or is_admin(user_id):
        return "off"
    now = time.monotonic()
    gids = await check_groups()
    for gid in gids:
        if now - _cache.get((user_id, gid), -1e9) < _CACHE_TTL:
            return "time"
    has_ads = False
    try:
        for gid in gids:
            subs = await _subs(user_id, gid)
            if any(_time_active(d) for _, d in subs):
                _cache[(user_id, gid)] = now
                return "time"
            if any(_ads_left(d) > 0 for _, d in subs):
                has_ads = True
    except Exception as e:
        log.warning("subscription check failed: %s", e)
        raise CheckFailed() from e
    return "ads" if has_ads else "none"


async def consume_ad(user_id: int) -> bool:
    """يخصم إعلان من أقدم باقة إعلانات (لما ينعتمد إعلان عضو ما عنده اشتراك مدة)"""
    if not enabled() or is_admin(user_id):
        return True
    try:
        if await status(user_id) == "time":
            return True
        for gid in await check_groups():
            subs = sorted((s for s in await _subs(user_id, gid) if _ads_left(s[1]) > 0),
                          key=lambda s: s[1].get("paidAt") or s[1].get("startDate") or _now())
            for ref, d in subs:
                if _fake_fetch is not None:
                    d["adsLeft"] = _ads_left(d) - 1
                    if d["adsLeft"] <= 0:
                        d["status"] = "expired"
                    return True
                if await asyncio.to_thread(_consume_sync, ref):
                    return True
    except Exception as e:
        log.warning("consume ad failed: %s", e)
    return False


def _consume_sync(ref) -> bool:
    from google.cloud import firestore
    client = _db()

    @firestore.transactional
    def txn(transaction):
        fresh = ref.get(transaction=transaction).to_dict() or {}
        left = int(fresh.get("adsLeft") or 0)
        if fresh.get("status") != "active" or left <= 0:
            return False
        update = {"adsLeft": left - 1, "lastAdAt": _now()}
        if left - 1 <= 0:
            update.update({"status": "expired", "adsUsedUpAt": _now()})
        transaction.update(ref, update)
        return True

    return txn(client.transaction())


async def subscribe_kb() -> InlineKeyboardMarkup:
    gids = await groups()
    url = f"https://t.me/{SUB_BOT}?start=sub_{gids[0]}" if gids else f"https://t.me/{SUB_BOT}"
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="✅ اشترك الآن", url=url)]])


NOT_SUBSCRIBED = (
    "🔒 <b>إضافة الإعلانات للمشتركين فقط</b>\n\n"
    "الاشتراك إلزامي لمنع الأرقام الوهمية والمحتالين.\n"
    f"اشترك من بوت @{SUB_BOT} بالزر تحت، وبعدها ارجع هنا وأضف إعلانك 👇"
)
CHECK_FAILED = "⚠️ ما قدرنا نتحقق من اشتراكك الحين، جرّب بعد دقيقة لو سمحت."


async def guard(message, user_id: int | None = None) -> bool:
    """يرجع True لو مسموح له يضيف إعلان، وإلا يرسل له رسالة الاشتراك"""
    uid = user_id or message.from_user.id
    try:
        st = await status(uid)
    except CheckFailed:
        await message.answer(CHECK_FAILED)
        return False
    if st == "none":
        await message.answer(NOT_SUBSCRIBED, reply_markup=await subscribe_kb())
        return False
    return True
