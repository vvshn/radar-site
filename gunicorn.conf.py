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
"""

import multiprocessing  # noqa: F401  — оставлено как подсказка для будущих правок
import os

# ── Сеть ─────────────────────────────────────────────────────────────────────
bind = f"0.0.0.0:{os.getenv('PORT', '5000')}"

certfile = os.getenv("SSL_CERTFILE")
keyfile = os.getenv("SSL_KEYFILE")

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

# ── Хуки жизненного цикла ────────────────────────────────────────────────────
def worker_exit(server, worker):
    """Корректно останавливаем фоновые потоки и закрываем пул БД."""
    try:
        from web_dashboard import shutdown
        shutdown()
    except Exception as exc:
        worker.log.error("worker_exit shutdown error: %s", exc)
