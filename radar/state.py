"""
radar/state.py — единое хранилище module-level state для web_dashboard.

Что здесь лежит:
  * блокировки (threading.Lock) и потокобезопасные структуры (deque, Queue);
  * runtime-синглтоны (_system, _simulator, _bot) — заполняются в init_app;
  * SQL-константы для фонового db-writer'а;
  * флаги окружения, вычисляемые на import-time (_REPORTLAB, _DUMMY_HASH).

Правила:
  * state.py — лист дерева зависимостей: не импортирует ничего из radar.*.
  * Имена, которые *переприсваиваются* после import (_FONT_AVAILABLE,
    _initialized, _db_write_dropped, _simulator, _system, _bot), ВСЕГДА
    читаются/пишутся через `state.X` — иначе локальное `from state import X`
    даст устаревшую копию ссылки.
  * Matplotlib backend Agg инициализируется ДО первого импорта Figure.
    pyplot не потокобезопасен: /report и /pwa/icon рендерятся из разных
    HTTP-потоков, поэтому используем объектный API (Figure + FigureCanvasAgg).
    Любой модуль, работающий с matplotlib, должен импортировать radar.state
    раньше, чем matplotlib.figure.
"""

import matplotlib
matplotlib.use("Agg")

import queue
import threading
import time
from collections import OrderedDict, defaultdict, deque
from typing import Dict, List, Optional

from radar import config as cfg
from radar.core.anomaly_detector import AlertLevel
from radar.password import hash_password

# ── reportlab ────────────────────────────────────────────────────────────────
# Проверка доступности reportlab выполняется один раз при import. Роут /report
# читает этот флаг и при False возвращает 500 без попытки построить PDF.
try:
    import reportlab  # noqa: F401
    _REPORTLAB = True
except ImportError:
    _REPORTLAB = False

# ── Roles / users ────────────────────────────────────────────────────────────
ROLE_PERMISSIONS = {
    "admin":    {"dashboard", "stream", "report", "test_alert", "audit_log"},
    "engineer": {"dashboard", "stream", "report", "audit_log"},
    "operator": {"dashboard", "stream"},
}
_users_lock = threading.Lock()

# Константный bcrypt-хэш для защиты от timing-атак при несуществующем юзере.
# _verify_user() вызывает verify_password(password, _DUMMY_HASH) для
# отсутствующих пользователей, чтобы время ответа совпадало с реальной
# проверкой и по нему нельзя было enumerate'ить логины.
_DUMMY_HASH = hash_password("dummy-password")

# ── Brute-force protection ───────────────────────────────────────────────────
# ip → список timestamp неудачных попыток за последние LOCKOUT_SECONDS.
_login_attempts: Dict[str, list] = defaultdict(list)
_login_lock = threading.Lock()

# ── History / runtime singletons ─────────────────────────────────────────────
# in-memory ring buffer последних HISTORY_MAXLEN тиков data_loop.
# Потоки: data_loop пишет, /api/data, /api/stats, /report, status_cb/health_cb
# читают под _lock.
_lock = threading.Lock()
_history: deque = deque(maxlen=cfg.HISTORY_MAXLEN)

# SSE: список живых клиентских очередей + карта ip→очереди для per-IP лимита.
# _broadcast() читает под _sse_lock список и раскидывает сообщения.
# /stream добавляет/удаляет очередь при подключении/отключении.
_sse_lock = threading.Lock()
_sse_queues: List[queue.Queue] = []
_sse_ip_map: Dict[str, List[queue.Queue]] = defaultdict(list)

# Lazy-инициализация в init_app(). Хранятся здесь, чтобы cleanup,
# data_loop и роуты видели одни и те же экземпляры без глобального app-state.
_system = None        # MonitoringSystem | None
_simulator = None     # PumpSimulator  | None
_bot = None           # TelegramBot    | None

# Сигнал фоновым потокам завершиться. shutdown() ставит, потоки проверяют
# на каждой итерации и в конце wait().
_stop_event = threading.Event()
# Устанавливается при первом import и сбрасывается в reset_for_tests().
# init_app() также обновляет его, чтобы uptime считался от момента старта
# приложения, а не от первого import модуля.
_session_start = time.time()

