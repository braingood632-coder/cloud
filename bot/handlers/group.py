"""القروبات: تسجيل القروب لما ينضاف البوت، وتنبيه اللي ينزل إعلان بنفسه إن الإعلان عن طريق البوت"""
import asyncio
import logging
import time

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import ChatMemberUpdatedFilter, JOIN_TRANSITION, LEAVE_TRANSITION
from aiogram.types import ChatMemberUpdated, InlineKeyboardButton, InlineKeyboardMarkup, Message

from ..config import config, is_admin
from ..db import BotGroup, Session
from ..utils import h

log = logging.getLogger(__name__)
router = Router()

_user_last: dict[tuple[int, int], float] = {}
_group_last: dict[int, float] = {}
_admins: dict[int, tuple[float, set[int]]] = {}


def link_kb(chat_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔗 اربطه (نشر + تنبيه)", callback_data=f"grp:link:{chat_id}"),
        InlineKeyboardButton(text="تجاهل", callback_data=f"grp:show:{chat_id}"),
    ]])


async def _register(chat_id: int, title: str | None, active: bool = True) -> tuple[BotGroup, bool]:
    async with Session() as s:
        g = await s.get(BotGroup, chat_id)
        new = g is None
        if new:
            g = BotGroup(chat_id=chat_id, title=title, publish=False, notice=False, active=active)
            s.add(g)
        else:
            if title:
                g.title = title
            g.active = active
        await s.commit()
    return g, new


async def _tell_admins(bot: Bot, text: str, kb=None) -> None:
    targets = [config.review_chat_id] if config.review_chat_id else list(config.admin_ids)
    for chat in targets:
        try:
            await bot.send_message(chat, text, reply_markup=kb)
        except TelegramAPIError:
            pass


@router.my_chat_member(ChatMemberUpdatedFilter(JOIN_TRANSITION))
async def bot_added(event: ChatMemberUpdated, bot: Bot):
    if event.chat.type not in ("group", "supergroup") or event.chat.id == config.review_chat_id:
        return
    g, _ = await _register(event.chat.id, event.chat.title)
    if g.publish or g.notice:
        return
    await _tell_admins(
        bot,
        f"➕ البوت انضاف لقروب <b>{h(event.chat.title)}</b>\n<code>{event.chat.id}</code>\n\n"
        "تبي تربطه؟ الربط ينشر فيه الإعلانات المعتمدة ويشغّل تنبيه «الإعلان عن طريق البوت».",
        link_kb(event.chat.id),
    )


@router.my_chat_member(ChatMemberUpdatedFilter(LEAVE_TRANSITION))
async def bot_removed(event: ChatMemberUpdated, bot: Bot):
    if event.chat.type not in ("group", "supergroup"):
        return
    g, _ = await _register(event.chat.id, event.chat.title, active=False)
    if g.publish or g.notice:
        await _tell_admins(bot, f"➖ البوت طلع من قروب <b>{h(event.chat.title)}</b>، ووقف النشر والتنبيه فيه.")


async def _group_admins(bot: Bot, chat_id: int) -> set[int]:
    cached = _admins.get(chat_id)
    if cached and time.monotonic() - cached[0] < 600:
        return cached[1]
    try:
        ids = {m.user.id for m in await bot.get_chat_administrators(chat_id)}
    except TelegramAPIError:
        ids = set()
    _admins[chat_id] = (time.monotonic(), ids)
    return ids


def notice_text(message: Message) -> str:
    u = message.from_user
    who = f'<a href="tg://user?id={u.id}">{h(u.first_name or "هلا")}</a>'
    return (
        f"👋 هلا {who}\n"
        "الإعلانات في القروب تنزل عن طريق البوت 🤖\n"
        "أضف إعلانك من الزر تحت، تراجعه الإدارة وينشر هنا تلقائياً، "
        "ويوصل تنبيه لكل من يدور على مثله 🔔"
    )


def notice_kb() -> InlineKeyboardMarkup:
    base = f"https://t.me/{config.bot_username}?start="
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🏠 أضف عقارك", url=base + "add_re"),
         InlineKeyboardButton(text="🚗 أضف سيارتك", url=base + "add_car")],
    ])


async def _delete_later(bot: Bot, chat_id: int, mid: int, delay: int) -> None:
    await asyncio.sleep(delay)
    try:
        await bot.delete_message(chat_id, mid)
    except TelegramAPIError:
        pass


# كل رسائل القروبات تنتهي هنا (عدا قروب المراجعة) عشان ما تشغّل أزرار البوت داخل القروب
@router.message(F.chat.type.in_({"group", "supergroup"}), F.chat.id != config.review_chat_id)
async def group_message(message: Message, bot: Bot):
    chat = message.chat
    if message.migrate_to_chat_id:  # القروب تحول لسوبر قروب ورقمه تغير
        async with Session() as s:
            old = await s.get(BotGroup, chat.id)
            if old:
                if await s.get(BotGroup, message.migrate_to_chat_id) is None:
                    s.add(BotGroup(chat_id=message.migrate_to_chat_id, title=old.title,
                                   publish=old.publish, notice=old.notice, active=True))
                old.active = False
                await s.commit()
        return
    async with Session() as s:
        g = await s.get(BotGroup, chat.id)
    if g is None:
        await _register(chat.id, chat.title)
        return
    if not g.active or (chat.title and g.title != chat.title):
        await _register(chat.id, chat.title)
    if not g.notice:
        return
    u = message.from_user
    # نتجاهل: رسائل البوتات، المشرفين المجهولين/القنوات، رسائل النظام، مشرفي البوت ومشرفي القروب
    if u is None or u.is_bot or message.sender_chat is not None or u.id == 777000:
        return
    if not (message.text or message.photo or message.video or message.document or message.caption):
        return
    if message.text and message.text.startswith("/"):
        return
    if is_admin(u.id) or u.id in await _group_admins(bot, chat.id):
        return
    from .. import subscription
    if subscription.enabled():
        # غير المشتركين يتكفل فيهم بوت Cloud (يحذف رسالتهم وينبههم)، التنبيه هنا للمشتركين بس
        try:
            if await subscription.status(u.id) == "none":
                return
        except subscription.CheckFailed:
            return
    now = time.monotonic()
    key = (chat.id, u.id)
    if now - _user_last.get(key, -1e9) < config.notice_user_cooldown:
        return
    if now - _group_last.get(chat.id, -1e9) < config.notice_group_cooldown:
        return
    _user_last[key] = _group_last[chat.id] = now
    try:
        m = await message.reply(notice_text(message), reply_markup=notice_kb(), disable_web_page_preview=True)
    except TelegramAPIError as e:
        log.warning("group notice failed in %s: %s", chat.id, e)
        return
    if config.notice_delete_after > 0:
        asyncio.create_task(_delete_later(bot, chat.id, m.message_id, config.notice_delete_after))
