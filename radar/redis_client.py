"""
radar/redis_client.py — обёртка над Redis для внешнего хранения state.

Предоставляет Redis-бэкенд для:
  * history   — ring buffer последних HISTORY_MAXLEN тиков (Redis List).
  * alerts    — счётчики алертов по уровням (Redis Hash).
  * SSE       — Pub/Sub для рассылки событий между подами K8s.

Redis опционален: если REDIS_URL не задан или пакет redis не установлен,
все операции — no-op, система работает на in-memory структурах (radar.state).
Это обеспечивает обратную совместимость и позволяет запускать тесты и
dev-режим без Redis.

Инварианты:
  * Модуль не импортирует ничего из radar.* — может использоваться из
    любого модуля без риска циклической зависимости.
  * Все Redis-операции оборачиваются в try/except: сбой Redis не должен
    crash'ить приложение. При недоступности — graceful degradation
    на in-memory fallback (radar.store).
"""

import json
import logging
import math
import os
import threading
import time
from typing import Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

# ── Подключение ──────────────────────────────────────────────────────────────

_redis: Optional[object] = None

# Уникальный идентификатор процесса — используется в SSE Pub/Sub для
# пропуска собственных сообщений и предотвращения двойной доставки
# клиентам в пределах одного pod'а.
_PROCESS_ID = f"{os.getpid()}_{time.time()}"


def init_redis(url: str = None) -> Optional[bool]:
    """Инициализирует подключение к Redis.

    Returns:
        True  — подключение установлено.
        False — Redis недоступен (ошибка подключения).
        None  — REDIS_URL не задан (in-memory режим).
    """
    global _redis

    if url is None:
        url = os.getenv("REDIS_URL", "")

    url = url.strip()
    if not url:
        logger.info("[redis] REDIS_URL не задан — in-memory state")
        return None

    try:
        import redis as _redis_mod
        _redis = _redis_mod.Redis.from_url(url, decode_responses=True)
        _redis.ping()
        logger.info("[redis] Подключено: %s", _mask_url(url))
        return True
    except ImportError:
        logger.warning("[redis] Пакет redis не установлен — in-memory fallback")
        return None
    except Exception as exc:
        logger.warning("[redis] Ошибка подключения %s: %s — in-memory fallback",
                       _mask_url(url), exc)
        _redis = None
        return False


def get_redis():
    """Возвращает Redis-клиент или None."""
    return _redis


def is_available() -> bool:
    """True если Redis подключён и отвечает на PING."""
    if _redis is None:
        return False
    try:
        _redis.ping()
        return True
    except Exception:
        return False


def close() -> None:
    """Закрывает подключение к Redis."""
    global _redis
    if _redis is not None:
        try:
            _redis.close()
        except Exception:
            pass
        _redis = None


def _mask_url(url: str) -> str:
    """Маскирует пароль в URL для безопасного логирования."""
    if "@" in url:
        return url.split("@")[-1]
    return url


def _safe_json_value(v):
    """Заменяет NaN/Inf на None — json.dumps падает на этих значениях."""
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return None
    return v


# ── History (Redis List — ring buffer) ──────────────────────────────────────
#
# Ключ radar:history:{pump_id} хранит до HISTORY_MAXLEN JSON-записей.
# RPUSH + LTRIM в pipeline — атомарная операция добавления с обрезкой.
# Каждая запись — JSON-массив (tuple при десериализации):
#   (time, vibration, temperature, pressure, suction_pressure,
#    current, health, status, if_score, prediction_hours)

_HISTORY_KEY_PREFIX = "radar:history:"


