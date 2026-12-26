import asyncio
from collections import defaultdict
from datetime import datetime
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from .config import config, is_admin
from .db import Session, User


class UserMiddleware(BaseMiddleware):
    """يسجل المستخدم ويمنع المحظورين، ويرتب رسائل كل مستخدم (عشان الصور المتعددة ما تضيع)"""

    def __init__(self) -> None:
        self.locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._seen: dict[int, float] = {}

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        u = getattr(event, "from_user", None)
        if u is None or u.is_bot:
            return await handler(event, data)
        if isinstance(event, Message) and event.chat.type != "private":
            # قروب المراجعة للمشرفين يكمل عادي، وباقي القروبات تروح لمعالج القروبات (التنبيه) بدون تسجيل المستخدم
            if not (config.review_chat_id and event.chat.id == config.review_chat_id):
                if event.chat.type in ("group", "supergroup"):
                    return await handler(event, data)
                return None
            if not is_admin(u.id):
                return None
        now = datetime.utcnow()
        last = self._seen.get(u.id, 0)
        banned = False
        if now.timestamp() - last > 60:  # نحدّث بيانات المستخدم مرة بالدقيقة كحد أقصى
            async with Session() as s:
                db_user = await s.get(User, u.id)
                if db_user is None:
                    db_user = User(id=u.id)
                    s.add(db_user)
                db_user.username = u.username
                db_user.full_name = u.full_name
                db_user.last_seen = now
                banned = db_user.is_banned
                await s.commit()
            self._seen[u.id] = now.timestamp() if not banned else 0
        if banned and not is_admin(u.id):
            if isinstance(event, Message):
                await event.answer("🚫 حسابك موقوف من استخدام البوت. تواصل مع الإدارة.")
            elif isinstance(event, CallbackQuery):
                await event.answer("🚫 حسابك موقوف", show_alert=True)
            return None
        if isinstance(event, Message) and event.text:
            # أي زر من قائمة قسم يحدد القسم الحالي للمستخدم
            from . import constants as C
            from . import sections
            if event.text in C.RE_BUTTONS:
                await sections.set_section(u.id, sections.RE)
            elif event.text in C.CAR_BUTTONS:
                await sections.set_section(u.id, sections.CAR)
        async with self.locks[u.id]:
            return await handler(event, data)


user_mw = UserMiddleware()


def refresh_user(user_id: int) -> None:
    """بعد الحظر/فك الحظر نخلي الوسيط يعيد قراءة حالة المستخدم"""
    user_mw._seen.pop(user_id, None)
