"""Разбор фразы о поездке (Этап 12): «лечу в Тбилиси 3–7 января».

Здесь только текст и календарь, без БД: даты вынимаются из фразы,
остаток разбирается на варианты названия города. Сам город ищет
services/cities.find_places.
"""

import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import product

MAX_AHEAD_DAYS = 365
MAX_TRIP_DAYS = 180

MONTHS = {
    "янв": 1, "фев": 2, "мар": 3, "апр": 4, "мая": 5, "май": 5, "мае": 5,
    "июн": 6, "июл": 7, "авг": 8, "сен": 9, "окт": 10, "ноя": 11, "дек": 12,
}
MONTHS_GEN = (
    "января", "февраля", "марта", "апреля", "мая", "июня", "июля",
    "августа", "сентября", "октября", "ноября", "декабря",
)
NUMBERS = {
    "один": 1, "одну": 1, "пару": 2, "два": 2, "две": 2, "три": 3,
    "четыре": 4, "пять": 5, "шесть": 6, "семь": 7, "восемь": 8,
    "девять": 9, "десять": 10,
}

_MONTH = (
    r"(январ[ьяе]|янв|феврал[ьяе]|фев|март[ае]?|мар|апрел[ьяе]|апр|ма[йяе]|"
    r"июн[ьяе]|июл[ьяе]|август[ае]?|авг|сентябр[ьяе]|сен|октябр[ьяе]|окт|"
    r"ноябр[ьяе]|ноя|декабр[ьяе]|дек)\b\.?"
)
_DAY = r"(\d{1,2})(?:-?го)?"
_YEAR = r"(?:\s*(20\d\d)(?:\s*г(?:ода|\.)?)?)?"
_SEP = r"\s*(?:-|по|до)\s*"
_NUM = r"(\d{1,3}|" + "|".join(NUMBERS) + r")"

RE_NUMERIC_RANGE = re.compile(
    r"\b(?:с\s+)?(\d{1,2})\.(\d{1,2})(?:\.(\d{4}|\d{2}))?"
    + _SEP + r"(\d{1,2})\.(\d{1,2})(?:\.(\d{4}|\d{2}))?(?!\d)"
)
RE_SHORT_NUMERIC_RANGE = re.compile(
    r"\b(?:с\s+)?(\d{1,2})" + _SEP + r"(\d{1,2})\.(\d{1,2})(?:\.(\d{4}|\d{2}))?(?!\d)"
)
RE_TWO_MONTHS = re.compile(
    r"\b(?:с\s+|со\s+)?" + _DAY + r"\s*" + _MONTH + _YEAR + _SEP
    + _DAY + r"\s*" + _MONTH + _YEAR
)
RE_ONE_MONTH = re.compile(
    r"\b(?:с\s+|со\s+)?" + _DAY + _SEP + _DAY + r"\s*" + _MONTH + _YEAR
)
RE_NUMERIC_DAY = re.compile(
    r"\b(?:с\s+)?(\d{1,2})\.(\d{1,2})(?:\.(\d{4}|\d{2}))?(?!\d)"
)
RE_DAY = re.compile(r"\b(?:с\s+|со\s+)?" + _DAY + r"\s*" + _MONTH + _YEAR)
RE_WHOLE_MONTH = re.compile(r"\b(?:в|на)\s+(?:весь\s+)?" + _MONTH + _YEAR)
RE_RELATIVE = re.compile(r"\b(?:с\s+)?(послезавтра|завтра|сегодня)\b")
RE_IN_DAYS = re.compile(
    r"\bчерез\s+(?:" + _NUM + r"\s+)?(день|дня|дней|недел[юиь]|недель)(?!\w)"
)
RE_WEEKEND = re.compile(
    r"\b(?:в|на)\s+(?:эти(?:х)?\s+|(следующи[ехй]+)\s+)?выходны[ехй]\b"
)
RE_NEW_YEAR = re.compile(r"\bна\s+(?:новый\s+год|нг)\b")
RE_DURATION = re.compile(
    r"\bна\s+(?:" + _NUM
    + r"\s+)?(день|дня|дней|дн|ноч[ьи]|ночей|недел[юиь]|недель|месяц)(?!\w)"
)

RE_UNTIL = re.compile(r"\b(?:по|до)\s+" + _DAY + r"(?:\s*" + _MONTH + r"|\.(\d{1,2}))?")

TRAVEL_WORDS = re.compile(
    r"\b(лечу|летим|полечу|полетим|вылетаю|прилечу|прилетаю|еду|едем|поеду|"
    r"поедем|приеду|приедем|приезжаю|уезжаю|буду|будем|собираюсь|собираемся|"
    r"планирую|планируем|хочу|хотим|мотнусь|поездка|командировка|отпуск|"
    r"билеты?)\b"
)
NOISE = {
    "я", "мы", "привет", "а", "и", "ну", "вот", "скоро", "туда", "там",
    "съездить", "слетать", "полететь", "поехать", "взял", "взяла", "купил",
    "купила", "билет", "билеты", "отпуск", "командировка", "командировку",
    "поездка", "город", "городе", "дней", "днях", "числа",
}
# После этих слов название города точно закончилось.
STOPS = {"с", "со", "к", "из", "от", "и", "по", "до", "на", "в", "за", "чтобы", "у"}