def history_append(pump_id: str, row: tuple, maxlen: int = 200) -> None:
    """Добавляет запись в Redis ring buffer.

    Использует RPUSH + LTRIM в pipeline для атомарности:
    новая запись добавляется в конец, затем список обрезается
    до maxlen элементов с хвоста (оставляются самые свежие).
    """
    r = get_redis()
    if r is None:
        return
    try:
        key = f"{_HISTORY_KEY_PREFIX}{pump_id}"
        safe = [_safe_json_value(v) for v in row]
        pipe = r.pipeline()
        pipe.rpush(key, json.dumps(safe))
        pipe.ltrim(key, -maxlen, -1)
        pipe.execute()
    except Exception:
        logger.debug("[redis] history_append error", exc_info=True)


def history_get_all(pump_id: str) -> List[tuple]:
    """Возвращает все записи из Redis в хронологическом порядке."""
    r = get_redis()
    if r is None:
        return []
    try:
        raw = r.lrange(f"{_HISTORY_KEY_PREFIX}{pump_id}", 0, -1)
        return [tuple(json.loads(item)) for item in raw]
    except Exception:
        logger.debug("[redis] history_get_all error", exc_info=True)
        return []


def history_get_last(pump_id: str) -> Optional[tuple]:
    """Возвращает последнюю запись или None."""
    r = get_redis()
    if r is None:
        return None
    try:
        raw = r.lindex(f"{_HISTORY_KEY_PREFIX}{pump_id}", -1)
        if raw is None:
            return None
        return tuple(json.loads(raw))
    except Exception:
        return None


def history_count(pump_id: str) -> int:
    """Количество записей в Redis history."""
    r = get_redis()
    if r is None:
        return 0
    try:
        return r.llen(f"{_HISTORY_KEY_PREFIX}{pump_id}")
    except Exception:
        return 0


def history_clear(pump_id: str) -> None:
    """Очищает Redis history (для тестов)."""
    r = get_redis()
    if r is None:
        return
    try:
        r.delete(f"{_HISTORY_KEY_PREFIX}{pump_id}")
    except Exception:
        pass


# ── Alert counts (Redis Hash) ───────────────────────────────────────────────
#
# Ключ radar:alert_counts:{pump_id} — hash {level_name: count}.
# HINCRBY — атомарный инкремент, безопасен при concurrent-доступе
# из нескольких pod'ов.

_ALERT_COUNTS_KEY_PREFIX = "radar:alert_counts:"


def alert_count_increment(pump_id: str, level: str) -> None:
    """Увеличивает счётчик алертов для указанного уровня."""
    r = get_redis()
    if r is None:
        return
    try:
        r.hincrby(f"{_ALERT_COUNTS_KEY_PREFIX}{pump_id}", level, 1)
    except Exception:
        logger.debug("[redis] alert_count_increment error", exc_info=True)


def alert_counts_get_all(pump_id: str, default_levels: list = None) -> Dict[str, int]:
    """Возвращает словарь {level: count}.

    default_levels заполняет отсутствующие ключи нулями,
    чтобы вызывающий код не ломался на .get() с None.
    """
    r = get_redis()
    if r is None:
        return {}
    try:
        raw = r.hgetall(f"{_ALERT_COUNTS_KEY_PREFIX}{pump_id}")
        result = {k: int(v) for k, v in raw.items()}
        if default_levels:
            for lvl in default_levels:
                result.setdefault(lvl, 0)
        return result
    except Exception:
        return {}


def alert_counts_clear(pump_id: str) -> None:
    """Очищает Redis alert counts."""
    r = get_redis()
    if r is None:
        return
    try:
        r.delete(f"{_ALERT_COUNTS_KEY_PREFIX}{pump_id}")
    except Exception:
        pass


# ── SSE Pub/Sub ─────────────────────────────────────────────────────────────
#
# Архитектура SSE с Redis:
#
#   data_loop (pod A)
#       ↓ _broadcast(data)
#       ├── _distribute_data(data)     → локальные queue.Queue (pod A)
#       └── sse_publish(data)          → Redis channel "radar:sse"
#               ↓
#       subscriber thread (pod B)      ← Redis Pub/Sub
#               ↓ _on_sse_message(data)
#               └── _distribute_data(data) → локальные queue.Queue (pod B)
#
# Каждое сообщение содержит поле "_source" с PROCESS_ID.
# Subscriber пропускает сообщения от собственного процесса,
# чтобы не было двойной доставки (прямая + через Redis).

