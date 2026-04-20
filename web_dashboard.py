"""
web_dashboard.py — Flask веб-дашборд РАДАР.
SSE + PWA + Push + PostgreSQL/SQLite.

Module-level state перенесён в radar.state (PR1 рефакторинга). Здесь
остаются только фабричная сборка Flask-приложения, роуты, фоновые потоки
и публичный API (app, init_app, shutdown) — пока миграция не завершена.
"""

import json
import logging
import os
import queue
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from io import BytesIO
from typing import List, Optional

# radar.state должен импортироваться ДО matplotlib.figure: внутри state
# вызывается matplotlib.use("Agg"), который обязан отработать раньше, чем
# будет создан первый Figure (pyplot не потокобезопасен — /report и
# /pwa/icon рендерятся из разных HTTP-потоков).
from radar import state
from radar import security as _security
from radar.state import (
    _DUMMY_HASH,
    _REPORTLAB,
    # _login_attempts / _login_lock — реэкспорт для tests/conftest.py и
    # tests/test_security.py (они импортируют их через web_dashboard).
    _login_attempts,  # noqa: F401
    _login_lock,      # noqa: F401
    _lock,
    _history,
    _sse_lock,
    _sse_queues,
    _sse_ip_map,
    _stop_event,
    _session_start,
    _alert_counts,
    _alert_counts_lock,
    _init_lock,
    _worker_threads,
    _db_write_queue,
    _HISTORY_INSERT_SQL,
    _EVENT_INSERT_SQL,
    _AUDIT_INSERT_SQL,
    _pwa_icon_cache,
    _pwa_icon_lock,
)
# Единственный источник правды для auth-хелперов и декораторов — radar.auth.
# Реэкспорт: тесты импортируют _safe_next_url, login_required и т.п. из
# web_dashboard (см. tests/test_basic.py, tests/conftest.py), поэтому имена
# должны остаться доступными как атрибуты этого модуля.
from radar.auth import (  # noqa: F401  (реэкспорт для тестов/совместимости)
    _clear_attempts,
    _get_client_ip,
    _has_permission,
    _is_locked_out,
    _load_users,
    _purge_login_attempts,
    _record_failed_attempt,
    _restore_login_attempts,
    _safe_next_url,
    _save_users,
    login_required,
    requires_permission,
)

from matplotlib.figure import Figure
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.patches import Circle
import numpy as np

from flask import (Flask, Response, jsonify, redirect, render_template,
                   request, send_file, session, stream_with_context, url_for)
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_wtf.csrf import CSRFProtect
from werkzeug.middleware.proxy_fix import ProxyFix

from auth import hash_password, verify_password
from anomaly_detector import AlertLevel, AnomalyDetector
from data_simulator import PumpSimulator
from monitoring_system import MonitoringRecord, MonitoringSystem
from telegram_bot import TelegramBot, make_alert_callback
from database import get_db, q, init_schema, close_pool
from push_manager import (
    get_public_key as get_vapid_public_key,
    save_subscription,
    send_push_to_all,
)

import config as cfg

if _REPORTLAB:
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import inch
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import (Image, Paragraph, SimpleDocTemplate,
                                    Spacer, Table, TableStyle)

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# Flask
# ─────────────────────────────────────────────────────────────────────────────
app = Flask(__name__)
# Принудительно отключаем debug — Werkzeug debugger даёт удалённое
# выполнение кода. Переменная FLASK_DEBUG не должна влиять.
app.debug = False
if os.getenv("FLASK_DEBUG"):
    logger.warning(
        "FLASK_DEBUG установлен, но принудительно отключён. "
        "Werkzeug debugger небезопасен для production."
    )
csrf = CSRFProtect(app)

# При работе за reverse proxy ProxyFix корректно подставляет remote_addr и
# protocol из заголовков X-Forwarded-*. Без него ручной парсинг X-Forwarded-For
# тривиально подделывается → обход брутфорс-защиты.
if cfg.TRUST_PROXY:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

# Rate limiting — защита API от перегрузки и злоупотреблений.
# Дефолт 60/min на все эндпоинты; критичные маршруты ограничены строже.
limiter = Limiter(
    get_remote_address,
    app=app,
    default_limits=["60 per minute"],
    storage_uri="memory://",
)


