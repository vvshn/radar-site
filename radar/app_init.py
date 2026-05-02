"""
radar/app_init.py — инициализация/остановка приложения и error-handlers.

Публичный API:
  * load_secret_key()                  — env > файл > генерация+сохранение.
  * init_app(app, failure_mode, ...)   — запуск фоновых потоков и схемы БД.
  * shutdown()                         — остановка потоков, закрытие пула.
  * register_error_handlers(app)       — регистрирует 403/404/429.

Инварианты:
  * init_app идемпотентен через state._initialized + _init_lock: повторный
    вызов не создаёт лишних потоков.
  * shutdown дожидается worker-потоков (join timeout=5 сек), чтобы не
    закрыть пул соединений, пока они держат транзакции.
  * Error handlers зарегистрированы декораторами — app принимается
    параметром, register() вешает их через @app.errorhandler.
"""

import logging
import os
import queue
import secrets
import threading

from flask import Flask, jsonify, render_template

from radar import config as cfg
from radar.database import close_pool, init_schema

from radar import state
from radar import redis_client
from radar.auth import _restore_login_attempts
from radar.state import (
    _init_lock,
    _sse_ip_map,
    _sse_lock,
    _sse_queues,
    _stop_event,
    _worker_threads,
)
from radar.workers import _cleanup_db, _data_loop, _db_writer, _init_simulator

logger = logging.getLogger(__name__)


def load_secret_key() -> str:
    """SECRET_KEY: env > файл > сгенерировать и сохранить.

    Если сохранить сгенерированный ключ не удалось и это production —
    падаем с ошибкой: каждый рестарт даст новый ключ, что инвалидирует
    все сессии и CSRF-токены. В development (FLASK_ENV=development)
    разрешено эфемерное поведение."""
    env_key = os.getenv("SECRET_KEY", "").strip()
    if env_key:
        return env_key
    if os.path.exists(cfg.SECRET_KEY_FILE):
        with open(cfg.SECRET_KEY_FILE) as f:
            key = f.read().strip()
        if key:
            return key
    key = secrets.token_hex(32)
    try:
        with open(cfg.SECRET_KEY_FILE, "w") as f:
            f.write(key)
        os.chmod(cfg.SECRET_KEY_FILE, 0o600)
    except OSError as e:
        if os.getenv("FLASK_ENV", "").lower() == "development":
            logger.warning("Не удалось сохранить SECRET_KEY в файл: %s", e)
        else:
            raise RuntimeError(
                f"SECRET_KEY невозможно сохранить в {cfg.SECRET_KEY_FILE}: {e}. "
                "Установите SECRET_KEY через переменную окружения или дайте "
                "процессу права на запись в указанный путь."
            ) from e
    return key


def init_app(app: Flask, failure_mode: str = "bearing",
             degradation_rate: float = 0.0004, http_mode: bool = False) -> None:
    """Идемпотентная инициализация: init_schema, restore lockouts, запуск
    data_loop/cleanup_db/db_writer. Повторный вызов — no-op."""
    with _init_lock:
        if state._initialized:
            return
        # Инициализация Redis (опционально — при отсутствии REDIS_URL
        # возвращает None и система работает на in-memory state).
        redis_client.init_redis()
        app.config["SESSION_COOKIE_SECURE"] = not http_mode
        init_schema()
        # Регистрируем насос в таблице pumps (INSERT ON CONFLICT DO NOTHING).
        from radar.database import register_pump
        register_pump(cfg.PUMP_ID, cfg.PUMP_NAME)
        _restore_login_attempts()
        _init_simulator(failure_mode, degradation_rate)
        # uptime в /api/stats считается от момента init_app(), не от import.
        state._session_start = __import__("time").time()
        t1 = threading.Thread(target=_data_loop, daemon=True, name="DataLoop")
        t2 = threading.Thread(target=_cleanup_db, daemon=True, name="DBCleanup")
        t3 = threading.Thread(target=_db_writer, daemon=True, name="DBWriter")
        t1.start(); t2.start(); t3.start()
        _worker_threads.extend([t1, t2, t3])
        # Запуск SSE subscriber: при наличии Redis подписывается на канал
        # и рассылает сообщения от других pod'ов в локальные SSE-очереди.
        from radar.sse import _distribute_data
        redis_client.set_sse_message_callback(_distribute_data)
        redis_client.start_sse_subscriber(cfg.PUMP_ID)
        state._initialized = True
        logger.info("Приложение инициализировано (http_mode=%s)", http_mode)


def shutdown() -> None:
    """Корректная остановка: сигнал → ожидание потоков → SSE-close → Redis → пул."""
    _stop_event.set()
    # Остановка SSE subscriber до закрытия Redis-соединения.
    redis_client.stop_sse_subscriber()
    if state._bot:
        state._bot.stop()
    # Ждём worker-потоков, чтобы не закрыть пул, пока они держат соединение.
    for t in _worker_threads:
        if t.is_alive():
            t.join(timeout=5)
    with _sse_lock:
        for qq in list(_sse_queues):
            try:
                qq.put_nowait("event: close\ndata: shutdown\n\n")
            except queue.Full:
                pass
        _sse_queues.clear()
        _sse_ip_map.clear()
    # Закрытие Redis-соединения после остановки всех потоков.
    redis_client.close()
    close_pool()


def register_error_handlers(app: Flask) -> None:
    """Регистрирует обработчики 403/404/429."""

    @app.errorhandler(403)
    def forbidden(e):
        return render_template("403.html"), 403

    @app.errorhandler(404)
    def not_found(e):
        return jsonify({"error": "Маршрут не найден"}), 404

    @app.errorhandler(429)
    def too_many(e):
        return render_template("login.html", error="Слишком много попыток."), 429
