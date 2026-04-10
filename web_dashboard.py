"""
web_dashboard.py — Flask веб-дашборд РАДАР.
SSE + PWA + Push + PostgreSQL/SQLite.
"""

import json
import logging
import math
import os
import queue
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from functools import wraps
from io import BytesIO
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

import bcrypt
from flask import (Flask, Response, jsonify, redirect, render_template,
                   request, send_file, session, stream_with_context, url_for)
from flask_wtf.csrf import CSRFProtect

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

try:
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import inch
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import (Image, Paragraph, SimpleDocTemplate,
                                    Spacer, Table, TableStyle)
    _REPORTLAB = True
except ImportError:
    _REPORTLAB = False

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# Flask
# ─────────────────────────────────────────────────────────────────────────────
app = Flask(__name__)
csrf = CSRFProtect(app)


def _load_secret_key() -> str:
    """SECRET_KEY: env > файл > сгенерировать."""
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
        logger.warning("Не удалось сохранить SECRET_KEY в файл: %s", e)
    return key


app.secret_key = _load_secret_key()
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=True,
    PERMANENT_SESSION_LIFETIME=timedelta(minutes=30),
    WTF_CSRF_TIME_LIMIT=3600,
)

# ─────────────────────────────────────────────────────────────────────────────
# Brute-force protection
# ─────────────────────────────────────────────────────────────────────────────
_login_attempts: Dict[str, list] = defaultdict(list)
_login_lock = threading.Lock()


def _is_locked_out(ip: str) -> Tuple[bool, int]:
    with _login_lock:
        attempts = _login_attempts[ip]
        now = time.time()
        attempts[:] = [t for t in attempts if now - t < cfg.LOCKOUT_SECONDS]
        if len(attempts) >= cfg.MAX_LOGIN_ATTEMPTS:
            return True, max(int(cfg.LOCKOUT_SECONDS - (now - attempts[0])), 0)
        return False, 0


def _record_failed_attempt(ip: str) -> None:
    with _login_lock:
        _login_attempts[ip].append(time.time())


def _clear_attempts(ip: str) -> None:
    with _login_lock:
        _login_attempts.pop(ip, None)


# ─────────────────────────────────────────────────────────────────────────────
# Users
# ─────────────────────────────────────────────────────────────────────────────
ROLE_PERMISSIONS = {
    "admin":    {"dashboard", "stream", "report", "test_alert", "audit_log"},
    "engineer": {"dashboard", "stream", "report", "audit_log"},
    "operator": {"dashboard", "stream"},
}
_users_lock = threading.Lock()


def _load_users() -> dict:
    if not os.path.exists(cfg.USERS_FILE):
        # users.json создаётся через init_users.py — здесь только инициализация на лету
        from init_users import create_default_users
        create_default_users()
    with _users_lock:
        with open(cfg.USERS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)


def _save_users(users: dict) -> None:
    with _users_lock:
        with open(cfg.USERS_FILE, "w", encoding="utf-8") as f:
            json.dump(users, f, ensure_ascii=False, indent=2)
        try:
            os.chmod(cfg.USERS_FILE, 0o600)
        except OSError:
            pass


# Константный bcrypt-хэш для защиты от timing-атак при несуществующем юзере
_DUMMY_HASH = bcrypt.hashpw(b"dummy-password", bcrypt.gensalt(cfg.BCRYPT_ROUNDS))


def _verify_user(username: str, password: str) -> Optional[dict]:
    users = _load_users()
    user = users.get(username)
    try:
        if user:
            ok = bcrypt.checkpw(password.encode(), user["password"].encode())
        else:
            # Симулируем работу bcrypt для постоянного времени ответа
            bcrypt.checkpw(password.encode(), _DUMMY_HASH)
            return None
    except (ValueError, TypeError):
        return None
    if not ok:
        return None
    return {
        "role": user["role"],
        "name": user.get("name", username),
        "must_change_password": user.get("must_change_password", False),
    }


