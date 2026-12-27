import re
from datetime import datetime, timedelta
from html import escape, unescape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    KeyboardButtonRequestUsers,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    SharedUser,
    User as TgUser,
)
from sqlalchemy.orm import Session

from src.db.base import SessionLocal
from src.db.models import User
from src.handlers.nearby import new_friend_line, with_username
from src.handlers.menu import show_screen
from src.jobs import notify
from src.keyboards import BACK, BACK_ROW, HTML, MAIN_MENU_KB, menu_row
from src.services.invites import via_payload
from src.services.analytics import track
from src.services.clock import utcnow
from src.services.friends import (
    accept_request,
    block_requests,
    can_find,
    decline_request,
    find_user_by_username,
    get_friendship,
    incoming_before,
    incoming_requests,
    list_friends,
    remove_friend,
    request_by_id,
    set_alias,
)
from src.services.names import clean_alias, full_name, join_name, name_for, name_link
from src.services.viewing import FriendView, view_user

router = Router()

PICK_KB = ReplyKeyboardMarkup(
    keyboard=[
        [
            KeyboardButton(
                text="👥 Выбрать из Telegram",
                request_users=KeyboardButtonRequestUsers(
                    request_id=1,
                    user_is_bot=False,
                    max_quantity=10,
                    request_name=True,
                    request_username=True,
                ),
            )
        ],
        [KeyboardButton(text=BACK)],
    ],
    resize_keyboard=True,
    one_time_keyboard=True,
)
TO_FRIENDS_ROW = menu_row(("⬅️ К друзьям", "my_friends"))
EPOCH = datetime(1970, 1, 1)
MAX_LINES = 30  # сообщение — до 4096 знаков
MAX_REMOVE = 90  # Telegram пропускает не больше 100 кнопок


class AddFriend(StatesGroup):
    waiting_for_username = State()


class NameFriend(StatesGroup):
    waiting = State()


def _label(person: User | TgUser | SharedUser) -> str:
    """Имя из Telegram и @username: для заявок, где человека ещё не знают."""
    name = join_name(person.first_name, person.last_name)
    return with_username(name or person.username or "Без имени", person.username)


def _fit(lines: list[str], limit: int = 4096) -> str:
    """Целыми строками: обрезать посреди тега нельзя. Теги в лимит не входят."""
    kept, used = [], 0
    for line in lines:
        used += len(unescape(re.sub(r"<[^>]+>", "", line))) + 1
        if used > limit:
            break
        kept.append(line)
    return "\n".join(kept)


def _request_kb(from_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Принять", callback_data=f"fr_accept:{from_id}"
                ),
                InlineKeyboardButton(
                    text="❌ Отклонить", callback_data=f"fr_decline:{from_id}"
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🚫 Больше не получать от этого человека",
                    callback_data=f"fr_block:{from_id}",
                )
            ],
        ]
    )


async def request_people(
    bot: Bot, me: TgUser, people: dict[int, str], via: str | None, by_mark: bool = False
) -> dict[int, str]:
    """Отправить заявки и уведомить адресатов. people: id -> имя.

    Возвращает результат для каждого id, см. services.friends.request_by_id.
    """
    results: dict[int, str] = {}
    outgoing = []
    me_label = _label(me)
    with SessionLocal.begin() as session:
        for target_id in people:
            result = request_by_id(session, me.id, target_id, via, by_mark)
            results[target_id] = result
            if result == "sent":
                track(session, "friend_request_sent", me.id, {"via": via} if via else None)
                outgoing.append(
                    (
                        target_id,
                        f"👋 {me_label} хочет добавить тебя в друзья в Раскидало.",
                        _request_kb(me.id),
                    )
                )
            elif result == "auto_mutual":
                track(
                    session,
                    "friend_request_accepted",
                    me.id,
                    via_payload(session, me.id, target_id),
                )
                line = new_friend_line(session, target_id, me.id)
                outgoing.append((target_id, f"🤝 Вы с {me_label} теперь друзья!{line}", None))
    for target_id, text, kb in outgoing:
        await notify(bot, target_id, text, kb)
    return results


