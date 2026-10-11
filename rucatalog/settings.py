import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .domain import ValidationError, utc_timestamp


@dataclass(frozen=True)
class Settings:
    database: str = "catalog.sqlite3"
    host: str = "127.0.0.1"
    port: int = 8000
    import_interval_seconds: int = 3600
    as_of: datetime | None = None

    @classmethod
    def read(cls, filename=None):
        data = json.loads(Path(filename).read_text(encoding="utf-8-sig")) if filename else {}
        if not isinstance(data, dict):
            raise ValidationError("Конфигурация должна содержать JSON-объект")
        known = {"database", "host", "port", "import_interval_seconds", "as_of"}
        if data.keys() - known:
            raise ValidationError("Неизвестный параметр конфигурации")
        defaults = cls()
        database = os.environ.get("RUCATALOG_DB", data.get("database", defaults.database))
        host = data.get("host", defaults.host)
        if not all(isinstance(value, str) and value.strip() for value in (database, host)):
            raise ValidationError("database и host должны быть непустыми строками")
        port = _integer(data.get("port", defaults.port), "port", 0, 65535)
        interval = _integer(
            data.get("import_interval_seconds", defaults.import_interval_seconds),
            "import_interval_seconds", 1, 604800,
        )
        as_of = data.get("as_of")
        clock = datetime.fromisoformat(utc_timestamp(as_of)) if as_of is not None else None
        return cls(database, host, port, interval, clock)


def _integer(value, name, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValidationError(f"{name}: ожидается целое число от {minimum} до {maximum}")
    return value
