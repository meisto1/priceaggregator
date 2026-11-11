import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from rucatalog.api import create_server
from rucatalog.catalog import Catalog
from rucatalog.domain import Feed, ValidationError, price_to_cent, valid_ean
from rucatalog.feeds import read_feed
from rucatalog.matching import MatchIndex
from rucatalog.settings import Settings


ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
EAN = "4006381333931"


class QualityTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.catalog = Catalog(self.folder / "db.sqlite3")
        self.catalog.initialize()

    def test_price_follows_ruble_range_and_decimal_precision(self):
        for value, expected in (
            ("1 290,50 ₽", 129050), ("0,01", 1), ("999999999.99", 99999999999),
            ("0", None), ("-1", None), ("12,345", None), ("1000000000", None), (True, None),
        ):
            with self.subTest(value=value):
                self.assertEqual(price_to_cent(value), expected)

    def test_ean_checks_length_and_check_digit(self):
        self.assertTrue(valid_ean(EAN))
        for code in ("4006381333930", "01234", "400638133393x", 4006381333931):
            with self.subTest(code=code):
                self.assertFalse(valid_ean(code))

    def test_invalid_schema_leaves_all_tables_unchanged(self):
        self.catalog.import_feed(read_feed(EXAMPLES / "shop-a.json"))
        with self.assertRaisesRegex(ValidationError, r"offers\[1\].*price.*cost"):
            self.catalog.import_feed(read_feed(EXAMPLES / "fixtures" / "invalid-schema.json"))
        with closing(sqlite3.connect(self.catalog.path)) as conn:
            row = conn.execute(
                "SELECT (SELECT count(*) FROM batches), (SELECT count(*) FROM products),"
                " (SELECT count(*) FROM offers), (SELECT count(*) FROM history)"
            ).fetchone()
        self.assertEqual(row, (1, 1, 1, 1))
        self.assertEqual(self.catalog.product(EAN)["min_available_price"], "1000.00")
        self.assertEqual(self.catalog.import_feed(read_feed(EXAMPLES / "fixtures" / "corrected-schema.json")), 1)
        self.assertEqual(self.catalog.product(EAN)["min_available_price"], "900.00")

    def test_schema_rejects_duplicate_ids_types_and_missing_fields(self):
        initial = read_feed(EXAMPLES / "shop-a.json")
        first = initial["offers"][0]
        for changed, expected in (
            ([first, first], "повторяется"),
            ([dict(first, available="true")], "available"),
            ([{k: v for k, v in first.items() if k != "title"}], "title"),
            ([dict(first, price=-3)], "price"),
        ):
            with self.subTest(expected=expected), self.assertRaisesRegex(ValidationError, expected):
                Feed.from_payload(dict(initial, offers=changed))

    def test_yml_maps_rur_category_vendor_and_model(self):
        path = self.folder / "seller.yml"
        path.write_text(
            """<!DOCTYPE yml_catalog SYSTEM "shops.dtd">
<yml_catalog date="2026-12-01T10:00:00+03:00"><shop>
<categories><category id="9">Смартфоны</category><category id="10" parentId="9">Линейка P</category></categories>
<offers><offer id="p1" available="false"><name>Example Phone</name>
<currencyId>RUR</currencyId><price>10000</price><categoryId>10</categoryId>
<vendor>Example</vendor><vendorCode>P1</vendorCode></offer></offers>
</shop></yml_catalog>""",
            encoding="utf-8",
        )
        self.assertEqual(self.catalog.import_feed(read_feed(path, "retailer", "a01")), 1)
        product, = self.catalog.search(category="смартфоны", series="линейка p")
        self.assertTrue(product["id"].startswith("sku-"))
        self.assertEqual(product["series"], "Линейка P")
        self.assertIsNone(self.catalog.product(product["id"])["min_available_price"])

    def test_existing_phone_category_becomes_series_without_losing_offers(self):
        self.catalog.import_feed(read_feed(EXAMPLES / "shop-a.json"))
        with closing(sqlite3.connect(self.catalog.path)) as conn, conn:
            conn.execute("ALTER TABLE products DROP COLUMN series")
            conn.execute("UPDATE products SET category = 'iPhone 17' WHERE ean = ?", (EAN,))
        self.catalog.initialize()
        self.catalog.initialize()
        product, = self.catalog.search(category="iPhone 17")
        self.assertEqual((product["id"], product["category"], product["series"]), (EAN, "Смартфоны", "iPhone 17"))
        self.assertEqual(self.catalog.product(EAN)["min_available_price"], "1000.00")
        self.assertEqual(len(self.catalog.history(EAN)), 1)

    def test_matching_has_four_outcomes(self):
        index = MatchIndex([{
            "ean": EAN, "title": "Example Smartphone 128GB Black",
            "category": "Смартфоны", "brand": "Example", "mpn": "P1",
        }])
        initial = read_feed(EXAMPLES / "shop-a.json")
        for ean, title, outcome in (
            (EAN, "Some Phone", "exact"),
            (None, "Example Smartphone 128GB Black", "auto"),
            (None, "Example Smartphone 128GB White", "review"),
            (None, "Tablet", "reject"),
        ):
            with self.subTest(title=title):
                raw = dict(initial["offers"][0], ean=ean, title=title, category="Смартфоны")
                offer, = Feed.from_payload(dict(initial, offers=[raw])).offers
                self.assertEqual(index.match(offer)[0], outcome)

    def test_pilot_keeps_distinct_iphone_configurations(self):
        for path in sorted((EXAMPLES / "pilot").glob("*.json")):
            self.assertEqual(self.catalog.import_feed(read_feed(path)), 4)
        self.assertEqual(len(self.catalog.search("iPhone")), 4)
        self.assertEqual(len(self.catalog.search(category="iPhone 17")), 2)
        product, = self.catalog.search("MTP03HN/A")
        card = self.catalog.product(product["id"])
        self.assertEqual({offer["source_id"] for offer in card["offers"]}, {"КНС", "Позитроника"})
        self.assertEqual(card["min_available_price"], "71590.00")

    def test_conflicting_storage_on_same_article_requires_review(self):
        exemplar = read_feed(EXAMPLES / "pilot" / "kns.json")
        original = exemplar["offers"][0]
        self.assertEqual(self.catalog.import_feed(dict(exemplar, offers=[original])), 1)
        altered = dict(original, title=original["title"].replace("128", "256"))
        conflict = dict(exemplar, source_id="Другой источник", offers=[altered])
        report = self.catalog.ingest(conflict)
        self.assertEqual((report.published, report.queued), (0, 1))

    def test_moderation_requires_token_and_keeps_audit(self):
        initial = read_feed(EXAMPLES / "shop-a.json")
        self.catalog.import_feed(initial)
        anomaly = dict(initial, batch_id="drop", offers=[dict(initial["offers"][0], price="299.99")])
        self.assertEqual(self.catalog.ingest(anomaly).queued, 1)
        self.assertEqual(self.catalog.product(EAN)["min_available_price"], "1000.00")

        server = self.enterContext(create_server(self.catalog, port=0, moderation_token="test-token"))
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}/api/moderation"
        with self.assertRaises(HTTPError) as denied:
            urlopen(url, timeout=5)
        self.assertEqual(denied.exception.code, 401)
        denied.exception.close()
        headers = {"Authorization": "Bearer test-token", "Content-Type": "application/json"}
        request = Request(url, headers=headers)
        with urlopen(request, timeout=5) as response:
            waiting, = json.load(response)
        body = json.dumps({"action": "approve", "actor": "Test QA"}).encode("utf-8")
        request = Request(f"{url}/{waiting['id']}", data=body, headers=headers)
        with urlopen(request, timeout=5) as response:
            self.assertEqual(json.load(response)["status"], "approved")
        self.assertEqual(self.catalog.product(EAN)["min_available_price"], "299.99")
        with closing(sqlite3.connect(self.catalog.path)) as conn:
            self.assertEqual(conn.execute("SELECT actor, action FROM review_actions").fetchone(), ("Test QA", "approve"))

    def test_config_example_loads_without_secrets(self):
        settings = Settings.read(ROOT / "config.example.json")
        self.assertEqual(settings.host, "127.0.0.1")
        self.assertEqual(settings.port, 8000)
        self.assertGreater(settings.import_interval_seconds, 0)
