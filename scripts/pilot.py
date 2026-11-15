import json
import tempfile
import threading
from pathlib import Path
from time import perf_counter
from urllib.request import urlopen

from rucatalog.api import create_server
from rucatalog.catalog import Catalog
from rucatalog.feeds import read_feed
from rucatalog.settings import Settings


ROOT = Path(__file__).resolve().parents[1]


def main():
    settings = Settings.read(ROOT / "config.pilot.json")
    with tempfile.TemporaryDirectory() as temp:
        catalog = Catalog(Path(temp) / "pilot.sqlite3")
        catalog.initialize()
        feeds = [read_feed(path) for path in sorted((ROOT / "examples" / "pilot").glob("*.json"))]
        assert len(feeds) == 2, "Ожидаются два магазина"
        totals = {"published": 0, "queued": 0, "unmatched": 0}
        for feed in feeds:
            report = catalog.ingest(feed)
            for key in totals:
                totals[key] += getattr(report, key)
            assert catalog.ingest(feed).repeated
        products = catalog.search()
        assert len(products) == 4 and totals["published"] == 8
        categories = sorted({item["category"] for item in products})
        series = sorted({item["series"] for item in products if item["series"]})
        results = []
        requests = []
        with create_server(catalog, port=0, clock=lambda: settings.as_of) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
            thread.start()
            base_url = f"http://127.0.0.1:{server.server_port}"

            def probe(path):
                start = perf_counter()
                with urlopen(base_url + path, timeout=5) as response:
                    value = json.load(response)
                    assert response.status == 200
                requests.append(round((perf_counter() - start) * 1000, 3))
                return value

            try:
                assert probe("/health") == {"status": "ok"}
                assert len(probe("/products?q=apple")) == len(products)
                for product in products:
                    path = f'/products/{product["id"]}'
                    card = probe(f"{path}?fresh=1")
                    history = probe(f"{path}/history")
                    assert len(card["offers"]) == len(history) == 2
                    results.append({
                        "title": product["title"],
                        "values": {offer["source_id"]: offer["price"] for offer in card["offers"]},
                    })
            finally:
                server.shutdown()
                thread.join()
        print(json.dumps({
            "snapshot_utc": settings.as_of.isoformat(), "sources": [feed["source_id"] for feed in feeds],
            "categories": categories, "series": series,
            "products": len(products), "products_with_both_sellers": len(results),
            "imports_ok": len(feeds), "imports_total": len(feeds), "http_ok": len(requests),
            "http_under_3s": sum(elapsed <= 3000 for elapsed in requests), "http_max_ms": max(requests),
            **totals, "comparisons": results,
        }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
