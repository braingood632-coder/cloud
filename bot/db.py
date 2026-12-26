import os
from datetime import datetime

from sqlalchemy import (
    JSON, BigInteger, Boolean, DateTime, Float, ForeignKey, Integer, String, Text,
    UniqueConstraint, func,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .config import config


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # Telegram user id
    username: Mapped[str | None] = mapped_column(String(64))
    full_name: Mapped[str | None] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(32))
    is_banned: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    last_seen: Mapped[datetime | None] = mapped_column(DateTime)


class Office(Base):
    """مكتب عقاري أو مسوق"""
    __tablename__ = "offices"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # office | marketer
    name: Mapped[str] = mapped_column(String(200))
    city: Mapped[str] = mapped_column(String(64), index=True)
    phone: Mapped[str] = mapped_column(String(32))
    license_no: Mapped[str | None] = mapped_column(String(64))  # رخصة فال / السجل
    bio: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    plan: Mapped[str | None] = mapped_column(String(32))  # باقة
    plan_until: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class Property(Base):
    __tablename__ = "properties"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), index=True)
    office_id: Mapped[int | None] = mapped_column(ForeignKey("offices.id"))
    deal: Mapped[str] = mapped_column(String(8), index=True)  # sale | rent
    city: Mapped[str] = mapped_column(String(64), index=True)
    district: Mapped[str] = mapped_column(String(120), index=True)
    ptype: Mapped[str] = mapped_column(String(32), index=True)
    area: Mapped[float | None] = mapped_column(Float)
    price: Mapped[float | None] = mapped_column(Float)  # None = على السوم
    rooms: Mapped[int | None] = mapped_column(Integer)
    facade: Mapped[str | None] = mapped_column(String(64))
    description: Mapped[str | None] = mapped_column(Text)
    photos: Mapped[list] = mapped_column(JSON, default=list)  # [{"id": file_id, "u": unique_id}]
    lat: Mapped[float | None] = mapped_column(Float)
    lon: Mapped[float | None] = mapped_column(Float)
    location_url: Mapped[str | None] = mapped_column(String(500))
    contact: Mapped[str] = mapped_column(String(64))
    ad_license: Mapped[str | None] = mapped_column(String(64))
    # pending | approved | rejected | expired | closed
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    reject_reason: Mapped[str | None] = mapped_column(String(300))
    duplicate_of: Mapped[int | None] = mapped_column(Integer)
    fingerprint: Mapped[str | None] = mapped_column(String(64), index=True)
    featured_until: Mapped[datetime | None] = mapped_column(DateTime)
    pinned_until: Mapped[datetime | None] = mapped_column(DateTime)
    publish_requested: Mapped[bool] = mapped_column(Boolean, default=False)  # في طابور النشر
    group_message_ids: Mapped[list] = mapped_column(JSON, default=list)
    views: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    approved_at: Mapped[datetime | None] = mapped_column(DateTime)
    published_at: Mapped[datetime | None] = mapped_column(DateTime)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)