def _has_permission(perm: str) -> bool:
    return perm in ROLE_PERMISSIONS.get(session.get("role", ""), set())


def _safe_next_url(u: str) -> str:
    if not u:
        return "/"
    p = urlparse(u)
    if p.netloc or p.scheme or not u.startswith("/"):
        return "/"
    return u


def _get_client_ip() -> str:
    if cfg.TRUST_PROXY and request.headers.get("X-Forwarded-For"):
        return request.headers["X-Forwarded-For"].split(",")[0].strip()
    return request.remote_addr or "unknown"


# ─────────────────────────────────────────────────────────────────────────────
# Auth decorators
# ─────────────────────────────────────────────────────────────────────────────
def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("logged_in"):
            return redirect(url_for("login", next=request.path))
        if time.time() - session.get("last_active", 0) > cfg.SESSION_TIMEOUT:
            session.clear()
            return redirect(url_for("login", reason="timeout"))
        if session.get("must_change_password") and request.endpoint != "change_password":
            return redirect(url_for("change_password"))
        session["last_active"] = time.time()
        session.permanent = True
        return f(*args, **kwargs)
    return decorated


def requires_permission(permission: str):
    def decorator(f):
        @wraps(f)
        @login_required
        def decorated(*args, **kwargs):
            if not _has_permission(permission):
                return render_template("403.html"), 403
            return f(*args, **kwargs)
        return decorated
    return decorator


# ─────────────────────────────────────────────────────────────────────────────
# Security headers
# ─────────────────────────────────────────────────────────────────────────────
@app.after_request
def add_security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-XSS-Protection"] = "1; mode=block"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self' https://cdn.jsdelivr.net 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "connect-src 'self'; "
        "img-src 'self' data:; "
        "font-src 'self' https://cdn.jsdelivr.net https://fonts.gstatic.com"
    )
    if app.config.get("SESSION_COOKIE_SECURE"):
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


# ─────────────────────────────────────────────────────────────────────────────
# PDF font
# ─────────────────────────────────────────────────────────────────────────────
_FONT_AVAILABLE = None


def _ensure_font() -> bool:
    global _FONT_AVAILABLE
    if _FONT_AVAILABLE is not None:
        return _FONT_AVAILABLE
    if not _REPORTLAB:
        _FONT_AVAILABLE = False
        return False
    try:
        import matplotlib as mpl
        mpl_font = os.path.join(mpl.get_data_path(), "fonts", "ttf", "DejaVuSans.ttf")
        if os.path.exists(mpl_font):
            pdfmetrics.registerFont(TTFont("DejaVu", mpl_font))
            _FONT_AVAILABLE = True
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
                _FONT_AVAILABLE = True
                return True
            except Exception:
                continue
    _FONT_AVAILABLE = False
    return False


# ─────────────────────────────────────────────────────────────────────────────
# Shared state
# ─────────────────────────────────────────────────────────────────────────────
_lock       = threading.Lock()
_history: deque = deque(maxlen=cfg.HISTORY_MAXLEN)
_sse_lock   = threading.Lock()
_sse_queues: List[queue.Queue] = []
_system:    Optional[MonitoringSystem] = None
_simulator: Optional[PumpSimulator]   = None
_bot:       Optional[TelegramBot]     = None
_stop_event = threading.Event()
_session_start = time.time()
_alert_counts  = {l.value: 0 for l in AlertLevel}
_initialized   = False
_init_lock     = threading.Lock()


# ─────────────────────────────────────────────────────────────────────────────
# DB helpers (через database.py)
# ─────────────────────────────────────────────────────────────────────────────
def log_event(event_type: str, message: str) -> None:
    now = datetime.now().strftime("%H:%M:%S")
    try:
        with get_db() as cur:
            cur.execute(
                q("INSERT INTO events(time, type, message, ts) VALUES (?,?,?,?)"),
                (now, event_type, message, time.time()),
            )
    except Exception as e:
        logger.error("[log_event] %s", e)


