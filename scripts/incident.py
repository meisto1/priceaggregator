import json
import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

from rucatalog.catalog import Catalog
from rucatalog.domain import ValidationError
from rucatalog.feeds import read_feed


ROOT = Path(__file__).resolve().parents[1] / "examples"
TABLES = ("batches", "products", "offers", "history", "reviews", "review_actions")
EAN = "4006381333931"


def snapshot(path):
    with closing(sqlite3.connect(path)) as connection:
        return {
            table: connection.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
            for table in TABLES
        }


def emit(event, **details):
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    print(json.dumps({"time_utc": now, "event": event, **details}, ensure_ascii=False))


def main():
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp)
        catalog = Catalog(path / "incident.sqlite3")
        backup = path / "before.sqlite3"
        feed_path = path / "feed.json"
        catalog.initialize()
        assert catalog.import_feed(read_feed(ROOT / "shop-a.json")) == 1
        catalog.backup(backup)
        before = snapshot(backup)
        emit("baseline", counts={name: len(rows) for name, rows in before.items()}, price="1000.00")

        shutil.copyfile(ROOT / "fixtures" / "invalid-schema.json", feed_path)
        started = perf_counter()
        try:
            catalog.import_feed(read_feed(feed_path))
        except ValidationError as error:
            emit("incident", id="INC-12-001", detail=str(error))
        else:
            raise RuntimeError("Некорректный пакет был принят")
        assert snapshot(catalog.path) == before
        assert catalog.product(EAN)["min_available_price"] == "1000.00"
        emit("integrity", unchanged_tables=len(before), price="1000.00")

        shutil.copyfile(ROOT / "fixtures" / "corrected-schema.json", feed_path)
        assert catalog.import_feed(read_feed(feed_path)) == 1
        elapsed = (perf_counter() - started) * 1000
        assert catalog.product(EAN)["min_available_price"] == "900.00"
        assert len(catalog.history(EAN)) == 2
        recovered = snapshot(catalog.path)
        assert catalog.import_feed(read_feed(feed_path)) == 0
        assert snapshot(catalog.path) == recovered
        emit("recovered", scenario_ms=round(elapsed, 2), price="900.00", history=2, duplicates=0)

        restored = Catalog(backup)
        assert restored.product(EAN)["min_available_price"] == "1000.00"
        emit("backup_verified", restored_price="1000.00")


if __name__ == "__main__":
    main()
