import hashlib
import re
from collections import defaultdict
from difflib import SequenceMatcher


AUTO_MATCH = 0.95
REVIEW_MATCH = 0.80


def _normalized(text):
    return " ".join(re.findall(r"[^\W_]+", text.casefold()))


def _article(brand, mpn):
    if brand and mpn:
        return " ".join(brand.casefold().split()), "".join(mpn.casefold().split())
    return None


def _features(title):
    numbers = tuple(re.findall(r"[0-9]+", title))
    variants = set(re.findall(r"\b(?:pro|max|mini|plus|ultra|air|[0-9]+e)\b", title))
    return numbers, variants


class MatchIndex:
    def __init__(self, rows):
        self.products = {}
        self.articles = defaultdict(set)
        self.categories = defaultdict(set)
        for row in rows:
            self.remember(row)

    def remember(self, row):
        row = dict(row)
        key = row["ean"]
        self.products[key] = row
        article = _article(row["brand"], row["mpn"])
        if article:
            self.articles[article].add(key)
        if row["category"]:
            self.categories[row["category"].casefold()].add(key)

    def match(self, offer):
        """Вернуть решение, идентификатор кандидата и оценку сходства."""
        if offer.ean is not None:
            return "exact", offer.ean, 1
        article = _article(offer.brand, offer.mpn)
        title = _normalized(offer.title)
        if article:
            exact = self.articles.get(article, ())
            if len(exact) == 1:
                key = next(iter(exact))
                product = self.products[key]
                known_title = _normalized(product["title"])
                score = SequenceMatcher(None, title, known_title).ratio()
                same_category = not (offer.category and product["category"]) or (
                    offer.category.casefold() == product["category"].casefold()
                )
                compatible = _features(title) == _features(known_title) and same_category
                return ("exact" if score >= REVIEW_MATCH and compatible else "review"), key, score
            if len(exact) > 1:
                return "review", None, 1
            digest = hashlib.sha256("\0".join(article).encode()).hexdigest()[:24]
            return "new_article", f"sku-{digest}", 1

        candidates = sorted((
            (SequenceMatcher(None, title, _normalized(self.products[key]["title"])).ratio(), key)
            for key in self.categories.get(offer.category.casefold(), ())
            if not offer.series or self.products[key].get("series", "").casefold() == offer.series.casefold()
        ), reverse=True)
        if not candidates or candidates[0][0] < REVIEW_MATCH:
            return "reject", None, candidates[0][0] if candidates else 0
        score, key = candidates[0]
        unique = len(candidates) == 1 or score - candidates[1][0] >= 0.05
        compatible = _features(title) == _features(_normalized(self.products[key]["title"]))
        return ("auto" if score >= AUTO_MATCH and unique and compatible else "review"), key, score