def log_audit(username: str, ip: str, success: bool, reason: str = "") -> None:
    now = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
    try:
        with get_db() as cur:
            cur.execute(
                q("INSERT INTO audit_log(ts, username, ip, success, reason) VALUES (?,?,?,?,?)"),
                (now, username, ip, int(success), reason),
            )
    except Exception as e:
        logger.error("[log_audit] %s", e)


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
        except Exception as e:
            logger.error("[cleanup] %s", e)
        _stop_event.wait(cfg.DB_CLEANUP_INTERVAL)


# ─────────────────────────────────────────────────────────────────────────────
# Simulator init
# ─────────────────────────────────────────────────────────────────────────────
def _init_simulator(failure_mode: str = "bearing", degradation_rate: float = 0.0004) -> None:
    global _simulator, _system, _bot

    _simulator = PumpSimulator(failure_mode=failure_mode, degradation_rate=degradation_rate)
    detector   = AnomalyDetector(window_size=cfg.WINDOW_SIZE)
    _system    = MonitoringSystem(detector, alert_cooldown=cfg.ALERT_COOLDOWN)

    def db_cb(record: MonitoringRecord) -> None:
        r, d = record.report, record.data
        _alert_counts[r.alert_level.value] = _alert_counts.get(r.alert_level.value, 0) + 1
        msg = (f"Health={r.health:.1f}, V={d.get('vibration', 0):.3f}, "
               f"T={d.get('temperature', 0):.1f}, P={d.get('pressure', 0):.3f}, "
               f"Ps={d.get('suction_pressure', 0):.2f}, I={d.get('current', 0):.2f}")
        log_event(r.alert_level.value, msg)
        if r.alert_level in (AlertLevel.CRITICAL, AlertLevel.FAILURE):
            try:
                send_push_to_all(
                    title=f"\U0001f6a8 {r.alert_level.value}",
                    body=f"Health: {r.health:.1f}\n{msg}",
                    tag=f"radar-{r.alert_level.name.lower()}",
                )
            except Exception as e:
                logger.warning("[push] %s", e)

    _system.add_alert_callback(db_cb)

    _bot = TelegramBot.from_env()
    if _bot:
        if _bot.allowed_chat_id:
            _system.add_alert_callback(
                make_alert_callback(_bot),
                levels=[AlertLevel.CRITICAL, AlertLevel.FAILURE],
            )
        _register_bot_commands()
        _bot.start()


def _register_bot_commands() -> None:
    if not _bot:
        return

    def status_cb() -> str:
        with _lock:
            if not _history:
                return "\u26a0\ufe0f Данных пока нет"
            last = _history[-1]
        return (
            f"*Статус ЦН-1000*\n"
            f"\U0001f550 {last[0]}\n"
            f"\U0001f4ca Состояние: `{last[6]:.1f}` / 100\n"
            f"\u26a1 Статус: `{last[7]}`\n"
            f"\u3030\ufe0f Вибрация: `{last[1]:.3f}` мм/с\n"
            f"\U0001f321 Температура: `{last[2]:.1f}` °C\n"
            f"\U0001f535 Давл.нагн: `{last[3]:.2f}` бар\n"
            f"\U0001f535 Давл.всас: `{last[4]:.2f}` бар\n"
            f"\u26a1 Ток: `{last[5]:.2f}` А"
        )

    def health_cb() -> str:
        with _lock:
            if not _history:
                return "\u26a0\ufe0f Данных пока нет"
            last = _history[-1]
            pred = last[9]
        pred_str = f"\u23f3 Прогноз: `{pred}` ч" if pred else "\u2705 Отказ не прогнозируется"
        return f"*Индекс состояния*\n\U0001f4ca `{last[6]:.1f}` / 100\n{pred_str}"

    def events_cb() -> str:
        try:
            with get_db() as cur:
                cur.execute("SELECT time, type, message FROM events ORDER BY id DESC LIMIT 5")
                rows = cur.fetchall()
            if not rows:
                return "\u2705 Событий нет"
            lines = ["*Последние события:*"]
            for r in rows:
                lines.append(f"`{r['time']}` [{r['type']}] {r['message']}")
            return "\n".join(lines)
        except Exception as e:
            logger.error("[bot] %s", e)
            return "\u26a0\ufe0f Ошибка чтения"

    def reset_cb() -> str:
        if _system:
            _system.detector.reset()
            return "\U0001f504 Детектор сброшен"
        return "\u26a0\ufe0f Система не инициализирована"

    _bot.register(status=status_cb, health=health_cb, events=events_cb, reset=reset_cb)


