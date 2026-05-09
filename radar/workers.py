"""
radar/workers.py — фоновые потоки, DB-writer, симулятор, Telegram-бот.

Публичный API (используется из web_dashboard):
  * log_event(type, message)           — событие приложения → events.
  * log_audit(user, ip, ok, reason)    — запись audit_log (login/logout).
  * _enqueue_db_write(sql, params, kind) — низкоуровневый producer.
  * _cleanup_db()                      — периодический retention-cleanup.
  * _db_writer()                       — consumer _db_write_queue.
  * _data_loop()                       — генерация тика и рассылка SSE.
  * _init_simulator(...)               — инициализация PumpSimulator/bot.
  * _register_bot_commands()           — регистрация команд бота.
  * _utcnow()                          — UTC-aware текущее время.

Инварианты:
  * DB-writer и _data_loop изолированы через очередь: HTTP-путь (login/
    change_password) кладёт через _enqueue_db_write, writer выгребает.
    Если PostgreSQL зависнет, писатель блокируется, но остальные потоки
    продолжают работать. При восстановлении очередь разгребётся.
  * _init_simulator/_register_bot_commands мутируют state._simulator,
    state._system, state._bot. Обращаемся только через state.X, чтобы
    from-импорт не зафиксировал устаревшую ссылку на None.
  * Push-нотификации запускаются fire-and-forget: pywebpush синхронный,
    100 подписчиков × 200мс = 20 секунд блокировки data-loop.
"""

import logging
import queue
import threading
import time
from datetime import datetime, timezone

from radar import config as cfg

from radar.core.anomaly_detector import AlertLevel, AnomalyDetector
from radar.core.data_simulator import PumpSimulator
from radar.database import get_db, q
from radar.core.monitoring_system import MonitoringRecord, MonitoringSystem
from radar.integrations.push_manager import send_push_to_all
from radar.integrations.telegram_bot import TelegramBot, make_alert_callback

from radar import state
from radar import store
from radar.auth import _purge_login_attempts
from radar.metrics import alerts_total as _alerts_total
from radar.sse import _broadcast
from radar.state import (
    _AUDIT_INSERT_SQL,
    _EVENT_INSERT_SQL,
    _HISTORY_INSERT_SQL,
    _db_write_queue,
    _stop_event,
)

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    """Текущее время с явной UTC-timezone."""
    return datetime.now(timezone.utc)


# ─── Logging → DB (через очередь) ────────────────────────────────────────────
def log_event(event_type: str, message: str) -> None:
    now = _utcnow().strftime("%H:%M:%S")
    _enqueue_db_write(
        _EVENT_INSERT_SQL,
        (now, event_type, message, time.time(), cfg.PUMP_ID),
        kind="log_event",
    )


def log_audit(username: str, ip: str, success: bool, reason: str = "") -> None:
    now = _utcnow().strftime("%d.%m.%Y %H:%M:%S")
    _enqueue_db_write(
        _AUDIT_INSERT_SQL,
        (now, username, ip, int(success), reason),
        kind="log_audit",
    )


def _enqueue_db_write(sql: str, params: tuple, kind: str) -> None:
    """Producer: кладёт запись в _db_write_queue, дропает старейшую при
    переполнении. Переполнение логируется раз в 100 дропов."""
    try:
        _db_write_queue.put_nowait((sql, params))
    except queue.Full:
        try:
            _db_write_queue.get_nowait()
            _db_write_queue.put_nowait((sql, params))
        except (queue.Empty, queue.Full):
            pass
        state._db_write_dropped += 1
        if state._db_write_dropped % 100 == 1:
            logger.warning(
                "[%s] очередь записи переполнена, дропнуто всего %d",
                kind, state._db_write_dropped,
            )


def _db_writer() -> None:
    """Consumer: пишет history/events/audit из очереди в БД. При падении
    PostgreSQL блокируется здесь, но не влияет на HTTP/SSE."""
    while not _stop_event.is_set():
        try:
            item = _db_write_queue.get(timeout=1)
        except queue.Empty:
            continue
        sql, params = item
        try:
            with get_db() as cur:
                cur.execute(q(sql), params)
        except Exception:
            logger.exception("[db_writer]")


