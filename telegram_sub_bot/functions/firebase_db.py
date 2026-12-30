"""
firebase_db.py
--------------
طبقة قاعدة البيانات على Firebase Firestore (بدل SQLite).

المجموعات (Collections):
  owners/{uid}            حسابات أصحاب القروبات (تُنشأ من الموقع عند التسجيل)
  linkCodes/{code}        أكواد ربط مؤقتة يولّدها صاحب القروب من لوحة التحكم
  groups/{chatId}         القروبات المربوطة بالبوت ولمن تتبع
  subscriptions/{invoice} كل اشتراك (فاتورة ميسر) لعضو في قروب معيّن
  payouts/{id}            التحويلات التي حوّلتها أنت لأصحاب القروبات

كل الدوال هنا async وتشغّل عميل Firestore المتزامن داخل thread منفصل حتى
لا توقف البوت.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os
import secrets
import time
from typing import Any, Optional

import firebase_admin
from firebase_admin import auth as fb_auth
from firebase_admin import firestore
from google.cloud.firestore_v1.base_query import FieldFilter

from config import (
    INVOICE_EXPIRY_MINUTES,
    CACHE_TTL_SECONDS,
    LINK_CODE_TTL_MINUTES,
    MULTI_LINK_CODE_TTL_MINUTES,
    PLANS,
    REDEEM_CODE_ALPHABET,
    REDEEM_CODE_LENGTH,
    service_account_info,
    settings,
)

logger = logging.getLogger(__name__)

_db: Optional[firestore.firestore.Client] = None


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def init_firebase() -> None:
    """تهيئة Firebase Admin مرة واحدة لكل نسخة من الدالة (بدون مفاتيح: Cloud Functions توفرها تلقائياً)."""
    global _db
    if _db is not None:
        return

    if not firebase_admin._apps:
        options = {"projectId": settings.FIREBASE_PROJECT_ID} if settings.FIREBASE_PROJECT_ID else None
        sa = service_account_info()
        if sa and not os.getenv("FIRESTORE_EMULATOR_HOST"):
            # خارج Firebase (Render): الدخول بمفتاح Service Account
            from firebase_admin import credentials

            firebase_admin.initialize_app(credentials.Certificate(sa), options=options)
        else:
            firebase_admin.initialize_app(options=options)

    if os.getenv("FIRESTORE_EMULATOR_HOST"):
        # التجربة المحلية على Firebase Emulator
        from google.auth.credentials import AnonymousCredentials
        from google.cloud import firestore as gc_firestore

        _db = gc_firestore.Client(project=settings.FIREBASE_PROJECT_ID, credentials=AnonymousCredentials())
    else:
        _db = firestore.client(database_id=settings.FIRESTORE_DATABASE or None)


def db() -> firestore.firestore.Client:
    if _db is None:
        raise RuntimeError("Firebase لم تتم تهيئته بعد، استدعِ init_firebase() أولاً")
    return _db


async def _run(fn, *args, **kwargs):
    return await asyncio.to_thread(fn, *args, **kwargs)


# ---------------------------------------------------------------------------
# كاش بسيط في الذاكرة لتقليل قراءات Firestore مع كل رسالة في القروب
# ---------------------------------------------------------------------------

class _TTLCache:
    def __init__(self, ttl: float):
        self.ttl = ttl
        self._data: dict[Any, tuple[float, Any]] = {}

    def get(self, key):
        item = self._data.get(key)
        if item is None:
            return None, False
        expires, value = item
        if expires < time.monotonic():
            self._data.pop(key, None)
            return None, False
        return value, True

    def set(self, key, value, ttl: Optional[float] = None):
        self._data[key] = (time.monotonic() + (ttl if ttl is not None else self.ttl), value)

    def pop(self, key):
        self._data.pop(key, None)

    def clear(self):
        self._data.clear()


_group_cache = _TTLCache(CACHE_TTL_SECONDS)
_active_cache = _TTLCache(CACHE_TTL_SECONDS)
_bundle_cache = _TTLCache(CACHE_TTL_SECONDS)  # القروبات المشتركة في نفس الاشتراك


def clear_caches() -> None:
    _group_cache.clear()
    _active_cache.clear()
    _bundle_cache.clear()


# ---------------------------------------------------------------------------
# القروبات وربطها
# ---------------------------------------------------------------------------

def clean_prices(prices) -> dict:
    """أسعار مخصصة لقروب: {plan_key: سعر} — نقبل فقط الباقات المعروفة وأسعاراً منطقية."""
    out = {}
    for key, value in (prices or {}).items():
        try:
            price = float(value)
        except (TypeError, ValueError):
            continue
        if key in PLANS and 1 <= price <= 10000:
            out[key] = round(price, 2)
    return out


MAX_GROUP_PLANS = 6
MAX_PLAN_ADS = 1000


def ads_label(n: int) -> str:
    """«إعلان واحد / إعلانين / 3 إعلانات / 11 إعلان» بالعربي الصحيح."""
    n = int(n)
    if n == 1:
        return "إعلان واحد"
    if n == 2:
        return "إعلانين"
    if 3 <= n <= 10:
        return f"{n} إعلانات"
    return f"{n} إعلان"


def plan_label(plan: dict) -> str:
    """وصف الباقة: عدد الإعلانات لباقات الإعلانات، وإلا المدة بالأيام."""
    if plan.get("ads"):
        return ads_label(plan["ads"])
    return f"{plan['days']} يوم"


def clean_plans(plans) -> list[dict]:
    """
    باقات مخصصة لقروب يحددها الأدمن: [{key, name, days, price}] أو باقة إعلانات [{key, name, ads, price}]
    (باقة الإعلانات بدون مدة: المشترك يكتب عدد رسائل محدد ثم ينتهي اشتراكه).
    نتجاهل أي باقة ناقصة أو قيمها غير منطقية، وبحد أقصى 6 باقات.
    """
    out, seen = [], set()
    for item in (plans or [])[:MAX_GROUP_PLANS]:
        if not isinstance(item, dict):
            continue
        key = "".join(ch for ch in str(item.get("key") or "") if ch.isalnum() or ch == "_")[:20]
        name = str(item.get("name") or "").strip()[:40]
        try:
            price = round(float(item.get("price")), 2)
            ads = int(item["ads"]) if item.get("ads") not in (None, "", 0) else None
            days = None if ads else int(item.get("days"))
        except (TypeError, ValueError):
            continue
        if not key or key in seen or not name or not (1 <= price <= 10000):
            continue
        if ads is not None:
            if not (1 <= ads <= MAX_PLAN_ADS):
                continue
            seen.add(key)
            out.append({"key": key, "name": name, "ads": ads, "price": price})
            continue
        if not (1 <= days <= 3650):
            continue
        seen.add(key)
        out.append({"key": key, "name": name, "days": days, "price": price})
    return out


def group_plans(group: Optional[dict]) -> dict:
    """
    باقات القروب حسب ما حدده الأدمن:
    - باقات مخصصة (plans) إن وُجدت: عددها وأسماؤها ومددها وأسعارها،
    - وإلا الباقات الافتراضية بسعر القروب إن حدّده (prices).
    """
    custom_plans = clean_plans((group or {}).get("plans"))
    if custom_plans:
        return {p["key"]: {"name": p["name"], "days": p.get("days"), "ads": p.get("ads"), "price": p["price"],
                           "label": plan_label(p)} for p in custom_plans}
    custom = clean_prices((group or {}).get("prices"))
    return {key: {**plan, "price": custom.get(key, plan["price"])} for key, plan in PLANS.items()}


LINK_OK = "ok"
LINK_INVALID = "invalid"
LINK_EXPIRED = "expired"
LINK_TAKEN = "taken"  # القروب مربوط بحساب آخر
LINK_NO_OWNER = "no_owner"


def _consume_link_code_sync(code: str, chat_id: int, title: str, telegram_user_id: int) -> tuple[str, Optional[dict]]:
    client = db()
    code_ref = client.collection("linkCodes").document(code)
    group_ref = client.collection("groups").document(str(chat_id))

    @firestore.transactional
    def txn(transaction):
        code_snap = code_ref.get(transaction=transaction)
        if not code_snap.exists:
            return LINK_INVALID, None
        data = code_snap.to_dict()
        owner_uid = data.get("ownerUid")
        created_at = data.get("createdAt")
        # كود لأكثر من قروب (اشتراك واحد للكل) صالح مدة أطول عشان يلحق يضيف البوت لكل القروبات
        max_uses = int(data.get("maxUses") or 1)
        ttl = MULTI_LINK_CODE_TTL_MINUTES if max_uses > 1 else LINK_CODE_TTL_MINUTES
        if created_at is None or utcnow() - created_at > dt.timedelta(minutes=ttl):
            transaction.delete(code_ref)
            return LINK_EXPIRED, None

        owner_snap = client.collection("owners").document(owner_uid).get(transaction=transaction)
        if not owner_snap.exists:
            return LINK_NO_OWNER, None

        group_snap = group_ref.get(transaction=transaction)
        existing = group_snap.to_dict() if group_snap.exists else {}
        # قروب مربوط ونشط بحساب آخر = محجوز. أما المنتهي/المفكوك فيمكن ربطه من جديد
        if existing.get("ownerUid") not in (None, owner_uid) and existing.get("active", True):
            return LINK_TAKEN, None

        now = utcnow()
        minutes = int(data.get("durationMinutes") or 0)
        group_data = {
            **({"prices": clean_prices(data.get("prices"))} if data.get("prices") else {}),
            **({"plans": clean_plans(data.get("plans"))} if clean_plans(data.get("plans")) else {}),
            # مدة الربط: None = بدون حد (يبقى شغالاً حتى يفكه الأدمن)
            "linkExpiresAt": now + dt.timedelta(minutes=minutes) if minutes > 0 else None,
            "linkWarnDays": max(0, min(30, int(data.get("warnDays") or 0))),
            "lastLinkWarnAt": None,
            "ownerUid": owner_uid,
            "ownerName": owner_snap.to_dict().get("name", ""),
            "title": title,
            "chatId": chat_id,
            "linkedAt": now,
            "linkedByTelegramId": telegram_user_id,
            "active": True,
            "remindersEnabled": True,
            "updatedAt": now,
        }
        if not group_snap.exists:
            group_data.update({"blockedMessages": 0, "memberCount": 0})
        if max_uses > 1 and data.get("bundleId"):
            # كل القروبات اللي تنربط بهذا الكود تتشارك الاشتراك
            group_data["bundleId"] = data["bundleId"]
        transaction.set(group_ref, group_data, merge=True)
        used = [int(x) for x in (data.get("usedGroups") or [])]
        if chat_id not in used:
            used.append(chat_id)
        if max_uses > 1 and len(used) < max_uses:
            transaction.update(code_ref, {"usedGroups": used})
        else:
            transaction.delete(code_ref)
        return LINK_OK, {**group_data, "codeUsesLeft": max(0, max_uses - len(used)) if max_uses > 1 else 0}

    return txn(client.transaction())


async def consume_link_code(code: str, chat_id: int, title: str, telegram_user_id: int) -> tuple[str, Optional[dict]]:
    result = await _run(_consume_link_code_sync, code.strip().upper(), chat_id, title, telegram_user_id)
    _group_cache.pop(chat_id)
    if result[0] == LINK_OK and (result[1] or {}).get("bundleId"):
        clear_bundle_cache()
    return result


MAX_MULTI_LINK_GROUPS = 10


def _make_multi_link_code_sync(code: str, groups: int) -> str:
    """الأدمن: يخلي كود الربط يشتغل في عدة قروبات، وكلها باشتراك واحد ونفس الإعدادات."""
    ref = db().collection("linkCodes").document(code)
    snap = ref.get()
    if not snap.exists:
        return "not_found"
    data = snap.to_dict()
    if data.get("usedGroups"):
        return "already_used"
    groups = max(1, min(MAX_MULTI_LINK_GROUPS, int(groups)))
    if groups == 1:
        ref.update({"maxUses": firestore.DELETE_FIELD, "bundleId": firestore.DELETE_FIELD})
        return "ok"
    ref.update({"maxUses": groups, "usedGroups": [], "bundleId": data.get("bundleId") or _new_bundle_id()})
    return "ok"


def _get_group_sync(chat_id: int) -> Optional[dict]:
    snap = db().collection("groups").document(str(chat_id)).get()
    return snap.to_dict() if snap.exists else None


async def get_linked_group(chat_id: int) -> Optional[dict]:
    """يرجع بيانات القروب إذا كان مربوطاً ومفعّلاً، وإلا None."""
    cached, hit = _group_cache.get(chat_id)
    if hit:
        return cached
    data = await _run(_get_group_sync, chat_id)
    if data is not None and not data.get("active", True):
        data = None
    _group_cache.set(chat_id, data)
    return data


async def update_group(chat_id: int, **fields) -> None:
    def _sync():
        ref = db().collection("groups").document(str(chat_id))
        if ref.get().exists:
            ref.update({**fields, "updatedAt": utcnow()})

    await _run(_sync)
    _group_cache.pop(chat_id)


async def increment_blocked_messages(chat_id: int) -> None:
    def _sync():
        db().collection("groups").document(str(chat_id)).update(
            {"blockedMessages": firestore.Increment(1), "lastBlockedAt": utcnow()}
        )

    try:
        await _run(_sync)
    except Exception:
        logger.debug("تعذر تحديث عداد الرسائل المحذوفة للقروب %s", chat_id)


async def groups_expiring_before(when: dt.datetime) -> list[dict]:
    """القروبات التي تنتهي مدة ربطها قبل `when` (استعلام بحقل واحد، بدون فهرس مركّب)."""
    def _sync():
        docs = db().collection("groups").where(filter=FieldFilter("linkExpiresAt", "<=", when)).stream()
        return [d.to_dict() | {"id": d.id} for d in docs if d.to_dict().get("active", True)]

    return await _run(_sync)


async def expire_group_link(chat_id: int) -> None:
    """انتهت مدة الربط: نوقف حماية القروب (يمكن ربطه من جديد بكود)."""
    await update_group(chat_id, active=False, unlinkedAt=utcnow(), unlinkReason="expired", pinnedReminders=[])


async def list_active_groups() -> list[dict]:
    def _sync():
        docs = db().collection("groups").where(filter=FieldFilter("active", "==", True)).stream()
        return [d.to_dict() | {"id": d.id} for d in docs]

    return await _run(_sync)


# ---------------------------------------------------------------------------
# التنبيهات الدورية (تُدار من صفحة «التنبيهات» في لوحة الأدمن)
# notices/{id}: text, everyHours, groups ("all" أو قائمة معرفات), pin, enabled, deleted, kind, until,
#               updatedAt, sent: {groupId: {msg, at, v}}  (sent يكتبه السيرفر فقط)
# ---------------------------------------------------------------------------

async def list_notices() -> list[dict]:
    def _sync():
        return [d.to_dict() | {"id": d.id} for d in db().collection("notices").stream()]

    return await _run(_sync)


async def set_notice_sent(notice_id: str, changes: dict) -> None:
    """changes: {groupId: حالة أو None للحذف} — نعدّل sent فقط حتى ما نلمس تعديلات الأدمن."""
    def _sync():
        sent = {gid: (firestore.DELETE_FIELD if v is None else v) for gid, v in changes.items()}
        db().collection("notices").document(notice_id).set({"sent": sent}, merge=True)

    await _run(_sync)


async def delete_notice(notice_id: str) -> None:
    await _run(lambda: db().collection("notices").document(notice_id).delete())


async def seed_notices_once(notices: list[dict]) -> bool:
    """يضيف التنبيهات القديمة للصفحة مرة وحدة بس (لو الأدمن حذفها بعدين ما ترجع)."""
    def _sync():
        client = db()
        marker = client.collection("meta").document("notices")
        if marker.get().exists:
            return False
        batch = client.batch()
        for n in notices:
            nid = n.pop("id")
            batch.set(client.collection("notices").document(nid), n)
        batch.set(marker, {"seededAt": utcnow()})
        batch.commit()
        return True

    return await _run(_sync)


async def get_group_fresh(chat_id: int) -> Optional[dict]:
    return await _run(_get_group_sync, chat_id)


async def migrate_group(old_chat_id: int, new_chat_id: int) -> None:
    """عند تحويل القروب العادي إلى Supergroup يتغير الـ ID: ننقل البيانات."""

    def _sync():
        client = db()
        old_ref = client.collection("groups").document(str(old_chat_id))
        snap = old_ref.get()
        if not snap.exists:
            return
        data = snap.to_dict()
        data["chatId"] = new_chat_id
        data["migratedFrom"] = old_chat_id
        client.collection("groups").document(str(new_chat_id)).set(data)
        old_ref.delete()

        batch = client.batch()
        count = 0
        for sub in client.collection("subscriptions").where(filter=FieldFilter("groupId", "==", old_chat_id)).stream():
            batch.update(sub.reference, {"groupId": new_chat_id})
            count += 1
            if count % 400 == 0:
                batch.commit()
                batch = client.batch()
        batch.commit()

    await _run(_sync)
    _group_cache.pop(old_chat_id)
    _group_cache.pop(new_chat_id)
    _active_cache.clear()



# ---------------------------------------------------------------------------
# الاشتراك المشترك: قروبات مربوطة ببعض باشتراك واحد
# groups/{chatId}.bundleId: كل القروبات اللي لها نفس bundleId تتشارك الاشتراكات،
# فالعضو اللي اشترك في أي قروب منها يكتب في الباقي بدون اشتراك ثاني.
# ---------------------------------------------------------------------------


SHARE_OK = "ok"
SHARE_INVALID = "invalid"
SHARE_EXPIRED = "expired"
SHARE_SAME = "same"
SHARE_OTHER_OWNER = "other_owner"
SHARE_NOT_LINKED = "not_linked"
SHARE_NOT_ALLOWED = "not_allowed"
MAX_BUNDLE_GROUPS = 20


def _new_bundle_id() -> str:
    return "b" + secrets.token_hex(6)


def _bundle_members_sync(bundle_id: str) -> list[dict]:
    docs = db().collection("groups").where(filter=FieldFilter("bundleId", "==", bundle_id)).stream()
    return [d.to_dict() | {"id": d.id} for d in docs]


def _bundle_group_ids_sync(group_id: int) -> list[int]:
    """كل القروبات اللي تتشارك الاشتراك مع هذا القروب (هو أولهم). بدون ربط مشترك = [هو بس]."""
    group_id = int(group_id)
    cached, hit = _bundle_cache.get(group_id)
    if hit:
        return cached
    snap = db().collection("groups").document(str(group_id)).get()
    bundle_id = (snap.to_dict() or {}).get("bundleId") if snap.exists else None
    ids = [group_id]
    if bundle_id:
        for g in _bundle_members_sync(bundle_id):
            try:
                gid = int(g.get("chatId") or g["id"])
            except (TypeError, ValueError):
                continue
            if gid not in ids:
                ids.append(gid)
    _bundle_cache.set(group_id, ids)
    return ids


async def bundle_group_ids(group_id: int) -> list[int]:
    return await _run(_bundle_group_ids_sync, group_id)


async def bundle_members(group_id: int) -> list[dict]:
    """بيانات القروبات المشتركة مع هذا القروب (بدونه)."""
    def _sync():
        snap = db().collection("groups").document(str(int(group_id))).get()
        bundle_id = (snap.to_dict() or {}).get("bundleId") if snap.exists else None
        if not bundle_id:
            return []
        return [g for g in _bundle_members_sync(bundle_id) if str(g["id"]) != str(int(group_id))]

    return await _run(_sync)


def clear_bundle_cache() -> None:
    _bundle_cache.clear()
    _active_cache.clear()
    _group_cache.clear()


def _set_bundle_sync(group_ids: list[int]) -> tuple[str, Optional[str]]:
    """
    يجمع القروبات في ربط مشترك واحد. لو أحدها داخل ربط مشترك من قبل، ينضم الباقي له
    (وأي ربط ثاني يندمج فيه). يرجع (SHARE_OK, bundleId) أو (خطأ, None).
    """
    client = db()
    ids = []
    for gid in group_ids:
        gid = int(gid)
        if gid not in ids:
            ids.append(gid)
    if len(ids) < 2:
        return SHARE_SAME, None
    snaps = {gid: client.collection("groups").document(str(gid)).get() for gid in ids}
    if any(not s.exists for s in snaps.values()):
        return SHARE_NOT_LINKED, None
    existing = [s.to_dict().get("bundleId") for s in snaps.values() if s.to_dict().get("bundleId")]
    bundle_id = existing[0] if existing else _new_bundle_id()
    # كل أعضاء الروابط القديمة ينضمون للربط الجديد
    to_update = set(ids)
    for old in set(existing):
        for g in _bundle_members_sync(old):
            to_update.add(int(g.get("chatId") or g["id"]))
    if len(to_update) > MAX_BUNDLE_GROUPS:
        return SHARE_NOT_ALLOWED, None
    now = utcnow()
    batch = client.batch()
    for gid in to_update:
        batch.update(client.collection("groups").document(str(gid)), {"bundleId": bundle_id, "updatedAt": now})
    batch.commit()
    return SHARE_OK, bundle_id


async def set_bundle(group_ids: list[int]) -> tuple[str, Optional[str]]:
    result = await _run(_set_bundle_sync, group_ids)
    clear_bundle_cache()
    return result


def _leave_bundle_sync(group_id: int) -> bool:
    """يفصل القروب عن الاشتراك المشترك. لو بقى قروب واحد بس في الربط، ينفصل هو بعد."""
    client = db()
    ref = client.collection("groups").document(str(int(group_id)))
    snap = ref.get()
    bundle_id = (snap.to_dict() or {}).get("bundleId") if snap.exists else None
    if not bundle_id:
        return False
    now = utcnow()
    ref.update({"bundleId": firestore.DELETE_FIELD, "updatedAt": now})
    rest = [g for g in _bundle_members_sync(bundle_id) if str(g["id"]) != str(int(group_id))]
    if len(rest) == 1:
        client.collection("groups").document(str(rest[0]["id"])).update(
            {"bundleId": firestore.DELETE_FIELD, "updatedAt": now})
    return True


async def leave_bundle(group_id: int) -> bool:
    result = await _run(_leave_bundle_sync, group_id)
    clear_bundle_cache()
    return result


def _save_bundle_sync(bundle_id: Optional[str], group_ids: list[int]) -> tuple[str, Optional[str]]:
    """
    من لوحة الأدمن: يخلي الربط المشترك فيه هذي القروبات بالضبط.
    القروب اللي انشال من القائمة ينفصل، واللي كان في ربط ثاني ينتقل لهذا.
    أقل من قروبين = يُلغى الربط كله.
    """
    client = db()
    ids = []
    for gid in group_ids or []:
        gid = int(gid)
        if gid not in ids:
            ids.append(gid)
    if len(ids) > MAX_BUNDLE_GROUPS:
        return SHARE_NOT_ALLOWED, None
    for gid in ids:
        if not client.collection("groups").document(str(gid)).get().exists:
            return SHARE_NOT_LINKED, None
    bundle_id = bundle_id or _new_bundle_id()
    if not bundle_id.isalnum() or len(bundle_id) > 40:
        return SHARE_INVALID, None
    now = utcnow()
    batch = client.batch()
    keep = set(ids) if len(ids) >= 2 else set()
    touched_bundles = set()
    for g in _bundle_members_sync(bundle_id):
        gid = int(g.get("chatId") or g["id"])
        if gid not in keep:
            batch.update(client.collection("groups").document(g["id"]), {"bundleId": firestore.DELETE_FIELD, "updatedAt": now})
    for gid in keep:
        snap = client.collection("groups").document(str(gid)).get()
        old = (snap.to_dict() or {}).get("bundleId")
        if old and old != bundle_id:
            touched_bundles.add(old)
        batch.update(snap.reference, {"bundleId": bundle_id, "updatedAt": now})
    batch.commit()
    # ربط قديم بقى فيه قروب واحد بس بعد النقل: ينفصل هو بعد
    for old in touched_bundles:
        rest = _bundle_members_sync(old)
        if len(rest) == 1:
            client.collection("groups").document(rest[0]["id"]).update({"bundleId": firestore.DELETE_FIELD, "updatedAt": now})
    return SHARE_OK, (bundle_id if keep else None)


async def save_bundle(bundle_id: Optional[str], group_ids: list[int]) -> tuple[str, Optional[str]]:
    result = await _run(_save_bundle_sync, bundle_id, group_ids)
    clear_bundle_cache()
    return result


async def create_share_code(group_id: int, telegram_user_id: int, owner_uid: str) -> str:
    """كود مؤقت لربط قروب ثاني بنفس الاشتراك: يُكتب /share الكود داخل القروب الثاني."""
    code = "".join(secrets.choice(REDEEM_CODE_ALPHABET) for _ in range(6))

    def _sync():
        db().collection("shareCodes").document(code).set({
            "groupId": int(group_id), "createdBy": int(telegram_user_id),
            "ownerUid": owner_uid or "", "createdAt": utcnow(),
        })

    await _run(_sync)
    return code


async def use_share_code(code: str, group_id: int, telegram_user_id: int, owner_uid: str,
                         is_platform_owner: bool) -> tuple[str, Optional[dict]]:
    """
    يربط القروب الحالي بالقروب اللي ولّد الكود. شروط الأمان:
    نفس الشخص اللي ولّد الكود، وخلال مدة الكود، والقروبين لنفس صاحب الحساب (إلا مالك المنصة).
    """
    code = normalize_redeem_code(code)

    def _sync():
        ref = db().collection("shareCodes").document(code)
        snap = ref.get()
        if not snap.exists:
            return SHARE_INVALID, None
        data = snap.to_dict()
        created = data.get("createdAt")
        if created is None or utcnow() - created > dt.timedelta(minutes=LINK_CODE_TTL_MINUTES):
            ref.delete()
            return SHARE_EXPIRED, None
        if int(data.get("createdBy") or 0) != int(telegram_user_id) and not is_platform_owner:
            return SHARE_NOT_ALLOWED, None
        if int(data.get("groupId") or 0) == int(group_id):
            return SHARE_SAME, None
        if not is_platform_owner and (data.get("ownerUid") or "") != (owner_uid or ""):
            return SHARE_OTHER_OWNER, None
        ref.delete()
        return SHARE_OK, data

    status, data = await _run(_sync)
    if status != SHARE_OK:
        return status, None
    status, bundle_id = await set_bundle([int(data["groupId"]), int(group_id)])
    return status, ({"bundleId": bundle_id, "fromGroupId": int(data["groupId"])} if status == SHARE_OK else None)


# ---------------------------------------------------------------------------
# الاشتراكات
# ---------------------------------------------------------------------------

def _active_subs_sync(telegram_user_id: int, group_id: int) -> list:
    """اشتراكات العضو النشطة في هذا القروب، أو في أي قروب يتشارك معه الاشتراك."""
    ids = _bundle_group_ids_sync(group_id)
    query = db().collection("subscriptions").where(filter=FieldFilter("telegramUserId", "==", telegram_user_id))
    if len(ids) == 1:
        query = query.where(filter=FieldFilter("groupId", "==", ids[0]))
    docs = query.where(filter=FieldFilter("status", "==", "active")).stream()
    if len(ids) == 1:
        return list(docs)
    allowed = {int(i) for i in ids}
    out = []
    for d in docs:
        try:
            if int(d.to_dict().get("groupId") or 0) in allowed:
                out.append(d)
        except (TypeError, ValueError):
            continue
    return out


def _active_end_date_sync(telegram_user_id: int, group_id: int) -> Optional[dt.datetime]:
    docs = _active_subs_sync(telegram_user_id, group_id)
    now = utcnow()
    best = None
    for d in docs:
        end = d.to_dict().get("endDate")
        if end and end >= now and (best is None or end > best):
            best = end
    return best


async def get_active_end_date(telegram_user_id: int, group_id: int) -> Optional[dt.datetime]:
    return await _run(_active_end_date_sync, telegram_user_id, group_id)


async def is_user_active(telegram_user_id: int, group_id: int) -> bool:
    key = (telegram_user_id, group_id)
    cached, hit = _active_cache.get(key)
    if hit:
        return cached
    end = await get_active_end_date(telegram_user_id, group_id)
    active = end is not None
    # نخزّن "مشترك" فقط. "غير مشترك" لا يُخزَّن أبداً: التفعيل يحدث في دالة أخرى
    # (Webhook ميسر) فلا يمكنها مسح كاش هذه النسخة، والعضو يجب أن يُفتح له القروب فور الدفع.
    if active:
        _active_cache.set(key, True)
    return active


def _ad_subs_sync(telegram_user_id: int, group_id: int) -> list:
    docs = _active_subs_sync(telegram_user_id, group_id)
    subs = [d for d in docs if (d.to_dict().get("planAds") or 0) > 0 and (d.to_dict().get("adsLeft") or 0) > 0]
    return sorted(subs, key=lambda d: d.to_dict().get("paidAt") or d.to_dict().get("startDate") or utcnow())


def _consume_ad_sync(telegram_user_id: int, group_id: int) -> tuple[bool, int]:
    """
    يخصم إعلاناً واحداً من أقدم باقة إعلانات نشطة للعضو في هذا القروب.
    يرجع (انخصم؟، الرصيد الباقي في كل باقاته). لما يصير رصيد الباقة صفر تنتهي (status=expired).
    """
    client = db()
    for snap in _ad_subs_sync(telegram_user_id, group_id):
        ref = snap.reference

        @firestore.transactional
        def txn(transaction):
            fresh = ref.get(transaction=transaction).to_dict() or {}
            left = int(fresh.get("adsLeft") or 0)
            if fresh.get("status") != "active" or left <= 0:
                return False
            update = {"adsLeft": left - 1, "lastAdAt": utcnow()}
            if left - 1 <= 0:
                update.update({"status": "expired", "adsUsedUpAt": utcnow()})
            transaction.update(ref, update)
            return True

        if txn(client.transaction()):
            remaining = sum(int(d.to_dict().get("adsLeft") or 0) for d in _ad_subs_sync(telegram_user_id, group_id))
            return True, remaining
    return False, 0


async def consume_ad(telegram_user_id: int, group_id: int) -> tuple[bool, int]:
    return await _run(_consume_ad_sync, telegram_user_id, group_id)


def compute_shares(amount: float) -> tuple[float, float]:
    """يرجع (حصة صاحب القروب، عمولة المنصة)."""
    commission = round(amount * settings.PLATFORM_COMMISSION_PERCENT / 100.0, 2)
    return round(amount - commission, 2), commission


async def create_pending_subscription(
    invoice_id: str,
    telegram_user: dict,
    group: dict,
    group_id: int,
    plan_key: str,
) -> None:
    plan = group_plans(group)[plan_key]  # بسعر القروب
    owner_share, commission = compute_shares(plan["price"])

    def _sync():
        db().collection("subscriptions").document(invoice_id).set(
            {
                "invoiceId": invoice_id,
                "telegramUserId": telegram_user["id"],
                "telegramName": telegram_user.get("name", ""),
                "telegramUsername": telegram_user.get("username") or "",
                "groupId": group_id,
                "groupTitle": group.get("title", ""),
                "ownerUid": group["ownerUid"],
                "planKey": plan_key,
                "planName": plan["name"],
                "planDays": plan.get("days"),
                "planAds": plan.get("ads"),
                "amount": plan["price"],
                "ownerShare": owner_share,
                "commission": commission,
                "status": "pending",
                "createdAt": utcnow(),
            }
        )

    await _run(_sync)


async def get_subscription(invoice_id: str) -> Optional[dict]:
    def _sync():
        snap = db().collection("subscriptions").document(invoice_id).get()
        return snap.to_dict() if snap.exists else None

    return await _run(_sync)


def _activate_sync(invoice_id: str, payment_id: Optional[str], phone: Optional[str]) -> tuple[str, Optional[dict]]:
    client = db()
    ref = client.collection("subscriptions").document(invoice_id)
    snap = ref.get()
    if not snap.exists:
        return "not_found", None
    data = snap.to_dict()
    if data.get("status") == "active" or data.get("status") == "expired":
        return "already", data

    now = utcnow()
    ads = int(data.get("planAds") or 0)
    if ads:
        # باقة إعلانات: بدون مدة، تنتهي لما يخلص رصيد الإعلانات
        start, end = now, None
    else:
        # التجديد: لو عنده اشتراك نشط في نفس القروب نكمّل من تاريخ انتهائه
        current_end = _active_end_date_sync(data["telegramUserId"], data["groupId"])
        start = current_end if current_end and current_end > now else now
        end = start + dt.timedelta(days=int(data.get("planDays") or PLANS.get(data["planKey"], {}).get("days", 30)))

    @firestore.transactional
    def txn(transaction):
        fresh = ref.get(transaction=transaction).to_dict()
        if fresh.get("status") != "pending" and fresh.get("status") != "canceled":
            return "already", fresh
        update = {"status": "active", "startDate": start, "endDate": end, "paidAt": now}
        if ads:
            update["adsLeft"] = ads
        if payment_id:
            update["paymentId"] = payment_id
        if phone:
            update["phone"] = phone
        transaction.update(ref, update)
        return "ok", fresh | update

    return txn(client.transaction())


async def activate_subscription(invoice_id: str, payment_id: Optional[str] = None, phone: Optional[str] = None):
    status, data = await _run(_activate_sync, invoice_id, payment_id, phone)
    if data:
        _active_cache.pop((data["telegramUserId"], data["groupId"]))
    return status, data


async def expire_outdated_subscriptions() -> list[dict]:
    def _sync():
        client = db()
        now = utcnow()
        expired = []
        for d in client.collection("subscriptions").where(filter=FieldFilter("status", "==", "active")).stream():
            data = d.to_dict()
            if data.get("endDate") and data["endDate"] < now:
                d.reference.update({"status": "expired"})
                expired.append(data)
        return expired

    expired = await _run(_sync)
    if expired:
        # الاشتراك المنتهي ممكن يكون مخزّن «مشترك» في كاش قروبات الاشتراك المشترك
        _active_cache.clear()
    return expired


async def cancel_unpaid(now: Optional[dt.datetime] = None) -> int:
    """
    يلغي كل فاتورة لم تُدفع بعد انتهاء مهلة الدفع (30 دقيقة) حتى لا تبقى «بانتظار الدفع» في اللوحات.
    لو دفع العضو لاحقاً (نادراً، مثلاً تأخر إشعار ميسر) يتفعّل اشتراكه عادي لأن التفعيل يقبل الملغاة.
    """
    def _sync():
        client = db()
        cutoff = (now or utcnow()) - dt.timedelta(minutes=INVOICE_EXPIRY_MINUTES)
        count = 0
        for col in ("subscriptions", "codeOrders"):
            for d in client.collection(col).where(filter=FieldFilter("status", "==", "pending")).stream():
                created = d.to_dict().get("createdAt")
                if created and created < cutoff:
                    d.reference.update({"status": "canceled", "canceledAt": utcnow()})
                    count += 1
        return count

    return await _run(_sync)


async def active_subscription_dates(group_id: Optional[int] = None) -> list[tuple[dt.datetime, dt.datetime]]:
    """(بداية، نهاية) لكل اشتراك نشط — للملفات العامة (تواريخ فقط بدون أي بيانات شخصية)."""
    def _sync():
        now = utcnow()
        out = []
        for d in db().collection("subscriptions").where(filter=FieldFilter("status", "==", "active")).stream():
            s = d.to_dict()
            if group_id is not None and int(s.get("groupId") or 0) != group_id:
                continue
            if s.get("endDate") and s["endDate"] >= now:
                out.append((s.get("startDate") or s.get("paidAt") or s["endDate"], s["endDate"]))
        return out

    return await _run(_sync)


async def list_user_active_subscriptions(telegram_user_id: int) -> list[dict]:
    def _sync():
        now = utcnow()
        docs = (
            db()
            .collection("subscriptions")
            .where(filter=FieldFilter("telegramUserId", "==", telegram_user_id))
            .where(filter=FieldFilter("status", "==", "active"))
            .stream()
        )
        return [d.to_dict() for d in docs if (d.to_dict().get("endDate") or now) >= now]

    return await _run(_sync)


# ---------------------------------------------------------------------------
# الشراء من البوت مباشرة (بدون قروب): طلب دفع (codeOrders) -> بعد الدفع كود (redeemCodes)
# الكود يُكتب داخل أي قروب مربوط فيتفعّل الاشتراك بمدة الباقة. كل كود يُستخدم مرة واحدة،
# وكل عملية دفع لها كود جديد مختلف.
# ---------------------------------------------------------------------------

ORDER_PENDING = "pending"
ORDER_PAID = "paid"
ORDER_REDEEMED = "redeemed"

REDEEM_OK = "ok"
REDEEM_INVALID = "invalid"
REDEEM_USED = "used"
REDEEM_NO_GROUP = "no_group"


def normalize_redeem_code(text: str) -> str:
    return "".join(ch for ch in (text or "").upper() if ch.isalnum())


def looks_like_redeem_code(text: str) -> bool:
    raw = (text or "").strip()
    if not raw or len(raw) > 20:
        return False
    code = normalize_redeem_code(raw)
    return len(code) == REDEEM_CODE_LENGTH and all(ch in REDEEM_CODE_ALPHABET for ch in code)


def format_redeem_code(code: str) -> str:
    return f"{code[:4]}-{code[4:]}"


async def create_code_order(invoice_id: str, telegram_user: dict, plan_key: str) -> None:
    plan = PLANS[plan_key]

    def _sync():
        db().collection("codeOrders").document(invoice_id).set(
            {
                "invoiceId": invoice_id,
                "buyerTelegramId": telegram_user["id"],
                "buyerName": telegram_user.get("name", ""),
                "buyerUsername": telegram_user.get("username") or "",
                "planKey": plan_key,
                "planName": plan["name"],
                "planDays": plan["days"],
                "amount": plan["price"],
                "status": ORDER_PENDING,
                "createdAt": utcnow(),
            }
        )

    await _run(_sync)


async def get_code_order(invoice_id: str) -> Optional[dict]:
    def _sync():
        snap = db().collection("codeOrders").document(invoice_id).get()
        return snap.to_dict() if snap.exists else None

    return await _run(_sync)


def _new_code() -> str:
    return "".join(secrets.choice(REDEEM_CODE_ALPHABET) for _ in range(REDEEM_CODE_LENGTH))


def _mark_code_order_paid_sync(invoice_id: str, payment_id: Optional[str]) -> tuple[str, Optional[dict]]:
    """يعلّم الطلب مدفوعاً ويولّد له كوداً فريداً واحداً. يرجع ('new'|'already', الطلب)."""
    client = db()
    order_ref = client.collection("codeOrders").document(invoice_id)

    for _ in range(5):  # احتمال تكرار الكود ضئيل جداً، نعيد المحاولة احتياطاً
        code = _new_code()
        code_ref = client.collection("redeemCodes").document(code)

        @firestore.transactional
        def txn(transaction):
            snap = order_ref.get(transaction=transaction)
            if not snap.exists:
                return "missing", None
            data = snap.to_dict()
            if data.get("code"):
                return "already", data
            if code_ref.get(transaction=transaction).exists:
                return "retry", None
            now = utcnow()
            update = {"status": ORDER_PAID, "code": code, "paidAt": now}
            if payment_id:
                update["paymentId"] = payment_id
            transaction.update(order_ref, update)
            transaction.set(code_ref, {"invoiceId": invoice_id, "used": False, "createdAt": now})
            return "new", data | update

        status, data = txn(client.transaction())
        if status != "retry":
            return status, data
    raise RuntimeError("تعذر توليد كود فريد")


async def mark_code_order_paid(invoice_id: str, payment_id: Optional[str] = None) -> tuple[str, Optional[dict]]:
    return await _run(_mark_code_order_paid_sync, invoice_id, payment_id)


def _redeem_gift_sync(client, code: str, code_ref, code_data: dict, telegram_user: dict, group_id: int, group: dict):
    """
    كود اشتراك مؤقت يولّده الأدمن من الموقع (مجاني): يُستخدم مرة واحدة في أي قروب مربوط،
    ويعطي العضو اشتراكاً بالمدة المحددة فلا تُحذف رسائله حتى تنتهي.
    """
    days = max(1, min(3650, int(code_data.get("days") or 1)))
    tg_id = int(telegram_user["id"])
    current_end = _active_end_date_sync(tg_id, group_id)
    now = utcnow()
    start = current_end if current_end and current_end > now else now
    end = start + dt.timedelta(days=days)
    sub_ref = client.collection("subscriptions").document(f"gift_{code}")

    @firestore.transactional
    def txn(transaction):
        fresh = code_ref.get(transaction=transaction).to_dict()
        if fresh.get("used"):
            return REDEEM_USED, None
        sub = {
            "invoiceId": f"gift_{code}",
            "telegramUserId": tg_id,
            "telegramName": telegram_user.get("name", ""),
            "telegramUsername": telegram_user.get("username") or "",
            "groupId": group_id,
            "groupTitle": group.get("title", ""),
            "ownerUid": group["ownerUid"],
            "planKey": "gift",
            "planName": f"كود مجاني ({days} يوم)",
            "planDays": days,
            "amount": 0.0,
            "ownerShare": 0.0,
            "commission": 0.0,
            "status": "active",
            "source": "gift",
            "redeemCode": code,
            "createdAt": now,
            "paidAt": now,
            "startDate": start,
            "endDate": end,
        }
        transaction.set(sub_ref, sub)
        transaction.update(code_ref, {"used": True, "usedBy": tg_id, "usedAt": now, "groupId": group_id,
                                      "usedByName": telegram_user.get("name", ""), "groupTitle": group.get("title", "")})
        return REDEEM_OK, sub

    return txn(client.transaction())


def _redeem_code_sync(code: str, telegram_user: dict, group_id: int) -> tuple[str, Optional[dict]]:
    client = db()
    code_ref = client.collection("redeemCodes").document(code)
    code_snap = code_ref.get()
    if not code_snap.exists:
        return REDEEM_INVALID, None
    if code_snap.to_dict().get("used"):
        return REDEEM_USED, None

    group_snap = client.collection("groups").document(str(group_id)).get()
    group = group_snap.to_dict() if group_snap.exists else None
    if group is None or not group.get("active", True):
        return REDEEM_NO_GROUP, None

    if code_snap.to_dict().get("kind") == "gift":
        return _redeem_gift_sync(client, code, code_ref, code_snap.to_dict(), telegram_user, int(group_id), group)

    invoice_id = code_snap.to_dict()["invoiceId"]
    order_ref = client.collection("codeOrders").document(invoice_id)
    order = order_ref.get().to_dict() or {}

    tg_id = int(telegram_user["id"])
    current_end = _active_end_date_sync(tg_id, int(group_id))
    now = utcnow()
    start = current_end if current_end and current_end > now else now
    end = start + dt.timedelta(days=int(order.get("planDays") or PLANS.get(order.get("planKey"), {}).get("days", 30)))
    owner_share, commission = compute_shares(float(order["amount"]))
    sub_ref = client.collection("subscriptions").document(invoice_id)

    @firestore.transactional
    def txn(transaction):
        fresh = code_ref.get(transaction=transaction).to_dict()
        if fresh.get("used"):
            return REDEEM_USED, None
        sub = {
            "invoiceId": invoice_id,
            "telegramUserId": tg_id,
            "telegramName": telegram_user.get("name", ""),
            "telegramUsername": telegram_user.get("username") or "",
            "groupId": int(group_id),
            "groupTitle": group.get("title", ""),
            "ownerUid": group["ownerUid"],
            "planKey": order.get("planKey"),
            "planName": order.get("planName"),
            "planDays": order.get("planDays"),
            "amount": order["amount"],
            "ownerShare": owner_share,
            "commission": commission,
            "status": "active",
            "source": "code",
            "redeemCode": code,
            "buyerTelegramId": order.get("buyerTelegramId"),
            "createdAt": order.get("createdAt") or now,
            "paidAt": order.get("paidAt") or now,
            "startDate": start,
            "endDate": end,
        }
        if order.get("paymentId"):
            sub["paymentId"] = order["paymentId"]
        transaction.set(sub_ref, sub)
        transaction.update(code_ref, {"used": True, "usedBy": tg_id, "usedAt": now, "groupId": int(group_id)})
        transaction.update(order_ref, {"status": ORDER_REDEEMED, "redeemedBy": tg_id, "redeemedAt": now})
        return REDEEM_OK, sub

    return txn(client.transaction())


async def redeem_code(code: str, telegram_user: dict, group_id: int) -> tuple[str, Optional[dict]]:
    status, data = await _run(_redeem_code_sync, normalize_redeem_code(code), telegram_user, group_id)
    if status == REDEEM_OK and data:
        _active_cache.pop((data["telegramUserId"], data["groupId"]))
    return status, data


# ---------------------------------------------------------------------------
# الأدمن
# ---------------------------------------------------------------------------

async def sync_admin_roles() -> None:
    """يعطي صلاحية admin للحسابات المسجلة بالإيميلات الموجودة في ADMIN_EMAILS."""
    if not settings.ADMIN_EMAILS:
        return

    def _sync():
        for email in settings.ADMIN_EMAILS:
            try:
                user = fb_auth.get_user_by_email(email)
            except fb_auth.UserNotFoundError:
                continue
            except Exception:
                logger.exception("تعذر جلب حساب الأدمن %s", email)
                continue
            if not user.email_verified:
                continue  # حتى لا يسجّل أحد بإيميلك قبلك ويأخذ صلاحية الأدمن
            ref = db().collection("owners").document(user.uid)
            snap = ref.get()
            if snap.exists and snap.to_dict().get("role") != "admin":
                ref.update({"role": "admin"})
                logger.info("تم منح صلاحية الأدمن للحساب %s", email)

    await _run(_sync)


# ---------------------------------------------------------------------------
# حذف تنبيهات "يجب الاشتراك" لاحقاً (احتياط إذا تعذر استخدام Cloud Tasks)
# ---------------------------------------------------------------------------

async def add_pending_delete(chat_id: int, message_id: int, delete_at: dt.datetime) -> None:
    def _sync():
        db().collection("pendingDeletes").document(f"{chat_id}_{message_id}").set(
            {"chatId": chat_id, "messageId": message_id, "deleteAt": delete_at}
        )

    await _run(_sync)


async def remove_pending_delete(chat_id: int, message_id: int) -> None:
    await _run(lambda: db().collection("pendingDeletes").document(f"{chat_id}_{message_id}").delete())


async def pop_due_deletes(chat_id: Optional[int] = None) -> list[dict]:
    """يرجع التنبيهات التي حان وقت حذفها ويزيلها من السجل."""

    def _sync():
        now = utcnow()
        q = db().collection("pendingDeletes")
        if chat_id is not None:
            q = q.where(filter=FieldFilter("chatId", "==", chat_id))
        due = []
        for d in q.stream():
            data = d.to_dict()
            if data.get("deleteAt") and data["deleteAt"] <= now:
                due.append(data)
                d.reference.delete()
        return due

    return await _run(_sync)