@dataclass
class ParsedTrip:
    date_from: date | None
    date_to: date | None
    place_text: str  # остаток фразы без дат, в нижнем регистре
    has_travel_word: bool
    # Даты в тексте есть, но не годятся: "past" | "far" | "long" | "invalid".
    problem: str | None = None


def clean(text: str) -> str:
    text = text.lower().replace("ё", "е")
    text = re.sub(r"[–—−]", "-", text)
    return re.sub(r"\s+", " ", text).strip()


def _month(word: str) -> int:
    return MONTHS[word[:3]]


def _number(word: str | None) -> int:
    if not word:
        return 1
    return int(word) if word.isdigit() else NUMBERS[word]


def _year(text: str | None) -> int | None:
    if not text:
        return None
    return int(text) + 2000 if len(text) == 2 else int(text)


def _resolve(
    today: date,
    start: tuple[int, int, int | None],
    end: tuple[int, int, int | None] | None,
) -> tuple[date, date]:
    """(день, месяц, год) -> даты. Без года берётся ближайшая не прошедшая
    поездка: та, что уже идёт, тоже годится."""
    d1, m1, y1 = start
    d2, m2, y2 = end or start
    explicit = y1 or y2
    if y1 is None and y2 is not None:
        y1 = y2 - 1 if (m1, d1) > (m2, d2) else y2
    years = [y1] if explicit else [today.year - 1, today.year, today.year + 1]
    last_error: ValueError | None = None
    result = None
    for year in years:
        try:
            first = date(year, m1, d1)
            last = date(y2 or (year + 1 if (m2, d2) < (m1, d1) else year), m2, d2)
        except ValueError as error:  # 31 февраля; 29 февраля не в тот год
            last_error = error
            continue
        result = (first, last)
        if last >= today:
            break
    if result is None:
        raise last_error or ValueError("нет такой даты")
    return result


def _find_dates(text: str, today: date) -> tuple[date | None, date | None, str]:
    """Вернуть (от, до, текст без дат). «до» пустое, если назван один день."""

    def cut(match: re.Match) -> str:
        return f"{text[: match.start()]} {text[match.end():]}"

    if m := RE_NUMERIC_RANGE.search(text):
        a, b, c, d, e, f = m.groups()
        first, last = _resolve(
            today, (int(a), int(b), _year(c)), (int(d), int(e), _year(f))
        )
        return first, last, cut(m)
    if m := RE_SHORT_NUMERIC_RANGE.search(text):
        a, b, c, d = m.groups()
        first, last = _resolve(
            today, (int(a), int(c), _year(d)), (int(b), int(c), _year(d))
        )
        return first, last, cut(m)
    if m := RE_TWO_MONTHS.search(text):
        a, b, c, d, e, f = m.groups()
        first, last = _resolve(
            today, (int(a), _month(b), _year(c)), (int(d), _month(e), _year(f))
        )
        return first, last, cut(m)
    if m := RE_ONE_MONTH.search(text):
        a, b, c, d = m.groups()
        # «28–3 января» — это с 28 декабря.
        month = _month(c)
        start_month = month if int(a) <= int(b) else (month - 2) % 12 + 1
        first, last = _resolve(
            today, (int(a), start_month, None if start_month != month else _year(d)),
            (int(b), month, _year(d)),
        )
        return first, last, cut(m)
    if m := RE_NUMERIC_DAY.search(text):
        a, b, c = m.groups()
        return _resolve(today, (int(a), int(b), _year(c)), None)[0], None, cut(m)
    if m := RE_DAY.search(text):
        a, b, c = m.groups()
        return _resolve(today, (int(a), _month(b), _year(c)), None)[0], None, cut(m)
    if m := RE_NEW_YEAR.search(text):
        first, last = _resolve(today, (31, 12, None), (1, 1, None))
        return first, last, cut(m)
    if m := RE_WEEKEND.search(text):
        saturday = today + timedelta(days=(5 - today.weekday()) % 7)
        if today.weekday() == 6:
            saturday = today - timedelta(days=1)
        if m.group(1):
            saturday += timedelta(days=7)
        return max(saturday, today), saturday + timedelta(days=1), cut(m)
    if m := RE_RELATIVE.search(text):
        shift = {"сегодня": 0, "завтра": 1, "послезавтра": 2}[m.group(1)]
        return today + timedelta(days=shift), None, cut(m)
    if m := RE_IN_DAYS.search(text):
        unit = 7 if m.group(2).startswith("нед") else 1
        return today + timedelta(days=_number(m.group(1)) * unit), None, cut(m)
    if m := RE_WHOLE_MONTH.search(text):
        month, year = _month(m.group(1)), _year(m.group(2))
        year = year or today.year + (month < today.month)
        last = date(year, month, monthrange(year, month)[1])
        return max(date(year, month, 1), min(today, last)), last, cut(m)
    return None, None, text