RESULT_LINES = {
    "sent": "📨 Заявка ушла",
    "auto_mutual": "🤝 Теперь вы друзья",
    "already_mutual": "✅ Уже друзья",
    "already_pending": "⏳ Заявка уже отправлена, ждём ответа",
    "limit": "🛑 На сегодня заявок хватит, продолжи завтра",
    "self": "🙂 Себя добавить нельзя",
    "not_found": "👋 В Раскидало пока не видно",
}


def _summary(me_id: int, people: dict[int, str], results: dict[int, str]) -> str:
    lines = []
    for result, title in RESULT_LINES.items():
        names = [people[i] for i in people if results[i] == result]
        if names:
            lines.append(f"{title}: {', '.join(names)}.")
    with SessionLocal() as session:
        for target_id, result in results.items():
            if result == "auto_mutual":
                lines.append(new_friend_line(session, me_id, target_id).strip())
    return "\n".join(line for line in lines if line)


async def _add_and_report(message: Message, people: dict[int, str], via: str | None) -> None:
    me = message.from_user
    results = await request_people(message.bot, me, people, via)
    # Одним сообщением нельзя и убрать нижнюю клавиатуру, и показать меню (UX-4).
    await message.answer(
        _summary(me.id, people, results), reply_markup=ReplyKeyboardRemove()
    )
    if "not_found" in results.values():
        await message.answer(
            "Кого не видно, тех позови сам: я первым писать людям не могу. "
            "Откроет ссылку, и тебе придёт заявка.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="📨 Позвать по ссылке", callback_data="invite")]
                ]
            ),
        )
    else:
        await message.answer("Что дальше?", reply_markup=MAIN_MENU_KB)


def _is_registered(user_id: int) -> bool:
    with SessionLocal() as session:
        user = session.get(User, user_id)
        return user is not None and user.deleted_at_utc is None


@router.callback_query(F.data == "add_friend")
async def ask_username(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AddFriend.waiting_for_username)
    if callback.message is not None:
        await callback.message.answer(
            "Кого добавить? Нажми кнопку внизу и отметь до 10 своих из Telegram.\n\n"
            "Ещё можно прислать @username или карточку контакта. "
            "Номера и имена тех, кого в Раскидало нет, я не сохраняю.",
            reply_markup=PICK_KB,
        )
    await callback.answer()


@router.message(F.chat.type == "private", F.users_shared)
async def friends_picked(message: Message, state: FSMContext) -> None:
    if message.from_user is None or message.users_shared is None:
        return
    await state.clear()
    if not _is_registered(message.from_user.id):
        await message.answer("Сначала нажми /start.")
        return
    people = {u.user_id: _label(u) for u in message.users_shared.users}
    await _add_and_report(message, people, "picker")


@router.message(F.chat.type == "private", F.contact)
async def contact_sent(message: Message) -> None:
    """Карточка из телефонной книжки: берём Telegram ID, номер не храним."""
    contact = message.contact
    if message.from_user is None or contact is None:
        return
    if not _is_registered(message.from_user.id):
        await message.answer("Сначала нажми /start.")
        return
    if contact.user_id is None:
        await message.answer(
            f"В карточке «{contact.first_name}» нет аккаунта Telegram. "
            "Позови этого человека по личной ссылке.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="📨 Позвать по ссылке", callback_data="invite")]
                ]
            ),
        )
        return
    await _add_and_report(message, {contact.user_id: contact.first_name}, "contact")


@router.message(AddFriend.waiting_for_username, F.text)
async def username_typed(message: Message, state: FSMContext) -> None:
    if message.from_user is None:
        return
    people = {}
    with SessionLocal() as session:
        target = find_user_by_username(session, message.text or "")
        if target is not None and can_find(
            session, message.from_user.id, target.telegram_id
        ):
            people = {target.telegram_id: _label(target)}
    if not people:
        await message.answer(
            "Этого человека в Раскидало пока не видно. "
            "Пришли другой @username или позови по ссылке.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[menu_row(("📨 Позвать по ссылке", "invite")), BACK_ROW]
            ),
        )
        return
    await state.clear()
    await _add_and_report(message, people, None)