def _load_secret_key() -> str:
    """
    SECRET_KEY: env > файл > сгенерировать.

    Если сохранить сгенерированный ключ на диск не удалось — это критическая
    ситуация: каждый рестарт даст новый ключ, что инвалидирует все сессии и
    CSRF-токены. В production падаем с ошибкой, чтобы оператор это заметил.
    Для разработки разрешено эфемерное поведение через FLASK_ENV=development.
    """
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


app.secret_key = _load_secret_key()
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=True,
    PERMANENT_SESSION_LIFETIME=timedelta(minutes=30),
    WTF_CSRF_TIME_LIMIT=3600,
)

# Security headers (X-Content-Type-Options, X-Frame-Options, CSP, HSTS, ...)
# регистрируются как @app.after_request в radar.security.
_security.register(app)

# ─────────────────────────────────────────────────────────────────────────────
# Auth: helpers/decorators — в radar.auth. Здесь остался только _verify_user:
# тест timing-mitigation (tests/test_security.py::TestTimingMitigation)
# monkeypatch'ит `web_dashboard.verify_password` и ожидает, что _verify_user
# разрешит имя через глобалы этого модуля. Перенос в radar.auth сломал бы
# тест без правки — делать это будем отдельным PR вместе с заменой роутов
# на Blueprint.
# ─────────────────────────────────────────────────────────────────────────────
def _verify_user(username: str, password: str) -> Optional[dict]:
    users = _load_users()
    user = users.get(username)
    if user:
        ok = verify_password(password, user["password"])
    else:
        # Симулируем работу bcrypt для постоянного времени ответа
        verify_password(password, _DUMMY_HASH)
        return None
    if not ok:
        return None
    return {
        "role": user["role"],
        "name": user.get("name", username),
        "must_change_password": user.get("must_change_password", False),
    }


# ─────────────────────────────────────────────────────────────────────────────
# PDF font (_FONT_AVAILABLE — в radar.state, мутируется через state._FONT_AVAILABLE)
# ─────────────────────────────────────────────────────────────────────────────
def _ensure_font() -> bool:
    if state._FONT_AVAILABLE is not None:
        return state._FONT_AVAILABLE
    if not _REPORTLAB:
        state._FONT_AVAILABLE = False
        return False
    try:
        import matplotlib as mpl
        mpl_font = os.path.join(mpl.get_data_path(), "fonts", "ttf", "DejaVuSans.ttf")
        if os.path.exists(mpl_font):
            pdfmetrics.registerFont(TTFont("DejaVu", mpl_font))
            state._FONT_AVAILABLE = True
            return True
    except Exception:
        pass
    for path in [
        os.path.join(cfg.PROJECT_DIR, "DejaVuSans.ttf"),
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    ]:
        if os.path.exists(path):
            try:
                pdfmetrics.registerFont(TTFont("DejaVu", path))
                state._FONT_AVAILABLE = True
                return True
            except Exception:
                continue
    state._FONT_AVAILABLE = False
    return False


# ─────────────────────────────────────────────────────────────────────────────
# Shared state — перенесён целиком в radar.state.
# _system / _simulator / _bot / _initialized / _db_write_dropped мутируются,
# поэтому в теле модуля обращаемся через state._X (иначе from-import даёт
# устаревшую ссылку).
# ─────────────────────────────────────────────────────────────────────────────


# ─────────────────────────────────────────────────────────────────────────────
# DB helpers (через database.py)
# ─────────────────────────────────────────────────────────────────────────────
def _utcnow() -> datetime:
    """Возвращает текущее время с явной timezone UTC."""
    return datetime.now(timezone.utc)


def log_event(event_type: str, message: str) -> None:
    now = _utcnow().strftime("%H:%M:%S")
    _enqueue_db_write(
        _EVENT_INSERT_SQL,
        (now, event_type, message, time.time()),
        kind="log_event",
    )


def log_audit(username: str, ip: str, success: bool, reason: str = "") -> None:
    now = _utcnow().strftime("%d.%m.%Y %H:%M:%S")
    _enqueue_db_write(
        _AUDIT_INSERT_SQL,
        (now, username, ip, int(success), reason),
        kind="log_audit",
    )


