import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from urllib.parse import urlsplit


_GROUP_SPACE = " \u00a0\u202f"
_PRICE = re.compile(
    rf"([0-9]+|[0-9]{{1,3}}(?:[{_GROUP_SPACE}][0-9]{{3}})+)"
    r"(?:[.,]([0-9]{1,2}))?\s*(?:₽|RUB|руб\.?)?",
    re.IGNORECASE,
)


class ValidationError(ValueError):
    """Данные не соответствуют входному контракту."""


def category_and_series(category, series):
    """Принять прежнее обозначение линейки iPhone в поле category."""
    if category.casefold().startswith("iphone "):
        return "Смартфоны", series or category
    return category, series


def price_to_cent(value):
    """Преобразовать положительную цену в копейки или вернуть None."""
    if not isinstance(value, (str, int, float, Decimal)) or isinstance(value, bool):
        return None
    match = _PRICE.fullmatch(str(value).strip())
    if match is None:
        return None
    whole, fraction = match.groups()
    whole = re.sub(r"\s", "", whole).lstrip("0") or "0"
    if len(whole) > 9:
        return None
    cents = int(whole) * 100 + int((fraction or "").ljust(2, "0"))
    return cents or None


def rub(cents):
    """Представить целое число копеек как строку с двумя знаками после точки."""
    whole, fraction = divmod(cents, 100)
    return f"{whole}.{fraction:02d}"


def valid_ean(value):
    if not isinstance(value, str) or re.fullmatch(r"[0-9]{13}", value) is None:
        return False
    total = sum(int(digit) * weight for digit, weight in zip(value[:12], (1, 3) * 6))
    return (-total) % 10 == int(value[-1])


def utc_timestamp(value):
    if not isinstance(value, str):
        raise ValidationError("ожидается дата и время в ISO 8601 с часовым поясом")
    try:
        timestamp = datetime.fromisoformat(value)
        if timestamp.tzinfo is not None:
            return timestamp.astimezone(timezone.utc).isoformat(timespec="microseconds").replace(
                "+00:00", "Z"
            )
    except (ValueError, OverflowError):
        pass
    raise ValidationError("ожидается дата и время в ISO 8601 с часовым поясом")


def _required_text(data, field):
    value = data.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field}: ожидается непустая строка")
    return value.strip()


def _optional_text(data, field):
    if field not in data:
        return ""
    return _required_text(data, field)


@dataclass(frozen=True)
class Offer:
    offer_id: str
    ean: str | None
    title: str
    price_cents: int
    available: bool
    category: str = ""
    url: str = ""
    brand: str = ""
    mpn: str = ""
    series: str = ""

    @classmethod
    def from_payload(cls, data):
        if not isinstance(data, dict):
            raise ValidationError("ожидается объект предложения")
        offer_id = _required_text(data, "offer_id")
        ean = data.get("ean")
        if ean is not None and not valid_ean(ean):
            raise ValidationError("ean: ожидается корректный EAN-13 в виде строки")
        title = _required_text(data, "title")
        if "price" not in data and "cost" in data:
            raise ValidationError("price: поле отсутствует, получено cost. Проверьте контракт фида")
        cents = price_to_cent(data.get("price"))
        if cents is None:
            raise ValidationError("price: ожидается цена от 0,01 до 999 999 999,99 RUB")
        available = data.get("available")
        if not isinstance(available, bool):
            raise ValidationError("available: ожидается true или false")
        url = _optional_text(data, "url")
        if url:
            try:
                address = urlsplit(url)
                if address.scheme not in {"https", "http"} or not address.hostname:
                    raise ValueError
            except ValueError as error:
                raise ValidationError("url: ожидается ссылка HTTP или HTTPS") from error
        category, series = category_and_series(_optional_text(data, "category"), _optional_text(data, "series"))
        return cls(
            offer_id, ean, title, cents, available,
            category, url, _optional_text(data, "brand"), _optional_text(data, "mpn"), series,
        )


@dataclass(frozen=True)
class Feed:
    source_id: str
    batch_id: str
    observed_at: str
    offers: tuple[Offer, ...]

    @classmethod
    def from_payload(cls, data):
        if not isinstance(data, dict):
            raise ValidationError("ожидается объект фида")
        source_id = _required_text(data, "source_id")
        batch_id = _required_text(data, "batch_id")
        try:
            observed_at = utc_timestamp(data.get("observed_at"))
        except ValidationError as error:
            raise ValidationError(f"observed_at: {error}") from error
        raw_offers = data.get("offers")
        if not isinstance(raw_offers, list) or not raw_offers:
            raise ValidationError("offers: ожидается непустой массив предложений")

        offers = []
        seen_ids = set()
        for index, raw_offer in enumerate(raw_offers):
            try:
                offer = Offer.from_payload(raw_offer)
                if offer.offer_id in seen_ids:
                    raise ValidationError(f"offer_id повторяется: {offer.offer_id}")
            except ValidationError as error:
                raise ValidationError(f"offers[{index}]: {error}") from error
            seen_ids.add(offer.offer_id)
            offers.append(offer)
        return cls(source_id, batch_id, observed_at, tuple(offers))
