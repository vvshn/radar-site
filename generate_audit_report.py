"""
Генератор аудиторского отчёта backend системы РАДАР в формате Word.
Запуск: python generate_audit_report.py
"""

from docx import Document
from docx.shared import Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH


SEVERITY_COLORS = {
    "Критично": RGBColor(0xC0, 0x39, 0x2B),
    "Высокий":  RGBColor(0xE6, 0x7E, 0x22),
    "Средний":  RGBColor(0xB7, 0x95, 0x0B),
    "Низкий":   RGBColor(0x27, 0x88, 0xB0),
}


FINDINGS = [
    # ── БЕЗОПАСНОСТЬ ──
    {
        "id": "SEC-01",
        "category": "Безопасность",
        "severity": "Высокий",
        "title": "Нижняя граница BCRYPT_ROUNDS не валидируется",
        "location": "config.py:44",
        "problem": (
            "Параметр BCRYPT_ROUNDS читается из env без ограничений. Оператор "
            "может задать BCRYPT_ROUNDS=4, bcrypt примет это значение и хэши "
            "станут уязвимы к offline-подбору. Аналогично LOCKOUT_SECONDS и "
            "MAX_LOGIN_ATTEMPTS можно обнулить, отключив brute-force защиту."
        ),
        "fix": (
            "В config.py добавить нижние и верхние границы:\n"
            "BCRYPT_ROUNDS      = max(10, min(_env_int('BCRYPT_ROUNDS', 12), 15))\n"
            "MAX_LOGIN_ATTEMPTS = max(3,  _env_int('MAX_LOGIN_ATTEMPTS', 5))\n"
            "LOCKOUT_SECONDS    = max(60, _env_int('LOCKOUT_SECONDS', 300))\n"
            "SESSION_TIMEOUT    = max(300,_env_int('SESSION_TIMEOUT', 1800))\n"
            "При выходе за границы логировать WARNING."
        ),
    },
    {
        "id": "SEC-02",
        "category": "Безопасность",
        "severity": "Высокий",
        "title": "VAPID subject содержит mailto:radar@localhost",
        "location": "push_manager.py:29",
        "problem": (
            "VAPID_CLAIMS = {'sub': 'mailto:radar@localhost'}. Push-сервисы "
            "(FCM, Mozilla autopush, Apple) могут отклонять запросы с невалидным "
            "mailto. В production это приведёт к неработающим уведомлениям и "
            "засорению логов 400-ми."
        ),
        "fix": (
            "Вынести subject в env, с проверкой что значение начинается с "
            "'mailto:' или 'https://':\n"
            "VAPID_SUBJECT = os.getenv('VAPID_SUBJECT', '').strip()\n"
            "if not (VAPID_SUBJECT.startswith('mailto:') or VAPID_SUBJECT.startswith('https://')):\n"
            "    raise RuntimeError('VAPID_SUBJECT должен быть mailto: или https://')\n"
            "VAPID_CLAIMS = {'sub': VAPID_SUBJECT}\n"
            "Добавить переменную в .env.example."
        ),
    },
    {
        "id": "SEC-03",
        "category": "Безопасность",
        "severity": "Средний",
        "title": "TRUST_PROXY без проверки сетевого контура",
        "location": "web_dashboard.py:79, config.py:62",
        "problem": (
            "Флаг TRUST_PROXY=1 подключает ProxyFix(x_for=1). Если приложение "
            "запущено напрямую (без reverse proxy) с этим флагом, атакующий "
            "может подделать X-Forwarded-For и обойти brute-force защиту и "
            "rate-limiter, которые работают по IP."
        ),
        "fix": (
            "1. В README явно предупредить, что TRUST_PROXY включается только "
            "за reverse proxy.\n"
            "2. В init_app() sanity-check: если TRUST_PROXY=1, но переменная "
            "FORWARDED_ALLOW_IPS не задана, выводить WARNING.\n"
            "3. Указывать явное число доверенных прокси в ProxyFix."
        ),
    },
    {
        "id": "SEC-04",
        "category": "Безопасность",
        "severity": "Средний",
        "title": "Content-Length может отсутствовать (chunked upload)",
        "location": "web_dashboard.py:1191-1194",
        "problem": (
            "В csp_report() cl = request.content_length or 0. Если клиент "
            "прислал Transfer-Encoding: chunked, content_length отсутствует, "
            "проверка на _CSP_REPORT_MAX_BYTES пропускается, тело парсится "
            "полностью. Возможна DoS-атака большими телами."
        ),
        "fix": (
            "Читать байты с ограничением:\n"
            "raw = request.get_data(cache=False, as_text=False, parse_form_data=False)\n"
            "if len(raw) > _CSP_REPORT_MAX_BYTES:\n"
            "    return '', 413\n"
            "data = json.loads(raw) if raw else None\n"
            "Или глобально: app.config['MAX_CONTENT_LENGTH'] = 64 * 1024."
        ),
    },
    {
        "id": "SEC-05",
        "category": "Безопасность",
        "severity": "Средний",
        "title": "push_subscribe принимает произвольный endpoint без валидации URL",
        "location": "web_dashboard.py:1138-1147, push_manager.py:78-93",
        "problem": (
            "save_subscription проверяет только наличие endpoint/keys. endpoint "
            "может быть любым URL (http://attacker.example, file://...). При "
            "расширении логики сервер может быть превращён в SSRF-инструмент."
        ),
        "fix": (
            "Валидировать схему и хост endpoint:\n"
            "from urllib.parse import urlparse\n"
            "p = urlparse(endpoint)\n"
            "if p.scheme != 'https':\n"
            "    return False\n"
            "ALLOWED = ('fcm.googleapis.com', 'updates.push.services.mozilla.com',\n"
            "           'push.apple.com')\n"
            "if not any(p.netloc.endswith(a) for a in ALLOWED):\n"
            "    return False\n"
            "Также валидировать длину полей p256dh и auth."
        ),
    },
    {
        "id": "SEC-06",
        "category": "Безопасность",
        "severity": "Низкий",
        "title": "SESSION_COOKIE_SAMESITE=Lax вместо Strict",
        "location": "web_dashboard.py:129",
        "problem": (
            "Lax разрешает отправку cookie при переходах по top-level GET-ссылкам "
            "с других сайтов. Для системы мониторинга без внешних "
            "ссылок Strict даёт дополнительный защитный слой."
        ),
        "fix": (
            "Изменить на 'Strict':\n"
            "SESSION_COOKIE_SAMESITE='Strict'\n"
            "Проверить, что логин-флоу работает — POST /login происходит "
            "внутри одного origin, проблем быть не должно."
        ),
    },
    {
        "id": "SEC-07",
        "category": "Безопасность",
        "severity": "Низкий",
        "title": "SSL-ключ сохраняется без шифрования",
        "location": "generate_cert.py:58-63",
        "problem": (
            "generate_cert.py сохраняет приватный ключ с "
            "encryption_algorithm=NoEncryption(). Для self-signed localhost "
            "приемлемо, но в production развёртывании ключ окажется читаемым "
            "любым процессом с правами radar-пользователя."
        ),
        "fix": (
            "В README явно указать, что generate_cert.py предназначен для "
            "localhost-разработки. Для production использовать сертификат "
            "Let's Encrypt или монтировать cert.pem и key.pem из внешнего "
            "Docker-volume, а не генерировать в контейнере."
        ),
    },
    {
        "id": "SEC-08",
        "category": "Безопасность",
        "severity": "Средний",
        "title": "Начальные пароли хранятся в .initial_credentials plain-text",
        "location": "init_users.py:82-91",
        "problem": (
            "Скрипт записывает свежесгенерированные пароли в .initial_credentials. "
            "Администраторы часто забывают удалить этот файл. При утечке "
            "бэкапа или образа пароли трёх ролей скомпрометированы."
        ),
        "fix": (
            "1. Выводить пароли ТОЛЬКО в stdout, не сохраняя на диск.\n"
            "2. Если файл всё же нужен, добавить cron/at-задачу на удаление "
            "через 1 час.\n"
            "3. В логин-флоу проверять: если файл существует после смены пароля "
            "всеми пользователями, выводить предупреждение в лог."
        ),
    },

    # ── НАДЁЖНОСТЬ / БАГИ ──
    {
        "id": "BUG-01",
        "category": "Надёжность / Баги",
        "severity": "Высокий",
        "title": "Обращение к переменной цикла вне цикла в _restore_login_attempts",
        "location": "web_dashboard.py:208-211",
        "problem": (
            "После цикла for row in rows: выполняется if not _login_attempts[ip]: "
            "del _login_attempts[ip]. ip имя из последней итерации. Если rows "
            "пустой, возможен NameError. Если непустой, удаление касается "
            "одного случайного ключа. Очевидно, код должен был быть внутри "
            "цикла. Это dead и buggy code одновременно."
        ),
        "fix": (
            "Удалить ошибочный блок — далее на стадии _is_locked_out фильтр "
            "по времени сам отбросит устаревшие записи. Либо перенести логику "
            "в конец цикла:\n"
            "with _login_lock:\n"
            "    for row in rows:\n"
            "        ...\n"
            "    for ip_key in list(_login_attempts):\n"
            "        if not _login_attempts[ip_key]:\n"
            "            del _login_attempts[ip_key]"
        ),
    },
    {
        "id": "BUG-02",
        "category": "Надёжность / Баги",
        "severity": "Высокий",
        "title": "matplotlib.pyplot не потокобезопасен — глобальный state",
        "location": "web_dashboard.py:1046-1060, 1095-1111",
        "problem": (
            "plt.subplots, plt.savefig, plt.close используют глобальное "
            "состояние matplotlib. При одновременных HTTP-запросах /report "
            "и /pwa/icon/<size> с разных потоков возможны коррумпированные "
            "изображения, ошибки backend, утечки figure-объектов."
        ),
        "fix": (
            "Вариант 1: глобальный lock на все matplotlib-операции.\n"
            "_mpl_lock = threading.Lock()\n"
            "with _mpl_lock:\n"
            "    fig, ax = plt.subplots(...)\n"
            "    ...\n"
            "    plt.close(fig)\n"
            "Вариант 2 (предпочтительный): OO-API без pyplot.\n"
            "from matplotlib.figure import Figure\n"
            "from matplotlib.backends.backend_agg import FigureCanvasAgg\n"
            "fig = Figure(figsize=...); canvas = FigureCanvasAgg(fig)\n"
            "ax = fig.subplots(); canvas.print_png(buf)\n"
            "OO-API потоко-безопасен."
        ),
    },
    {
        "id": "BUG-03",
        "category": "Надёжность / Баги",
        "severity": "Средний",
        "title": "_alert_counts изменяется без блокировки",
        "location": "web_dashboard.py:513-514",
        "problem": (
            "_alert_counts[r.alert_level.value] = _alert_counts.get(...) + 1 "
            "выполняется в callback-е data-loop. /api/stats читает тот же "
            "словарь из HTTP-потока. Простые dict-операции атомарны в CPython, "
            "но read-modify-write нет."
        ),
        "fix": (
            "Защитить отдельной блокировкой:\n"
            "_alert_counts_lock = threading.Lock()\n"
            "with _alert_counts_lock:\n"
            "    _alert_counts[r.alert_level.value] = _alert_counts.get(r.alert_level.value, 0) + 1\n"
            "В /api/stats делать snapshot:\n"
            "with _alert_counts_lock:\n"
            "    counts_snapshot = dict(_alert_counts)"
        ),
    },
    {
        "id": "BUG-04",
        "category": "Надёжность / Баги",
        "severity": "Средний",
        "title": "Синхронные DB-вызовы в data_loop блокируют сбор данных",
        "location": "web_dashboard.py:686-697",
        "problem": (
            "Каждая 10-я итерация data_loop пишет в БД синхронно. При "
            "зависании PostgreSQL (сеть, рестарт) весь цикл симуляции "
            "остановится, SSE-клиенты перестанут получать обновления."
        ),
        "fix": (
            "Ввести отдельный поток-writer и очередь:\n"
            "_db_write_queue = queue.Queue(maxsize=1000)\n"
            "def _db_writer():\n"
            "    while not _stop_event.is_set():\n"
            "        try: row = _db_write_queue.get(timeout=1)\n"
            "        except queue.Empty: continue\n"
            "        try:\n"
            "            with get_db() as cur:\n"
            "                cur.execute(q('INSERT INTO history ...'), row)\n"
            "        except Exception as e:\n"
            "            logger.error('[db_writer] %s', e)\n"
            "В data_loop вместо execute вызывать _db_write_queue.put_nowait."
        ),
    },
    {
        "id": "BUG-05",
        "category": "Надёжность / Баги",
        "severity": "Средний",
        "title": "log_audit / log_event блокируют HTTP при недоступной БД",
        "location": "web_dashboard.py:456-477",
        "problem": (
            "log_audit вызывается в login-handler до возврата ответа. Если БД "
            "недоступна, login зависнет до socket timeout. Аналогично "
            "log_event в data-loop."
        ),
        "fix": (
            "Вынести запись аудита и событий в очередь (см. BUG-04). "
            "HTTP-обработчики не должны ждать записи в БД. При переполнении "
            "очереди логировать WARNING и дропать."
        ),
    },
    {
        "id": "BUG-06",
        "category": "Надёжность / Баги",
        "severity": "Низкий",
        "title": "q() не обрабатывает экранированные одинарные кавычки ''",
        "location": "database.py:94-116",
        "problem": (
            "SQL-стандарт разрешает '' для экранирования кавычки: 'O''Brien'. "
            "Парсер q() переключит in_quote некорректно и возможно неверно "
            "заменит ?. Сейчас опасных строк нет, но это мина на будущее."
        ),
        "fix": (
            "Использовать регулярное выражение:\n"
            "import re\n"
            "_QS_RE = re.compile(r\"'(?:[^']|'')*'\")\n"
            "def q(sql):\n"
            "    if BACKEND != 'pg': return sql\n"
            "    parts, last = [], 0\n"
            "    for m in _QS_RE.finditer(sql):\n"
            "        parts.append(sql[last:m.start()].replace('?', '%s'))\n"
            "        parts.append(m.group(0))\n"
            "        last = m.end()\n"
            "    parts.append(sql[last:].replace('?', '%s'))\n"
            "    return ''.join(parts)"
        ),
    },
    {
        "id": "BUG-07",
        "category": "Надёжность / Баги",
        "severity": "Низкий",
        "title": "_pwa_icon_cache неограничен по размеру",
        "location": "web_dashboard.py:1091-1126",
        "problem": (
            "size принимается из URL с clamp 32..1024 — 993 разных значения. "
            "Каждая иконка ~20KB, ≈20MB теоретически. Любой клиент может "
            "заставить сервер отрендерить и хранить все варианты."
        ),
        "fix": (
            "Ограничить whitelist-ом:\n"
            "_ALLOWED_ICON_SIZES = (72, 96, 128, 192, 256, 384, 512)\n"
            "size = min(_ALLOWED_ICON_SIZES, key=lambda s: abs(s - size))\n"
            "Это стандартный набор PWA-иконок."
        ),
    },
    {
        "id": "BUG-08",
        "category": "Надёжность / Баги",
        "severity": "Низкий",
        "title": "sqlite3.connect на каждом запросе без пула",
        "location": "database.py:78-91",
        "problem": (
            "На каждый get_db() создаётся новое соединение SQLite. Для "
            "высокочастотных /api/data и /stream это 0.1-0.5мс overhead "
            "на запрос."
        ),
        "fix": (
            "Добавить thread-local:\n"
            "_tls = threading.local()\n"
            "def _get_sqlite_conn():\n"
            "    conn = getattr(_tls, 'conn', None)\n"
            "    if conn is None:\n"
            "        conn = sqlite3.connect(cfg.DB_FILE, check_same_thread=False, timeout=10)\n"
            "        conn.row_factory = sqlite3.Row\n"
            "        conn.execute('PRAGMA journal_mode=WAL')\n"
            "        _tls.conn = conn\n"
            "    return conn\n"
            "Закрывать при shutdown."
        ),
    },

    # ── АРХИТЕКТУРА ──
    {
        "id": "ARC-01",
        "category": "Архитектура / Качество",
        "severity": "Средний",
        "title": "web_dashboard.py разросся до 1237 строк",
        "location": "web_dashboard.py",
        "problem": (
            "Один файл содержит Flask-инициализацию, auth-декораторы, "
            "security-заголовки, SSE, data-loop, PDF-отчёт, PWA-иконки, "
            "CSP-reporting и error handlers. Плохо масштабируется, "
            "конфликты при параллельной работе."
        ),
        "fix": (
            "Разбить на Flask Blueprint-ы:\n"
            "  radar/__init__.py   — create_app factory\n"
            "  radar/auth.py       — login, logout, change_password\n"
            "  radar/dashboard.py  — index, /api/data, /api/events, /api/stats\n"
            "  radar/sse.py        — stream и _broadcast\n"
            "  radar/report.py     — PDF generator\n"
            "  radar/pwa.py        — sw.js, иконки, push\n"
            "  radar/csp.py        — CSP reporting\n"
            "  radar/security.py   — заголовки и brute-force\n"
            "  radar/state.py      — global runtime state\n"
            "Переносить инкрементально, по одному Blueprint за PR."
        ),
    },
    {
        "id": "ARC-02",
        "category": "Архитектура / Качество",
        "severity": "Средний",
        "title": "Глобальное состояние затрудняет тестирование",
        "location": "web_dashboard.py:432-445",
        "problem": (
            "_history, _simulator, _system, _alert_counts, _sse_queues — "
            "module-level globals. Unit-тесты вынуждены использовать "
            "monkeypatch и страдают от shared state между тестами."
        ),
        "fix": (
            "Инкапсулировать в класс AppState:\n"
            "class AppState:\n"
            "    def __init__(self, ...):\n"
            "        self.history = deque(maxlen=cfg.HISTORY_MAXLEN)\n"
            "        self.simulator = ...\n"
            "В create_app() хранить на app.extensions:\n"
            "app.extensions['radar_state'] = AppState(...)\n"
            "В routes: current_app.extensions['radar_state']."
        ),
    },
    {
        "id": "ARC-03",
        "category": "Архитектура / Качество",
        "severity": "Низкий",
        "title": "Неконсистентное использование q() в SQL",
        "location": "web_dashboard.py:589, 966, 991",
        "problem": (
            "Чистые SELECT без параметров написаны без q()-обёртки, "
            "параметризованные через q(). Это работает, но запутывает: при "
            "добавлении параметра разработчик может забыть обернуть."
        ),
        "fix": (
            "Применять q() ко всем запросам единообразно, даже без "
            "параметров. Альтернатива — helper execute(cur, sql, params=()), "
            "всегда вызывающий q() внутри."
        ),
    },
    {
        "id": "ARC-04",
        "category": "Архитектура / Качество",
        "severity": "Низкий",
        "title": "Exception-логгирование без exc_info",
        "location": "web_dashboard.py:464-465, 476-477, 969-971",
        "problem": (
            "Большинство except пишут только logger.error(..., e) — без "
            "traceback. При диагностике production-инцидента не хватает "
            "stack trace."
        ),
        "fix": (
            "Заменить на logger.exception(...):\n"
            "except Exception as e:\n"
            "    logger.exception('[log_event] %s', e)\n"
            "logger.exception уже включает traceback."
        ),
    },

    # ── ПРОИЗВОДИТЕЛЬНОСТЬ ──
    {
        "id": "PERF-01",
        "category": "Производительность",
        "severity": "Средний",
        "title": "Flask-Limiter хранит счётчики in-memory",
        "location": "web_dashboard.py:88",
        "problem": (
            "storage_uri='memory://'. При рестарте контейнера все лимиты "
            "сбрасываются — атакующий может перезапускать атаку. При OOM-kill "
            "или редеплое защита временно отключается."
        ),
        "fix": (
            "Переключить на Redis:\n"
            "storage_uri=os.getenv('RATE_LIMIT_STORAGE', 'memory://')\n"
            "Для dev оставить memory://. В docker-compose добавить "
            "redis:7-alpine, передать RATE_LIMIT_STORAGE=redis://redis:6379/0."
        ),
    },
    {
        "id": "PERF-02",
        "category": "Производительность",
        "severity": "Низкий",
        "title": "DB-cleanup не делает VACUUM для SQLite",
        "location": "web_dashboard.py:480-499",
        "problem": (
            "DELETE не освобождает место в SQLite. При DB_RETENTION_HOURS=168 "
            "и плотном потоке данных файл monitoring.db будет монотонно расти."
        ),
        "fix": (
            "Раз в сутки для SQLite запускать VACUUM:\n"
            "if database.BACKEND == 'sqlite':\n"
            "    if time.time() - _last_vacuum > 86400:\n"
            "        with get_db() as cur:\n"
            "            cur.execute('VACUUM')\n"
            "        _last_vacuum = time.time()"
        ),
    },

    # ── ЗАВИСИМОСТИ ──
    {
        "id": "DEP-01",
        "category": "Зависимости / Сборка",
        "severity": "Средний",
        "title": "requirements.txt без lock-файла",
        "location": "requirements.txt",
        "problem": (
            "Все зависимости указаны диапазонами. Через 6 месяцев установятся "
            "другие patch-версии — возможна регрессия (matplotlib, numpy)."
        ),
        "fix": (
            "Внедрить pip-tools:\n"
            "pip install pip-tools\n"
            "mv requirements.txt requirements.in\n"
            "pip-compile --generate-hashes requirements.in\n"
            "В Dockerfile:\n"
            "RUN pip install --no-cache-dir --require-hashes -r requirements.txt\n"
            "Обновление через pip-compile --upgrade с ревью diff."
        ),
    },
    {
        "id": "DEP-02",
        "category": "Зависимости / Сборка",
        "severity": "Низкий",
        "title": "psycopg2-binary в production",
        "location": "requirements.txt:15",
        "problem": (
            "Разработчики psycopg2 официально не рекомендуют psycopg2-binary "
            "для production — он включает предкомпилированный libpq, может "
            "конфликтовать с системным SSL."
        ),
        "fix": (
            "Для production переключиться на psycopg2 (source build):\n"
            "psycopg2>=2.9,<3.0\n"
            "Dockerfile уже ставит libpq-dev и libpq5. Альтернатива — "
            "мигрировать на psycopg (v3) с async-поддержкой."
        ),
    },
    {
        "id": "DEP-03",
        "category": "Зависимости / Сборка",
        "severity": "Низкий",
        "title": "Dockerfile без digest-pinning",
        "location": "Dockerfile:1,9",
        "problem": (
            "FROM python:3.11-slim — тег movable. docker build через год даст "
            "другое содержимое образа. Нужен digest для воспроизводимости."
        ),
        "fix": (
            "Зафиксировать по SHA:\n"
            "FROM python:3.11.10-slim@sha256:<digest> AS builder\n"
            "FROM python:3.11.10-slim@sha256:<digest>\n"
            "Получить digest: docker pull python:3.11-slim && docker image inspect.\n"
            "Обновлять вручную с записью в CHANGELOG."
        ),
    },

    # ── ТЕСТИРОВАНИЕ ──
    {
        "id": "TST-01",
        "category": "Тестирование",
        "severity": "Высокий",
        "title": "Отсутствуют security-тесты",
        "location": "tests/",
        "problem": (
            "В tests/ только test_basic.py и test_web.py. Нет тестов на CSRF, "
            "блокировку IP, timing-attack mitigation, ACL (operator не "
            "должен иметь /report, /test_alert), security-заголовки."
        ),
        "fix": (
            "Добавить tests/test_security.py:\n"
            "def test_csrf_rejected(client):\n"
            "    r = client.post('/change_password', data={...})\n"
            "    assert r.status_code == 400\n"
            "def test_lockout(client):\n"
            "    for _ in range(cfg.MAX_LOGIN_ATTEMPTS + 1):\n"
            "        client.post('/login', data={'username':'admin','password':'x'})\n"
            "    assert client.post('/login', ...).status_code == 429\n"
            "def test_operator_forbidden(operator_client):\n"
            "    assert operator_client.get('/report').status_code == 403\n"
            "Запускать в CI на каждый PR."
        ),
    },
    {
        "id": "TST-02",
        "category": "Тестирование",
        "severity": "Низкий",
        "title": "Нет CI-конфигурации",
        "location": ".github/",
        "problem": (
            "Каталог .github/ существует, но workflow для pytest, линтера "
            "и проверки хэшей requirements отсутствует. Регрессии выявляются "
            "только после деплоя."
        ),
        "fix": (
            "Добавить .github/workflows/ci.yml:\n"
            "name: CI\n"
            "on: [push, pull_request]\n"
            "jobs:\n"
            "  test:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps:\n"
            "      - uses: actions/checkout@v4\n"
            "      - uses: actions/setup-python@v5\n"
            "        with: {python-version: '3.11'}\n"
            "      - run: pip install -r requirements.txt\n"
            "      - run: pip install pytest ruff bandit\n"
            "      - run: ruff check .\n"
            "      - run: bandit -r . -x tests,.venv\n"
            "      - run: pytest -v"
        ),
    },

    # ── КОНФИГУРАЦИЯ ──
    {
        "id": "CFG-01",
        "category": "Конфигурация",
        "severity": "Средний",
        "title": ".env в рабочем каталоге",
        "location": ".env",
        "problem": (
            "Файл .env присутствует рядом с кодом. Если .gitignore неполный "
            "или сделан git add -f, секреты попадут в репозиторий."
        ),
        "fix": (
            "1. git ls-files | grep -E '^\\.env$' — должно быть пусто.\n"
            "2. В .gitignore:\n"
            "   .env\n"
            "   .env.*\n"
            "   !.env.example\n"
            "3. Настроить pre-commit hook (detect-secrets/git-secrets) для "
            "блокировки коммитов с похожими на ключи строками.\n"
            "4. Для production использовать Docker Secrets или Vault."
        ),
    },
    {
        "id": "CFG-02",
        "category": "Конфигурация",
        "severity": "Низкий",
        "title": "_env_int молча возвращает default при ValueError",
        "location": "config.py:14-21",
        "problem": (
            "Если оператор случайно задаст BCRYPT_ROUNDS='twelve', функция "
            "тихо вернёт 12 без уведомления. Оператор уверен, что настройка "
            "применена, фактически — нет."
        ),
        "fix": (
            "Логировать и в strict-режиме падать:\n"
            "def _env_int(name, default):\n"
            "    raw = os.getenv(name)\n"
            "    if raw is None or raw.strip() == '':\n"
            "        return default\n"
            "    try:\n"
            "        return int(raw)\n"
            "    except ValueError:\n"
            "        logging.getLogger(__name__).error(\n"
            "            'Env %s=%r не int, default=%d', name, raw, default)\n"
            "        if os.getenv('CONFIG_STRICT', '0') == '1':\n"
            "            raise\n"
            "        return default"
        ),
    },
]