def _cleanup_db() -> None:
    while not _stop_event.is_set():
        try:
            cutoff = time.time() - cfg.DB_RETENTION_HOURS * 3600
            with get_db() as cur:
                cur.execute(q("DELETE FROM history WHERE ts < ?"), (cutoff,))
                d1 = cur.rowcount
                cur.execute(q("DELETE FROM events WHERE ts < ?"), (cutoff,))
                d2 = cur.rowcount
                deleted = d1 + d2
                if deleted > 0:
                    logger.info("[cleanup] Удалено %d записей", deleted)
        except Exception:
            logger.exception("[cleanup]")
        # Очистка брутфорс-защиты от устаревших IP
        try:
            _purge_login_attempts()
        except Exception:
            logger.exception("[cleanup] login_attempts")
        _stop_event.wait(cfg.DB_CLEANUP_INTERVAL)


# ─────────────────────────────────────────────────────────────────────────────
# Simulator init
# ─────────────────────────────────────────────────────────────────────────────
def _init_simulator(failure_mode: str = "bearing", degradation_rate: float = 0.0004) -> None:
    state._simulator = PumpSimulator(failure_mode=failure_mode, degradation_rate=degradation_rate)
    detector = AnomalyDetector(window_size=cfg.WINDOW_SIZE)
    state._system = MonitoringSystem(detector, alert_cooldown=cfg.ALERT_COOLDOWN)

    def db_cb(record: MonitoringRecord) -> None:
        r, d = record.report, record.data
        with _alert_counts_lock:
            _alert_counts[r.alert_level.value] = _alert_counts.get(r.alert_level.value, 0) + 1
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
        from telegram_bot import md2_escape
        with _lock:
            if not _history:
                return md2_escape("\u26a0\ufe0f Данных пока нет")
            last = _history[-1]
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
        from telegram_bot import md2_escape
        with _lock:
            if not _history:
                return md2_escape("\u26a0\ufe0f Данных пока нет")
            last = _history[-1]
            pred = last[9]   # prediction_hours
        if pred is not None:
            pred_str = f"\u23f3 Прогноз: `{md2_escape(f'{pred:.2f}')}` ч"
        else:
            pred_str = md2_escape("\u2705 Отказ не прогнозируется")
        return (f"*Индекс состояния*\n"
                f"\U0001f4ca `{md2_escape(f'{last[6]:.1f}')}` / 100\n{pred_str}")

    def events_cb() -> str:
        from telegram_bot import md2_escape
        try:
            with get_db() as cur:
                cur.execute("SELECT time, type, message FROM events ORDER BY id DESC LIMIT 5")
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
        from telegram_bot import md2_escape
        if state._system:
            state._system.detector.reset()
            return md2_escape("\U0001f504 Детектор сброшен")
        return md2_escape("\u26a0\ufe0f Система не инициализирована")

    state._bot.register(status=status_cb, health=health_cb, events=events_cb, reset=reset_cb)


# ─────────────────────────────────────────────────────────────────────────────
# SSE
# ─────────────────────────────────────────────────────────────────────────────
def _broadcast(data: dict) -> None:
    msg  = f"data: {json.dumps(data, ensure_ascii=False)}\n\n"
    overflow_event = (
        f"event: overflow\n"
        f"data: {json.dumps({'reason': 'slow_client'})}\n\n"
    )
    dead = []
    with _sse_lock:
        queues = list(_sse_queues)
    for qq in queues:
        try:
            qq.put_nowait(msg)
        except queue.Full:
            # Очередь клиента переполнена → клиент медленнее, чем поток данных.
            # Drainаем половину буфера и помещаем явное событие overflow,
            # чтобы фронтенд мог честно показать "соединение перегружено"
            # вместо молчаливой потери данных.
            drained = 0
            try:
                while drained < qq.maxsize // 2:
                    qq.get_nowait()
                    drained += 1
            except queue.Empty:
                pass
            try:
                qq.put_nowait(overflow_event)
                qq.put_nowait(msg)
            except queue.Full:
                dead.append(qq)
            logger.warning("[sse] клиентская очередь переполнена, drained=%d", drained)
    if dead:
        with _sse_lock:
            for qq in dead:
                try:
                    _sse_queues.remove(qq)
                except ValueError:
                    pass
            logger.warning("[sse] удалено %d мёртвых очередей", len(dead))


def _db_writer() -> None:
    """Фоновый writer: пишет history/events/audit строки из очереди в БД.

    Изоляция от HTTP-обработчиков и data_loop: если PostgreSQL зависнет,
    writer будет блокироваться на get_db(), но login/data_loop/SSE продолжат
    работать. При восстановлении БД очередь разгребётся.

    Элемент очереди: (sql, params).
    """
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


