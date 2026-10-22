import argparse
import json
import os
import sqlite3
import sys
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from .api import create_server
from .catalog import Catalog
from .domain import ValidationError
from .feeds import FEED_SUFFIXES, read_feed
from .settings import Settings


_IMPORT_ERRORS = (OSError, sqlite3.Error, UnicodeError, json.JSONDecodeError, ValidationError)


def _log(event, **fields):
    record = {"time": datetime.now(timezone.utc).isoformat(), "event": event, **fields}
    print(json.dumps(record, ensure_ascii=False), flush=True)


def _import(catalog, path, source_id=None, batch_id=None, observed_at=None):
    payload = read_feed(path, source_id, batch_id, observed_at)
    report = catalog.ingest(payload)
    _log("import", file=path.name, source=payload["source_id"], batch=payload["batch_id"], **asdict(report))


def _collect(catalog, directory, once, interval):
    if not directory.is_dir():
        raise ValidationError("Папка фидов недоступна")
    while True:
        feeds = sorted(path for path in directory.iterdir() if path.is_file() and path.suffix.casefold() in FEED_SUFFIXES)
        failures = 0
        for path in feeds:
            try:
                _import(catalog, path)
            except _IMPORT_ERRORS as error:
                failures += 1
                _log("import_error", file=path.name, detail=str(error))
        _log("collection", files=len(feeds), failed=failures)
        if once:
            return int(bool(failures))
        time.sleep(interval)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Учебный агрегатор цен ruCATALOG")
    parser.add_argument("--config", type=Path, help="Путь к JSON-конфигурации")
    parser.add_argument("--db", help="Переопределить путь к SQLite")
    commands = parser.add_subparsers(dest="command", required=True)
    importer = commands.add_parser("import", help="Загрузить JSON или YML/XML-фид")
    importer.add_argument("feed", type=Path)
    importer.add_argument("--source-id", help="Идентификатор магазина для YML")
    importer.add_argument("--batch-id", help="Идентификатор выгрузки для YML")
    importer.add_argument("--observed-at", help="Время выгрузки с часовым поясом для YML")
    collector = commands.add_parser("collect", help="Импортировать выгрузки из папки по расписанию")
    collector.add_argument("directory", type=Path)
    collector.add_argument("--once", action="store_true")
    backup = commands.add_parser("backup", help="Сохранить согласованную копию существующей базы")
    backup.add_argument("destination", type=Path)
    server = commands.add_parser("serve", help="Запустить HTTP API")
    server.add_argument("--host")
    server.add_argument("--port", type=int, choices=range(65536), metavar="0..65535")
    args = parser.parse_args(argv)

    try:
        settings = Settings.read(args.config)
        catalog = Catalog(args.db or settings.database)
        if args.command == "backup":
            catalog.backup(args.destination)
            _log("backup", file=args.destination.name)
            return 0
        catalog.initialize()
        if args.command == "import":
            _import(catalog, args.feed, args.source_id, args.batch_id, args.observed_at)
        elif args.command == "collect":
            return _collect(catalog, args.directory, args.once, settings.import_interval_seconds)
        else:
            host = args.host or settings.host
            port = settings.port if args.port is None else args.port
            clock = (lambda: settings.as_of) if settings.as_of is not None else None
            with create_server(
                catalog, host, port, clock=clock, moderation_token=os.environ.get("RUCATALOG_MODERATION_TOKEN", "")
            ) as httpd:
                print(f"ruCATALOG: http://{host}:{httpd.server_port}/", flush=True)
                httpd.serve_forever()
    except KeyboardInterrupt:
        return 0
    except _IMPORT_ERRORS as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