def add_run(paragraph, text, bold=False, color=None, size=None, mono=False):
    run = paragraph.add_run(text)
    run.bold = bold
    if color is not None:
        run.font.color.rgb = color
    if size is not None:
        run.font.size = Pt(size)
    if mono:
        run.font.name = "Consolas"
        run.font.size = Pt(9)
    return run


def is_code_line(line: str) -> bool:
    s = line.lstrip()
    if not s:
        return False
    prefixes = (
        "def ", "import ", "from ", "class ", "with ", "for ",
        "if ", "elif ", "else:", "try:", "except", "return ", "raise ",
        "@", "#", "FROM ", "RUN ", "CMD ", "  ", "- run:", "- uses:",
        "pip install", "git ", "docker ", "mv ",
    )
    if s.startswith(prefixes):
        return True
    first = s.split(" ")[0]
    if first.endswith(":") or first.endswith("="):
        return True
    if first.isupper() and "_" in first:
        return True
    if "=" in s and not s.endswith(".") and len(s) < 120:
        return True
    return False


def build_doc(path: str) -> None:
    doc = Document()

    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(11)

    title = doc.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    add_run(title, "Отчёт аудита backend системы РАДАР", bold=True, size=20)

    subtitle = doc.add_paragraph()
    subtitle.alignment = WD_ALIGN_PARAGRAPH.CENTER
    add_run(
        subtitle,
        "Мониторинг насосного агрегата ЦН-1000-180-3",
        size=12,
        color=RGBColor(0x55, 0x55, 0x55),
    )
    meta = doc.add_paragraph()
    meta.alignment = WD_ALIGN_PARAGRAPH.CENTER
    add_run(meta, "Дата: 19.04.2026      Ветка: beta_01", size=10)

    doc.add_paragraph()

    doc.add_heading("1. Сводка", level=1)
    total = len(FINDINGS)
    by_sev, by_cat = {}, {}
    for f in FINDINGS:
        by_sev[f["severity"]] = by_sev.get(f["severity"], 0) + 1
        by_cat[f["category"]] = by_cat.get(f["category"], 0) + 1

    p = doc.add_paragraph()
    add_run(p, f"Всего замечаний: {total}", bold=True)

    t = doc.add_table(rows=1, cols=2)
    t.style = "Light Grid Accent 1"
    hdr = t.rows[0].cells
    hdr[0].text = "Серьёзность"
    hdr[1].text = "Количество"
    for sev in ("Критично", "Высокий", "Средний", "Низкий"):
        if sev in by_sev:
            row = t.add_row().cells
            row[0].text = sev
            row[1].text = str(by_sev[sev])

    doc.add_paragraph()
    p = doc.add_paragraph()
    add_run(p, "Распределение по категориям:", bold=True)
    for cat, cnt in by_cat.items():
        doc.add_paragraph(f"{cat} — {cnt}", style="List Bullet")

    doc.add_paragraph()
    p = doc.add_paragraph()
    add_run(p, "Рамки аудита:", bold=True)
    for item in [
        "Конфигурация и секреты (config.py, .env, Dockerfile, docker-compose.yml)",
        "Аутентификация и сессии (auth.py, init_users.py, web_dashboard.py)",
        "Слой данных (database.py, push_manager.py)",
        "HTTP-слой, SSE, CSP, rate-limit (web_dashboard.py)",
        "Фоновые потоки и data-loop симулятора",
        "WSGI-деплой (gunicorn.conf.py, wsgi.py)",
        "Зависимости (requirements.txt) и CI",
        "Тесты (tests/)",
    ]:
        doc.add_paragraph(item, style="List Bullet")

    doc.add_page_break()

    doc.add_heading("2. Замечания и инструкции по устранению", level=1)

    categories_order = [
        "Безопасность",
        "Надёжность / Баги",
        "Архитектура / Качество",
        "Производительность",
        "Зависимости / Сборка",
        "Тестирование",
        "Конфигурация",
    ]

    for cat_idx, cat in enumerate(categories_order, start=1):
        items = [f for f in FINDINGS if f["category"] == cat]
        if not items:
            continue
        doc.add_heading(f"2.{cat_idx} {cat}", level=2)

        for f in items:
            h = doc.add_paragraph()
            add_run(h, f"[{f['id']}] {f['title']}", bold=True, size=13)

            sev = doc.add_paragraph()
            add_run(sev, "Серьёзность: ", bold=True)
            add_run(
                sev,
                f["severity"],
                bold=True,
                color=SEVERITY_COLORS.get(f["severity"], RGBColor(0, 0, 0)),
            )

            loc = doc.add_paragraph()
            add_run(loc, "Расположение: ", bold=True)
            add_run(loc, f["location"])

            p = doc.add_paragraph()
            add_run(p, "Проблема:", bold=True)
            doc.add_paragraph(f["problem"])

            p = doc.add_paragraph()
            add_run(p, "Инструкция по устранению:", bold=True)

            for line in f["fix"].split("\n"):
                if line == "":
                    continue
                para = doc.add_paragraph()
                if is_code_line(line):
                    add_run(para, line, mono=True)
                else:
                    para.add_run(line)

            doc.add_paragraph("─" * 70)

    doc.add_page_break()
    doc.add_heading("3. Рекомендуемая очерёдность устранения", level=1)

    p = doc.add_paragraph()
    add_run(
        p,
        "Список упорядочен по соотношению «риск / трудоёмкость». "
        "Верхние пункты закрываются быстрее и снимают наибольший риск.",
    )

    priority = [
        ("Спринт 1 (1–2 дня): быстрые критические правки", [
            "BUG-01 — удалить / исправить мёртвый блок в _restore_login_attempts",
            "BUG-02 — добавить lock на matplotlib pyplot",
            "SEC-01 — добавить границы на BCRYPT_ROUNDS и LOCKOUT_SECONDS",
            "BUG-03 — защитить _alert_counts блокировкой",
            "CFG-01 — проверить .gitignore, настроить pre-commit detect-secrets",
        ]),
        ("Спринт 2 (3–5 дней): отвязка аудита от критического пути", [
            "BUG-04 — асинхронная запись history через очередь",
            "BUG-05 — асинхронный audit / event writer",
            "SEC-02 — вынести VAPID_SUBJECT в env с валидацией",
            "SEC-05 — валидация endpoint в push_subscribe",
            "TST-01 — добавить security-тесты",
        ]),
        ("Спринт 3 (1 неделя): observability и зрелость", [
            "DEP-01 — pip-tools с --require-hashes",
            "PERF-01 — Redis-хранилище для Flask-Limiter",
            "TST-02 — GitHub Actions CI (pytest + ruff + bandit)",
            "ARC-04 — перейти на logger.exception",
            "DEP-03 — digest-pinning в Dockerfile",
        ]),
        ("Спринт 4 (2+ недели): рефакторинг", [
            "ARC-01 — разбить web_dashboard.py на Blueprint-ы",
            "ARC-02 — инкапсуляция состояния в AppState",
            "ARC-03 — единообразное использование q()",
            "BUG-06 — корректный парсинг SQL в q()",
            "BUG-08 — thread-local connection pool для SQLite",
        ]),
    ]

    for header, items in priority:
        h = doc.add_paragraph()
        add_run(h, header, bold=True, size=12)
        for item in items:
            doc.add_paragraph(item, style="List Bullet")
        doc.add_paragraph()

    doc.add_paragraph()
    p = doc.add_paragraph()
    add_run(
        p,
        "Отчёт подготовлен на основе статического анализа кода ветки beta_01. "
        "Динамическое тестирование (fuzzing, penetration testing) не проводилось "
        "и рекомендуется как следующий этап.",
        size=10,
        color=RGBColor(0x55, 0x55, 0x55),
    )

    doc.save(path)
    print(f"Отчёт сохранён: {path}")


if __name__ == "__main__":
    build_doc("/Users/vladimirdubenkov/radar-develop/RADAR_Backend_Audit_Report.docx")