def _enqueue_db_write(sql: str, params: tuple, kind: str) -> None:
    """Кладёт запись в очередь, при переполнении дропает старейшую.

    HTTP-обработчики (login, change_password) и data_loop вызывают это
    вместо прямого execute — чтобы не блокироваться при недоступной БД.
    Переполнение логируется раз в 100 дропов на каждый вид записи.
    """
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
            with _lock:
                _history.append(row)
            _broadcast({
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
                        time.time(), now, data["vibration"], data["temperature"],
                        data["pressure"], data["suction_pressure"],
                        data["current"], r.health, r.alert_level.value,
                    ),
                    kind="data_loop",
                )
            _stop_event.wait(1.0)
        except Exception as e:
            logger.error("[data_loop] %s", e, exc_info=True)
            _stop_event.wait(2.0)


# ─────────────────────────────────────────────────────────────────────────────
# App init / shutdown
# ─────────────────────────────────────────────────────────────────────────────
def init_app(failure_mode: str = "bearing", degradation_rate: float = 0.0004,
             http_mode: bool = False) -> None:
    with _init_lock:
        if state._initialized:
            return
        app.config["SESSION_COOKIE_SECURE"] = not http_mode
        init_schema()                        # database.py — пул + таблицы
        _restore_login_attempts()            # восстановить блокировки IP
        _init_simulator(failure_mode, degradation_rate)
        t1 = threading.Thread(target=_data_loop, daemon=True, name="DataLoop")
        t2 = threading.Thread(target=_cleanup_db, daemon=True, name="DBCleanup")
        t3 = threading.Thread(target=_db_writer, daemon=True, name="DBWriter")
        t1.start(); t2.start(); t3.start()
        _worker_threads.extend([t1, t2, t3])
        state._initialized = True
        logger.info("Приложение инициализировано (http_mode=%s)", http_mode)


def shutdown() -> None:
    """Корректная остановка: сигнал → ожидание потоков → закрытие пула."""
    _stop_event.set()
    if state._bot:
        state._bot.stop()
    # Ждём завершения фоновых потоков, чтобы не закрыть пул, пока они держат соединение
    for t in _worker_threads:
        if t.is_alive():
            t.join(timeout=5)
    # Закрываем все SSE очереди
    with _sse_lock:
        for qq in list(_sse_queues):
            try:
                qq.put_nowait("event: close\ndata: shutdown\n\n")
            except queue.Full:
                pass
        _sse_queues.clear()
        _sse_ip_map.clear()
    close_pool()


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────
def _predict_rul(health_values: List[float]) -> dict:
    """
    Прогноз остаточного ресурса по сглаженной серии health.

    Возвращает структуру со status:
        ok            — есть прогноз (hours указано)
        insufficient  — мало точек
        stable        — деградации нет (slope ≥ 0)
    """
    n = len(health_values)
    if n < 10:
        return {"status": "insufficient", "hours": None, "label": "Недостаточно данных"}
    x_mean = (n - 1) / 2
    y_mean = sum(health_values) / n
    num = sum((i - x_mean) * (y - y_mean) for i, y in enumerate(health_values))
    den = sum((i - x_mean) ** 2 for i in range(n))
    if den == 0 or num >= 0:
        return {"status": "stable", "hours": None, "label": "Износ не наблюдается"}
    slope_per_step = num / den   # health/шаг
    if health_values[-1] <= 0:
        return {"status": "ok", "hours": 0.0, "label": "≈ 0 ч"}
    steps_to_zero = -health_values[-1] / slope_per_step
    # шаг данных в _history = 1 секунда (DB_WRITE_INTERVAL не влияет на in-memory)
    hours = round(steps_to_zero / 3600.0, 2)
    return {"status": "ok", "hours": hours, "label": f"≈ {hours} ч"}