# ─────────────────────────────────────────────────────────────────────────────
# SSE
# ─────────────────────────────────────────────────────────────────────────────
def _broadcast(data: dict) -> None:
    msg  = f"data: {json.dumps(data, ensure_ascii=False)}\n\n"
    dead = []
    with _sse_lock:
        queues = list(_sse_queues)
    for qq in queues:
        try:
            qq.put_nowait(msg)
        except queue.Full:
            dead.append(qq)
    if dead:
        with _sse_lock:
            for qq in dead:
                try:
                    _sse_queues.remove(qq)
                except ValueError:
                    pass


def _data_loop() -> None:
    db_counter = 0
    while not _stop_event.is_set():
        try:
            if _simulator is None or _system is None:
                _stop_event.wait(0.5)
                continue
            data   = _simulator.generate()
            record = _system.process(data)
            r      = record.report
            now    = datetime.now().strftime("%H:%M:%S")
            row = (
                now,
                data["vibration"], data["temperature"],
                data["pressure"], data["suction_pressure"], data["current"],
                r.health, r.alert_level.value, r.if_score, r.prediction_steps,
            )
            with _lock:
                _history.append(row)
            _broadcast({
                "time": now, "vibration": data["vibration"],
                "temperature": data["temperature"], "pressure": data["pressure"],
                "suction_pressure": data["suction_pressure"], "current": data["current"],
                "health": r.health, "status": r.alert_level.value,
                "if_score": r.if_score, "prediction": r.prediction_steps,
                "degradation": _simulator.degradation_level, "z_scores": r.z_scores,
            })
            db_counter += 1
            if db_counter % cfg.DB_WRITE_INTERVAL == 0:
                try:
                    with get_db() as cur:
                        cur.execute(
                            q("INSERT INTO history(ts,time,vibration,temperature,pressure,"
                              "suction_pressure,current,health,status) VALUES (?,?,?,?,?,?,?,?,?)"),
                            (time.time(), now, data["vibration"], data["temperature"],
                             data["pressure"], data["suction_pressure"],
                             data["current"], r.health, r.alert_level.value),
                        )
                except Exception as e:
                    logger.error("[data_loop] DB: %s", e)
            _stop_event.wait(1.0)
        except Exception as e:
            logger.error("[data_loop] %s", e, exc_info=True)
            _stop_event.wait(2.0)


# ─────────────────────────────────────────────────────────────────────────────
# App init / shutdown
# ─────────────────────────────────────────────────────────────────────────────
def init_app(failure_mode: str = "bearing", degradation_rate: float = 0.0004,
             http_mode: bool = False) -> None:
    global _initialized
    with _init_lock:
        if _initialized:
            return
        app.config["SESSION_COOKIE_SECURE"] = not http_mode
        init_schema()                        # database.py — пул + таблицы
        _init_simulator(failure_mode, degradation_rate)
        threading.Thread(target=_data_loop, daemon=True, name="DataLoop").start()
        threading.Thread(target=_cleanup_db, daemon=True, name="DBCleanup").start()
        _initialized = True
        logger.info("Приложение инициализировано (http_mode=%s)", http_mode)


