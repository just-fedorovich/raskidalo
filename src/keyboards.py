from urllib.parse import quote

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    WebAppInfo,
)

from src.config.settings import WEBAPP_URL

AUTHOR_USERNAME = "fedorovich"
AUTHOR_URL = f"https://t.me/{AUTHOR_USERNAME}?text=" + quote("Привет! Я насчёт Raskidalo: ")


def is_author(user) -> bool:
    """Автор бота: username подтверждает Telegram, у двух людей он не совпадёт."""
    return (user.username or "").lower() == AUTHOR_USERNAME


# Главное меню: только разделы (Этап 16). Всё остальное лежит внутри них.
# Старые callback_data живут дальше: их кнопки остались в чатах людей.


def menu_row(*buttons: tuple[str, str]) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=text, callback_data=data) for text, data in buttons]


# Для сообщений, где имена — ссылки на профиль (names.name_link). Остальной
# текст в них экранировать: имена и города пишут люди.
HTML = {"parse_mode": "HTML", "link_preview_options": LinkPreviewOptions(is_disabled=True)}

BACK = "⬅️ В меню"
BACK_ROW = menu_row((BACK, "menu"))
BACK_KB = InlineKeyboardMarkup(inline_keyboard=[BACK_ROW])
FAQ_ROW = [InlineKeyboardButton(text="❓ Вопросы и ответы", callback_data="faq")]
NEWS_ROW = [InlineKeyboardButton(text="🗞 Что нового", callback_data="news")]

# Кнопка есть, только когда webapp включён (Этап 15).
_WEBAPP_ROWS = (
    [[InlineKeyboardButton(text="🗺 Карта своих", web_app=WebAppInfo(url=WEBAPP_URL))]]
    if WEBAPP_URL
    else []
)

# Только в настройках автора (is_author): у остальных ни кнопки, ни команды нет.
STATS_ROWS = (
    [[InlineKeyboardButton(text="📊 Статистика", web_app=WebAppInfo(url=f"{WEBAPP_URL}/stats.html"))]]
    if WEBAPP_URL
    else []
)

# Под картинкой-приветствием; None — webapp выключен.
WELCOME_KB = (
    InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📍 Начать", web_app=WebAppInfo(url=WEBAPP_URL))]
        ]
    )
    if WEBAPP_URL
    else None
)

MAIN_MENU_KB = InlineKeyboardMarkup(
    inline_keyboard=[
        *_WEBAPP_ROWS,
        menu_row(("👥 Друзья", "my_friends"), ("📨 Позвать друга", "add")),
        menu_row(("✈️ Еду в город", "trip"), ("📍 Мой город", "set_city")),
        menu_row(("⚙️ Настройки", "settings")),
    ]
)

# Три способа позвать своих: раздел «Позвать друга» и второй шаг новичка.
ADD_KB = InlineKeyboardMarkup(
    inline_keyboard=[
        menu_row(("📨 Отправить ссылку", "invite")),
        menu_row(("👤 Выбрать из Telegram", "add_friend")),
        menu_row(("✋ Кто из чата", "roll")),
        BACK_ROW,
    ]
)

HELP_KB = InlineKeyboardMarkup(inline_keyboard=[NEWS_ROW, FAQ_ROW, BACK_ROW])

# Под ответами: связь с человеком остаётся для тех, кому их не хватило.
FAQ_KB = InlineKeyboardMarkup(
    inline_keyboard=[
        [InlineKeyboardButton(text="✍️ Не нашёл ответа", url=AUTHOR_URL)],
        BACK_ROW,
    ]
)
