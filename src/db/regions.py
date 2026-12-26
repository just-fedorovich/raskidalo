"""Чья это строка: основа для разделения базы на РФ и остальных (ADR-23).

Правило: строка принадлежит одному человеку и не указывает на другого.
Тогда при разделении она целиком уезжает в базу своего владельца.
За правилом следит tests/test_regions.py: новая таблица должна попасть сюда.
"""

# Таблица -> колонка с telegram_id владельца. Порядок — для вставки (FK).
OWNER_COLUMN = {
    "users": "telegram_id",
    "locations": "user_id",
    "visibility_settings": "user_id",
    "friend_links": "owner_id",
    "trips": "user_id",
    "country_stays": "user_id",
    "roll_marks": "user_id",
}

# Владелец записан хешем (src/services/analytics.py), а не telegram_id.
ANON_OWNER_COLUMN = {"analytics_events": "user_id_anon"}

# Справочники без данных людей: одинаковы в обеих базах.
SHARED = ("countries", "cities")

# Кто в какой базе. Заполнена только в основной (src/db/split.py).
MAIN_ONLY = ("region_people",)
