"""
gunicorn.conf.py — production-конфигурация WSGI-сервера.

Особенности:
  - gthread worker (не sync): фоновый поток data-loop в _одном_ процессе
    разделяет состояние с HTTP-обработчиками. Несколько процессов потеряли
    бы in-memory _history и счётчики тревог.
  - 1 воркер, много потоков: SSE требует одного источника broadcast.
  - timeout 300с: достаточно для тяжёлых запросов (PDF), при этом
    зависший worker будет перезапущен. SSE-потоки не блокируют worker
    целиком, т.к. gthread обрабатывает их в отдельных потоках.
  - Graceful shutdown: вызывает web_dashboard.shutdown() для остановки
    фоновых потоков и сброса пула БД.
  - LOG_FORMAT=json → JSON-логи (Loki/ELK); text → человекочитаемые.
"""

import logging
import multiprocessing  # noqa: F401  — оставлено как подсказку для будущих правок
import os

# ── Сеть ─────────────────────────────────────────────────────────────────────
bind = f"0.0.0.0:{os.getenv('PORT', '5000')}"

certfile = os.getenv("SSL_CERTFILE") or os.getenv("CERT_FILE")
keyfile = os.getenv("SSL_KEYFILE") or os.getenv("KEY_FILE")

# ── Воркеры ──────────────────────────────────────────────────────────────────
workers = 1                    # SSE + in-memory state требуют одного процесса
worker_class = "gthread"
threads = int(os.getenv("GUNICORN_THREADS", "16"))

# ── Таймауты ─────────────────────────────────────────────────────────────────
timeout = 300                  # 5 мин — зависший worker будет перезапущен
graceful_timeout = 30
keepalive = 75

# ── Логирование ──────────────────────────────────────────────────────────────
accesslog = "-"
errorlog = "-"
loglevel = os.getenv("GUNICORN_LOGLEVEL", "info")


def on_starting(server):
    from radar.config import LOG_FORMAT
    if LOG_FORMAT != "json":
        return
    from radar.logging_json import JsonFormatter
    _json = JsonFormatter()
    for logger in (server.log.error_log, server.log.access_log):
        for h in logger.handlers:
            h.setFormatter(_json)


def post_worker_init(worker):
    from radar.config import LOG_FORMAT
    if LOG_FORMAT != "json":
        return
    from radar.logging_json import JsonFormatter
    _json = JsonFormatter()
    for h in logging.getLogger().handlers:
        h.setFormatter(_json)


# ── Хуки жизненного цикла ───────────────────────────────────────────────────
def worker_exit(server, worker):
    """Корректно останавливаем фоновые потоки и закрываем пул БД."""
    try:
        from radar.app import shutdown
        shutdown()
    except Exception as exc:
        worker.log.error("worker_exit shutdown error: %s", exc)
