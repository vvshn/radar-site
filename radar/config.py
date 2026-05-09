"""
config.py — Централизованная конфигурация системы РАДАР.
"""

import logging
import os

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


logger = logging.getLogger(__name__)


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _clamp(name: str, value: int, lo: int, hi: int | None = None) -> int:
    """Ограничивает value диапазоном [lo, hi] и логирует WARNING при выходе.

    Защищает параметры безопасности от случайного или намеренного ослабления
    через env (например, BCRYPT_ROUNDS=4 → хэши уязвимы к offline-подбору).
    """
    clamped = value
    if clamped < lo:
        clamped = lo
    if hi is not None and clamped > hi:
        clamped = hi
    if clamped != value:
        logger.warning(
            "%s=%d вне допустимого диапазона [%s..%s], применено %d",
            name, value, lo, hi if hi is not None else "∞", clamped,
        )
    return clamped


PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ── Пути к файлам ──────────────────────────────────────────────────────────
USERS_FILE      = os.getenv("USERS_FILE", os.path.join(PROJECT_DIR, "users.json"))
SECRET_KEY_FILE = os.getenv("SECRET_KEY_FILE", os.path.join(PROJECT_DIR, ".secret_key"))
CERT_FILE       = os.getenv("CERT_FILE", os.path.join(PROJECT_DIR, "cert.pem"))
KEY_FILE        = os.getenv("KEY_FILE", os.path.join(PROJECT_DIR, "key.pem"))

# ── LEGACY (SQLite fallback) ────────────────────────────────────────────────
DB_FILE = os.getenv("MONITORING_DB", os.path.join(PROJECT_DIR, "monitoring.db"))

# ── PostgreSQL / SQLite ─────────────────────────────────────────────────────
#  postgresql://user:pass@host:5432/radar  → PostgreSQL
#  (пусто или не задано)                    → SQLite (разработка)
DATABASE_URL = os.getenv("DATABASE_URL", "")

# ── Безопасность ────────────────────────────────────────────────────────────
# Нижние/верхние границы защищают параметры от ослабления через env.
# BCRYPT_ROUNDS < 10 — хэши уязвимы к offline-подбору; > 15 — неприемлемые
# задержки логина. MAX_LOGIN_ATTEMPTS < 3 делает UX невыносимым, при этом
# не добавляет защиты (brute-force всё равно блокируется). LOCKOUT_SECONDS < 60
# и SESSION_TIMEOUT < 300 — бесполезно короткие окна защиты.
MAX_LOGIN_ATTEMPTS = _clamp("MAX_LOGIN_ATTEMPTS", _env_int("MAX_LOGIN_ATTEMPTS", 5), 3)
LOCKOUT_SECONDS    = _clamp("LOCKOUT_SECONDS",    _env_int("LOCKOUT_SECONDS", 300), 60)
SESSION_TIMEOUT    = _clamp("SESSION_TIMEOUT",    _env_int("SESSION_TIMEOUT", 1800), 300)
BCRYPT_ROUNDS      = _clamp("BCRYPT_ROUNDS",      _env_int("BCRYPT_ROUNDS", 12), 10, 15)
MAX_USERNAME_LEN   = 64
MAX_PASSWORD_LEN   = 256
MIN_PASSWORD_LEN   = 8

# ── Мониторинг ──────────────────────────────────────────────────────────────
HISTORY_MAXLEN      = 200
ALERT_COOLDOWN      = 30.0
WINDOW_SIZE         = 30
DB_WRITE_INTERVAL   = 10
DB_RETENTION_HOURS  = _env_int("DB_RETENTION_HOURS", 168)
DB_CLEANUP_INTERVAL = 3600

# ── SSE ─────────────────────────────────────────────────────────────────────
MAX_SSE_PER_IP    = _env_int("MAX_SSE_PER_IP", 3)
MAX_SSE_TOTAL     = _env_int("MAX_SSE_TOTAL", 100)

# ── Идентификация насоса ──────────────────────────────────────────────────────
# Уникальный идентификатор насосного агрегата. В K8s каждый pod (Deployment)
# мониторит один насос со своим PUMP_ID. Если не задан — используется
# дефолт «cn1000-180-3» для обратной совместимости с single-pump режимом.
PUMP_ID = os.getenv("PUMP_ID", "cn1000-180-3")
PUMP_NAME = os.getenv("PUMP_NAME", "ЦН-1000-180-3")

# ── Redis ────────────────────────────────────────────────────────────────────
# redis://host:6379/0 → внешнее хранилище state (history, alert counts, SSE Pub/Sub).
# Пусто → in-memory (текущее поведение, без Redis).
REDIS_URL = os.getenv("REDIS_URL", "")

# ── Rate limiting ───────────────────────────────────────────────────────────
# Storage URI для flask-limiter. Redis → rate limits разделяются между pod'ами.
# Пусто → in-process memory:// (dev/test, не синхронизируется между подами).
RATELIMIT_STORAGE_URI = os.getenv("RATELIMIT_STORAGE_URI", "") or REDIS_URL or ""

# Глобальный дефолт (применяется ко всем эндпоинтам без явного @limiter.limit).
RATELIMIT_DEFAULT = os.getenv("RATELIMIT_DEFAULT", "60 per minute")

# ── Сеть ────────────────────────────────────────────────────────────────────
TRUST_PROXY = os.getenv("TRUST_PROXY", "").lower() in ("1", "true", "yes")

# ── Логирование ──────────────────────────────────────────────────────────────
# json  → JSON (одна строка, для Loki/ELK/Grafana в K8s).
# text  → человекочитаемый (по умолчанию, для dev / консоли).
LOG_FORMAT = os.getenv("LOG_FORMAT", "text").lower()

# ── Observability ────────────────────────────────────────────────────────────
# Prometheus и Grafana URL для проксирования запросов из UI.
# Пусто → секция мониторинга не отображается.
PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "").rstrip("/")
GRAFANA_URL = os.getenv("GRAFANA_URL", "").rstrip("/")
GRAFANA_PUBLIC_URL = os.getenv("GRAFANA_PUBLIC_URL", "").rstrip("/") or GRAFANA_URL
