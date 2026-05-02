"""
database.py — Унифицированный слой доступа к БД (PostgreSQL / SQLite).

DATABASE_URL = "postgresql://user:pass@host:5432/radar"  → PostgreSQL
DATABASE_URL = ""                                         → SQLite (разработка)
"""

import logging
import threading
from contextlib import contextmanager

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


# ── Создание схемы ───────────────────────────────────────────────────────────
def init_schema() -> None:
    """Создаёт пул соединений и все таблицы."""
    _create_pool()

    if BACKEND == "pg":
        ddl = [
            # ── Таблица насосов ──────────────────────────────────────────────
            # Регистрируется при старте каждого pod'а. Один pod = один насос.
            # В K8s несколько Deployments (по одному на насос) пишут в общую БД.
            """CREATE TABLE IF NOT EXISTS pumps(
                id VARCHAR(64) PRIMARY KEY,
                name VARCHAR(128) NOT NULL,
                description TEXT,
                created_at DOUBLE PRECISION)""",
            """CREATE TABLE IF NOT EXISTS history(
                id SERIAL PRIMARY KEY,
                ts DOUBLE PRECISION, time VARCHAR(16),
                pump_id VARCHAR(64) NOT NULL DEFAULT 'cn1000-180-3',
                vibration DOUBLE PRECISION, temperature DOUBLE PRECISION,
                pressure DOUBLE PRECISION, suction_pressure DOUBLE PRECISION,
                current DOUBLE PRECISION, health DOUBLE PRECISION,
                status VARCHAR(32))""",
            """CREATE TABLE IF NOT EXISTS events(
                id SERIAL PRIMARY KEY,
                time VARCHAR(16), type VARCHAR(32),
                message TEXT, ts DOUBLE PRECISION,
                pump_id VARCHAR(64) NOT NULL DEFAULT 'cn1000-180-3')""",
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
            "CREATE INDEX IF NOT EXISTS idx_history_pump ON history(pump_id)",
            "CREATE INDEX IF NOT EXISTS idx_events_pump ON events(pump_id)",
        ]
    else:
        ddl = [
            """CREATE TABLE IF NOT EXISTS pumps(
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT,
                created_at REAL)""",
            """CREATE TABLE IF NOT EXISTS history(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL, time TEXT,
                pump_id TEXT NOT NULL DEFAULT 'cn1000-180-3',
                vibration REAL, temperature REAL,
                pressure REAL, suction_pressure REAL, current REAL,
                health REAL, status TEXT)""",
            """CREATE TABLE IF NOT EXISTS events(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                time TEXT, type TEXT, message TEXT, ts REAL,
                pump_id TEXT NOT NULL DEFAULT 'cn1000-180-3')""",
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
            "CREATE INDEX IF NOT EXISTS idx_history_pump ON history(pump_id)",
            "CREATE INDEX IF NOT EXISTS idx_events_pump ON events(pump_id)",
        ]

    with get_db() as cur:
        for stmt in ddl:
            cur.execute(stmt)
        # Миграция: добавляем pump_id в существующие таблицы (при обновлении
        # с версии без мульти-насосной поддержки). Ошибки (колонка уже есть)
        # подавляются — это безопасно для обеих БД.
        _migrate_add_pump_id(cur)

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


def _migrate_add_pump_id(cur) -> None:
    """Добавляет колонку pump_id в history и events, если её ещё нет.

    Вызывается из init_schema() после CREATE TABLE IF NOT EXISTS.
    При обновлении с single-pump версии колонок нет — ALTER TABLE
    добавит их со значением по умолчанию. При чистой установке
    CREATE TABLE уже создал колонки — ALTER TABLE упадёт,
    ошибка подавляется.
    """
    default_id = "cn1000-180-3"
    for table in ("history", "events"):
        try:
            if BACKEND == "pg":
                cur.execute(
                    f"ALTER TABLE {table} ADD COLUMN pump_id VARCHAR(64) "
                    f"NOT NULL DEFAULT '{default_id}'"
                )
            else:
                cur.execute(
                    f"ALTER TABLE {table} ADD COLUMN pump_id TEXT "
                    f"NOT NULL DEFAULT '{default_id}'"
                )
        except Exception:
            pass  # Колонка уже существует — это нормально
    # Создаём индексы для pump_id (если созданы — будет no-op для IF NOT EXISTS)
    for idx_sql in (
        "CREATE INDEX IF NOT EXISTS idx_history_pump ON history(pump_id)",
        "CREATE INDEX IF NOT EXISTS idx_events_pump ON events(pump_id)",
    ):
        try:
            cur.execute(idx_sql)
        except Exception:
            pass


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