import argparse
import hashlib
import json
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

from rucatalog.domain import Feed, price_to_cent, rub


_PRODUCTS = {
    "MTP03HN/A": ("iPhone 15", "Apple iPhone 15 128 ГБ, чёрный"),
    "MYEA3HN/A": ("iPhone 16", "Apple iPhone 16 128 ГБ, розовый"),
    "MG6L4HN/A": ("iPhone 17", "Apple iPhone 17 256 ГБ, голубой"),
    "MG8H4ZA/A": ("iPhone 17", "Apple iPhone 17 Pro 256 ГБ, оранжевый"),
}
_SOURCES = (
    ("kns.html", "КНС", "https://www.kns.ru/catalog/smartfony/apple/",
     "goods-item", "goods-name", "goods-price1", "в наличии"),
    ("positronica.html", "Позитроника", "https://positronica.ru/catalog/smartfony/apple/?method=asc&sort=price",
     "product_catalog", "product__title", "product__price", "в корзину"),
)
_VOID = set("area base br col embed hr img input link meta param source track wbr".split())


class Cards(HTMLParser):
    def __init__(self, card_class, title_class, price_class):
        super().__init__()
        self.card_class = card_class
        self.fields = {title_class: "title", price_class: "price"}
        self.frames = []
        self.current = None
        self.cards = []

    def handle_starttag(self, tag, raw_attributes):
        attributes = dict(raw_attributes)
        classes = attributes.get("class", "").split()
        if self.card_class in classes and self.current is None:
            self.current = {"title": [], "price": [], "all": [], "link": ""}
            self.frames = [(tag, "card")]
            return
        if self.current is None or tag in _VOID:
            return
        role = next((self.fields[name] for name in classes if name in self.fields), None)
        self.frames.append((tag, role))
        if tag == "a" and (role == "title" or "product__content" in classes):
            self.current["link"] = attributes.get("href", "")

    def handle_endtag(self, tag):
        for i in range(len(self.frames) - 1, -1, -1):
            if self.frames[i][0] == tag:
                del self.frames[i:]
                if not self.frames:
                    self.cards.append(self.current)
                    self.current = None
                break

    def handle_data(self, data):
        if self.current is not None and not any(tag in {"script", "style"} for tag, _ in self.frames):
            self.current["all"].append(data)
            for _, role in self.frames:
                if role in {"title", "price"}:
                    self.current[role].append(data)


def _export(path, spec):
    _, source, url, card_class, title_class, price_class, stock = spec
    content = path.read_bytes()
    parser = Cards(card_class, title_class, price_class)
    parser.feed(content.decode("utf-8-sig"))
    parser.close()
    offers = {}
    for card in parser.cards:
        title = " ".join(" ".join(card["title"]).split())
        part = re.search(r"\b([A-Z][A-Z0-9]{5,8}/A)\b", title, re.IGNORECASE)
        if not part or part.group(1).upper() not in _PRODUCTS:
            continue
        mpn = part.group(1).upper()
        series, canonical_title = _PRODUCTS[mpn]
        price = price_to_cent(" ".join(" ".join(card["price"]).split()))
        if price is None or not card["link"]:
            raise ValueError(f"{source}, {mpn}: цена или ссылка отсутствует")
        status = " ".join(" ".join(card["all"]).casefold().split())
        offers[mpn] = {
            "offer_id": mpn, "title": canonical_title, "brand": "Apple", "mpn": mpn,
            "price": rub(price), "available": stock in status and "нет в наличии" not in status,
            "category": "Смартфоны", "series": series, "url": urljoin(url, card["link"]),
        }
    if offers.keys() != _PRODUCTS.keys():
        raise ValueError(f"{source}: не найдены позиции {_PRODUCTS.keys() - offers.keys()}")
    sha = hashlib.sha256(content).hexdigest()
    observed_at = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")
    return {
        "source_id": source, "batch_id": sha[:16], "observed_at": observed_at,
        "offers": list(offers.values()),
        "provenance": {"kind": "public_store_catalog_snapshot", "catalog_url": url, "raw_sha256": sha},
    }


def main():
    parser = argparse.ArgumentParser(description="Собрать JSON-фиды по сохранённым страницам КНС и Позитроники")
    parser.add_argument("downloads", type=Path, help="Папка с kns.html и positronica.html")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    feeds = [(spec[0], _export(args.downloads / spec[0], spec)) for spec in _SOURCES]
    for _, payload in feeds:
        Feed.from_payload(payload)
    args.output.mkdir(parents=True, exist_ok=True)
    for name, payload in feeds:
        target = args.output / Path(name).with_suffix(".json")
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"{target.name}: {len(payload['offers'])} предложений, {payload['observed_at']}")


if __name__ == "__main__":
    main()
