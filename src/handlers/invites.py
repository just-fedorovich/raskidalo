from urllib.parse import quote

from aiogram import Bot, F, Router
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    User as TgUser,
)
from aiogram.utils.deep_linking import create_start_link

from src.db.base import SessionLocal
from src.handlers.friends import _display, _request_kb
from src.handlers.nearby import new_friend_line
from src.services.invites import get_or_create_token

router = Router()

# Текст, который уходит другу вместе со ссылкой (бриф копирайтинга).
INVITE_TEXT = (
    "Нас всех раскидало, и я уже не помню, кто где. Raskidalo помнит: "
    "показывает, в каком городе сейчас свои. Только страна и город, "
    "только взаимным друзьям. Жми ссылку, потом Start — и ты в списке."
)

# Что видит открывший ссылку. Имени пригласившего здесь нет намеренно:
# до подтверждения посторонний не узнаёт ничего.
OPENED_LINES = {
    "sent": (
        "📨 Заявка в друзья ушла тому, кто тебя позвал. Как только её "
        "подтвердят, вы увидите города друг друга."
    ),
    "already_pending": "📨 Твоя заявка уже отправлена — ждём подтверждения.",
    "auto_mutual": "🤝 Вы позвали друг друга — теперь вы друзья!",
    "already_mutual": "✅ С тем, кто тебя позвал, вы уже друзья.",
    "self": "Это твоя собственная ссылка 🙂 Отправь её другу.",
    "invalid": (
        "Эта ссылка-приглашение больше не работает. "
        "Попроси друга прислать новую."
    ),
}


async def notify_inviter(
    bot: Bot, result: str, inviter_id: int | None, guest: TgUser
) -> None:
    """Сообщить пригласившему. Если бот заблокирован — заявка ждёт в списке."""
    if inviter_id is None or result not in ("sent", "auto_mutual"):
        return
    label = _display(guest.first_name, guest.username)
    if result == "sent":
        text = (
            f"👋 По твоей ссылке в Раскидало теперь {label}. "
            "Если это свой человек — подтверди дружбу."
        )
        kb = _request_kb(guest.id)
    else:
        with SessionLocal() as session:
            line = new_friend_line(session, inviter_id, guest.id)
        text = f"🤝 Вы с {label} теперь друзья!{line}"
        kb = None
    try:
        await bot.send_message(inviter_id, text, reply_markup=kb)
    except Exception:
        pass


@router.callback_query(F.data == "invite")
async def show_invite(callback: CallbackQuery) -> None:
    with SessionLocal.begin() as session:
        token = get_or_create_token(session, callback.from_user.id)
    if token is None:
        await callback.answer("Сначала нажми /start.", show_alert=True)
        return
    if callback.message is not None:
        link = await create_start_link(callback.bot, token)
        url, text = quote(link, safe=""), quote(INVITE_TEXT, safe="")
        share_url = f"https://t.me/share/url?url={url}&text={text}"
        whatsapp = quote(f"{INVITE_TEXT}\n{link}", safe="")
        await callback.message.answer(
            "📨 Твоя личная ссылка:\n"
            f"{link}\n\n"
            "Отправь её другу. Друг откроет бота, а тебе придёт заявка — "
            "подтвердишь одним нажатием.\n\n"
            "В ВК, Facebook и X откроется запись на твоей странице: ссылку увидят "
            "все её читатели. Заявки от чужих просто отклоняй.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="📨 Отправить в Telegram", url=share_url)],
                    [
                        InlineKeyboardButton(
                            text="WhatsApp", url=f"https://wa.me/?text={whatsapp}"
                        ),
                        InlineKeyboardButton(
                            text="ВК",
                            url=f"https://vk.com/share.php?url={url}&title={text}",
                        ),
                    ],
                    [
                        InlineKeyboardButton(
                            text="Facebook",
                            url=f"https://www.facebook.com/sharer/sharer.php?u={url}",
                        ),
                        InlineKeyboardButton(
                            text="X",
                            url=f"https://x.com/intent/post?url={url}&text={text}",
                        ),
                    ],
                ]
            ),
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
    await callback.answer()
