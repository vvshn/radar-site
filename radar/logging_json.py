"""
radar/logging_json.py — JSON-форматтер для structured logging (Loki/ELK).

Использование:
    from radar.logging_json import JsonFormatter, setup_logging
    setup_logging()          # настройка root logger
    JsonFormatter            # для ручного навешивания на handler

Формат записи:
    {
        "ts":        "2026-05-03T06:45:09.123Z",
        "level":     "INFO",
        "logger":    "radar.database",
        "message":   "Схема инициализирована (sqlite)",
        "pump_id":   "cn1000-180-3"           # если доступен
    }

Дополнительные поля (exception info, custom kwargs) добавляются
только при наличии, чтобы не мусорить в логе.
"""

import json
import logging
import os
import time
from datetime import datetime, timezone


class JsonFormatter(logging.Formatter):
    """Форматирует LogRecord как одну строку JSON."""

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "ts": datetime.fromtimestamp(
                record.created, tz=timezone.utc
            ).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }

        pump_id = os.getenv("PUMP_ID")
        if pump_id:
            entry["pump_id"] = pump_id

        if record.exc_info and record.exc_info[0] is not None:
            entry["exception"] = self.formatException(record.exc_info)

        if record.stack_info:
            entry["stack"] = self.formatStack(record.stack_info)

        return json.dumps(entry, ensure_ascii=False)


_TEXT_FORMAT = "%(asctime)s  %(message)s"
_TEXT_DATEFMT = "%H:%M:%S"


def setup_logging(level: int = logging.INFO) -> None:
    """Настраивает root logger: JSON или text в зависимости от LOG_FORMAT."""
    from radar.config import LOG_FORMAT

    root = logging.getLogger()
    root.setLevel(level)

    if root.handlers:
        handler = root.handlers[0]
    else:
        handler = logging.StreamHandler()
        root.addHandler(handler)

    if LOG_FORMAT == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter(_TEXT_FORMAT, _TEXT_DATEFMT))
