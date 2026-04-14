"""
config.py — Централизованная конфигурация системы РАДАР.
"""

import os

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))

# ── Пути к файлам ──────────────────────────────────────────────────────────
USERS_FILE      = os.path.join(PROJECT_DIR, "users.json")
SECRET_KEY_FILE = os.path.join(PROJECT_DIR, ".secret_key")
CERT_FILE       = os.path.join(PROJECT_DIR, "cert.pem")
KEY_FILE        = os.path.join(PROJECT_DIR, "key.pem")

# ── LEGACY (SQLite fallback) ────────────────────────────────────────────────
DB_FILE = os.getenv("MONITORING_DB", os.path.join(PROJECT_DIR, "monitoring.db"))

# ── PostgreSQL / SQLite ─────────────────────────────────────────────────────
#  postgresql://user:pass@host:5432/radar  → PostgreSQL
#  (пусто или не задано)                    → SQLite (разработка)
DATABASE_URL = os.getenv("DATABASE_URL", "")

# ── Безопасность ────────────────────────────────────────────────────────────
MAX_LOGIN_ATTEMPTS = _env_int("MAX_LOGIN_ATTEMPTS", 5)
LOCKOUT_SECONDS    = _env_int("LOCKOUT_SECONDS", 300)
SESSION_TIMEOUT    = _env_int("SESSION_TIMEOUT", 1800)
BCRYPT_ROUNDS      = _env_int("BCRYPT_ROUNDS", 12)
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

# ── Сеть ────────────────────────────────────────────────────────────────────
TRUST_PROXY = os.getenv("TRUST_PROXY", "").lower() in ("1", "true", "yes")