def shutdown() -> None:
    _stop_event.set()
    if _bot:
        _bot.stop()
    close_pool()


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────
def _predict_rul(health_values: List[float]) -> str:
    n = len(health_values)
    if n < 10:
        return "Недостаточно данных"
    x_mean = (n - 1) / 2
    y_mean = sum(health_values) / n
    num = sum((i - x_mean) * (y - y_mean) for i, y in enumerate(health_values))
    den = sum((i - x_mean) ** 2 for i in range(n))
    if den == 0 or num >= 0:
        return "Износ не наблюдается"
    slope = num / den
    steps = -health_values[-1] / slope
    return f"≈ {round(steps, 1)} ч"


# ─────────────────────────────────────────────────────────────────────────────
# Routes — Auth
# ─────────────────────────────────────────────────────────────────────────────
@app.route("/login", methods=["GET", "POST"])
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
                users[username]["password"] = bcrypt.hashpw(
                    new_pass.encode(), bcrypt.gensalt(cfg.BCRYPT_ROUNDS)
                ).decode()
                users[username]["must_change_password"] = False
                _save_users(users)
                session["must_change_password"] = False
                log_audit(username, _get_client_ip(), True, "смена пароля")
                return redirect("/")
            error = "Пользователь не найден"
    return render_template("login.html", error=error, success=success,
                           change_password=True,
                           must_change=session.get("must_change_password", False))


@app.route("/logout")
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
    q_sse: queue.Queue = queue.Queue(maxsize=50)
    with _sse_lock:
        _sse_queues.append(q_sse)
    session_time = session.get("last_active", time.time())

    def generate():
        try:
            yield f"data: {json.dumps({'type': 'connected'})}\n\n"
            cnt = 0
            while not _stop_event.is_set():
                try:
                    msg = q_sse.get(timeout=15)
                    yield msg
                    cnt += 1
                    if cnt % 60 == 0 and time.time() - session_time > cfg.SESSION_TIMEOUT:
                        break
                except queue.Empty:
                    yield ": heartbeat\n\n"
        finally:
            with _sse_lock:
                try:
                    _sse_queues.remove(q_sse)
                except ValueError:
                    pass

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
    return jsonify({
        "time": [r[0] for r in snapshot],
        "vibration": [r[1] for r in snapshot],
        "temperature": [r[2] for r in snapshot],
        "pressure": [r[3] for r in snapshot],
        "suction_pressure": [r[4] for r in snapshot],
        "current": [r[5] for r in snapshot],
        "health": hl, "status": last[7], "rul": _predict_rul(hl),
        "degradation": _simulator.degradation_level if _simulator else 0,
    })


@app.route("/api/events")
@login_required
def api_events():
    try:
        with get_db() as cur:
            cur.execute("SELECT time, type, message FROM events ORDER BY id DESC LIMIT 50")
            rows = cur.fetchall()
        return jsonify([dict(r) for r in rows])
    except Exception as e:
        logger.error("[api_events] %s", e)
        return jsonify({"error": "Ошибка"}), 500


