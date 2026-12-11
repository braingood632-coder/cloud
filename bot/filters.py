from aiogram import F

from .constants import BTN_DONE, BTN_SKIP, MENU_BUTTONS

# نص يكتبه المستخدم (مو زر من القائمة الرئيسية)
TEXT_INPUT = F.text & ~F.text.in_(MENU_BUTTONS | {BTN_SKIP, BTN_DONE})
SKIP = F.text == BTN_SKIP
