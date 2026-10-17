import json
import re
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree

from .domain import ValidationError


FEED_SUFFIXES = {".json", ".xml", ".yml"}


def read_feed(path, source_id=None, batch_id=None, observed_at=None):
    path = Path(path)
    suffix = path.suffix.casefold()
    if suffix == ".json":
        return json.loads(path.read_text(encoding="utf-8-sig"), parse_float=Decimal)
    if suffix not in FEED_SUFFIXES:
        raise ValidationError("Формат фида должен быть JSON, XML или YML")
    raw = path.read_bytes()
    declared_cp1251 = re.search(rb"""encoding=["'](?:windows-1251|cp1251)["']""", raw[:200], re.I)
    text = raw.decode("cp1251" if declared_cp1251 else "utf-8-sig")
    return _read_yml(text, source_id, batch_id, observed_at)


def _read_yml(text, source_id, batch_id, observed_at):
    text = re.sub(r"""<!DOCTYPE\s+yml_catalog\s+SYSTEM\s+(['"])shops\.dtd\1\s*>""", "", text)
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", text, flags=re.IGNORECASE):
        raise ValidationError("Поддерживается только стандартное объявление shops.dtd без сущностей")
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as error:
        raise ValidationError(f"Некорректный XML: {error}") from error
    for element in root.iter():
        element.tag = element.tag.rsplit("}", 1)[-1]
    if root.tag != "yml_catalog" or root.find("shop") is None:
        raise ValidationError("Ожидается YML с корневым элементом yml_catalog и блоком shop")
    shop = root.find("shop")
    categories = {
        category.get("id"): ((category.text or "").strip(), category.get("parentId"))
        for category in shop.findall("categories/category")
        if category.get("id")
    }

    offers = []
    for offer in shop.findall("offers/offer"):
        currency = offer.findtext("currencyId", "RUB").strip()
        if currency not in {"RUB", "RUR"}:
            raise ValidationError(f"Предложение {offer.get('id')}: поддерживается только RUB")
        available = offer.get("available", "true").casefold()
        item = {
            "offer_id": offer.get("id"),
            "title": offer.findtext("name") or offer.findtext("model"),
            "available": {"true": True, "false": False}.get(available),
        }
        for field in ("price", "cost"):
            element = offer.find(field)
            if element is not None:
                item[field] = element.text
        for key, tags in {
            "ean": ("barcode",),
            "brand": ("VendorName", "vendor"),
            "mpn": ("vendorCode", "sku"),
            "url": ("url",),
        }.items():
            values = (offer.findtext(tag, "").strip() for tag in tags)
            value = next((value for value in values if value), "")
            if value:
                item[key] = value
        path = _category_path(offer.findtext("categoryId", "").strip(), categories)
        if path:
            item["category"] = path[0]
            if len(path) > 1:
                item["series"] = " / ".join(path[1:])
        offers.append(item)
    return {
        "source_id": source_id or root.get("source_id"),
        "batch_id": batch_id or root.get("batch_id"),
        "observed_at": observed_at or root.get("date"),
        "offers": offers,
    }


def _category_path(key, categories):
    seen = set()
    path = []
    while key in categories and key not in seen:
        seen.add(key)
        name, key = categories[key]
        if name:
            path.append(name)
    return list(reversed(path))