# ─────────────────────────────────────────────────────────────────────────────
# Routes — Auth
# ─────────────────────────────────────────────────────────────────────────────
@app.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute")
def login():
    reason = request.args.get("reason", "")
    error  = "Сессия истекла — войдите снова" if reason == "timeout" else None

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        ip       = _get_client_ip()

        if len(username) > cfg.MAX_USERNAME_LEN or len(password) > cfg.MAX_PASSWORD_LEN:
            return render_template("login.html", error="Слишком длинный логин или пароль"), 400

        locked, remaining = _is_locked_out(ip)
        if locked:
            log_audit(username, ip, False, "IP заблокирован")
            return render_template("login.html",
                                   error=f"Подождите {remaining} сек."), 429

        user = _verify_user(username, password)
        if user:
            _clear_attempts(ip)
            session.clear()
            session.update(logged_in=True, username=username, role=user["role"],
                           name=user["name"],
                           must_change_password=user.get("must_change_password", False),
                           last_active=time.time())
            session.permanent = True
            log_audit(username, ip, True, f"роль: {user['role']}")
            if user.get("must_change_password"):
                return redirect(url_for("change_password"))
            return redirect(_safe_next_url(request.args.get("next", "/")))
        else:
            _record_failed_attempt(ip)
            log_audit(username, ip, False, "неверный пароль")
            locked_now, _ = _is_locked_out(ip)
            error = (f"IP заблокирован на {cfg.LOCKOUT_SECONDS // 60} мин."
                     if locked_now else "Неверный логин или пароль")

    return render_template("login.html", error=error)


@app.route("/change_password", methods=["GET", "POST"])
@login_required
def change_password():
    error = success = None
    if request.method == "POST":
        old_pass = request.form.get("old_password", "")
        new_pass = request.form.get("new_password", "")
        confirm  = request.form.get("confirm_password", "")
        username = session.get("username", "")
        user = _verify_user(username, old_pass)
        if not user:
            error = "Неверный текущий пароль"
        elif len(new_pass) < cfg.MIN_PASSWORD_LEN:
            error = f"Минимум {cfg.MIN_PASSWORD_LEN} символов"
        elif new_pass != confirm:
            error = "Пароли не совпадают"
        elif new_pass == old_pass:
            error = "Новый пароль должен отличаться"
        else:
            users = _load_users()
            if username in users:
                users[username]["password"] = hash_password(new_pass)
                users[username]["must_change_password"] = False
                _save_users(users)
                session["must_change_password"] = False
                log_audit(username, _get_client_ip(), True, "смена пароля")
                return redirect("/")
            error = "Пользователь не найден"
    return render_template("login.html", error=error, success=success,
                           change_password=True,
                           must_change=session.get("must_change_password", False))


@app.route("/logout", methods=["POST"])
def logout():
    log_audit(session.get("username", "—"), _get_client_ip(), True, "выход")
    session.clear()
    return redirect(url_for("login"))


# ─────────────────────────────────────────────────────────────────────────────
# Routes — Dashboard
# ─────────────────────────────────────────────────────────────────────────────
@app.route("/")
@login_required
def index():
    return render_template("index.html",
                           username=session.get("name", ""),
                           role=session.get("role", ""),
                           can_report=_has_permission("report"),
                           can_test=_has_permission("test_alert"),
                           can_audit=_has_permission("audit_log"))


