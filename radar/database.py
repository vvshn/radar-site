"""
database.py — Унифицированный слой доступа к БД (PostgreSQL / SQLite).

DATABASE_URL = "postgresql://user:pass@host:5432/radar"  → PostgreSQL
DATABASE_URL = ""                                         → SQLite (разработка)

Миграции схемы — через Alembic (alembic/). init_schema() вызывает
alembic.command.upgrade("head") вместо ручных CREATE TABLE.
"""

import logging
import os
import threading
from contextlib import contextmanager

from alembic import command
from alembic.config import Config as AlembicConfig

from radar import config as cfg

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

_pool = None                       # ThreadedConnectionPool для PG
_pool_lock = threading.Lock()

# SQLite: одно соединение на поток. sqlite3.connect() занимает 0.1-0.5 мс,
# что ощутимо на высокочастотных /api/data и /stream. Переиспользуем.
# check_same_thread=False задано на этапе connect, так что соединение
# может читаться из других потоков, но мы всё равно выдаём по одному
# на поток — это безопаснее и снимает contention на внутреннем локе SQLite.
_tls = threading.local()


def _get_sqlite_conn():
    conn = getattr(_tls, "conn", None)
    if conn is None:
        import sqlite3 as _sqlite3  # локально, чтобы не падать в PG-ветке
        conn = _sqlite3.connect(cfg.DB_FILE, check_same_thread=False, timeout=10)
        conn.row_factory = _sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        _tls.conn = conn
    return conn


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
            cur.execute(q("SELECT * FROM t WHERE id=%s"), (42,))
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
        conn = _get_sqlite_conn()
        cur = conn.cursor()
        try:
            yield cur
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()


# q() — SQL-адаптер. Конвенция: все SQL-строки пишутся с %s (PostgreSQL).
# Для SQLite q() делает простой replace('%s', '?') — без регекспов.
# %s не встречается в SQL-литералах (в отличие от '?'), поэтому
# простой replace безопасен и не ломается на сложных конструкциях.
_PLACEHOLDER_PG = "%s"
_PLACEHOLDER_SQLITE = "?"


def q(sql: str) -> str:
    """Адаптация SQL: %s → ? для SQLite.

    PostgreSQL использует %s нативно — SQL возвращается как есть.
    Замена безопасна: %s не появляется в SQL-строковых литералах,
    в отличие от ? (который встречался в 'что-то?' и ломал регексп).
    """
    if BACKEND == "pg":
        return sql
    return sql.replace(_PLACEHOLDER_PG, _PLACEHOLDER_SQLITE)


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


def _alembic_cfg() -> AlembicConfig:
    project_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    alembic_ini = os.path.join(project_dir, "alembic.ini")
    alembic_cfg = AlembicConfig(alembic_ini)
    alembic_cfg.set_main_option("script_location", os.path.join(project_dir, "alembic"))
    if BACKEND == "pg":
        alembic_cfg.set_main_option("sqlalchemy.url", _url)
    else:
        alembic_cfg.set_main_option("sqlalchemy.url", "sqlite:///" + cfg.DB_FILE)
    return alembic_cfg


# ── Создание схемы ───────────────────────────────────────────────────────────
def init_schema() -> None:
    """Создаёт пул соединений и накатывает миграции Alembic до head."""
    _create_pool()

    cfg_alembic = _alembic_cfg()
    command.upgrade(cfg_alembic, "head")

    logger.info("[db] Схема инициализирована (%s)", BACKEND)


def close_pool() -> None:
    """Закрытие пула соединений.

    Для SQLite закрывает thread-local соединение ТЕКУЩЕГО потока. В тестах
    этого достаточно — conftest переключает cfg.DB_FILE и вызывает
    close_pool() из главного потока; background-потоки не стартуют
    (init_app не зовётся). В проде вызывается один раз при shutdown,
    соединения других потоков закроются при их завершении.
    """
    global _pool
    if BACKEND == "pg" and _pool:
        _pool.closeall()
        _pool = None
    conn = getattr(_tls, "conn", None)
    if conn is not None:
        try:
            conn.close()
        except Exception as e:
            logger.warning("[db] close sqlite tls: %s", e)
        _tls.conn = None


def register_pump(pump_id: str, name: str, description: str = "") -> None:
    """Регистрирует насос в таблице pumps (INSERT ... ON CONFLICT DO NOTHING).

    Вызывается при старте приложения. Если насос уже зарегистрирован —
    запись не обновляется (сохраняется оригинальный created_at).
    """
    import time as _time
    try:
        with get_db() as cur:
            if BACKEND == "pg":
                cur.execute(
                    "INSERT INTO pumps(id, name, description, created_at) "
                    "VALUES (%s, %s, %s, %s) ON CONFLICT (id) DO NOTHING",
                    (pump_id, name, description, _time.time()),
                )
            else:
                cur.execute(
                    "INSERT OR IGNORE INTO pumps(id, name, description, created_at) "
                    "VALUES (?, ?, ?, ?)",
                    (pump_id, name, description, _time.time()),
                )
        logger.info("[db] Насос зарегистрирован: %s (%s)", pump_id, name)
    except Exception:
        logger.warning("[db] Ошибка регистрации насоса %s", pump_id, exc_info=True)