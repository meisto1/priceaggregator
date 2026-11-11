import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

from rucatalog.api import create_server
from rucatalog.catalog import Catalog


class FreshnessTests(unittest.TestCase):
    def open_server(self, catalog, clock):
        server = self.enterContext(create_server(catalog, port=0, clock=clock))
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def test_api_excludes_offers_older_than_36_hours(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        catalog = Catalog(Path(folder) / "test.sqlite3")
        catalog.initialize()
        template = {
            "batch_id": "first",
            "offers": [
                {"offer_id": "1", "ean": "4006381333931", "title": "Phone", "available": True}
            ],
        }
        now = datetime.now(timezone.utc)
        for shop, age, price in (("old-shop", 37, 100), ("fresh-shop", 35, 200)):
            payload = dict(template, source_id=shop, observed_at=(now - timedelta(hours=age)).isoformat())
            payload["offers"] = [dict(template["offers"][0], price=price)]
            catalog.import_feed(payload)

        origin = self.open_server(catalog, lambda: now)
        base = f"{origin}/products/4006381333931"
        with urlopen(f"{base}?fresh=1", timeout=5) as response:
            card = json.load(response)
        self.assertEqual(card["min_available_price"], "200.00")
        self.assertEqual([offer["source_id"] for offer in card["offers"]], ["fresh-shop"])
        with urlopen(f"{base}/history", timeout=5) as response:
            self.assertEqual(len(json.load(response)), 2)

    def test_catalog_filters_and_sorts_using_only_fresh_available_prices(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        catalog = Catalog(Path(folder) / "test.sqlite3")
        catalog.initialize()
        now = datetime(2026, 12, 1, 16, tzinfo=timezone.utc)
        alpha = {"offer_id": "a", "ean": "4006381333931", "title": "Phone Alpha", "available": True}
        beta = {"offer_id": "b", "ean": "5901234123457", "title": "Phone Beta", "available": True}
        gamma = {"offer_id": "c", "ean": "9780201379624", "title": "Phone Gamma", "available": False}
        catalog.import_feed({
            "source_id": "old-shop", "batch_id": "older", "observed_at": (now - timedelta(hours=37)).isoformat(),
            "offers": [dict(alpha, price=50)],
        })
        catalog.import_feed({
            "source_id": "current-shop", "batch_id": "current", "observed_at": now.isoformat(),
            "offers": [dict(alpha, price=300), dict(beta, price=80), dict(gamma, price=20)],
        })
        url = f"{self.open_server(catalog, lambda: now)}/catalog"
        with urlopen(f"{url}?sort=price_asc", timeout=5) as response:
            products = json.load(response)
        self.assertEqual([item["title"] for item in products], ["Phone Beta", "Phone Alpha", "Phone Gamma"])
        self.assertEqual([item["min_available_price"] for item in products], ["80.00", "300.00", None])
        with urlopen(f"{url}?available=1&sort=price_desc", timeout=5) as response:
            self.assertEqual([item["title"] for item in json.load(response)], ["Phone Alpha", "Phone Beta"])
        with urlopen(f"{url}?max_price=100", timeout=5) as response:
            self.assertEqual([item["title"] for item in json.load(response)], ["Phone Beta"])
        with self.assertRaises(HTTPError) as invalid:
            urlopen(f"{url}?max_price=-1", timeout=5)
        self.assertEqual(invalid.exception.code, 422)
        invalid.exception.close()

    def test_catalog_lists_categories_and_filters_within_them(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        catalog = Catalog(Path(folder) / "test.sqlite3")
        catalog.initialize()
        now = datetime(2026, 12, 1, 16, tzinfo=timezone.utc)
        offers = [
            {"offer_id": "phone", "ean": "4006381333931", "title": "Phone", "category": "Смартфоны", "series": "iPhone 17"},
            {"offer_id": "laptop", "ean": "5901234123457", "title": "Laptop", "category": "Компьютеры", "series": "Ноутбуки"},
        ]
        catalog.import_feed({
            "source_id": "test-shop", "batch_id": "current", "observed_at": now.isoformat(),
            "offers": [dict(offer, price=800, available=True) for offer in offers],
        })
        origin = self.open_server(catalog, lambda: now)
        with urlopen(f"{origin}/catalog/groups", timeout=5) as response:
            groups = json.load(response)
        self.assertEqual(groups, [
            {"category": "Компьютеры", "series": "Ноутбуки", "count": 1},
            {"category": "Смартфоны", "series": "iPhone 17", "count": 1},
        ])
        for filters, titles in (
            ({"category": "Компьютеры", "series": "Ноутбуки"}, ["Laptop"]),
            ({"category": "Компьютеры", "series": "iPhone 17"}, []),
            ({"category": "Аудио"}, []),
        ):
            with self.subTest(filters=filters), urlopen(f"{origin}/catalog?{urlencode(filters)}", timeout=5) as response:
                self.assertEqual([item["title"] for item in json.load(response)], titles)
