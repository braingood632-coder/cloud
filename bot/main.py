import asyncio
import logging
import os

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand

from .config import config
from .db import init_db
from .handlers import add_property, admin, car_admin, cars, group, my, offices, requests, search, showrooms, start
from .middlewares import user_mw
from .services import expiry_loop, publish_loop

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("bot")


def build_dispatcher() -> Dispatcher:
    dp = Dispatcher(storage=MemoryStorage())
    dp.message.outer_middleware(user_mw)
    dp.callback_query.outer_middleware(user_mw)
    # الترتيب مهم: الإلغاء والبداية أولاً، ثم الإدارة، ثم باقي المسارات
    dp.include_routers(group.router, start.router, admin.router, car_admin.router, add_property.router, search.router,
                       requests.router, offices.router, my.router, cars.router, showrooms.router)
    return dp


async def on_startup(bot: Bot) -> list[asyncio.Task]:
    await init_db()
    from . import groups, sections
    await sections.load()
    await groups.ensure_default_group()
    me = await bot.get_me()
    config.bot_username = me.username
    log.info("Bot @%s started. admins=%s group=%s", me.username, config.admin_ids, config.group_chat_id)
    await bot.set_my_commands([
        BotCommand(command="start", description="البداية واختيار القسم"),
        BotCommand(command="realestate", description="🏠 قسم العقارات"),
        BotCommand(command="cars", description="🚗 قسم السيارات"),
        BotCommand(command="skip", description="تخطي الخطوة الحالية"),
        BotCommand(command="cancel", description="إلغاء العملية الحالية"),
    ])
    return [asyncio.create_task(publish_loop(bot)), asyncio.create_task(expiry_loop(bot))]


async def run_polling():
    bot = Bot(config.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = build_dispatcher()
    await bot.delete_webhook(drop_pending_updates=False)
    await on_startup(bot)
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


def run_webhook():
    """وضع الويب هوك (لـ Render Web Service): يتفعل إذا WEBHOOK_BASE موجود"""
    from aiohttp import web
    from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application

    base = os.environ["WEBHOOK_BASE"].rstrip("/")
    secret = os.getenv("WEBHOOK_SECRET", config.bot_token.split(":")[-1][:32].replace("-", "_"))
    path = "/tg/webhook"
    bot = Bot(config.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = build_dispatcher()

    async def _startup(bot: Bot):
        await on_startup(bot)
        await bot.set_webhook(base + path, secret_token=secret, allowed_updates=dp.resolve_used_update_types())

    dp.startup.register(_startup)
    app = web.Application()
    app.router.add_get("/", lambda r: web.Response(text="ok"))
    SimpleRequestHandler(dispatcher=dp, bot=bot, secret_token=secret).register(app, path=path)
    setup_application(app, dp, bot=bot)
    web.run_app(app, host="0.0.0.0", port=int(os.getenv("PORT", "8080")))


def main():
    if not config.bot_token:
        raise SystemExit("BOT_TOKEN غير موجود. انسخ .env.example إلى .env وعبّه.")
    if os.getenv("WEBHOOK_BASE"):
        run_webhook()
    else:
        asyncio.run(run_polling())


if __name__ == "__main__":
    main()