def _where(view: FriendView) -> str:
    if view.country_name is None:
        return "город не показывает"
    place = f"{view.city_name}, {view.country_name}" if view.city_name else view.country_name
    return f"{place} ({view.updated_ago})"


REQUESTS_TITLE = "📨 Заявки тебе"


def _friends_screen(me: int, opened: bool = True) -> tuple[str, InlineKeyboardMarkup]:
    """Раздел «Друзья»: заявки, кто где и всё, что можно сделать.

    opened=False — список обновили после ответа на заявку, в статистику не идёт.
    """
    lines: list[str] = []
    rows: list[list[InlineKeyboardButton]] = []
    with SessionLocal.begin() as session:
        incoming = incoming_requests(session, me)
        views = [view_user(session, u, me) for u in list_friends(session, me)]
        if opened:
            track(
                session, "friends_viewed", me,
                {"found": sum(v.country_name is not None for v in views)},
            )
        if incoming:
            lines += [f"{REQUESTS_TITLE}, прими или отклони кнопками:"]
            lines += [f"• {escape(_label(u))}" for u in incoming[:MAX_LINES]]
            lines.append("")
            if len(incoming) > 1:
                # Момент показа: заявка, пришедшая позже, одной кнопкой не примется.
                shown = (utcnow() - EPOCH) // timedelta(microseconds=1)
                rows.append(menu_row((f"✅ Принять всех ({len(incoming)})", f"fr_all:{shown}")))
            rows += [
                menu_row(
                    (f"✅ {full_name(u)}"[:40], f"fr_accept:{u.telegram_id}"),
                    ("❌", f"fr_decline:{u.telegram_id}"),
                )
                for u in incoming[:MAX_LINES]
            ]
        if views:
            lines.append(f"👥 Твои друзья: {len(views)}")
            lines += [
                f"• {name_link(v.name, v.user)} — {escape(_where(v))}"
                for v in views[:MAX_LINES]
            ]
            if len(views) > MAX_LINES:
                lines.append(f"…и ещё {len(views) - MAX_LINES}, их найдёт «🔍 Найти друга».")
            rows.append(menu_row(("🔍 Найти друга", "find_friend"), ("🏙 Кто в городе", "friends_in_city")))
        else:
            lines.append("👥 Друзей пока нет. Позови своих, и здесь будет видно, кто где.")
    rows.append(menu_row(("📨 Позвать друга", "add")))
    if views:
        rows.append(menu_row(("✏️ Назвать по-своему", "fr_names")))
        rows.append(menu_row(("🗑 Убрать из друзей", "fr_list")))
    rows.append(BACK_ROW)
    return _fit(lines), InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "my_friends")
