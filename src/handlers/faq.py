"""«Вопросы и ответы» (ADR-46): отвечает сам бот."""

from aiogram import F, Router
from aiogram.types import CallbackQuery, LinkPreviewOptions, Message

from src.handlers.menu import show_screen
from src.keyboards import FAQ_KB

router = Router()
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)

# Что храним и где — как в docs/privacy.md: меняя политику, поправь и здесь.
FAQ_TEXT = (
    "❓ Вопросы и ответы\n\n"
    "Это чтобы за мной следили?\n"
    "Нет. Город ты называешь сам, видят его только взаимные друзья. Улицу бот "
    "не знает. Не хочешь показывать город — оставь страну или включи невидимку "
    "в настройках.\n\n"
    "Что вы храните?\n"
    "Имя из Telegram, город, который ты указал, друзей, настройки, отметки "
    "«Я тут» на 30 дней, поездки до трёх дней после окончания и список стран за "
    "последний год с датами. Страны нужны только из-за законов о месте хранения "
    "данных, друзья их не видят.\n\n"
    "Где лежат данные?\n"
    "Сейчас на серверах в США, резервные копии в Нидерландах.\n\n"
    "На чём вы зарабатываете?\n"
    "Ни на чём, проект некоммерческий. То, что бесплатно сейчас, платным не станет.\n\n"
    "Зашёл, а там пусто\n"
    "Так и будет, пока нет своих. Позови двух-трёх и подтверди их заявки.\n\n"
    "Как удалиться?\n"
    "Команда /deleteme. Останется только Telegram ID с датами регистрации и "
    "удаления, из резервных копий данные уйдут за 14 дней.\n\n"
    "Всё о данных: https://just-fedorovich.github.io/raskidalo/privacy"
)


async def send_faq(message: Message) -> None:
    """По ссылке ?start=faq."""
    await message.answer(FAQ_TEXT, reply_markup=FAQ_KB, link_preview_options=NO_PREVIEW)


@router.callback_query(F.data == "faq")
async def show_faq(callback: CallbackQuery) -> None:
    await show_screen(callback, FAQ_TEXT, FAQ_KB, link_preview_options=NO_PREVIEW)
    await callback.answer()
