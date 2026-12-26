"""Билет поездки (Этап 12): картинка с маршрутом и датами.

На картинке нет имён друзей, поэтому её можно пересылать в любой чат.
Стиль — из брифа визуальной идентичности: красный, тёплый белый,
почти чёрный, канцелярские булавки. Без самолётов и карты.
"""

import math
from datetime import date
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONTS = Path(__file__).resolve().parent.parent / "assets" / "fonts"
W, H = 1280, 800
RED, RED_DARK = "#E4261C", "#C41A12"
PAPER, INK, MUTED = "#FFF6EC", "#1B1614", "#8C7F76"
STUB_X = 905  # линия отрыва
LEFT, RIGHT, TOP, BOTTOM = 70, W - 70, 110, H - 110


@lru_cache
def _font(name: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONTS / f"Unbounded_{name}.ttf"), size)


def _fit(text: str, max_width: int, size: int, floor: int = 24):
    """Крупнейший кегль, при котором строка влезает; дальше — многоточие."""
    while size > floor and _font("800ExtraBold", size).getlength(text) > max_width:
        size -= 2
    font = _font("800ExtraBold", size)
    while font.getlength(text) > max_width and len(text) > 2:
        text = text[:-2].rstrip() + "…"
    return text, font


def _pin(draw: ImageDraw.ImageDraw, x: float, y: float, r: float, angle: float,
         head: str, needle: str) -> None:
    """Канцелярская булавка: (x, y) — остриё."""
    length = r * 3.6
    hx = x + length * math.sin(angle)
    hy = y - length * math.cos(angle)
    draw.line((x, y, hx, hy), fill=needle, width=max(3, round(r * 0.22)))
    draw.ellipse((hx - r, hy - r, hx + r, hy + r), fill=head)


@lru_cache(maxsize=1)
def _background() -> Image.Image:
    """Всё, кроме текста. Рисуется один раз вдвое крупнее — ради гладких краёв."""
    s = 2
    image = Image.new("RGB", (W * s, H * s), RED)
    draw = ImageDraw.Draw(image)
    # Раскиданные булавки на фоне.
    for x, y, r, a in (
        (60, 95, 13, 0.5), (330, 92, 10, -0.7), (640, 88, 12, 0.9),
        (1010, 94, 10, -0.4), (1225, 90, 13, -0.6), (150, 785, 11, 0.8),
        (480, 780, 13, -0.5), (800, 786, 10, 0.4), (1110, 782, 12, 0.9),
    ):
        _pin(draw, x * s, y * s, r * s, a, PAPER, RED_DARK)
    # Бумага с вырезами на линии отрыва.
    draw.rounded_rectangle(
        (LEFT * s, TOP * s, RIGHT * s, BOTTOM * s), 36 * s, fill=PAPER
    )
    x = STUB_X * s
    for y in (TOP * s, BOTTOM * s):
        draw.ellipse((x - 26 * s, y - 26 * s, x + 26 * s, y + 26 * s), fill=RED)
    for y in range((TOP + 48) * s, (BOTTOM - 40) * s, 26 * s):
        draw.ellipse((x - 4 * s, y - 4 * s, x + 4 * s, y + 4 * s), fill=RED)
    pin_y = (BOTTOM - 44) * s
    _pin(draw, (RIGHT - 110) * s, pin_y, 20 * s, 0.45, RED, INK)
    _pin(draw, (RIGHT - 165) * s, pin_y, 13 * s, -0.35, INK, MUTED)
    return image.resize((W, H), Image.Resampling.LANCZOS)


def _dates(first: date, last: date) -> str:
    if first == last:
        return f"{first:%d.%m}"
    return f"{first:%d.%m} – {last:%d.%m}"


def render_ticket(
    city: str,
    country: str,
    first: date,
    last: date,
    home: str | None = None,
    distance_km: int | None = None,
) -> bytes:
    """PNG 1280×800. Рисуется примерно за 0,1 с."""
    small = _background().copy()
    draw = ImageDraw.Draw(small)

    x0, width = LEFT + 56, STUB_X - LEFT - 112
    label = _font("500Medium", 22)
    draw.text((x0, TOP + 50), "RASKIDALO", font=_font("800ExtraBold", 30), fill=RED)
    draw.text((x0 + width, TOP + 58), "билет к своим", font=label, fill=MUTED,
              anchor="ra")

    if home:
        draw.text((x0, TOP + 150), "откуда", font=label, fill=MUTED)
        text, font = _fit(home, width, 44)
        draw.text((x0, TOP + 184), text, font=font, fill=INK)
    draw.text((x0, TOP + 278), "куда", font=label, fill=MUTED)
    text, font = _fit(city, width, 104)
    draw.text((x0, TOP + 385), text, font=font, fill=RED, anchor="lm")
    draw.text((x0, BOTTOM - 78), country, font=_font("500Medium", 28), fill=INK)

    # Корешок.
    sx, sw = STUB_X + 40, RIGHT - STUB_X - 76
    draw.text((sx, TOP + 58), "когда", font=label, fill=MUTED)
    text, font = _fit(_dates(first, last), sw, 42)
    draw.text((sx, TOP + 94), text, font=font, fill=INK)
    days = (last - first).days + 1
    draw.text((sx, TOP + 190), "дней", font=label, fill=MUTED)
    draw.text((sx, TOP + 220), str(days), font=_font("800ExtraBold", 60), fill=INK)
    if distance_km:
        draw.text((sx, TOP + 330), "ради своих", font=label, fill=MUTED)
        text, font = _fit(f"{distance_km:,} км".replace(",", " "), sw, 38)
        draw.text((sx, TOP + 360), text, font=font, fill=INK)

    buffer = BytesIO()
    small.save(buffer, "PNG")
    return buffer.getvalue()