# Счётчики алертов по уровням — /api/stats отдаёт снапшот этого словаря.
_alert_counts = {lvl.value: 0 for lvl in AlertLevel}
_alert_counts_lock = threading.Lock()

# Защита от двойной инициализации (gunicorn может import wsgi дважды).
_initialized = False
_init_lock = threading.Lock()
_worker_threads: List[threading.Thread] = []

# ── DB writer queue ──────────────────────────────────────────────────────────
# Асинхронная запись: data_loop и log_audit кладут (sql, params), фоновый
# _db_writer() берёт и выполняет. При зависании PostgreSQL HTTP не тормозит.
# Размер 1000: при DB_WRITE_INTERVAL=1с ≈17 минут буферизации до полного fill.
_db_write_queue: "queue.Queue[tuple]" = queue.Queue(maxsize=1000)
_db_write_dropped = 0

_HISTORY_INSERT_SQL = (
    "INSERT INTO history(ts,time,pump_id,vibration,temperature,pressure,"
    "suction_pressure,current,health,status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
)
_EVENT_INSERT_SQL = (
    "INSERT INTO events(time, type, message, ts, pump_id) VALUES (%s,%s,%s,%s,%s)"
)
_AUDIT_INSERT_SQL = (
    "INSERT INTO audit_log(ts, username, ip, success, reason) VALUES (%s,%s,%s,%s,%s)"
)

# ── PDF fonts ────────────────────────────────────────────────────────────────
# None → _ensure_font() ещё не вызывался. True/False → результат поиска
# DejaVuSans.ttf кешируется на время жизни процесса.
_FONT_AVAILABLE: Optional[bool] = None

# ── PWA icon cache ───────────────────────────────────────────────────────────
# matplotlib рендерит PNG иконку ~80мс; кешируем по размеру в памяти процесса.
# LRU с верхней границей: валидатор в /pwa/icon пропускает size ∈ [32..1024],
# т.е. 993 уникальных значения. Без лимита атакующий мог бы заполнить кеш
# ~50 МБ на процесс × N workers. Реальный PWA-манифест использует 3-8 размеров,
# 16 с запасом покрывает браузер + возможный Retina fallback.
_PWA_ICON_CACHE_MAX = 16
_pwa_icon_cache: "OrderedDict[int, bytes]" = OrderedDict()
_pwa_icon_lock = threading.Lock()


# ── Test isolation ───────────────────────────────────────────────────────────
def reset_for_tests() -> None:
    """Сброс мутабельной части state между тестами.

    Вызывается из tests/conftest.py::app_ctx. Тесты не вызывают init_app(),
    поэтому _system/_simulator/_bot/_initialized/_worker_threads остаются
    в исходном состоянии и не трогаются.
    """
    global _db_write_dropped, _session_start

    with _lock:
        _history.clear()
    with _sse_lock:
        _sse_queues.clear()
        _sse_ip_map.clear()
    with _login_lock:
        _login_attempts.clear()
    with _alert_counts_lock:
        for lvl in AlertLevel:
            _alert_counts[lvl.value] = 0
    with _pwa_icon_lock:
        _pwa_icon_cache.clear()

    # Осушаем очередь db-writer'а — DB_FILE между тестами меняется.
    while True:
        try:
            _db_write_queue.get_nowait()
        except queue.Empty:
            break
    _db_write_dropped = 0
    # Сброс uptime — иначе /api/stats показывает время от первого import.
    _session_start = time.time()

    # test_web.py::TestSSE ставит _stop_event.set() — без clear()
    # следующий тест увидит уже взведённый флаг.
    _stop_event.clear()

    # Очистка Redis state (late import — safe: redis_client не зависит от radar.*).
    # При отсутствии Redis (тесты, dev) — no-op.
    try:
        from radar import redis_client, config as _cfg
        if redis_client.is_available():
            redis_client.history_clear(_cfg.PUMP_ID)
            redis_client.alert_counts_clear(_cfg.PUMP_ID)
    except ImportError:
        pass