@app.route("/api/stats")
@login_required
def api_stats():
    with _lock:
        total_records = len(_history)
    return jsonify({
        "uptime_seconds": int(time.time() - _session_start),
        "total_records": total_records, "alert_counts": _alert_counts,
        "bot_active": _bot is not None,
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
    except Exception as e:
        logger.error("[api_audit] %s", e)
        return jsonify({"error": "Ошибка"}), 500


@app.route("/report")
@requires_permission("report")
def report():
    if not _REPORTLAB:
        return jsonify({"error": "reportlab не установлен"}), 500
    _ensure_font()
    font_name = "DejaVu" if _FONT_AVAILABLE else "Helvetica"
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
        p(f"Сформирован: {datetime.now().strftime('%d.%m.%Y %H:%M:%S')} "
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
            [p("Прогноз ресурса"), p(_predict_rul(hl))],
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
        fig, axes = plt.subplots(2, 2, figsize=(11, 6))
        for ax, (idx, label, color) in zip(axes.flatten(), [
            (1, "Вибрация (мм/с)", "#ef4444"), (2, "Температура (°C)", "#f97316"),
            (3, "Давл.нагн. (бар)", "#3b82f6"), (4, "Давл.всас. (бар)", "#10b981"),
        ]):
            ax.plot([r[idx] for r in snapshot], color=color, linewidth=1.3)
            ax.set_title(label, fontsize=9, fontweight="bold")
            ax.grid(alpha=0.25)
            ax.spines["top"].set_visible(False)
            ax.spines["right"].set_visible(False)
        plt.suptitle("Динамика параметров", fontsize=11, fontweight="bold", y=1.01)
        plt.tight_layout()
        img_buf = BytesIO()
        plt.savefig(img_buf, format="png", bbox_inches="tight", facecolor="white", dpi=130)
        plt.close(fig)
        img_buf.seek(0)
        elements.append(Image(img_buf, width=7*inch, height=4*inch))
    doc.build(elements)
    buf.seek(0)
    return send_file(buf, as_attachment=True,
                     download_name=f"radar_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.pdf",
                     mimetype="application/pdf")


@app.route("/test_alert")
@requires_permission("test_alert")
def test_alert():
    msg = "\u26a0\ufe0f Тестовое оповещение: Health=28, V=6.1, T=95"
    log_event(AlertLevel.FAILURE.value, msg)
    return jsonify({"message": msg, "status": "ok"})


# ─────────────────────────────────────────────────────────────────────────────
# PWA routes
# ─────────────────────────────────────────────────────────────────────────────
@app.route("/sw.js")
def service_worker():
    return app.send_static_file("sw.js"), 200, {
        "Content-Type": "application/javascript",
        "Service-Worker-Allowed": "/", "Cache-Control": "no-cache",
    }


@app.route("/pwa/icon/<int:size>")
def pwa_icon(size):
    size  = max(32, min(size, 1024))
    fig_s = size / 100
    fig, ax = plt.subplots(figsize=(fig_s, fig_s), dpi=100)
    ax.set_xlim(0, 1); ax.set_ylim(0, 1); ax.set_aspect("equal"); ax.axis("off")
    fig.patch.set_facecolor("#0f172a")
    for r in [0.4, 0.3, 0.2]:
        ax.add_patch(plt.Circle((0.5, 0.5), r, fill=False, color="#06b6d4",
                                linewidth=max(1, size/100), alpha=0.4))
    ax.plot(0.5, 0.5, "o", color="#06b6d4", markersize=max(3, size/25))
    angle = np.pi / 4
    ax.plot([0.5, 0.5 + 0.38*np.cos(angle)], [0.5, 0.5 + 0.38*np.sin(angle)],
            color="#3b82f6", linewidth=max(1, size/80), alpha=0.8)
    icon_buf = BytesIO()
    plt.savefig(icon_buf, format="png", bbox_inches="tight", pad_inches=0,
                facecolor="#0f172a", dpi=100)
    plt.close(fig)
    icon_buf.seek(0)
    return send_file(icon_buf, mimetype="image/png", max_age=86400)


@app.route("/api/push/key")
@login_required
def push_public_key():
    try:
        return jsonify({"public_key": get_vapid_public_key()})
    except Exception as e:
        return jsonify({"public_key": None, "error": str(e)}), 500


@app.route("/api/push/subscribe", methods=["POST"])
@login_required
def push_subscribe():
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"error": "Нет данных"}), 400
    if save_subscription(data, username=session.get("username", "")):
        return jsonify({"status": "subscribed"})
    return jsonify({"error": "Неверный формат"}), 400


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
