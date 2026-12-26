import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()


def _bool(name: str, default: bool = False) -> bool:
    v = os.getenv(name)
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on", "نعم")


def _int(name: str, default: int | None = None) -> int | None:
    v = (os.getenv(name) or "").strip()
    return int(v) if v else default


@dataclass
class Config:
    bot_token: str = os.getenv("BOT_TOKEN", "")
    admin_ids: set[int] = field(
        default_factory=lambda: {
            int(x) for x in (os.getenv("ADMIN_IDS") or "").replace(" ", "").split(",") if x
        }
    )
    group_chat_id: int | None = _int("GROUP_CHAT_ID")
    review_chat_id: int | None = _int("REVIEW_CHAT_ID")
    database_url: str = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///data/bot.db")
    brand_name: str = os.getenv("BRAND_NAME", "عقارات السعودية 2030")
    listing_days: int = _int("LISTING_DAYS", 30)
    require_ad_license: bool = _bool("REQUIRE_AD_LICENSE", True)
    publish_interval: int = _int("PUBLISH_INTERVAL_SECONDS", 60)
    delete_expired_from_group: bool = _bool("DELETE_EXPIRED_FROM_GROUP", True)
    # تنبيه القروب: كل كم ثانية ينبه نفس الشخص، وبعد كم ثانية تنحذف رسالة التنبيه (0 = تبقى)
    notice_user_cooldown: int = _int("NOTICE_USER_COOLDOWN_SECONDS", 600)
    notice_group_cooldown: int = _int("NOTICE_GROUP_COOLDOWN_SECONDS", 30)
    notice_delete_after: int = _int("NOTICE_DELETE_AFTER_SECONDS", 120)

    monetization: bool = _bool("MONETIZATION_ENABLED", False)
    price_featured: int = _int("PRICE_FEATURED", 50)
    price_pinned: int = _int("PRICE_PINNED", 100)
    price_bump: int = _int("PRICE_BUMP", 20)
    featured_days: int = _int("FEATURED_DAYS", 7)
    pinned_days: int = _int("PINNED_DAYS", 3)
    payment_info: str = os.getenv("PAYMENT_INFO", "تواصل مع الإدارة لإتمام الدفع")

    bot_username: str = ""  # يتعبى وقت التشغيل


config = Config()

# Render/Heroku يعطون رابط postgres:// ، نحوله لصيغة asyncpg
for _p in ("postgres://", "postgresql://"):
    if config.database_url.startswith(_p):
        config.database_url = "postgresql+asyncpg://" + config.database_url[len(_p):]


def is_admin(user_id: int) -> bool:
    return user_id in config.admin_ids
