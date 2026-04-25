"""
radar/sri.py — Subresource Integrity для собственных статических ассетов.

Зачем нужно:
  * Если файл в контейнере подменён (компрометация ФС, баг в CDN-кэше,
    MITM между обратным прокси и браузером) — без integrity браузер
    выполнит подменённый JS / применит подменённый CSS без детекции.
  * Атрибут integrity="sha384-..." заставляет браузер проверить хеш
    ответа и отвергнуть несовпадение. Для CDN-ассетов (chart.umd.min.js)
    это уже сделано вручную; для собственных файлов хеш меняется при
    каждой правке, поэтому считаем его на лету.

Публичный API:
  * sri_hash(rel_path) → "sha384-<base64>" или "" (если файл не найден).
  * register(app) — регистрирует sri_hash как Jinja global под именем
    `sri`, чтобы шаблоны писали {{ sri('app.js') }}.

Кэш:
  * Хеш считается один раз на (abs_path, mtime_ns). В production файл
    после деплоя не меняется → одно чтение на ассет за весь uptime.
    В dev mtime даёт автоматическую инвалидацию при правке файла.

Поведение при ошибке:
  * Файл не найден / unreadable → пустая строка и WARNING в логе.
    integrity="" в браузерах эквивалентен отсутствию атрибута, страница
    не падает. Лог подсветит расхождение шаблона и реальной ФС на деплое.

Ограничения:
  * SRI на CSS защищает сам CSS-файл; шрифты, подключённые через
    @font-face url(), под integrity не попадают (спецификация SRI пока
    охватывает только <link>/<script>/<img>). Для same-origin шрифтов
    риск ниже, чем для исполняемого JS.
  * static/offline.html не покрыт: это статический файл, не Jinja-шаблон.
    Чтобы добавить туда integrity, нужно либо отрендерить его через
    Flask-роут, либо сгенерировать на этапе сборки.
"""

import base64
import hashlib
import logging
import os
from typing import Dict, Tuple

from flask import Flask, current_app

logger = logging.getLogger(__name__)

# {abs_path: (mtime_ns, "sha384-...")}
_cache: Dict[str, Tuple[int, str]] = {}


def sri_hash(rel_path: str) -> str:
    """Считает sha384-base64 локального ассета под static_folder.

    rel_path принимается в трёх формах ради удобства шаблона:
      * "app.js"
      * "/static/app.js"
      * "static/app.js"
    Все три эквивалентны — лидер срезается до пути относительно
    static_folder.
    """
    p = rel_path.lstrip("/")
    if p.startswith("static/"):
        p = p[len("static/"):]
    abs_path = os.path.join(current_app.static_folder, p)
    try:
        st = os.stat(abs_path)
    except OSError:
        logger.warning("sri_hash: файл %s не найден (rel=%s)", abs_path, rel_path)
        return ""
    cached = _cache.get(abs_path)
    if cached and cached[0] == st.st_mtime_ns:
        return cached[1]
    h = hashlib.sha384()
    try:
        with open(abs_path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
    except OSError:
        logger.warning("sri_hash: не удалось прочитать %s", abs_path)
        return ""
    value = "sha384-" + base64.b64encode(h.digest()).decode("ascii")
    _cache[abs_path] = (st.st_mtime_ns, value)
    return value


def register(app: Flask) -> None:
    """Регистрирует sri_hash как Jinja global под именем `sri`."""
    app.jinja_env.globals["sri"] = sri_hash
