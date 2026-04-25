"""
web_dashboard.py — Flask-приложение РАДАР. Точка сборки.

После серии рефакторинг-PR (radar.*) здесь остались только:
  * Создание app/csrf/limiter/proxy.
  * Регистрация роутных модулей (radar.security/csp/pwa/report/sse/dashboard).
  * Auth-роуты /login /logout /change_password и _verify_user — их нельзя
    вынести в пакет, пока не переработан tests/test_security.py::
    TestTimingMitigation, который делает monkeypatch.setattr(web_dashboard,
    "verify_password", …). Перенос _verify_user в отдельный модуль сломал
    бы monkeypatch (name resolved в исходном модуле).
  * init_app/shutdown — тонкие делегаты в radar.app_init.

Реэкспорт ряда имён из radar.state / radar.auth / radar.sse оставлен для
тестов (tests/conftest.py, tests/test_web.py, tests/test_security.py,
tests/test_basic.py), которые импортируют эти имена через web_dashboard.
"""

import logging
import os
import time
from datetime import timedelta
from typing import Optional

# radar.state должен импортироваться ДО matplotlib.figure: внутри state
# вызывается matplotlib.use("Agg"), который обязан отработать раньше, чем
# будет создан первый Figure (pyplot не потокобезопасен — /report и
# /pwa/icon рендерятся из разных HTTP-потоков).
from radar import state  # noqa: F401 — side-effect: matplotlib.use("Agg")
from radar import app_init as _app_init
from radar import csp as _csp
from radar import dashboard as _dashboard
from radar import pwa as _pwa
from radar import report as _report
from radar import security as _security
from radar import sri as _sri
from radar import sse as _sse

# stream реэкспортируется для tests/test_web.py (inspect.getsource): тест
# читает её через `from web_dashboard import stream`, поэтому имя должно
# быть атрибутом этого модуля.
from radar.sse import stream  # noqa: F401

# Реэкспорт state-имён для тестов (tests/conftest.py, tests/test_security.py,
# tests/test_web.py импортируют их через web_dashboard).
from radar.state import (  # noqa: F401
    _DUMMY_HASH,
    _REPORTLAB,
    _history,
    _lock,
    _login_attempts,
    _login_lock,
    _sse_ip_map,
    _sse_lock,
    _sse_queues,
    _stop_event,
)

# Единственный источник правды для auth-хелперов и декораторов — radar.auth.
# Реэкспорт нужен тестам (tests/test_basic.py::_safe_next_url и т.п.).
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

from radar.workers import log_audit, log_event

from flask import (Flask, redirect, render_template,
                   request, session, url_for)
from flask_compress import Compress
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_wtf.csrf import CSRFProtect
from werkzeug.middleware.proxy_fix import ProxyFix

# verify_password остаётся именем этого модуля — tests/test_security.py
# monkeypatch'ит web_dashboard.verify_password, и _verify_user ниже
# обязан разрешать его через глобалы этого модуля.
from auth import hash_password, verify_password

import config as cfg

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

# gzip-сжатие текстовых ответов. Gunicorn сам не сжимает, обратного прокси
# в docker-compose нет — без этого app.js (~48 КБ) и dashboard.css (~38 КБ)
# уезжают сырыми. Default mimetypes покрывают html/js/css/json/svg, SSE
# (text/event-stream) в список не входит и проходит без сжатия.
Compress(app)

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

app.secret_key = _app_init.load_secret_key()
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=True,
    PERMANENT_SESSION_LIFETIME=timedelta(minutes=30),
    WTF_CSRF_TIME_LIMIT=3600,
    # Верхняя граница тела запроса. Защита от raw-flood на /api/csp-report
    # и прочих POST-роутах. CSP-violation reports — компактный JSON (<10 КБ),
    # push-subscribe — ~500 Б. 1 МБ с запасом под все реальные сценарии;
    # Flask вернёт 413 Request Entity Too Large без чтения всего тела.
    MAX_CONTENT_LENGTH=1 * 1024 * 1024,
)

# ─────────────────────────────────────────────────────────────────────────────
# Регистрация роутных модулей
# ─────────────────────────────────────────────────────────────────────────────
_security.register(app)                         # заголовки + CSP
_sri.register(app)                              # Jinja global `sri()` для integrity=
_csp.register(app, csrf, limiter)               # /api/csp-report
_pwa.register(app, limiter)                     # /sw.js, /pwa/icon, /api/push/*
_report.register(app, limiter)                  # /report
_sse.register(app)                              # /stream
_dashboard.register(app, limiter, log_event)    # /, /api/*, /test_alert
_app_init.register_error_handlers(app)          # 403/404/429


# ─────────────────────────────────────────────────────────────────────────────
# Auth — _verify_user остаётся здесь: tests/test_security.py::
# TestTimingMitigation monkeypatch'ит `web_dashboard.verify_password` и
# ожидает, что _verify_user разрешит имя через глобалы этого модуля.
# ─────────────────────────────────────────────────────────────────────────────
def _verify_user(username: str, password: str) -> Optional[dict]:
    # Весь код обёрнут в try/except, чтобы любая внутренняя ошибка
    # (users.json повреждён, отсутствует ключ "password" в записи, сбой ФС)
    # не давала аномально быстрого ответа: атакующий по timing'у иначе
    # отличает «сервис деградировал» от обычного 401 и enumerate'ит логины
    # в окне инцидента. В fallback-ветке выполняем верификацию против
    # _DUMMY_HASH, чтобы время ответа совпадало с обычным /login.
    try:
        users = _load_users()
        user = users.get(username)
        if user:
            ok = verify_password(password, user["password"])
        else:
            verify_password(password, _DUMMY_HASH)
            return None
        if not ok:
            return None
        return {
            "role": user["role"],
            "name": user.get("name", username),
            "must_change_password": user.get("must_change_password", False),
        }
    except Exception:
        logger.exception("[_verify_user] внутренняя ошибка, timing-parity fallback")
        try:
            verify_password(password, _DUMMY_HASH)
        except Exception:
            logger.exception("[_verify_user] bcrypt fallback провалился")
        return None


# ─────────────────────────────────────────────────────────────────────────────
# Routes — Auth
# ─────────────────────────────────────────────────────────────────────────────
@app.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute")
def login():
    reason = request.args.get("reason", "")
    error  = ("Сессия истекла — войдите снова"
              if reason in ("timeout", "expired")
              else None)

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
@limiter.limit("5 per minute")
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
            log_audit(username, _get_client_ip(), False, "неверный текущий пароль")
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
# App init / shutdown — тонкие делегаты в radar.app_init.
# ─────────────────────────────────────────────────────────────────────────────
def init_app(failure_mode: str = "bearing", degradation_rate: float = 0.0004,
             http_mode: bool = False) -> None:
    _app_init.init_app(app, failure_mode, degradation_rate, http_mode)


def shutdown() -> None:
    _app_init.shutdown()
