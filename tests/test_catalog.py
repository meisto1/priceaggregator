import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

from rucatalog.api import create_server
from rucatalog.catalog import Catalog


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
EAN = "4006381333931"


def read_example(name):
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


class CatalogTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.catalog = Catalog(Path(folder) / "tests.sqlite3")
        self.catalog.initialize()

    def test_import_rolls_back_whole_batch_when_second_write_fails(self):
        payload = read_example("shop-a.json")
        payload["offers"].append(dict(payload["offers"][0], offer_id="a-101"))
        with closing(sqlite3.connect(self.catalog.path)) as connection, connection:
            connection.execute(
                """
                CREATE TRIGGER reject_second_offer BEFORE INSERT ON history
                WHEN NEW.offer_id = 'a-101'
                BEGIN
                    SELECT RAISE(ABORT, 'test write failure');
                END
                """
            )

        with self.assertRaises(sqlite3.IntegrityError):
            self.catalog.import_feed(payload)
        self.assertEqual(self.catalog.search(), [])

        with closing(sqlite3.connect(self.catalog.path)) as connection, connection:
            connection.execute("DROP TRIGGER reject_second_offer")
        self.assertEqual(self.catalog.import_feed(payload), 2)
        self.assertEqual(self.catalog.import_feed(payload), 0)
        self.assertEqual(len(self.catalog.history(EAN)), 2)

    def test_two_feeds_and_history_excludes_upper_boundary_tc19(self):
        for filename in ("shop-a.json", "shop-b.json"):
            self.catalog.import_feed(read_example(filename))
        server = self.enterContext(create_server(self.catalog, port=0))
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        base_url = f"http://127.0.0.1:{server.server_port}"

        with urlopen(f"{base_url}/products?q=testbrand", timeout=5) as response:
            self.assertEqual([item["id"] for item in json.load(response)], [EAN])
        with urlopen(f"{base_url}/products/{EAN}", timeout=5) as response:
            card = json.load(response)
        self.assertEqual(card["min_available_price"], "950.00")
        self.assertEqual(len(card["offers"]), 2)

        path = f"/products/{EAN}/history?from=2026-10-01T10:00:00Z&to=2026-10-01T11:00:00Z"
        with urlopen(base_url + path, timeout=5) as response:
            self.assertEqual([point["price"] for point in json.load(response)], ["1000.00"])
        with self.assertRaises(HTTPError) as result:
            urlopen(f"{base_url}/products/{EAN}/history?from=invalid", timeout=5)
        self.assertEqual(result.exception.code, 422)
        result.exception.close()