@app.route("/stream")
@login_required
def stream():
    ip = _get_client_ip()
    q_sse: queue.Queue = queue.Queue(maxsize=50)

    with _sse_lock:
        # Лимит общего числа SSE-соединений
        if len(_sse_queues) >= cfg.MAX_SSE_TOTAL:
            logger.warning("[sse] отклонено: достигнут глобальный лимит (%d)", cfg.MAX_SSE_TOTAL)
            return jsonify({"error": "Слишком много подключений"}), 429

        # Лимит SSE-соединений с одного IP
        ip_queues = _sse_ip_map[ip]
        # Очистка мёртвых ссылок — очереди, уже удалённые из _sse_queues
        ip_queues[:] = [qq for qq in ip_queues if qq in _sse_queues]
        if len(ip_queues) >= cfg.MAX_SSE_PER_IP:
            logger.warning("[sse] отклонено: IP %s превысил лимит (%d)", ip, cfg.MAX_SSE_PER_IP)
            return jsonify({"error": "Слишком много подключений с одного IP"}), 429

        _sse_queues.append(q_sse)
        ip_queues.append(q_sse)

    session_time = session.get("last_active", time.time())

    def generate():
        try:
            yield f"data: {json.dumps({'type': 'connected'})}\n\n"
            while not _stop_event.is_set():
                # Проверка session timeout на КАЖДОЙ итерации (и на сообщении,
                # и на heartbeat). Раньше проверялось каждые 60 сообщений —
                # пользователь с истекшей сессией мог продолжать получать
                # до ~60 следующих событий. Теперь соединение рвётся сразу.
                if time.time() - session_time > cfg.SESSION_TIMEOUT:
                    yield f"data: {json.dumps({'type': 'session_expired'})}\n\n"
                    break
                try:
                    msg = q_sse.get(timeout=15)
                    yield msg
                except queue.Empty:
                    yield ": heartbeat\n\n"
        finally:
            with _sse_lock:
                try:
                    _sse_queues.remove(q_sse)
                except ValueError:
                    pass
                ip_list = _sse_ip_map.get(ip)
                if ip_list is not None:
                    try:
                        ip_list.remove(q_sse)
                    except ValueError:
                        pass
                    if not ip_list:
                        _sse_ip_map.pop(ip, None)

    return Response(stream_with_context(generate()), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.route("/api/data")
@login_required
def api_data():
    with _lock:
        snapshot = list(_history)
    if not snapshot:
        return jsonify({"status": "no_data"})
    last = snapshot[-1]
    hl   = [r[6] for r in snapshot]
    rul  = _predict_rul(hl)
    return jsonify({
        "time": [r[0] for r in snapshot],
        "vibration": [r[1] for r in snapshot],
        "temperature": [r[2] for r in snapshot],
        "pressure": [r[3] for r in snapshot],
        "suction_pressure": [r[4] for r in snapshot],
        "current": [r[5] for r in snapshot],
        "health": hl, "status": last[7],
        "rul_status": rul["status"],
        "rul_hours": rul["hours"],
        "rul_label": rul["label"],
        "degradation": state._simulator.degradation_level if state._simulator else 0,
    })


@app.route("/api/events")
@login_required
def api_events():
    try:
        with get_db() as cur:
            cur.execute("SELECT time, type, message FROM events ORDER BY id DESC LIMIT 50")
            rows = cur.fetchall()
        return jsonify([dict(r) for r in rows])
    except Exception:
        logger.exception("[api_events]")
        return jsonify({"error": "Ошибка"}), 500


@app.route("/api/stats")
@login_required
def api_stats():
    with _lock:
        total_records = len(_history)
    with _alert_counts_lock:
        counts_snapshot = dict(_alert_counts)
    return jsonify({
        "uptime_seconds": int(time.time() - _session_start),
        "total_records": total_records, "alert_counts": counts_snapshot,
        "bot_active": state._bot is not None,
    })


@app.route("/api/audit")
@requires_permission("audit_log")
def api_audit():
    try:
        with get_db() as cur:
            cur.execute("SELECT ts, username, ip, success, reason "
                        "FROM audit_log ORDER BY id DESC LIMIT 100")
            rows = cur.fetchall()
        return jsonify([dict(r) for r in rows])
    except Exception:
        logger.exception("[api_audit]")
        return jsonify({"error": "Ошибка"}), 500


@app.route("/report")
@requires_permission("report")
@limiter.limit("5 per minute")
def report():
    if not _REPORTLAB:
        return jsonify({"error": "reportlab не установлен"}), 500
    _ensure_font()
    font_name = "DejaVu" if state._FONT_AVAILABLE else "Helvetica"
    with _lock:
        snapshot = list(_history)
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, topMargin=0.5 * inch, bottomMargin=0.5 * inch)
    s  = ParagraphStyle("body", fontName=font_name, fontSize=11, leading=16)
    sh = ParagraphStyle("head", fontName=font_name, fontSize=14, leading=20, spaceAfter=6)
    def p(text, style=s):
        return Paragraph(str(text), style)
    elements = [
        p("Отчёт системы мониторинга РАДАР", sh),
        p(f"Сформирован: {_utcnow().strftime('%d.%m.%Y %H:%M:%S')} "
          f"| {session.get('name', '—')} ({session.get('role', '—')})"),
        Spacer(1, 12),
    ]
    if snapshot:
        last = snapshot[-1]
        hl   = [r[6] for r in snapshot]
        tbl = Table([
            [p("Параметр"), p("Значение")],
            [p("Индекс состояния"), p(f"{last[6]:.1f} / 100")],
            [p("Статус"), p(last[7])],
            [p("Прогноз ресурса"), p(_predict_rul(hl)["label"])],
            [p("Вибрация (мм/с)"), p(f"{last[1]:.3f}")],
            [p("Температура (°C)"), p(f"{last[2]:.1f}")],
            [p("Давл. нагн. (бар/МПа)"), p(f"{last[3]:.2f} / {last[3]/10:.3f}")],
            [p("Давл. всас. (бар/МПа)"), p(f"{last[4]:.2f} / {last[4]/10:.3f}")],
            [p("Ток (А)"), p(f"{last[5]:.2f}")],
        ], colWidths=[3.5*inch, 2.5*inch])
        tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
            ("TEXTCOLOR",  (0, 0), (-1, 0), colors.HexColor("#00f5ff")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.HexColor("#f1f5f9"), colors.white]),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
            ("TOPPADDING", (0, 0), (-1, -1), 7),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
            ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ]))
        elements += [tbl, Spacer(1, 18)]
        fig = Figure(figsize=(11, 6))
        FigureCanvasAgg(fig)  # привязка backend — без pyplot
        axes = fig.subplots(2, 2)
        for ax, (idx, label, color) in zip(axes.flatten(), [
            (1, "Вибрация (мм/с)", "#ef4444"), (2, "Температура (°C)", "#f97316"),
            (3, "Давл.нагн. (бар)", "#3b82f6"), (4, "Давл.всас. (бар)", "#10b981"),
        ]):
            ax.plot([r[idx] for r in snapshot], color=color, linewidth=1.3)
            ax.set_title(label, fontsize=9, fontweight="bold")
            ax.grid(alpha=0.25)
            ax.spines["top"].set_visible(False)
            ax.spines["right"].set_visible(False)
        fig.suptitle("Динамика параметров", fontsize=11, fontweight="bold", y=1.01)
        fig.tight_layout()
        img_buf = BytesIO()
        # fig.savefig на Figure, созданном без pyplot, потокобезопасен и
        # поддерживает все kwargs (bbox_inches, facecolor, dpi). Явный canvas
        # привязывает backend и удерживает reference до конца метода.
        fig.savefig(img_buf, format="png", bbox_inches="tight",
                    facecolor="white", dpi=130)
        img_buf.seek(0)
        elements.append(Image(img_buf, width=7*inch, height=4*inch))
    doc.build(elements)
    buf.seek(0)
    return send_file(buf, as_attachment=True,
                     download_name=f"radar_report_{_utcnow().strftime('%Y%m%d_%H%M%S')}.pdf",
                     mimetype="application/pdf")


