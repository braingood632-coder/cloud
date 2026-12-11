from aiogram import F

from .constants import MENU_BUTTONS, BTN_SKIP

# نص يكتبه المستخدم (مو زر من القائمة الرئيسية)
TEXT_INPUT = F.text & ~F.text.in_(MENU_BUTTONS)
SKIP = F.text == BTN_SKIP
