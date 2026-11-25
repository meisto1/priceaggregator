import json
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from .domain import Feed, Offer, ValidationError, category_and_series, rub, utc_timestamp
from .matching import MatchIndex


_SCHEMA = """
CREATE TABLE IF NOT EXISTS batches (
    source_id TEXT NOT NULL,
    batch_id TEXT NOT NULL,
    PRIMARY KEY (source_id, batch_id)
);

CREATE TABLE IF NOT EXISTS products (
    ean TEXT PRIMARY KEY NOT NULL,
    title TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS offers (
    source_id TEXT NOT NULL,
    offer_id TEXT NOT NULL,
    ean TEXT NOT NULL REFERENCES products(ean),
    price_cents INTEGER NOT NULL,
    available INTEGER NOT NULL,
    observed_at TEXT NOT NULL,
    PRIMARY KEY (source_id, offer_id)
);

CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY,
    ean TEXT NOT NULL REFERENCES products(ean),
    source_id TEXT NOT NULL,
    offer_id TEXT NOT NULL,
    price_cents INTEGER NOT NULL,
    available INTEGER NOT NULL,
    observed_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS offers_by_product ON offers(ean);
CREATE INDEX IF NOT EXISTS history_by_product_time ON history(ean, observed_at);

CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY,
    source_id TEXT NOT NULL,
    batch_id TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    payload TEXT NOT NULL,
    candidate TEXT REFERENCES products(ean),
    reason TEXT NOT NULL,
    status TEXT NOT NULL,
    FOREIGN KEY (source_id, batch_id) REFERENCES batches(source_id, batch_id)
);

CREATE TABLE IF NOT EXISTS review_actions (
    id INTEGER PRIMARY KEY,
    review_id INTEGER NOT NULL REFERENCES reviews(id),
    action TEXT NOT NULL,
    ean TEXT REFERENCES products(ean),
    actor TEXT NOT NULL,
    occurred_at TEXT NOT NULL
);
"""

_PRODUCT_FILTER = """
    (instr(casefold(products.title), :query) > 0 OR instr(products.ean, :code) > 0
     OR instr(casefold(products.mpn), :query) > 0)
    AND (:category = '' OR casefold(coalesce(nullif(products.category, ''), 'Без категории')) = :category)
    AND (:series = '' OR casefold(products.series) = :series)
"""


def _product_filter_values(query, category, series):
    category, series = category_and_series(category, series)
    return {
        "query": query.casefold(), "code": query,
        "category": category.casefold(), "series": series.casefold(),
    }


class ProductNotFound(LookupError):
    """Товар с указанным EAN отсутствует."""


@dataclass(frozen=True)
class ImportReport:
    published: int = 0
    queued: int = 0
    unmatched: int = 0
    repeated: bool = False