@app.route("/test_alert", methods=["POST"])
@requires_permission("test_alert")
@limiter.limit("3 per minute")
def test_alert():
    msg = "\u26a0\ufe0f Тестовое оповещение: Health=28, V=6.1, T=95"
    log_event(AlertLevel.FAILURE.value, msg)
    return jsonify({"message": msg, "status": "ok"})


# ─────────────────────────────────────────────────────────────────────────────
# PWA routes
# ─────────────────────────────────────────────────────────────────────────────
@app.route("/sw.js")
@limiter.exempt
def service_worker():
    return app.send_static_file("sw.js"), 200, {
        "Content-Type": "application/javascript",
        "Service-Worker-Allowed": "/", "Cache-Control": "no-cache",
    }


def _render_pwa_icon(size: int) -> bytes:
    fig_s = size / 100
    fig = Figure(figsize=(fig_s, fig_s), dpi=100)
    FigureCanvasAgg(fig)  # привязка backend — без pyplot
    ax = fig.subplots()
    ax.set_xlim(0, 1); ax.set_ylim(0, 1); ax.set_aspect("equal"); ax.axis("off")
    fig.patch.set_facecolor("#0f172a")
    for r in [0.4, 0.3, 0.2]:
        ax.add_patch(Circle((0.5, 0.5), r, fill=False, color="#06b6d4",
                            linewidth=max(1, size/100), alpha=0.4))
    ax.plot(0.5, 0.5, "o", color="#06b6d4", markersize=max(3, size/25))
    angle = np.pi / 4
    ax.plot([0.5, 0.5 + 0.38*np.cos(angle)], [0.5, 0.5 + 0.38*np.sin(angle)],
            color="#3b82f6", linewidth=max(1, size/80), alpha=0.8)
    icon_buf = BytesIO()
    fig.savefig(icon_buf, format="png", bbox_inches="tight", pad_inches=0,
                facecolor="#0f172a", dpi=100)
    return icon_buf.getvalue()


