"""
database.py — Унифицированный слой доступа к БД (PostgreSQL / SQLite).

DATABASE_URL = "postgresql://user:pass@host:5432/radar"  → PostgreSQL
DATABASE_URL = ""                                         → SQLite (разработка)
"""

import logging
import threading
from contextlib import contextmanager

import config as cfg

logger = logging.getLogger(__name__)

# ── Определение бэкенда ─────────────────────────────────────────────────────
_url = cfg.DATABASE_URL

if _url.startswith("postgresql"):
    BACKEND = "pg"
    import psycopg2
    import psycopg2.extras
    import psycopg2.pool
else:
    BACKEND = "sqlite"
    import sqlite3

_pool = None                       # ThreadedConnectionPool для PG
_pool_lock = threading.Lock()


# ── Инициализация пула ───────────────────────────────────────────────────────
def _create_pool() -> None:
    global _pool
    with _pool_lock:
        if _pool is not None:
            return
        if BACKEND == "pg":
            _pool = psycopg2.pool.ThreadedConnectionPool(
                minconn=2, maxconn=15, dsn=_url,
            )
            logger.info("[db] PostgreSQL pool: %s", _url.split("@")[-1] if "@" in _url else _url)
        else:
            logger.info("[db] SQLite: %s", cfg.DB_FILE)


# ── Контекстный менеджер доступа к БД ────────────────────────────────────────
@contextmanager
def get_db():
    """
    Возвращает курсор, совместимый с обоими бэкендами.
    Авто-commit при успехе, rollback при ошибке.

    Использование:
        with get_db() as cur:
            cur.execute(q("SELECT * FROM t WHERE id=?"), (42,))
            rows = cur.fetchall()
    """
    if BACKEND == "pg":
        conn = _pool.getconn()
        try:
            with conn:
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    yield cur
        except (psycopg2.InterfaceError, psycopg2.OperationalError):
            # Соединение разорвано (рестарт PG, network blip, idle timeout).
            # Закрываем дефектное соединение, чтобы пул создал свежее
            # вместо повторной выдачи broken connection.
            try:
                _pool.putconn(conn, close=True)
            except Exception as e:
                logger.error("[db] putconn(close=True): %s", e)
            conn = None
            raise
        finally:
            if conn is not None:
                _pool.putconn(conn)
    else:
        conn = sqlite3.connect(cfg.DB_FILE, check_same_thread=False, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        cur = conn.cursor()
        try:
            yield cur
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()
            conn.close()


def q(sql: str) -> str:
    """Адаптация SQL: ? → %s для PostgreSQL.

    В отличие от наивного str.replace, корректно пропускает символы '?'
    внутри строковых литералов (одинарные кавычки), чтобы не ломать
    запросы вида  WHERE col = 'что-то?'.
    """
    if BACKEND != "pg":
        return sql
    result: list[str] = []
    in_quote = False
    for ch in sql:
        if ch == "'" and not in_quote:
            in_quote = True
            result.append(ch)
        elif ch == "'" and in_quote:
            in_quote = False
            result.append(ch)
        elif ch == "?" and not in_quote:
            result.append("%s")
        else:
            result.append(ch)
    return "".join(result)


def upsert_sub() -> str:
    """SQL для INSERT OR REPLACE подписки."""
    if BACKEND == "pg":
        return (
            "INSERT INTO push_subscriptions (endpoint,p256dh,auth,username,created_at) "
            "VALUES (%s,%s,%s,%s,%s) "
            "ON CONFLICT (endpoint) DO UPDATE SET "
            "p256dh=EXCLUDED.p256dh, auth=EXCLUDED.auth, "
            "username=EXCLUDED.username, created_at=EXCLUDED.created_at"
        )
    return (
        "INSERT OR REPLACE INTO push_subscriptions "
        "(endpoint,p256dh,auth,username,created_at) VALUES (?,?,?,?,?)"
    )


# ── Создание схемы ───────────────────────────────────────────────────────────
def init_schema() -> None:
    """Создаёт пул соединений и все таблицы."""
    _create_pool()

    if BACKEND == "pg":
        ddl = [
            """CREATE TABLE IF NOT EXISTS history(
                id SERIAL PRIMARY KEY,
                ts DOUBLE PRECISION, time VARCHAR(16),
                vibration DOUBLE PRECISION, temperature DOUBLE PRECISION,
                pressure DOUBLE PRECISION, suction_pressure DOUBLE PRECISION,
                current DOUBLE PRECISION, health DOUBLE PRECISION,
                status VARCHAR(32))""",
            """CREATE TABLE IF NOT EXISTS events(
                id SERIAL PRIMARY KEY,
                time VARCHAR(16), type VARCHAR(32),
                message TEXT, ts DOUBLE PRECISION)""",
            """CREATE TABLE IF NOT EXISTS audit_log(
                id SERIAL PRIMARY KEY,
                ts VARCHAR(32), username VARCHAR(64),
                ip VARCHAR(64), success INTEGER, reason TEXT)""",
            """CREATE TABLE IF NOT EXISTS push_subscriptions(
                id SERIAL PRIMARY KEY,
                endpoint TEXT UNIQUE NOT NULL,
                p256dh TEXT NOT NULL, auth TEXT NOT NULL,
                username VARCHAR(64), created_at DOUBLE PRECISION)""",
            "CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts)",
            "CREATE INDEX IF NOT EXISTS idx_history_ts ON history(ts)",
        ]
    else:
        ddl = [
            """CREATE TABLE IF NOT EXISTS history(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL, time TEXT, vibration REAL, temperature REAL,
                pressure REAL, suction_pressure REAL, current REAL,
                health REAL, status TEXT)""",
            """CREATE TABLE IF NOT EXISTS events(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                time TEXT, type TEXT, message TEXT, ts REAL)""",
            """CREATE TABLE IF NOT EXISTS audit_log(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT, username TEXT, ip TEXT,
                success INTEGER, reason TEXT)""",
            """CREATE TABLE IF NOT EXISTS push_subscriptions(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                endpoint TEXT UNIQUE NOT NULL,
                p256dh TEXT NOT NULL, auth TEXT NOT NULL,
                username TEXT, created_at REAL)""",
            "CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts)",
            "CREATE INDEX IF NOT EXISTS idx_history_ts ON history(ts)",
        ]

    with get_db() as cur:
        for stmt in ddl:
            cur.execute(stmt)

    logger.info("[db] Схема инициализирована (%s)", BACKEND)


def close_pool() -> None:
    """Закрытие пула соединений."""
    global _pool
    if BACKEND == "pg" and _pool:
        _pool.closeall()
        _pool = None