class Catalog:
    def __init__(self, path):
        self.path = Path(path).resolve()

    def _connect(self):
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def check(self):
        with closing(self._connect()) as connection:
            connection.execute("SELECT ean FROM products LIMIT 1").fetchone()

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection, connection:
            connection.executescript(_SCHEMA)
            connection.execute("BEGIN IMMEDIATE")
            for table, names in {
                "products": ("category", "brand", "mpn", "series"),
                "offers": ("url",),
            }.items():
                columns = {
                    row["name"] for row in connection.execute("SELECT name FROM pragma_table_info(?)", (table,))
                }
                for name in names:
                    if name not in columns:
                        connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")
            connection.execute(
                """
                UPDATE products SET category = 'Смартфоны', series = coalesce(nullif(series, ''), category)
                WHERE lower(category) LIKE 'iphone %'
                """
            )

    def import_feed(self, payload):
        """Принять весь фид и вернуть число опубликованных предложений."""
        return self.ingest(payload).published

    def ingest(self, payload):
        feed = Feed.from_payload(payload)
        with closing(self._connect()) as connection, connection:
            accepted = connection.execute(
                "INSERT INTO batches VALUES (?, ?) ON CONFLICT DO NOTHING",
                (feed.source_id, feed.batch_id),
            )
            if accepted.rowcount == 0:
                return ImportReport(repeated=True)

            published = queued = unmatched = 0
            index = MatchIndex(connection.execute("SELECT ean, title, category, brand, mpn, series FROM products"))
            for offer in feed.offers:
                decision, ean, score = index.match(offer)
                candidate = ean if ean in index.products else None
                anomalous = candidate and self._price_anomaly(connection, feed, offer, candidate)
                if decision in {"exact", "auto", "new_article"} and not anomalous:
                    publish_product = offer.ean is not None or decision == "new_article"
                    self._publish(connection, feed.source_id, feed.observed_at, offer, ean, publish_product)
                    if publish_product:
                        index.remember(connection.execute(
                            "SELECT ean, title, category, brand, mpn, series FROM products WHERE ean = ?", (ean,)
                        ).fetchone())
                    published += 1
                    continue
                status = "unmatched" if decision == "reject" else "pending"
                reason = "Падение цены более чем на 70%" if anomalous else f"Сходство {score:.1%}"
                self._queue(
                    connection, feed, offer, candidate, reason, status
                )
                if status == "unmatched":
                    unmatched += 1
                else:
                    queued += 1
        return ImportReport(published, queued, unmatched)

    def _price_anomaly(self, connection, feed, offer, ean):
        previous = connection.execute(
            """
            SELECT price_cents FROM offers
            WHERE source_id = ? AND offer_id = ? AND ean = ? AND observed_at <= ?
            """,
            (feed.source_id, offer.offer_id, ean, feed.observed_at),
        ).fetchone()
        return previous is not None and offer.price_cents * 10 < previous["price_cents"] * 3

    def _queue(self, connection, feed, offer, candidate, reason, status):
        connection.execute(
            """
            INSERT INTO reviews (source_id, batch_id, observed_at, payload, candidate, reason, status)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (feed.source_id, feed.batch_id, feed.observed_at, json.dumps(asdict(offer)), candidate, reason, status),
        )

    def _publish(self, connection, source, observed_at, offer, ean, publish_product=False):
        if publish_product:
            connection.execute(
                """
                INSERT INTO products (ean, title, category, brand, mpn, series) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (ean) DO UPDATE SET
                    category = coalesce(nullif(products.category, ''), excluded.category),
                    series = CASE WHEN products.category = '' OR lower(products.category) = lower(excluded.category)
                        THEN coalesce(nullif(products.series, ''), excluded.series) ELSE products.series END,
                    brand = coalesce(nullif(products.brand, ''), excluded.brand),
                    mpn = coalesce(nullif(products.mpn, ''), excluded.mpn)
                """,
                (ean, offer.title, offer.category, offer.brand, offer.mpn, offer.series),
            )
        values = (source, offer.offer_id, ean, offer.price_cents, offer.available, observed_at)
        connection.execute(
            """
            INSERT INTO offers (source_id, offer_id, ean, price_cents, available, observed_at, url)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (source_id, offer_id) DO UPDATE SET
                ean = excluded.ean,
                price_cents = excluded.price_cents,
                available = excluded.available,
                observed_at = excluded.observed_at,
                url = excluded.url
            WHERE excluded.observed_at >= offers.observed_at
            """,
            (*values, offer.url),
        )
        connection.execute(
            """
            INSERT INTO history (source_id, offer_id, ean, price_cents, available, observed_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            values,
        )

    def groups(self):
        with closing(self._connect()) as connection:
            connection.create_function("casefold", 1, str.casefold)
            rows = connection.execute(
                """
                SELECT coalesce(nullif(category, ''), 'Без категории') AS category, series, count(*) AS count
                FROM products
                GROUP BY casefold(coalesce(nullif(category, ''), 'Без категории')), casefold(series)
                ORDER BY category, series
                """
            )
            return [dict(row) for row in rows]

    def search(self, query="", category="", series=""):
        with closing(self._connect()) as connection:
            connection.create_function("casefold", 1, str.casefold)
            rows = connection.execute(
                f"""
                SELECT ean AS id, title, category, series FROM products
                WHERE {_PRODUCT_FILTER}
                ORDER BY title, ean
                """,
                _product_filter_values(query, category, series),
            )
            return [dict(row) for row in rows]

    def browse(self, query, category, since, until, *, series="", available=False, maximum=None, sort="title"):
        with closing(self._connect()) as connection:
            connection.create_function("casefold", 1, str.casefold)
            rows = connection.execute(
                f"""
                WITH prices AS (
                    SELECT ean, min(price_cents) AS amount
                    FROM offers
                    WHERE available = 1 AND observed_at BETWEEN :since AND :until
                    GROUP BY ean
                )
                SELECT products.ean AS id, products.title, products.category, products.series,
                       products.brand, products.mpn, prices.amount
                FROM products LEFT JOIN prices ON prices.ean = products.ean
                WHERE {_PRODUCT_FILTER}
                  AND (:available = 0 OR prices.amount IS NOT NULL)
                  AND (:maximum IS NULL OR prices.amount <= :maximum)
                ORDER BY CASE WHEN :sort <> 'title' THEN prices.amount IS NULL END,
                         CASE WHEN :sort = 'price_asc' THEN prices.amount END ASC,
                         CASE WHEN :sort = 'price_desc' THEN prices.amount END DESC,
                         products.title, products.ean
                """,
                dict(_product_filter_values(query, category, series), since=since, until=until,
                     available=available, maximum=maximum, sort=sort),
            )
            products = []
            for row in rows:
                product = dict(row)
                amount = product.pop("amount")
                product["min_available_price"] = rub(amount) if amount is not None else None
                products.append(product)
            return products

    def _require_product(self, connection, ean):
        product = connection.execute(
            "SELECT ean AS id, title, category, series FROM products WHERE ean = ?", (ean,)
        ).fetchone()
        if product is None:
            raise ProductNotFound(ean)
        return dict(product)

    def product(self, ean, since=None, until=None):
        with closing(self._connect()) as connection:
            product = self._require_product(connection, ean)
            offers = connection.execute(
                """
                SELECT source_id, offer_id, price_cents, available, observed_at, url
                FROM offers WHERE ean = ?
                    AND (? IS NULL OR observed_at >= ?)
                    AND (? IS NULL OR observed_at <= ?)
                ORDER BY price_cents, source_id, offer_id
                """,
                (ean, since, since, until, until),
            ).fetchall()
        minimum = min((row["price_cents"] for row in offers if row["available"]), default=None)
        product["min_available_price"] = rub(minimum) if minimum is not None else None
        product["currency"] = "RUB"
        product["offers"] = [_price_record(offer) for offer in offers]
        return product

    def reviews(self):
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """
                SELECT id, source_id, observed_at, payload, candidate, reason, status
                FROM reviews WHERE status IN ('pending', 'unmatched') ORDER BY id
                """
            )
            items = []
            for row in rows:
                item = dict(row)
                offer = json.loads(item.pop("payload"))
                item["title"] = offer["title"]
                item["offer_id"] = offer["offer_id"]
                item["price"] = rub(offer["price_cents"])
                items.append(item)
            return items

    def decide(self, review_id, action, actor, ean=None):
        if action not in ("approve", "reassign", "reject"):
            raise ValidationError("Неизвестное действие модерации")
        if not isinstance(actor, str) or not actor.strip():
            raise ValidationError("Укажите имя проверяющего")
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM reviews WHERE id = ?", (review_id,)).fetchone()
            if row is None:
                raise ValidationError("Предложение не найдено в очереди")
            if row["status"] not in {"pending", "unmatched"}:
                raise ValidationError("Решение по предложению уже записано")
            if action == "reject":
                target = None
                status = "rejected"
            else:
                target = ean if action == "reassign" else row["candidate"]
                if not isinstance(target, str) or not target:
                    raise ValidationError("Для публикации укажите идентификатор существующего товара")
                self._require_product(connection, target)
                offer = Offer(**json.loads(row["payload"]))
                self._publish(connection, row["source_id"], row["observed_at"], offer, target)
                status = "approved"
            occurred = utc_timestamp(datetime.now(timezone.utc).isoformat())
            connection.execute("UPDATE reviews SET status = ? WHERE id = ?", (status, review_id))
            connection.execute(
                "INSERT INTO review_actions (review_id, action, ean, actor, occurred_at) VALUES (?, ?, ?, ?, ?)",
                (review_id, action, target, actor.strip(), occurred),
            )
        return {"id": review_id, "status": status, "ean": target}

    def backup(self, destination):
        target = Path(destination).resolve()
        if target == self.path:
            raise ValidationError("Укажите отдельный файл для копии")
        if not self.path.is_file():
            raise ValidationError("Исходный файл базы не найден")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb"):
            pass
        try:
            with closing(self._connect()) as source, closing(sqlite3.connect(target)) as backup:
                source.backup(backup)
        except (OSError, sqlite3.Error):
            target.unlink(missing_ok=True)
            raise

    def history(self, ean, since=None, until=None):
        """Вернуть наблюдения в диапазоне [since, until) по времени UTC."""
        with closing(self._connect()) as connection:
            self._require_product(connection, ean)
            rows = connection.execute(
                """
                SELECT source_id, offer_id, price_cents, available, observed_at FROM history
                WHERE ean = ?
                  AND (? IS NULL OR observed_at >= ?)
                  AND (? IS NULL OR observed_at < ?)
                ORDER BY observed_at, id
                """,
                (ean, since, since, until, until),
            )
            return [_price_record(row) for row in rows]


def _price_record(row):
    record = dict(row)
    record["price"] = rub(record.pop("price_cents"))
    record["available"] = bool(record["available"])
    return record
