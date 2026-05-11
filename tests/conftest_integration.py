"""
tests/conftest_integration.py — фикстуры для интеграционных тестов
с реальными PostgreSQL и Redis.

Локальный запуск (docker):
    docker run -d --name test-pg -e POSTGRES_USER=radar -e POSTGRES_PASSWORD=test -e POSTGRES_DB=radar -p 15432:5432 postgres:16-alpine
    docker run -d --name test-redis -p 16379:6379 redis:7-alpine

    export INTEGRATION_PG_URL="postgresql://radar:test@localhost:15432/radar"
    export INTEGRATION_REDIS_URL="redis://localhost:16379/0"
    pytest tests/test_integration.py -v

CI (GitHub Actions services):
    Сервисы pg/redis запускаются автоматически (см. ci.yml, job integration).
"""

import os
import time

import pytest

from radar import config as cfg
from radar.password import hash_password


# ── Markers ──────────────────────────────────────────────────────────────────

def pytest_configure(config):
    config.addinivalue_line("markers", "integration: requires real PostgreSQL/Redis")


# ── Connection helpers ───────────────────────────────────────────────────────

PG_URL = os.getenv("INTEGRATION_PG_URL", "")
REDIS_URL = os.getenv("INTEGRATION_REDIS_URL", "")


def _pg_available() -> bool:
    if not PG_URL:
        return False
    try:
        import psycopg2
        conn = psycopg2.connect(PG_URL)
        conn.close()
        return True
    except Exception:
        return False


def _redis_available() -> bool:
    if not REDIS_URL:
        return False
    try:
        import redis as _r
        r = _r.Redis.from_url(REDIS_URL, decode_responses=True)
        r.ping()
        r.close()
        return True
    except Exception:
        return False


PG_READY = _pg_available()
REDIS_READY = _redis_available()

# Пропускаем все integration-тесты, если нет хотя бы одного бэкенда.
# Отдельные тесты могут проверять только PG или только Redis.
pytestmark = pytest.mark.skipif(
    not PG_READY and not REDIS_READY,
    reason="INTEGRATION_PG_URL / INTEGRATION_REDIS_URL not set or backends unavailable",
)


# ── Fixtures ─────────────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def _reset_redis_state():
    """Очищаем Redis-ключи перед каждым тестом."""
    if REDIS_READY:
        from radar import redis_client
        redis_client.history_clear(cfg.PUMP_ID)
        redis_client.alert_counts_clear(cfg.PUMP_ID)
    yield


@pytest.fixture
def pg_db(monkeypatch, tmp_path):
    """PostgreSQL: monkeypatch DATABASE_URL, init_schema, yield, cleanup."""
    if not PG_READY:
        pytest.skip("PostgreSQL not available")

    import psycopg2
    from radar import database

    # Чистим таблицы перед тестом
    conn = psycopg2.connect(PG_URL)
    conn.autocommit = True
    with conn.cursor() as cur:
        for table in ("history", "events", "audit_log", "push_subscriptions", "pumps"):
            cur.execute(f'DELETE FROM "{table}"')
    conn.close()

    # Подменяем DATABASE_URL и DB_FILE на PostgreSQL
    monkeypatch.setattr(cfg, "DATABASE_URL", PG_URL)
    monkeypatch.setattr(cfg, "DB_FILE", str(tmp_path / "monitoring.db"))
    monkeypatch.setattr(database, "_pool", None)
    monkeypatch.setattr(database, "BACKEND", "pg")
    # Очищаем thread-local SQLite connection
    monkeypatch.setattr(database, "_tls", type(database._tls)())

    database.init_schema()
    yield
    database.close_pool()


@pytest.fixture
def redis_fx(monkeypatch):
    """Redis: monkeypatch REDIS_URL, init redis_client, yield, cleanup."""
    if not REDIS_READY:
        pytest.skip("Redis not available")

    from radar import redis_client

    monkeypatch.setattr(cfg, "REDIS_URL", REDIS_URL)
    redis_client.init_redis(REDIS_URL)
    yield
    redis_client.close()


@pytest.fixture
def app_integration(pg_db, redis_fx, tmp_path, monkeypatch):
    """Полное приложение с реальными PostgreSQL + Redis.

    Инициализирует init_app() (data_loop, db_writer, cleanup потоки),
    но не стартует Telegram-бот. Вызывает shutdown() после теста.
    """
    import json
    from radar.app import app, limiter
    from radar import state
    from radar import database
    from radar import redis_client

    # Пользователи
    users_file = tmp_path / "users.json"
    monkeypatch.setattr(cfg, "USERS_FILE", str(users_file))
    users = {
        "admin":    {"password": hash_password("admin-pass-123"), "role": "admin",    "name": "Admin"},
        "engineer": {"password": hash_password("engineer-pass-123"), "role": "engineer", "name": "Eng"},
        "operator": {"password": hash_password("operator-pass-123"), "role": "operator", "name": "Op"},
    }
    users_file.write_text(json.dumps(users), encoding="utf-8")

    state.reset_for_tests()
    try:
        limiter.reset()
    except Exception:
        pass

    app.config["TESTING"] = True
    app.config["SESSION_COOKIE_SECURE"] = False
    app.config["RATELIMIT_ENABLED"] = False

    # Инициализация с реальными бэкендами
    from radar.app_init import init_app, shutdown
    init_app(app, failure_mode="bearing", http_mode=True)

    yield app

    shutdown()


@pytest.fixture
def client_integration(app_integration):
    return app_integration.test_client()
