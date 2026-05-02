"""
radar/store.py — единая точка доступа к данным state (Redis + in-memory).

Все чтения/записи истории и счётчиков алертов проходят через этот модуль.
Логика:
  * Запись: dual-write — данные пишутся в in-memory (radar.state) и в Redis.
  * Чтение: Redis-first — при доступности Redis читаем из него, иначе из memory.
  * Redis опционален: без REDIS_URL модуль transparently работает на memory.

pump_id: каждая функция принимает pump_id для маршрутизации в Redis
(radar:history:{pump_id}, radar:alert_counts:{pump_id}). In-memory хранилища
остаются глобальными (один насос на процесс), но это допустимо —
в K8s один pod = один насос.

Используется из:
  * radar.workers      — запись history и alert counts.
  * radar.dashboard    — чтение history и stats.
  * radar.report       — чтение history для PDF.
  * radar.workers      — чтение последней записи для Telegram-бота.

Инварианты:
  * store.py импортирует radar.state и radar.redis_client — это безопасно:
    state — лист (нет radar.* импортов), redis_client тоже (нет radar.* импортов).
  * _lock / _alert_counts_lock всегда захватываются из store, вызывающий
    код НЕ должен держать их самостоятельно при вызове store-функций.
"""

import logging

from radar import redis_client
from radar.core.anomaly_detector import AlertLevel
from radar.state import _alert_counts, _alert_counts_lock, _history, _lock

logger = logging.getLogger(__name__)


# ── History ──────────────────────────────────────────────────────────────────

def history_append(pump_id: str, row: tuple) -> None:
    """Добавляет запись в историю: in-memory + Redis (dual-write).

    In-memory обновление нужно для процесса-писателя (data_loop),
    Redis — для процессов-читателей в других pod'ах.
    """
    with _lock:
        _history.append(row)
    # Redis-запись — fire-and-forget: при ошибке in-memory всё равно актуален.
    if redis_client.is_available():
        redis_client.history_append(pump_id, row)


def history_snapshot(pump_id: str) -> list:
    """Возвращает полную копию истории. Redis-first, in-memory fallback.

    Если Redis недоступен или пуст (напр. при первом старте до записи),
    читает из in-memory _history. Возвращает list[tuple].
    """
    if redis_client.is_available():
        data = redis_client.history_get_all(pump_id)
        if data:
            return data
    with _lock:
        return list(_history)


def history_last(pump_id: str):
    """Возвращает последнюю запись (tuple) или None."""
    if redis_client.is_available():
        entry = redis_client.history_get_last(pump_id)
        if entry is not None:
            return entry
    with _lock:
        return _history[-1] if _history else None


def history_count(pump_id: str) -> int:
    """Количество записей в истории."""
    if redis_client.is_available():
        count = redis_client.history_count(pump_id)
        if count > 0:
            return count
    with _lock:
        return len(_history)


# ── Alert counts ────────────────────────────────────────────────────────────

def alert_count_increment(pump_id: str, level_value: str) -> None:
    """Увеличивает счётчик алертов для уровня: in-memory + Redis."""
    with _alert_counts_lock:
        _alert_counts[level_value] = _alert_counts.get(level_value, 0) + 1
    if redis_client.is_available():
        redis_client.alert_count_increment(pump_id, level_value)


def alert_counts_snapshot(pump_id: str) -> dict:
    """Возвращает слепок счётчиков алертов {level_name: count}.

    Гарантирует наличие всех ключей AlertLevel (заполняет нулями).
    """
    if redis_client.is_available():
        levels = [lvl.value for lvl in AlertLevel]
        data = redis_client.alert_counts_get_all(pump_id, default_levels=levels)
        if data:
            return data
    with _alert_counts_lock:
        return dict(_alert_counts)


# ── Reset (тесты) ───────────────────────────────────────────────────────────

def reset_history_and_alerts(pump_id: str) -> None:
    """Сброс истории и счётчиков алертов (для тестов и reset_for_tests)."""
    with _lock:
        _history.clear()
    with _alert_counts_lock:
        for lvl in AlertLevel:
            _alert_counts[lvl.value] = 0
    # Redis-очистка — late import safe: redis_client не зависит от radar.*
    if redis_client.is_available():
        redis_client.history_clear(pump_id)
        redis_client.alert_counts_clear(pump_id)
