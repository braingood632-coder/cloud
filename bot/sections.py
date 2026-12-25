"""يتذكر كل مستخدم أي قسم اختار (عقار / سيارات) عشان نعطيه القائمة الصحيحة"""
from sqlalchemy import select

from .db import Session, UserSection

RE, CAR = "re", "car"
_cache: dict[int, str] = {}


async def load() -> None:
    async with Session() as s:
        for row in (await s.execute(select(UserSection))).scalars():
            _cache[row.user_id] = row.section


def get(user_id: int) -> str:
    return _cache.get(user_id, RE)


async def set_section(user_id: int, section: str) -> None:
    if _cache.get(user_id) == section:
        return
    _cache[user_id] = section
    async with Session() as s:
        row = await s.get(UserSection, user_id)
        if row is None:
            s.add(UserSection(user_id=user_id, section=section))
        else:
            row.section = section
        await s.commit()