_SSE_CHANNEL_PREFIX = "radar:sse:"
_subscriber_thread: Optional[threading.Thread] = None
_subscriber_stop = threading.Event()
_on_sse_message: Optional[Callable] = None


def set_sse_message_callback(cb: Callable) -> None:
    """Устанавливает callback для обработки SSE-сообщений от Redis.

    Callback вызывается в фоновом потоке subscriber'а с data dict
    (поле _source уже удалено). Обычно указывает на
    radar.sse._distribute_data.
    """
    global _on_sse_message
    _on_sse_message = cb


def sse_publish(pump_id: str, data: dict) -> None:
    """Публикует SSE-данные в Redis-канал для межпроцессной доставки.

    Канал: radar:sse:{pump_id}. Добавляет _source=PROCESS_ID,
    чтобы subscriber в этом же процессе пропустил сообщение
    и не продублировал его клиентам.
    """
    r = get_redis()
    if r is None:
        return
    try:
        payload = {**data, "_source": _PROCESS_ID}
        channel = f"{_SSE_CHANNEL_PREFIX}{pump_id}"
        r.publish(channel, json.dumps(payload, default=_safe_json_value))
    except Exception:
        logger.debug("[redis] sse_publish error", exc_info=True)


def start_sse_subscriber(pump_id: str) -> None:
    """Запускает фоновый поток для приёма SSE-сообщений из Redis.

    Поток подписывается на канал radar:sse:{pump_id} и вызывает
    _on_sse_message для каждого сообщения от другого процесса.
    Множественные вызовы безопасны — если поток уже запущен,
    новый не создаётся.
    """
    global _subscriber_thread

    if not is_available():
        return
    if _subscriber_thread is not None and _subscriber_thread.is_alive():
        return

    _subscriber_stop.clear()
    _subscriber_thread = threading.Thread(
        target=_subscriber_loop, args=(pump_id,), daemon=True, name="RedisSSE"
    )
    _subscriber_thread.start()
    logger.info("[redis] SSE subscriber запущен для насоса %s", pump_id)


def stop_sse_subscriber() -> None:
    """Останавливает SSE subscriber thread."""
    global _subscriber_thread
    _subscriber_stop.set()
    if _subscriber_thread is not None:
        _subscriber_thread.join(timeout=5)
    _subscriber_thread = None


def _subscriber_loop(pump_id: str) -> None:
    """Фоновый цикл: подписка на Redis Pub/Sub, вызов callback'а.

    get_message(timeout=1.0) — неблокирующий опрос: позволяет
    проверять _subscriber_stop каждую секунду и корректно завершаться.
    При ошибке подключения — ждёт 1 секунду и продолжает (Redis может
    временно быть недоступен).
    """
    r = get_redis()
    if r is None:
        return

    channel = f"{_SSE_CHANNEL_PREFIX}{pump_id}"
    pubsub = r.pubsub()
    try:
        pubsub.subscribe(channel)
        while not _subscriber_stop.is_set():
            try:
                msg = pubsub.get_message(timeout=1.0)
                if msg and msg["type"] == "message":
                    data = json.loads(msg["data"])
                    source = data.pop("_source", None)
                    # Пропускаем сообщения от собственного процесса —
                    # они уже доставлены через прямой _distribute_data.
                    if source == _PROCESS_ID:
                        continue
                    if _on_sse_message is not None:
                        _on_sse_message(data)
            except Exception:
                logger.debug("[redis] subscriber error", exc_info=True)
                _subscriber_stop.wait(1.0)
    finally:
        try:
            pubsub.unsubscribe(channel)
            pubsub.close()
        except Exception:
            pass