def _until(match: re.Match, first: date) -> date:
    day, word, number = match.groups()
    month = _month(word) if word else int(number) if number else first.month
    last = date(first.year, month, int(day))
    if last < first:
        last = date(first.year + 1, month, int(day))
    return last


def parse_trip(text: str, today: date) -> ParsedTrip:
    source = clean(text)
    has_verb = TRAVEL_WORDS.search(source) is not None
    days = None
    if m := RE_DURATION.search(source):
        unit = m.group(2)
        count = _number(m.group(1))
        if unit.startswith("нед"):
            days = count * 7 - 1
        elif unit == "месяц":
            days = 30
        elif unit.startswith("ноч"):
            days = count
        else:
            days = count - 1
        source = f"{source[: m.start()]} {source[m.end():]}"
    problem = None
    try:
        first, last, rest = _find_dates(source, today)
    except ValueError:
        first, last, rest, problem = None, None, source, "invalid"
    if first is not None and last is None and (m := RE_UNTIL.search(rest)):
        # «лечу 3 января в Вену до 7 января» — конец назван отдельно.
        try:
            last = _until(m, first)
            rest = f"{rest[: m.start()]} {rest[m.end():]}"
        except ValueError:
            problem = "invalid"
    if first is not None and last is None and days is not None:
        last = first + timedelta(days=max(days, 0))
    if first is not None:
        problem = check_dates(first, last or first, today)
        if problem:
            first = last = None
    return ParsedTrip(first, last, clean(rest), has_verb, problem)


def check_dates(first: date, last: date, today: date) -> str | None:
    if last < first:
        return "invalid"
    if last < today:
        return "past"
    if (first - today).days > MAX_AHEAD_DAYS:
        return "far"
    if (last - first).days > MAX_TRIP_DAYS:
        return "long"
    return None


# --- Название города в любом падеже ---

# окончание в тексте -> возможные окончания в справочнике
_ENDINGS = (
    ("ую", ("ая",)), ("ой", ("ая", "ой")), ("ом", ("ый", "ий", "ое", "")),
    ("ем", ("ий", "ее", "")), ("ие", ("ие", "ия")), ("ых", ("ые",)),
    ("их", ("ие",)), ("ах", ("ы", "и", "а")), ("ях", ("и",)),
    ("у", ("а", "")), ("ю", ("я", "ь", "й")), ("е", ("", "а", "я", "ь", "о", "й")),
    ("и", ("ь", "я", "а", "")), ("я", ("ь", "й")), ("а", ("",)),
    ("ы", ("а", "")),
)


def word_forms(word: str) -> list[str]:
    forms = [word]
    for ending, bases in _ENDINGS:
        stem = word[: -len(ending)]
        if word.endswith(ending) and len(stem) >= 2:
            forms += [stem + base for base in bases]
    return list(dict.fromkeys(forms))


def place_candidates(place_text: str) -> list[list[str]]:
    """Варианты названия: от самого длинного к короткому, в каждом —
    начальные формы. Дефисы заменены пробелами."""
    text = re.sub(r"[^\w\s'-]", " , ", TRAVEL_WORDS.sub(" ", place_text))
    match = re.search(r"(?:^|\s)(?:в|во|на)\s+(.+)", text)
    words: list[str] = []
    for word in (match.group(1) if match else text).split():
        if word == "," or word in STOPS:
            if words:
                break
            continue
        if word not in NOISE and not word.isdigit():
            words.append(word)
    result = []
    for length in range(min(len(words), 4), 0, -1):
        # Дефис дробит слово: «Санкт-Петербурге» склоняется по частям.
        parts = " ".join(words[:length]).replace("-", " ").split()[:4]
        if parts:
            options = [word_forms(part) for part in parts]
            result.append([" ".join(combo) for combo in product(*options)][:400])
    return result


def format_dates(first: date, last: date) -> str:
    """«3–7 января», «28 декабря – 3 января», «5 января»."""
    if first == last:
        return f"{first.day} {MONTHS_GEN[first.month - 1]}"
    if (first.year, first.month) == (last.year, last.month):
        return f"{first.day}–{last.day} {MONTHS_GEN[first.month - 1]}"
    return (
        f"{first.day} {MONTHS_GEN[first.month - 1]} – "
        f"{last.day} {MONTHS_GEN[last.month - 1]}"
    )
