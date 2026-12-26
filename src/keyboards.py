from urllib.parse import quote

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from src.config.settings import WEBAPP_URL

AUTHOR_USERNAME = "fedorovich"
AUTHOR_URL = f"https://t.me/{AUTHOR_USERNAME}?text=" + quote("Привет! Я насчёт Raskidalo: ")

# Единое главное меню бота. Кнопки-заглушки оживают по этапам:
# set_city — Этап 3, add_friend/my_friends — Этап 4,
# find_friend/friends_in_city — Этап 5, settings — Этап 6, trip — Этап 12.

NEW_USER_KB = InlineKeyboardMarkup(
    inline_keyboard=[
        [InlineKeyboardButton(text="📍 Указать город", callback_data="set_city")],
    ]
)

# Кнопка есть, только когда webapp включён (Этап 15).
_WEBAPP_ROWS = (
    [[InlineKeyboardButton(text="🗺 Карта своих", web_app=WebAppInfo(url=WEBAPP_URL))]]
    if WEBAPP_URL
    else []
)

MAIN_MENU_KB = InlineKeyboardMarkup(
    inline_keyboard=[
        *_WEBAPP_ROWS,
        [InlineKeyboardButton(text="✈️ Еду в город", callback_data="trip")],
        [InlineKeyboardButton(text="📍 Обновить город", callback_data="set_city")],
        [
            InlineKeyboardButton(text="➕ Добавить друга", callback_data="add_friend"),
            InlineKeyboardButton(text="🤝 Мои друзья", callback_data="my_friends"),
        ],
        [
            InlineKeyboardButton(text="🔍 Найти друга", callback_data="find_friend"),
            InlineKeyboardButton(text="👥 Друзья в городе", callback_data="friends_in_city"),
        ],
        [
            InlineKeyboardButton(text="📨 Позвать друга", callback_data="invite"),
            InlineKeyboardButton(text="👥 Кто из чата", callback_data="roll"),
        ],
        [InlineKeyboardButton(text="⚙️ Настройки", callback_data="settings")],
        [InlineKeyboardButton(text="💬 Написать автору", url=AUTHOR_URL)],
    ]
)
