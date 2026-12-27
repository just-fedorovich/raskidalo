from collections.abc import Sequence
from pathlib import Path

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.base import BaseStorage, StorageKey
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)

from src.db.base import SessionLocal
from src.db.models import City
from src.handlers.menu import next_step
from src.handlers.nearby import who_is_here
from src.handlers.trips import trip_typed
from src.keyboards import BACK, MAIN_MENU_KB, WELCOME_KB
from src.services.analytics import track
from src.services.cities import (
    city_label,
    city_labels,
    city_of_district,
    find_places,
    nearest_cities,
    search_cities,
)
from src.services.clock import utcnow
from src.services.locations import set_location
from src.services.residence import prepare_move
from src.services.trip_parse import parse_trip, place_candidates
from src.services.users import update_name
from src.services.viewing import my_city

router = Router()

PICTURES = Path(__file__).resolve().parent.parent / "assets" / "onboarding"

# Telegram отдаёт координаты только через reply-кнопку с request_location
# (inline-кнопки так не умеют), и только с телефона.
SHARE_LOCATION_KB = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="📍 Отправить геопозицию", request_location=True)]
    ],
    resize_keyboard=True,
    one_time_keyboard=True,
    input_field_placeholder="Например, Хайфа",
)


# То же для тех, у кого город уже есть: из вопроса можно выйти.
CHANGE_CITY_KB = ReplyKeyboardMarkup(
    keyboard=[*SHARE_LOCATION_KB.keyboard, [KeyboardButton(text=BACK)]],
    resize_keyboard=True,
    one_time_keyboard=True,
    input_field_placeholder="Например, Хайфа",
)


class SetCity(StatesGroup):
    waiting_for_city = State()


def _city_buttons(session, cities) -> list[list[InlineKeyboardButton]]:
    return [
        [InlineKeyboardButton(text=label, callback_data=f"pick_city:{city.id}")]
        for city, label in zip(cities, city_labels(session, cities))
    ]


async def start_city_step(
    message: Message,
    state: FSMContext,
    before: Sequence[str] = (),
    picture: str = "hello",
) -> None:
    """Первый шаг новичка: вопрос сразу, без кнопки «Указать город».

    Кнопка на картинке открывает экраны первого входа в webapp. Город можно
    и просто написать: экраны никому не обязательны.
    """
    await state.set_state(SetCity.waiting_for_city)
    how = (
        "Нажми «Начать» или просто напиши город сюда."
        if WELCOME_KB
        else "Напиши город или нажми кнопку внизу, чтобы отправить геопозицию с телефона."
    )
    text = "\n\n".join(
        [
            *before,
            f"Шаг 1 из 2. Где ты сейчас? {how}",
            "Увидят только взаимные друзья, и только страну и город.",
        ]
    )
    kb = WELCOME_KB or SHARE_LOCATION_KB
    try:
        await message.answer_photo(
            FSInputFile(PICTURES / f"welcome_{picture}.png"), caption=text, reply_markup=kb
        )
    except (TelegramBadRequest, TelegramNetworkError):
        await message.answer(text, reply_markup=kb)  # вопрос важнее картинки


async def forget_city_question(storage: BaseStorage, bot_id: int, user_id: int) -> None:
    """Город указали на карте: следующее сообщение в чате уже не ответ про город."""
    key = StorageKey(bot_id=bot_id, chat_id=user_id, user_id=user_id)
    if await storage.get_state(key) == SetCity.waiting_for_city.state:
        await storage.set_state(key, None)


@router.callback_query(F.data == "set_city")
async def ask_city(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(SetCity.waiting_for_city)
    with SessionLocal() as session:
        city = my_city(session, callback.from_user.id)
        now = f"Сейчас у меня записано: {city_label(session, city)}.\n\n" if city else ""
    if callback.message is not None:
        await callback.message.answer(
            f"{now}Где ты сейчас? Напиши город, например «Хайфа» или «Haifa». "
            "С телефона можно нажать кнопку внизу, и я предложу ближайшие города.",
            reply_markup=CHANGE_CITY_KB if city else SHARE_LOCATION_KB,
        )
    await callback.answer()


@router.message(SetCity.waiting_for_city, F.location)
async def location_shared(message: Message) -> None:
    if message.location is None:
        return
    with SessionLocal() as session:
        cities = nearest_cities(
            session, message.location.latitude, message.location.longitude
        )
        buttons = _city_buttons(session, cities)
    if not buttons:
        await message.answer(
            "Не нашёл город в 50 км от этой точки. Напиши название."
        )
        return
    await message.answer(
        "Вот ближайшие города, выбери свой:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )


@router.message(SetCity.waiting_for_city, F.text)
async def city_typed(message: Message, state: FSMContext) -> None:
    text = message.text or ""
    parsed = parse_trip(text[:200], utcnow().date())
    if parsed.date_from is not None:
        # «Лечу в Тбилиси 3–7 января»: это поездка, а не мой город.
        await state.clear()
        await trip_typed(message, state)
        return
    with SessionLocal() as session:
        cities = search_cities(session, text)
        if not cities:  # «я в Хайфе»
            cities, _ = find_places(
                session, place_candidates(parsed.place_text), fuzzy=False
            )
        buttons = _city_buttons(session, cities)
    if not buttons:
        await message.answer(
            "Не нашёл такого города. Попробуй написать иначе: "
            "по-русски или по-английски."
        )
        return
    buttons.append(
        [InlineKeyboardButton(text="🔁 Поискать ещё", callback_data="set_city")]
    )
    await message.answer(
        "Вот что я нашёл, выбери свой город:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )


@router.callback_query(F.data.startswith("pick_city:"))
async def city_picked(callback: CallbackQuery, state: FSMContext) -> None:
    city_id = int((callback.data or "pick_city:0").split(":", 1)[1])
    with SessionLocal() as session:
        # Кнопка из старого сообщения может вести на район.
        city_id = city_of_district(session, city_id)
        city = session.get(City, city_id)
        country_code = city.country_code if city else None
    prepare_move(callback.from_user.id, country_code)
    with SessionLocal.begin() as session:
        city = session.get(City, city_id)
        if city is None:
            label = None
            nearby, kb = None, MAIN_MENU_KB
        else:
            moved = set_location(session, callback.from_user.id, city)
            me = callback.from_user
            update_name(session, me.id, me.first_name, me.username, me.last_name)
            track(
                session, "location_updated", callback.from_user.id, {"moved": moved}
            )
            label = city_label(session, city)
            session.flush()
            nearby = who_is_here(session, callback.from_user.id, city)
            step, kb = next_step(session, callback.from_user.id)
    if label is None:
        await callback.answer("Этого города больше нет в списке.", show_alert=True)
        return
    await state.clear()
    if callback.message is not None:
        # Убрать нижнюю reply-клавиатуру и показать inline-меню одним
        # сообщением Telegram не позволяет — поэтому два.
        await callback.message.answer(
            f"Сохранил! Твой город: {label}. Обновлено только что.",
            reply_markup=ReplyKeyboardRemove(),
        )
        await callback.message.answer(nearby or step, reply_markup=kb)
    await callback.answer()