def _cleanup_db() -> None:
    """Периодический retention-cleanup: удаление history/events старше
    DB_RETENTION_HOURS и устаревших login_attempts."""
    while not _stop_event.is_set():
        try:
            cutoff = time.time() - cfg.DB_RETENTION_HOURS * 3600
            with get_db() as cur:
                cur.execute(q("DELETE FROM history WHERE ts < %s"), (cutoff,))
                d1 = cur.rowcount
                cur.execute(q("DELETE FROM events WHERE ts < %s"), (cutoff,))
                d2 = cur.rowcount
                deleted = d1 + d2
                if deleted > 0:
                    logger.info("[cleanup] Удалено %d записей", deleted)
        except Exception:
            logger.exception("[cleanup]")
        try:
            _purge_login_attempts()
        except Exception:
            logger.exception("[cleanup] login_attempts")
        _stop_event.wait(cfg.DB_CLEANUP_INTERVAL)


# ─── Simulator + система мониторинга + Telegram-бот ──────────────────────────
def _init_simulator(failure_mode: str = "bearing", degradation_rate: float = 0.0004) -> None:
    state._simulator = PumpSimulator(failure_mode=failure_mode, degradation_rate=degradation_rate)
    detector = AnomalyDetector(window_size=cfg.WINDOW_SIZE)
    state._system = MonitoringSystem(detector, alert_cooldown=cfg.ALERT_COOLDOWN)

    def db_cb(record: MonitoringRecord) -> None:
        r, d = record.report, record.data
        # Dual-write: in-memory + Redis (если доступен)
        store.alert_count_increment(cfg.PUMP_ID, r.alert_level.value)
        _alerts_total.labels(pump_id=cfg.PUMP_ID, level=r.alert_level.value).inc()
        msg = (f"Health={r.health:.1f}, V={d.get('vibration', 0):.3f}, "
               f"T={d.get('temperature', 0):.1f}, P={d.get('pressure', 0):.3f}, "
               f"Ps={d.get('suction_pressure', 0):.2f}, I={d.get('current', 0):.2f}")
        log_event(r.alert_level.value, msg)
        if r.alert_level in (AlertLevel.CRITICAL, AlertLevel.FAILURE):
            # pywebpush — синхронные HTTP-запросы (один на каждого подписчика).
            # Запускать их в data-loop недопустимо: 100 подписчиков × 200мс
            # заморозят поток обработки данных на 20 секунд. Выполняем в
            # отдельном потоке-«fire-and-forget».
            title = f"\U0001f6a8 {r.alert_level.value}"
            body = f"Health: {r.health:.1f}\n{msg}"
            tag = f"radar-{r.alert_level.name.lower()}"

            def _push_worker():
                try:
                    send_push_to_all(title=title, body=body, tag=tag)
                except Exception:
                    logger.warning("[push]", exc_info=True)

            threading.Thread(target=_push_worker, daemon=True, name="PushSend").start()

    state._system.add_alert_callback(db_cb)

    state._bot = TelegramBot.from_env()
    if state._bot:
        if state._bot.allowed_chat_id:
            state._system.add_alert_callback(
                make_alert_callback(state._bot),
                levels=[AlertLevel.CRITICAL, AlertLevel.FAILURE],
            )
        _register_bot_commands()
        state._bot.start()


