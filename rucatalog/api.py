import json
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from .catalog import ProductNotFound
from .domain import ValidationError, price_to_cent, utc_timestamp


_WEB = Path(__file__).with_name("web")
_STATIC = {
    "/": ("index.html", "text/html"),
    "/moderation": ("moderation.html", "text/html"),
    "/assets/app.js": ("app.js", "text/javascript"),
    "/assets/moderation.js": ("moderation.js", "text/javascript"),
    "/assets/style.css": ("style.css", "text/css"),
    "/assets/products/iphone-15-black.webp": ("products/iphone-15-black.webp", "image/webp"),
    "/assets/products/iphone-16-pink.webp": ("products/iphone-16-pink.webp", "image/webp"),
    "/assets/products/iphone-17-blue.webp": ("products/iphone-17-blue.webp", "image/webp"),
    "/assets/products/iphone-17-pro-orange.webp": ("products/iphone-17-pro-orange.webp", "image/webp"),
}


def create_server(catalog, host="127.0.0.1", port=8000, *, clock=None, moderation_token=""):
    clock = clock or (lambda: datetime.now(timezone.utc))

    def fresh_window():
        now = clock()
        return utc_timestamp((now - timedelta(hours=36)).isoformat()), utc_timestamp(now.isoformat())

    class CatalogHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            route, _, _ = self.path.partition("?")
            if route in _STATIC:
                file, content_type = _STATIC[route]
                return self._send(HTTPStatus.OK, (_WEB / file).read_bytes(), content_type)
            self._json_response(self._route)

        def do_POST(self):
            self._json_response(self._decide)

        def _json_response(self, handler):
            try:
                status, payload = handler()
            except ValidationError as error:
                status, payload = HTTPStatus.UNPROCESSABLE_ENTITY, {"detail": str(error)}
            except ProductNotFound:
                status, payload = HTTPStatus.NOT_FOUND, {"detail": "Товар не найден"}
            except sqlite3.Error as error:
                self.log_error("SQLite: %s", error)
                status, payload = HTTPStatus.INTERNAL_SERVER_ERROR, {"detail": "Ошибка хранилища"}

            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send(status, body, "application/json")

        def _send(self, status, body, content_type):
            self.send_response(status)
            if content_type.startswith("text/") or content_type == "application/json":
                content_type = f"{content_type}; charset=utf-8"
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _route(self):
            path, _, query_string = self.path.partition("?")
            parts = path.strip("/").split("/")
            params = parse_qs(query_string, keep_blank_values=True)
            if parts == ["health"]:
                catalog.check()
                return HTTPStatus.OK, {"status": "ok"}
            if parts == ["api", "moderation"]:
                return self._moderation_access() or (HTTPStatus.OK, catalog.reviews())
            if parts == ["catalog", "groups"]:
                return HTTPStatus.OK, catalog.groups()
            if parts == ["catalog"]:
                return HTTPStatus.OK, self._browse(params)
            if parts == ["products"]:
                query = _query_value(params, "q") or ""
                category = _query_value(params, "category") or ""
                series = _query_value(params, "series") or ""
                return HTTPStatus.OK, catalog.search(query, category, series)
            if parts[0] == "products" and len(parts) == 2:
                fresh = _query_value(params, "fresh")
                if fresh is not None and fresh != "1":
                    raise ValidationError("fresh: допустимое значение 1")
                if fresh:
                    lower, upper = fresh_window()
                    card = catalog.product(parts[1], lower, upper)
                    card["as_of"] = upper
                    return HTTPStatus.OK, card
                return HTTPStatus.OK, catalog.product(parts[1])
            if parts[0] == "products" and len(parts) == 3 and parts[2] == "history":
                since = _query_timestamp(params, "from")
                until = _query_timestamp(params, "to")
                if since is not None and until is not None and since >= until:
                    raise ValidationError("from должен быть раньше to")
                return HTTPStatus.OK, catalog.history(parts[1], since, until)
            return HTTPStatus.NOT_FOUND, {"detail": "Маршрут не найден"}

        def _browse(self, params):
            query = _query_value(params, "q") or ""
            category = _query_value(params, "category") or ""
            series = _query_value(params, "series") or ""
            available = _query_value(params, "available")
            maximum = _query_value(params, "max_price")
            sort = _query_value(params, "sort") or "title"
            if available not in (None, "1"):
                raise ValidationError("available: допустимое значение 1")
            if sort not in {"title", "price_asc", "price_desc"}:
                raise ValidationError("sort: допустимы title, price_asc или price_desc")
            cents = price_to_cent(maximum)
            if maximum is not None and cents is None:
                raise ValidationError("Укажите положительную цену до 999 999 999,99 ₽")
            return catalog.browse(query, category, *fresh_window(), series=series,
                                  available=available == "1", maximum=cents, sort=sort)

        def _moderation_access(self):
            if not moderation_token:
                return HTTPStatus.SERVICE_UNAVAILABLE, {"detail": "Модерация не настроена"}
            actual = self.headers.get("Authorization", "").encode("latin-1")
            expected = f"Bearer {moderation_token}".encode("utf-8")
            if not secrets.compare_digest(actual, expected):
                return HTTPStatus.UNAUTHORIZED, {"detail": "Нужен токен модерации"}
            return None

        def _decide(self):
            parts = self.path.strip("/").split("/")
            if len(parts) != 3 or parts[:2] != ["api", "moderation"] or not parts[2].isascii() or not parts[2].isdigit():
                return HTTPStatus.NOT_FOUND, {"detail": "Маршрут не найден"}
            access = self._moderation_access()
            if access:
                return access
            length = self.headers.get("Content-Length", "")
            if not length.isascii() or not length.isdigit() or len(length) > 4 or int(length) not in range(1, 4097):
                raise ValidationError("Ожидается JSON-запрос размером до 4096 байт")
            if self.headers.get_content_type() != "application/json":
                return HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"detail": "Ожидается application/json"}
            try:
                data = json.loads(self.rfile.read(int(length)))
            except (UnicodeError, json.JSONDecodeError) as error:
                raise ValidationError("Некорректный JSON") from error
            if not isinstance(data, dict):
                raise ValidationError("Ожидается JSON-объект")
            if len(parts[2]) > 18:
                raise ValidationError("Некорректный номер предложения")
            result = catalog.decide(int(parts[2]), data.get("action"), data.get("actor"), data.get("ean"))
            return HTTPStatus.OK, result

    return ThreadingHTTPServer((host, port), CatalogHandler)


def _query_value(params, key):
    if key not in params:
        return None
    values = params[key]
    if len(values) != 1 or not values[0].strip():
        raise ValidationError(f"{key}: ожидается одно непустое значение")
    return values[0].strip()


def _query_timestamp(params, key):
    value = _query_value(params, key)
    if value is None:
        return None
    try:
        return utc_timestamp(value)
    except ValidationError as error:
        raise ValidationError(f"{key}: {error}") from error