@app.route("/pwa/icon/<int:size>")
@limiter.exempt
def pwa_icon(size):
    size = max(32, min(size, 1024))
    # matplotlib-рендер занимает ~80мс на иконку. Браузеры запрашивают иконки
    # на каждом старте PWA — кешируем результат в памяти процесса.
    with _pwa_icon_lock:
        png = _pwa_icon_cache.get(size)
    if png is None:
        png = _render_pwa_icon(size)
        with _pwa_icon_lock:
            _pwa_icon_cache[size] = png
    return send_file(BytesIO(png), mimetype="image/png", max_age=86400)


@app.route("/api/push/key")
@login_required
def push_public_key():
    try:
        return jsonify({"public_key": get_vapid_public_key()})
    except Exception as e:
        return jsonify({"public_key": None, "error": str(e)}), 500


@app.route("/api/push/subscribe", methods=["POST"])
@login_required
@limiter.limit("10 per minute")
def push_subscribe():
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"error": "Нет данных"}), 400
    if save_subscription(data, username=session.get("username", "")):
        return jsonify({"status": "subscribed"})
    return jsonify({"error": "Неверный формат"}), 400


# ─────────────────────────────────────────────────────────────────────────────
# CSP violation reporting
# ─────────────────────────────────────────────────────────────────────────────
# Максимальный размер CSP-отчёта: защита от DoS через гигантские тела.
# Реальные отчёты укладываются в ~1KB, 8KB с большим запасом.
_CSP_REPORT_MAX_BYTES = 8192


def _log_csp_report(report: dict) -> None:
    """Логирует один CSP-violation. Все значения усекаются, чтобы
    злонамеренный клиент не мог забить диск через длинные поля."""
    def _s(v, n: int = 200) -> str:
        return str(v)[:n] if v is not None else ""
    # Legacy (application/csp-report) и Reporting API (reports+json)
    # используют разные имена полей — проверяем оба.
    logger.warning(
        "[csp-violation] uri=%s directive=%s blocked=%s source=%s line=%s ua=%s",
        _s(report.get("document-uri") or report.get("documentURL")),
        _s(report.get("violated-directive") or report.get("effectiveDirective")),
        _s(report.get("blocked-uri")   or report.get("blockedURL")),
        _s(report.get("source-file")   or report.get("sourceFile")),
        _s(report.get("line-number")   or report.get("lineNumber"), 20),
        _s(request.headers.get("User-Agent", ""), 120),
    )


@app.route("/api/csp-report", methods=["POST"])
@csrf.exempt
@limiter.limit("120 per minute")
def csp_report():
    """
    Приём отчётов о нарушениях Content-Security-Policy.

    Вызывается браузером автоматически при срабатывании CSP, поэтому:
      * login НЕ требуется (у браузера нет session cookie в этом запросе
        при некоторых типах нарушений);
      * CSRF-проверка отключена (отчёт не инициирован пользователем);
      * лимит 120/мин — одна страница может сгенерировать несколько отчётов,
        но больший поток — почти наверняка DoS/флуд, который нужно отсечь.
    """
    # Ранний отказ для слишком больших тел (до парсинга).
    cl = request.content_length or 0
    if cl > _CSP_REPORT_MAX_BYTES:
        return "", 413

    data = request.get_json(force=True, silent=True)
    if data is None:
        return "", 400

    # Legacy: {"csp-report": {...}}
    # Reporting API: [{"type": "csp-violation", "body": {...}}, ...]
    reports: List[dict] = []
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                body = item.get("body") if isinstance(item.get("body"), dict) else item
                reports.append(body)
    elif isinstance(data, dict):
        if isinstance(data.get("csp-report"), dict):
            reports.append(data["csp-report"])
        else:
            reports.append(data)

    if not reports:
        return "", 400

    for r in reports:
        if isinstance(r, dict):
            _log_csp_report(r)

    return "", 204


# ─────────────────────────────────────────────────────────────────────────────
# Error handlers
# ─────────────────────────────────────────────────────────────────────────────
@app.errorhandler(403)
def forbidden(e):
    return render_template("403.html"), 403

@app.errorhandler(404)
def not_found(e):
    return jsonify({"error": "Маршрут не найден"}), 404

@app.errorhandler(429)
def too_many(e):
    return render_template("login.html", error="Слишком много попыток."), 429