async def my_friends(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    me = callback.from_user.id
    await show_screen(callback, *_friends_screen(me), **HTML)
    if callback.message is not None:
        from src.handlers.hints import show_hint  # hints сам берёт отсюда заявки

        await show_hint(callback.bot, me)
    await callback.answer()


async def _settle(callback: CallbackQuery, note: str = "") -> None:
    """Заявка разобрана: обновить список или убрать кнопки под уведомлением."""
    message = callback.message
    text = getattr(message, "text", None)
    if not text:
        return
    try:
        if text.startswith(REQUESTS_TITLE):
            text, kb = _friends_screen(callback.from_user.id, opened=False)
            await message.edit_text(text, reply_markup=kb, **HTML)
        elif note:
            await message.edit_text(f"{text}\n\n{note}", reply_markup=None)
        else:
            await message.edit_reply_markup(reply_markup=None)
    except TelegramAPIError:
        pass  # сообщение слишком старое: ответ человек уже получил


def _known_as(session: Session, me: int, user: User) -> str:
    return with_username(name_for(session, me, user), user.username)


# --- Своё имя для друга ---


@router.callback_query(F.data == "fr_names")
async def choose_to_name(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    me = callback.from_user.id
    with SessionLocal() as session:
        rows = [
            menu_row((f"✏️ {_known_as(session, me, u)}"[:60], f"fr_name:{u.telegram_id}"))
            for u in list_friends(session, me)[:MAX_REMOVE]
        ]
    await show_screen(
        callback,
        "✏️ Кого назвать по-своему? Имя увидишь только ты." if rows else "👥 Друзей пока нет.",
        InlineKeyboardMarkup(inline_keyboard=[*rows, TO_FRIENDS_ROW]),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("fr_name:"))
async def ask_alias(callback: CallbackQuery, state: FSMContext) -> None:
    me = callback.from_user.id
    friend_id = int((callback.data or "fr_name:0").split(":", 1)[1])
    with SessionLocal() as session:
        link = get_friendship(session, me, friend_id)
        friend = session.get(User, friend_id)
        if link is None or link.status != "mutual" or friend is None:
            await callback.answer("Вы уже не друзья.", show_alert=True)
            return
        text = f"✏️ Как назвать этого друга? В Telegram: {_label(friend)}."
        rows = [TO_FRIENDS_ROW]
        if link.alias:
            text += f"\nСейчас у тебя: {link.alias}."
            rows.insert(0, menu_row(("↩️ Вернуть имя из Telegram", f"fr_name_off:{friend_id}")))
    await state.set_state(NameFriend.waiting)
    await state.update_data(friend_id=friend_id)
    await show_screen(
        callback,
        f"{text}\n\nПришли имя сообщением. Другу я о нём не скажу.",
        InlineKeyboardMarkup(inline_keyboard=rows),
    )
    await callback.answer()


def _rename(me: int, friend_id: int, alias: str | None) -> bool:
    with SessionLocal.begin() as session:
        done = set_alias(session, me, friend_id, alias)
        if done:
            track(session, "friend_named", me, {"set": alias is not None})
    return done


@router.callback_query(F.data.startswith("fr_name_off:"))
async def drop_alias(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    me = callback.from_user.id
    done = _rename(me, int((callback.data or "fr_name_off:0").split(":", 1)[1]), None)
    await callback.answer("Вернул имя из Telegram." if done else "Вы уже не друзья.")
    await show_screen(callback, *_friends_screen(me, opened=False), **HTML)


@router.message(NameFriend.waiting, F.text)
async def alias_typed(message: Message, state: FSMContext) -> None:
    if message.from_user is None:
        return
    alias = clean_alias(message.text or "")
    if alias is None:
        await message.answer("Пришли имя словами, до 64 знаков.")
        return
    friend_id = (await state.get_data())["friend_id"]
    await state.clear()
    done = _rename(message.from_user.id, friend_id, alias)
    await message.answer(
        f"✅ Запомнил: {alias}. Это имя видишь только ты." if done else "Вы уже не друзья.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[TO_FRIENDS_ROW, BACK_ROW]),
    )


@router.callback_query(F.data == "fr_list")
async def choose_to_remove(callback: CallbackQuery) -> None:
    me = callback.from_user.id
    with SessionLocal() as session:
        rows = [
            menu_row((f"🗑 {_known_as(session, me, u)}"[:60], f"fr_remove:{u.telegram_id}"))
            for u in list_friends(session, me)[:MAX_REMOVE]
        ]
    await show_screen(
        callback,
        "🗑 Кого убрать из друзей? Я ещё переспрошу." if rows else "👥 Друзей пока нет.",
        InlineKeyboardMarkup(
            inline_keyboard=[*rows, TO_FRIENDS_ROW]
        ),
    )
    await callback.answer()


async def accept_and_tell(bot: Bot, me: TgUser, from_id: int) -> str | None:
    """Принять заявку и сообщить отправителю. None — заявки уже нет."""
    with SessionLocal.begin() as session:
        if not accept_request(session, me.id, from_id):
            return None
        track(
            session, "friend_request_accepted", me.id, via_payload(session, me.id, from_id)
        )
        my_line = new_friend_line(session, me.id, from_id)
        their_line = new_friend_line(session, from_id, me.id)
    label = _label(me)
    await notify(bot, from_id, f"🤝 Вы с {label} теперь друзья!{their_line}")
    return my_line


@router.callback_query(F.data.startswith("fr_accept:"))
async def cb_accept(callback: CallbackQuery) -> None:
    from_id = int((callback.data or "fr_accept:0").split(":", 1)[1])
    my_line = await accept_and_tell(callback.bot, callback.from_user, from_id)
    if my_line is None:
        await callback.answer("Заявка уже неактуальна.", show_alert=True)
        await _settle(callback)
        return
    await callback.answer("Готово!")
    await _settle(callback)
    if callback.message is not None:
        await callback.message.answer(
            f"Вы теперь друзья 🤝{my_line}", reply_markup=MAIN_MENU_KB
        )


@router.callback_query(F.data.startswith("fr_all:"))
async def cb_accept_all(callback: CallbackQuery) -> None:
    moment = EPOCH + timedelta(microseconds=int((callback.data or "fr_all:0").split(":")[1]))
    with SessionLocal() as session:
        waiting = incoming_before(session, callback.from_user.id, moment)
    await callback.answer()
    lines = [
        await accept_and_tell(callback.bot, callback.from_user, from_id)
        for from_id in waiting
    ]
    accepted = [line for line in lines if line is not None]
    if callback.message is None:
        return
    await _settle(callback)
    if not accepted:
        await callback.message.answer("Новых заявок нет.", reply_markup=MAIN_MENU_KB)
        return
    text = f"🤝 Новых друзей: {len(accepted)}{''.join(accepted)}"
    await callback.message.answer(text[:4000], reply_markup=MAIN_MENU_KB)


@router.callback_query(F.data.startswith("fr_block:"))
async def cb_block(callback: CallbackQuery) -> None:
    from_id = int((callback.data or "fr_block:0").split(":", 1)[1])
    with SessionLocal.begin() as session:
        ok = block_requests(session, callback.from_user.id, from_id)
        if ok:
            track(session, "friend_request_blocked", callback.from_user.id)
    await callback.answer(
        "Заявок от этого человека больше не будет. Ему об этом не сообщаю."
        if ok
        else "Заявка уже неактуальна.",
        show_alert=True,
    )
    await _settle(callback, "🚫 Больше не покажу заявок от этого человека." if ok else "")


@router.callback_query(F.data.startswith("fr_decline:"))
async def cb_decline(callback: CallbackQuery) -> None:
    from_id = int((callback.data or "fr_decline:0").split(":", 1)[1])
    with SessionLocal.begin() as session:
        ok = decline_request(session, callback.from_user.id, from_id)
        if ok:
            track(session, "friend_request_declined", callback.from_user.id)
    await callback.answer("Заявка отклонена." if ok else "Заявка уже неактуальна.")
    await _settle(callback, "❌ Заявка отклонена." if ok else "")


# --- Удаление из друзей (Этап 6, флоу 0.5.7) ---
# Важно: "fr_remove_yes:" не начинается с "fr_remove:" (дальше идёт "_",
# а не ":"), поэтому обработчики не конфликтуют.


@router.callback_query(F.data.startswith("fr_remove_yes:"))
async def cb_remove_yes(callback: CallbackQuery) -> None:
    other_id = int((callback.data or "fr_remove_yes:0").split(":", 1)[1])
    with SessionLocal.begin() as session:
        ok = remove_friend(session, callback.from_user.id, other_id)
        if ok:
            track(session, "friend_removed", callback.from_user.id)
    await callback.answer("Готово. Сообщать об этом не буду." if ok else "Вы уже не друзья.")
    await show_screen(callback, *_friends_screen(callback.from_user.id, opened=False), **HTML)


@router.callback_query(F.data.startswith("fr_remove:"))
async def cb_remove_confirm(callback: CallbackQuery) -> None:
    other_id = int((callback.data or "fr_remove:0").split(":", 1)[1])
    with SessionLocal() as session:
        other = session.get(User, other_id)
        label = (
            _known_as(session, callback.from_user.id, other)
            if other is not None
            else "этого человека"
        )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🗑 Да, убрать",
                    callback_data=f"fr_remove_yes:{other_id}",
                ),
                InlineKeyboardButton(text="Оставить", callback_data="fr_list"),
            ]
        ]
    )
    await show_screen(
        callback,
        f"🗑 Убрать {label} из друзей? Вы перестанете видеть города друг друга. "
        "Уведомление не придёт, а позвать снова можно в любой момент.",
        kb,
    )
    await callback.answer()