class BuyerRequest(Base):
    """طلب عقاري محفوظ للمطابقة"""
    __tablename__ = "buyer_requests"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), index=True)
    deal: Mapped[str] = mapped_column(String(8))
    city: Mapped[str] = mapped_column(String(64), index=True)
    district: Mapped[str | None] = mapped_column(String(120))
    ptype: Mapped[str | None] = mapped_column(String(32))
    min_price: Mapped[float | None] = mapped_column(Float)
    max_price: Mapped[float | None] = mapped_column(Float)
    min_area: Mapped[float | None] = mapped_column(Float)
    max_area: Mapped[float | None] = mapped_column(Float)
    min_rooms: Mapped[int | None] = mapped_column(Integer)
    note: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class Match(Base):
    __tablename__ = "matches"
    __table_args__ = (UniqueConstraint("request_id", "property_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("buyer_requests.id"), index=True)
    property_id: Mapped[int] = mapped_column(ForeignKey("properties.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class SearchLog(Base):
    """سجل عمليات البحث للإحصائيات"""
    __tablename__ = "search_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger)
    deal: Mapped[str | None] = mapped_column(String(8))
    city: Mapped[str | None] = mapped_column(String(64))
    ptype: Mapped[str | None] = mapped_column(String(32))
    results: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class UpgradeOrder(Base):
    """طلب تمييز/تثبيت/رفع إعلان (الدفع يدوي حالياً وتأكيده من الإدارة)"""
    __tablename__ = "upgrade_orders"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    property_id: Mapped[int] = mapped_column(ForeignKey("properties.id"))
    user_id: Mapped[int] = mapped_column(BigInteger)
    kind: Mapped[str] = mapped_column(String(16))  # featured | pinned | bump
    amount: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending | paid | cancelled
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# ======================== قسم السيارات ========================
# جداول جديدة كلها، ما تلمس جداول العقار (create_all ينشئها بأمان على القاعدة الموجودة)

class UserSection(Base):
    """آخر قسم اختاره المستخدم (عقار / سيارات) عشان القائمة الصحيحة"""
    __tablename__ = "user_sections"
    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    section: Mapped[str] = mapped_column(String(8), default="re")  # re | car


class Showroom(Base):
    """معرض سيارات"""
    __tablename__ = "showrooms"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    city: Mapped[str] = mapped_column(String(64), index=True)
    phone: Mapped[str] = mapped_column(String(32))
    cr_no: Mapped[str | None] = mapped_column(String(64))  # السجل التجاري
    bio: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class Car(Base):
    __tablename__ = "cars"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), index=True)
    showroom_id: Mapped[int | None] = mapped_column(ForeignKey("showrooms.id"))
    city: Mapped[str] = mapped_column(String(64), index=True)
    make: Mapped[str] = mapped_column(String(64), index=True)
    model: Mapped[str] = mapped_column(String(100))
    year: Mapped[int] = mapped_column(Integer, index=True)
    mileage: Mapped[int | None] = mapped_column(Integer)
    transmission: Mapped[str | None] = mapped_column(String(32))
    condition: Mapped[str | None] = mapped_column(String(32))
    price: Mapped[float | None] = mapped_column(Float)  # None = على السوم
    description: Mapped[str | None] = mapped_column(Text)
    photos: Mapped[list] = mapped_column(JSON, default=list)
    contact: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    reject_reason: Mapped[str | None] = mapped_column(String(300))
    duplicate_of: Mapped[int | None] = mapped_column(Integer)
    fingerprint: Mapped[str | None] = mapped_column(String(64), index=True)
    featured_until: Mapped[datetime | None] = mapped_column(DateTime)
    publish_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    group_message_ids: Mapped[list] = mapped_column(JSON, default=list)
    views: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    approved_at: Mapped[datetime | None] = mapped_column(DateTime)
    published_at: Mapped[datetime | None] = mapped_column(DateTime)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)


class CarRequest(Base):
    """طلب سيارة محفوظ للمطابقة"""
    __tablename__ = "car_requests"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), index=True)
    city: Mapped[str | None] = mapped_column(String(64), index=True)  # None = كل المدن
    make: Mapped[str | None] = mapped_column(String(64))
    model: Mapped[str | None] = mapped_column(String(100))
    min_year: Mapped[int | None] = mapped_column(Integer)
    max_year: Mapped[int | None] = mapped_column(Integer)
    min_price: Mapped[float | None] = mapped_column(Float)
    max_price: Mapped[float | None] = mapped_column(Float)
    transmission: Mapped[str | None] = mapped_column(String(32))
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class CarMatch(Base):
    __tablename__ = "car_matches"
    __table_args__ = (UniqueConstraint("request_id", "car_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("car_requests.id"), index=True)
    car_id: Mapped[int] = mapped_column(ForeignKey("cars.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class CarSearchLog(Base):
    __tablename__ = "car_search_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger)
    city: Mapped[str | None] = mapped_column(String(64))
    make: Mapped[str | None] = mapped_column(String(64))
    results: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class BotGroup(Base):
    """القروبات اللي البوت فيها: هل تنشر فيها الإعلانات، وهل ينبه البوت اللي ينزل إعلان بنفسه"""
    __tablename__ = "bot_groups"
    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    title: Mapped[str | None] = mapped_column(String(255))
    publish: Mapped[bool] = mapped_column(Boolean, default=False)  # ينشر فيها إعلانات البوت
    notice: Mapped[bool] = mapped_column(Boolean, default=False)   # تنبيه «الإعلان عن طريق البوت»
    active: Mapped[bool] = mapped_column(Boolean, default=True)    # البوت للحين عضو فيها
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


if config.database_url.startswith("sqlite"):
    os.makedirs("data", exist_ok=True)

engine = create_async_engine(config.database_url, pool_pre_ping=True)
Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        if conn.dialect.name == "postgresql":
            # ترقية الجداول القديمة: المساحة والسعر صارت اختيارية
            from sqlalchemy import text
            await conn.execute(text("ALTER TABLE properties ALTER COLUMN area DROP NOT NULL"))
            await conn.execute(text("ALTER TABLE properties ALTER COLUMN price DROP NOT NULL"))
