"""
web_dashboard.py — Flask-приложение РАДАР. Точка сборки.

Содержит только:
  * Создание app/csrf/limiter/proxy.
  * Регистрация роутных модулей (radar.security/csp/pwa/report/sse/dashboard/routes_auth).
  * init_app/shutdown — тонкие делегаты в radar.app_init.

Реэкспорт ряда имён из radar.state / radar.auth / radar.sse оставлен для
тестов (tests/conftest.py, tests/test_web.py, tests/test_security.py,
tests/test_basic.py), которые импортируют эти имена через web_dashboard.
"""

import logging
import os
import time  # noqa: F401 — реэкспортируется для тестов (wd.time.time)
from datetime import timedelta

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
from radar import routes_auth as _routes_auth
from radar import health as _health
from radar import security as _security
from radar import sri as _sri
from radar import sse as _sse
from radar.metrics import setup_request_metrics as _setup_metrics
from radar import observability as _observability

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


from flask import (Flask)
from flask_compress import Compress
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_wtf.csrf import CSRFProtect
from werkzeug.middleware.proxy_fix import ProxyFix

# verify_password реэкспортируется для тестов (test_security.py monkeypatch'ит
# web_dashboard.verify_password, но сам патчит radar.routes_auth — см. ниже).
# После миграции в routes_auth.py тесты патчат по новому пути; реэкспорт
# оставлен на случай, если сторонний код импортирует через web_dashboard.
from radar.routes_auth import verify_password  # noqa: F401

from radar import config as cfg

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# Flask
# ─────────────────────────────────────────────────────────────────────────────
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
app = Flask(__name__,
            template_folder=os.path.join(_ROOT, "templates"),
            static_folder=os.path.join(_ROOT, "static"))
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

# Rate limiting — Redis-backed для production, memory:// для dev/test.
# REDIS_URL / RATELIMIT_STORAGE_URI задают storage: при непустом значении
# flask-limiter использует Redis → rate limits разделяются между pod'ами.
# Graceful degradation: если REDIS_URL не задан → memory:// (per-process).
_storage_uri = cfg.RATELIMIT_STORAGE_URI or "memory://"
limiter = Limiter(
    get_remote_address,
    app=app,
    default_limits=[cfg.RATELIMIT_DEFAULT],
    storage_uri=_storage_uri,
)

app.secret_key = _app_init.load_secret_key()
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=True,
    PERMANENT_SESSION_LIFETIME=timedelta(minutes=30),
    WTF_CSRF_TIME_LIMIT=3600,
    MAX_CONTENT_LENGTH=1 * 1024 * 1024,
)

_setup_metrics(app)

# ─────────────────────────────────────────────────────────────────────────────
# Регистрация роутных модулей
# ─────────────────────────────────────────────────────────────────────────────
_security.register(app)                         # заголовки + CSP
_health.register(app, limiter)                      # /healthz, /readyz, /metrics
_sri.register(app)                              # Jinja global `sri()` для integrity=
_csp.register(app, csrf, limiter)               # /api/csp-report
_pwa.register(app, limiter)                     # /sw.js, /pwa/icon, /api/push/*
_report.register(app, limiter)                  # /report
_sse.register(app, limiter)                        # /stream
_dashboard.register(app, limiter)                    # /, /api/*, /test_alert
_routes_auth.register(app, limiter)             # /login, /logout, /change_password
_observability.register(app, limiter)            # /api/prometheus/*, /api/observability/config
_app_init.register_error_handlers(app)          # 403/404/429


# ─────────────────────────────────────────────────────────────────────────────
# App init / shutdown — тонкие делегаты в radar.app_init.
# ─────────────────────────────────────────────────────────────────────────────
def init_app(failure_mode: str = "bearing", degradation_rate: float = 0.0004,
             http_mode: bool = False) -> None:
    _app_init.init_app(app, failure_mode, degradation_rate, http_mode)


def shutdown() -> None:
    _app_init.shutdown()
