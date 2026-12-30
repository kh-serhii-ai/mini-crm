"""Правила без бази та HTTP: гроші, дати, підписи."""
import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

STATUSES = {
    "issued": "Виставлено",
    "waiting": "Очікуємо",
    "partial": "Частково оплачено",
    "paid": "Оплачено",
    "refund": "Повернення",
}
MAX_AMOUNT = 100_000_000_000  # 1 млрд грн у копійках


class FormError(ValueError):
    """Помилка вводу, текст якої показуємо людині."""


def today() -> date:
    return datetime.now(ZoneInfo("Europe/Kyiv")).date()


def parse_money(text: str) -> int:
    """'12 500,50' -> 1250050 копійок."""
    cleaned = re.sub(r"\s", "", text).replace(",", ".")
    if not re.fullmatch(r"[0-9]{1,12}(\.[0-9]{1,2})?", cleaned):
        raise FormError("Введіть суму числом, наприклад 12500 або 12500,50")
    kopecks = int(Decimal(cleaned) * 100)
    if kopecks <= 0:
        raise FormError("Сума має бути більшою за нуль")
    if kopecks > MAX_AMOUNT:
        raise FormError("Сума завелика, перевірте кількість нулів")
    return kopecks


def parse_date(text: str, label: str) -> date:
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
            raise ValueError
        value = date.fromisoformat(text)
    except ValueError:
        raise FormError(f"Вкажіть дату: {label}") from None
    if not 2000 <= value.year <= 2100:
        raise FormError(f"Перевірте рік: {label}")
    return value


def clean_text(text: str) -> str:
    """Прибирає невидимі та керівні символи, зайві пробіли."""
    text = re.sub(r"\s+", " ", text)
    return "".join(c for c in text if not unicodedata.category(c).startswith("C")).strip()


def money_input(kopecks: int) -> str:
    whole, rest = divmod(kopecks, 100)
    return f"{whole},{rest:02d}" if rest else str(whole)


def money(kopecks: int) -> str:
    whole, rest = divmod(kopecks, 100)
    text = f"{whole:,}".replace(",", "\u00a0")
    return f"{text},{rest:02d}\u00a0₴" if rest else f"{text}\u00a0₴"


def plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return few
    return many


def days(n: int) -> str:
    return plural(n, "день", "дні", "днів")


def human_date(value: str) -> str:
    return date.fromisoformat(value).strftime("%d.%m.%Y")


def overdue_days(due_on: str, remaining: int) -> int:
    """Скільки днів минуло після строку оплати. У день строку ще 0."""
    if remaining <= 0:
        return 0
    return max(0, (today() - date.fromisoformat(due_on)).days)


def initials(name: str) -> str:
    """Дві літери для кружечка: 'ТОВ «Північний склад»' -> 'ПС'."""
    words = [w for w in re.findall(r"[^\W\d_][\w'’]*", name) if w.upper() not in ("ТОВ", "ФОП", "ПП")]
    return "".join(w[0] for w in words[:2]).upper() or "?"
