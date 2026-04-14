"""
wsgi.py — точка входа для WSGI-серверов (gunicorn / uWSGI).

Используется в Docker и production-окружении вместо встроенного
Flask-сервера, который не предназначен для production по производительности
и безопасности (отсутствие keep-alive, single-threaded, без graceful reload).

Запуск:
    gunicorn -c gunicorn.conf.py wsgi:app
"""

import os

from web_dashboard import app, init_app, shutdown

_VALID_FAILURE_MODES = ("bearing", "seal", "overload")

# Параметры симулятора берём из env, чтобы их можно было настроить через
# docker-compose без перепаковки образа.
_failure_mode = os.getenv("RADAR_FAILURE_MODE", "bearing")
if _failure_mode not in _VALID_FAILURE_MODES:
    raise ValueError(
        f"RADAR_FAILURE_MODE='{_failure_mode}' — недопустимое значение. "
        f"Допустимые: {', '.join(_VALID_FAILURE_MODES)}"
    )

try:
    _degradation_rate = float(os.getenv("RADAR_DEGRADATION_RATE", "0.0004"))
except ValueError as e:
    raise ValueError(
        f"RADAR_DEGRADATION_RATE — ожидается число с плавающей точкой: {e}"
    ) from e

init_app(
    failure_mode=_failure_mode,
    degradation_rate=_degradation_rate,
    http_mode=os.getenv("RADAR_HTTP_MODE", "0") == "1",
)

# gunicorn worker_exit hook вызывает shutdown() — см. gunicorn.conf.py
__all__ = ["app", "shutdown"]