def _register_bot_commands() -> None:
    if not state._bot:
        return

    def status_cb() -> str:
        from radar.integrations.telegram_bot import md2_escape
        last = store.history_last(cfg.PUMP_ID)
        if last is None:
            return md2_escape("\u26a0\ufe0f Данных пока нет")
        return (
            f"*Статус ЦН\\-1000*\n"
            f"\U0001f550 {md2_escape(last[0])}\n"
            f"\U0001f4ca Состояние: `{md2_escape(f'{last[6]:.1f}')}` / 100\n"
            f"\u26a1 Статус: `{md2_escape(last[7])}`\n"
            f"\u3030\ufe0f Вибрация: `{md2_escape(f'{last[1]:.3f}')}` мм/с\n"
            f"\U0001f321 Температура: `{md2_escape(f'{last[2]:.1f}')}` °C\n"
            f"\U0001f535 Давл\\.нагн: `{md2_escape(f'{last[3]:.2f}')}` бар\n"
            f"\U0001f535 Давл\\.всас: `{md2_escape(f'{last[4]:.2f}')}` бар\n"
            f"\u26a1 Ток: `{md2_escape(f'{last[5]:.2f}')}` А"
        )

    def health_cb() -> str:
        from radar.integrations.telegram_bot import md2_escape
        last = store.history_last(cfg.PUMP_ID)
        if last is None:
            return md2_escape("\u26a0\ufe0f Данных пока нет")
        pred = last[9]   # prediction_hours
        if pred is not None:
            pred_str = f"\u23f3 Прогноз: `{md2_escape(f'{pred:.2f}')}` ч"
        else:
            pred_str = md2_escape("\u2705 Отказ не прогнозируется")
        return (f"*Индекс состояния*\n"
                f"\U0001f4ca `{md2_escape(f'{last[6]:.1f}')}` / 100\n{pred_str}")

    def events_cb() -> str:
        from radar.integrations.telegram_bot import md2_escape
        try:
            with get_db() as cur:
                cur.execute(q("SELECT time, type, message FROM events ORDER BY id DESC LIMIT 5"))
                rows = cur.fetchall()
            if not rows:
                return md2_escape("\u2705 Событий нет")
            lines = ["*Последние события:*"]
            for r in rows:
                lines.append(
                    f"`{md2_escape(r['time'])}` "
                    f"\\[{md2_escape(r['type'])}\\] "
                    f"{md2_escape(r['message'])}"
                )
            return "\n".join(lines)
        except Exception:
            logger.exception("[bot]")
            return md2_escape("\u26a0\ufe0f Ошибка чтения")

    def reset_cb() -> str:
        from radar.integrations.telegram_bot import md2_escape
        if state._system:
            state._system.detector.reset()
            return md2_escape("\U0001f504 Детектор сброшен")
        return md2_escape("\u26a0\ufe0f Система не инициализирована")

    state._bot.register(status=status_cb, health=health_cb, events=events_cb, reset=reset_cb)


# ─── Основной цикл генерации данных ──────────────────────────────────────────
def _data_loop() -> None:
    db_counter = 0
    while not _stop_event.is_set():
        try:
            if state._simulator is None or state._system is None:
                _stop_event.wait(0.5)
                continue
            data   = state._simulator.generate()
            record = state._system.process(data)
            r      = record.report
            now    = _utcnow().strftime("%H:%M:%S")
            row = (
                now,
                data["vibration"], data["temperature"],
                data["pressure"], data["suction_pressure"], data["current"],
                r.health, r.alert_level.value, r.if_score, r.prediction_hours,
            )
            # Dual-write: in-memory + Redis (через store.history_append)
            store.history_append(cfg.PUMP_ID, row)
            _broadcast({
                "pump_id": cfg.PUMP_ID,
                "time": now, "vibration": data["vibration"],
                "temperature": data["temperature"], "pressure": data["pressure"],
                "suction_pressure": data["suction_pressure"], "current": data["current"],
                "health": r.health, "status": r.alert_level.value,
                "if_score": r.if_score, "prediction_hours": r.prediction_hours,
                "degradation": state._simulator.degradation_level, "z_scores": r.z_scores,
            })
            db_counter += 1
            if db_counter % cfg.DB_WRITE_INTERVAL == 0:
                _enqueue_db_write(
                    _HISTORY_INSERT_SQL,
                    (
                        time.time(), now, cfg.PUMP_ID,
                        data["vibration"], data["temperature"],
                        data["pressure"], data["suction_pressure"],
                        data["current"], r.health, r.alert_level.value,
                    ),
                    kind="data_loop",
                )
            _stop_event.wait(1.0)
        except Exception as e:
            logger.error("[data_loop] %s", e, exc_info=True)
            _stop_event.wait(2.0)
