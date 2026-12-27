from datetime import datetime, timezone


def utcnow() -> datetime:
    """Текущее время в UTC без tzinfo: в БД храним «наивный» UTC (ADR-7)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def plural(n: int, one: str, few: str, many: str) -> str:
    """«1 день», «2 дня», «5 дней»."""
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} {one}"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return f"{n} {few}"
    return f"{n} {many}"


def time_ago(then: datetime) -> str:
    """«только что», «5 мин назад», «3 ч назад», «вчера», «6 дней назад», «2 месяца назад»."""
    minutes = int((utcnow() - then).total_seconds() // 60)
    if minutes < 1:
        return "только что"
    if minutes < 60:
        return f"{minutes} мин назад"
    hours = minutes // 60
    if hours < 24:
        return f"{hours} ч назад"
    days = hours // 24
    if days == 1:
        return "вчера"
    if days < 30:
        return f"{plural(days, 'день', 'дня', 'дней')} назад"
    if days < 365:
        months = days // 30
        return "месяц назад" if months == 1 else f"{plural(months, 'месяц', 'месяца', 'месяцев')} назад"
    return "больше года назад"
