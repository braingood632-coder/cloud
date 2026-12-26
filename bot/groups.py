"""القروبات المربوطة: النشر في كل قروب مربوط، وحذف وتثبيت رسائل الإعلان"""
import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InputMediaPhoto
from sqlalchemy import select

from .config import config
from .db import BotGroup, Session

log = logging.getLogger(__name__)


async def ensure_default_group() -> None:
    """قروب GROUP_CHAT_ID القديم يبقى مربوط مثل ما كان (أول مرة فقط، بعدها التحكم من اللوحة)"""
    if not config.group_chat_id:
        return
    async with Session() as s:
        if await s.get(BotGroup, config.group_chat_id) is None:
            s.add(BotGroup(chat_id=config.group_chat_id, publish=True, notice=True, active=True))
            await s.commit()


async def publish_targets() -> list[int]:
    async with Session() as s:
        q = select(BotGroup.chat_id).where(BotGroup.publish.is_(True), BotGroup.active.is_(True))
        return list((await s.execute(q)).scalars())


def pairs(ids) -> list[tuple[int, int]]:
    """group_message_ids: القديم أرقام رسائل في GROUP_CHAT_ID، والجديد [رقم القروب، رقم الرسالة]"""
    out = []
    for x in ids or []:
        if isinstance(x, (list, tuple)) and len(x) == 2:
            out.append((int(x[0]), int(x[1])))
        elif isinstance(x, int) and config.group_chat_id:
            out.append((config.group_chat_id, x))
    return out


def first_per_chat(ids) -> list[tuple[int, int]]:
    seen, out = set(), []
    for chat, mid in pairs(ids):
        if chat not in seen:
            seen.add(chat)
            out.append((chat, mid))
    return out


async def post_listing(bot: Bot, text: str, photos: list) -> list[list[int]]:
    """ينشر الإعلان في كل القروبات المربوطة ويرجع [[قروب، رسالة], ...]"""
    out: list[list[int]] = []
    for chat in await publish_targets():
        try:
            if photos:
                if len(photos) == 1:
                    m = await bot.send_photo(chat, photos[0]["id"], caption=text)
                    out.append([chat, m.message_id])
                else:
                    media = [InputMediaPhoto(media=x["id"], caption=text if i == 0 else None)
                             for i, x in enumerate(photos[:10])]
                    for m in await bot.send_media_group(chat, media):
                        out.append([chat, m.message_id])
            else:
                m = await bot.send_message(chat, text, disable_web_page_preview=True)
                out.append([chat, m.message_id])
        except TelegramAPIError as e:
            log.warning("publish to group %s failed: %s", chat, e)
    return out


async def delete_listing(bot: Bot, ids) -> None:
    for chat, mid in pairs(ids):
        try:
            await bot.delete_message(chat, mid)
        except TelegramAPIError:
            pass


async def pin_listing(bot: Bot, ids) -> None:
    for chat, mid in first_per_chat(ids):
        try:
            await bot.pin_chat_message(chat, mid, disable_notification=True)
        except TelegramAPIError as e:
            log.warning("pin failed in %s: %s", chat, e)


async def unpin_listing(bot: Bot, ids) -> None:
    for chat, mid in first_per_chat(ids):
        try:
            await bot.unpin_chat_message(chat, message_id=mid)
        except TelegramAPIError:
            pass
