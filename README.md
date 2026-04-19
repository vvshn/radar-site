# РАДАР

**Система предиктивного мониторинга центробежного насосного агрегата ЦН-1000-180-3.**

Real-time дашборд + Telegram-бот, гибридный детектор аномалий
(статистика + ML), прогноз остаточного ресурса (RUL), Web Push,
PWA, ролевая модель и аудит.

---

## Содержание

1. [Назначение и контекст](#1-назначение-и-контекст)
2. [Возможности](#2-возможности)
3. [Архитектура](#3-архитектура)
4. [Теоретические основы](#4-теоретические-основы)
   - [4.1 Модель насоса и сценарии деградации](#41-модель-насоса-и-сценарии-деградации)
   - [4.2 Z-score: статистическое обнаружение выбросов](#42-z-score-статистическое-обнаружение-выбросов)
   - [4.3 Isolation Forest: ML-детектор](#43-isolation-forest-ml-детектор)
   - [4.4 Гибридный health-индекс](#44-гибридный-health-индекс)
   - [4.5 EMA-сглаживание и поминутная агрегация](#45-ema-сглаживание-и-поминутная-агрегация)
   - [4.6 Прогноз остаточного ресурса (RUL)](#46-прогноз-остаточного-ресурса-rul)
   - [4.7 Уровни тревог и cooldown](#47-уровни-тревог-и-cooldown)
5. [Быстрый старт](#5-быстрый-старт)
6. [Запуск в Docker](#6-запуск-в-docker)
7. [Конфигурация](#7-конфигурация)
8. [Telegram-бот](#8-telegram-бот)
9. [API](#9-api)
10. [Безопасность](#10-безопасность)
11. [Производственное развёртывание](#11-производственное-развёртывание)
12. [Тестирование](#12-тестирование)
13. [Структура репозитория](#13-структура-репозитория)
14. [Лицензия](#14-лицензия)

---

## 1. Назначение и контекст

**ЦН-1000-180-3** — центробежный конденсатный насос производительностью
1000 м³/ч и напором 180 м, применяемый на тепловых электростанциях для
перекачки конденсата из конденсатора в деаэратор. Двигатель ~630 кВт,
питание 6 кВ.

Внеплановый отказ такого агрегата приводит к остановке энергоблока, поэтому
ключевая задача — **обнаружить деградацию ДО того, как она перейдёт в
аварию**, и оценить, сколько часов до отказа осталось.

РАДАР реализует классический подход **предиктивного обслуживания (PdM)**:

```
Данные с датчиков → детектор аномалий → индекс здоровья → прогноз RUL → алерт
```

В репозитории идёт **симулятор** агрегата (`data_simulator.py`),
поэтому систему можно запустить без реального оборудования. Подключение
живых датчиков сводится к замене источника данных в `_data_loop()`
(`web_dashboard.py`) на чтение из OPC UA / Modbus / MQTT.

---

## 2. Возможности

**Дашборд:**
- Real-time SSE-стрим (Server-Sent Events) с auto-reconnect и
  экспоненциальным backoff
- Health-индекс с круговой диаграммой и градиентом
- Графики 5 параметров (Chart.js) + сводный график здоровья
- Журнал событий, аудит входов
- PDF-отчёт (ReportLab) с таблицей последних значений и графиками
- PWA: офлайн-режим, установка на главный экран, маскируемые иконки

**Уведомления:**
- Web Push (VAPID) — уведомления через Service Worker даже в закрытой вкладке
- Telegram-бот — двусторонний (команды + алерты)
- Cooldown между однотипными алертами

**Безопасность:**
- bcrypt с pre-hash SHA-256 (обход 72-байтного усечения bcrypt)
- CSRF-защита (Flask-WTF)
- Брутфорс-защита со скользящим окном
- Принудительная смена пароля при первом входе
- RBAC: `admin` / `engineer` / `operator`
- Аудит входов с IP и причиной отказа
- CSP без `unsafe-inline` для скриптов
- ProxyFix для корректной обработки X-Forwarded-For за reverse proxy

**Хранилище:**
- PostgreSQL (production) или SQLite (dev) — единый DAL с пулом соединений
- Автоматическая ротация старых записей по retention policy

---

## 3. Архитектура

```
                            ┌────────────────────┐
                            │  PumpSimulator     │
                            │  (или OPC UA, MQTT)│
                            └─────────┬──────────┘
                                      │ {vibration, temp, ...}
                                      ▼
┌───────────────────────────────────────────────────────────┐
│                     MonitoringSystem                       │
│  ┌──────────────────────────────────────────────────────┐ │
│  │              AnomalyDetector                          │ │
│  │  Z-score → IsolationForest → health → RUL            │ │
│  └──────────────────────────────────────────────────────┘ │
│  callbacks по уровням: WARNING / CRITICAL / FAILURE        │
└──────────┬─────────────────────┬─────────────────┬────────┘
           │                     │                 │
           ▼                     ▼                 ▼
   ┌──────────────┐     ┌────────────────┐  ┌─────────────┐
   │   SSE        │     │  TelegramBot   │  │  Web Push   │
   │ broadcast    │     │                │  │  (VAPID)    │
   └──────┬───────┘     └────────────────┘  └─────────────┘
          │
          ▼
   ┌──────────────┐     ┌────────────────┐
   │ Browser PWA  │◄───►│  Flask routes  │◄──► PostgreSQL/SQLite
   │ Chart.js     │ SSE │  /api/* /stream│     (history, events,
   │ ServiceWork. │     │  /report /...  │      audit_log, push_subs)
   └──────────────┘     └────────────────┘
```

**Поток данных в `_data_loop()`:**
1. Симулятор генерирует точку измерений раз в секунду.
2. `MonitoringSystem.process()` прогоняет её через детектор.
3. Результат пишется в in-memory `_history` (deque), бродкастится в SSE
   и каждые 10 точек — в БД.
4. При переходе в `CRITICAL`/`FAILURE` срабатывают callback'и: запись
   события в БД, push в браузер (в отдельном потоке, чтобы не блокировать
   data-loop), сообщение в Telegram.

**Параллелизм:** один процесс, два фоновых потока (`DataLoop`, `DBCleanup`)
плюс HTTP-обработчики gunicorn в `gthread`-режиме. Общая in-memory история
требует одного процесса, поэтому `workers = 1, threads = 16`.

---

## 4. Теоретические основы

### 4.1 Модель насоса и сценарии деградации

Симулятор моделирует насос пятью наблюдаемыми параметрами:

| Параметр              | Норма       | Предупреждение | Авария   |
|-----------------------|-------------|----------------|----------|
| Вибрация подшипников  | 1.5–3.0 мм/с | > 4.5         | > 7.0    |
| Температура подшипн.  | 40–70 °C    | > 80           | > 90     |
| Давление нагнетания   | 15–18 бар   | < 12 / > 20    | < 10     |
| Давление всасывания   | 1.0–3.0 бар | < 0.5          | < 0.2    |
| Ток двигателя 630 кВт | 60–75 А     | > 85           | > 95     |

Реализованы три сценария деградации:

- **`bearing`** — износ подшипника. Главное проявление: рост вибрации
  по нелинейному закону `9.5·wear^2.1` плюс импульсные выбросы при
  `wear > 0.35`. Температура подшипника растёт в кубе от износа.
- **`seal`** — износ сальника. Падает давление нагнетания
  (`-7.0·seal^1.8`), греется из-за трения, появляется протечка через
  сальник.
- **`overload`** — кавитация и перегрузка. Хаотичные провалы давления
  всасывания и нагнетания, рост тока, импульсная нагрузка на подшипник.

Уровень износа `level ∈ [0, 1]` растёт по нелинейному закону
с положительной обратной связью:

```
delta = degradation_rate · (1 + 5·level^2.2) · noise(0.85, 1.15)
level = min(level + delta, 1.0)
```

Это даёт характерную "хоккейную клюшку": медленный износ в начале,
быстрое лавинообразное разрушение в конце — типичное поведение
механических узлов.

### 4.2 Z-score: статистическое обнаружение выбросов

Для каждого параметра ведётся скользящее окно последних `N=30` измерений.
Z-score текущего значения относительно окна:

```
z = |x - μ| / σ
```

где `μ` — среднее по окну, `σ` — выборочное стандартное отклонение.

Z-score сравнивается с порогом `z_critical = 3.0`: значения с
`z > 3` интерпретируются как статистически значимые выбросы
(вероятность ~0.27% при нормальном распределении).

**Сильные стороны:** интерпретируемость, нулевая стоимость обучения,
работает с первой минуты.

**Слабые стороны:** видит только одномерные выбросы. Если четыре
параметра одновременно ушли на 2σ (что само по себе подозрительно как
*комбинация*) — Z-score этого не заметит. Поэтому нужен второй детектор.

### 4.3 Isolation Forest: ML-детектор

Isolation Forest (Liu et al., 2008) — алгоритм неконтролируемого
обнаружения аномалий. Идея: аномалии **легче изолировать** случайным
разбиением пространства признаков, чем нормальные точки. Чем меньше
разбиений нужно, чтобы изолировать точку — тем выше её аномальность.

В РАДАР:
- 5-мерный вектор признаков `[vibration, temperature, pressure,
  suction_pressure, current]`
- Буфер последних 500 точек
- Переобучение каждые `retrain_every = 50` шагов
- `n_estimators = 50` (компромисс времени/качества)
- `contamination = 0.05` — ожидаем ~5% аномалий

`score_samples()` возвращает значение в `[-1, 0]`, где `-1` — наиболее
аномальная точка, `0` — типичная.

**Зачем поверх Z-score:** IF ловит **многомерные** аномалии — точку,
у которой каждый параметр в норме, но их комбинация не встречалась
в недавней истории. Это типично для ранней стадии износа сальника:
давление падает в пределах нормы, ток растёт в пределах нормы, но
*такого сочетания* раньше не было.

### 4.4 Гибридный health-индекс

Health — единое число `[0, 100]`, агрегирующее оба детектора.

**Z-компонента.** Среднее Z-score по всем параметрам экспоненциально
маппится в `[0, 100]`:

```
mean_z = mean(z_scores)
k = ln(100/5) / z_critical          # коэффициент, чтобы при z=3 получить 5
z_health = 100 · exp(-k · mean_z)
```

То есть z=0 → health=100, z=z_critical → health=5, z=∞ → health=0.

**IF-компонента.** Score из `[-1, 0]` линейно растягивается в `[0, 100]`:

```
if_health = clip((if_score + 0.5) · 200, 0, 100)
```

**Комбинирование** — взвешенное среднее:

```
raw = (1 - w) · z_health + w · if_health
```

где `w = if_weight · warmup`. **Warmup** линейно поднимает вес IF-модели
от 0 до `if_weight = 0.4` за `2 · retrain_every` шагов после первой
тренировки. Без warmup модель давала ложные скачки health сразу после
fit, потому что `score_samples` ещё нестабилен на малой выборке.

### 4.5 EMA-сглаживание и поминутная агрегация

Сырой `raw` health дёрганый из-за шума измерений. Поверх него работает
**экспоненциально взвешенное скользящее среднее (EMA)**:

```
ema = α · raw + (1 - α) · ema_prev,    α = 0.2
```

Это эквивалент IIR-фильтра первого порядка с эффективным окном ~5 шагов.
EMA убирает high-frequency шум, не теряя реакции на резкие изменения.

**Параллельно** detector ведёт **поминутный агрегат health** (`_minute_health`):
последние 24 часа усреднённого по минуте health. Это нужно прогнозу:
секундная серия слишком шумная для линейной экстраполяции, минутная
показывает реальный тренд деградации.

### 4.6 Прогноз остаточного ресурса (RUL)

**RUL (Remaining Useful Life)** — сколько часов до того, как health
упадёт до 0 (т.е. до отказа).

Используется **простая линейная регрессия** по последним 15 минутным
точкам health:

```
slope = Σ(i - x̄)(y_i - ȳ) / Σ(i - x̄)²
```

Если `slope ≥ 0` — деградации нет, прогноз не выдаётся
(`status = "stable"`). Если `slope < 0` — экстраполяция до нуля:

```
points_to_zero = -current_health / slope
hours = points_to_zero · point_period_hours
```

При нехватке минутных данных детектор откатывается на тонкую (per-step)
серию `_health_history`, конвертируя период в часы через
`step_period_seconds`.

**Почему линейная регрессия, а не сложная модель.** В классической PdM
литературе для RUL применяют LSTM, Kalman filter, Wiener processes.
Но (а) для линейной зоны деградации между WARNING и CRITICAL прямая
работает не хуже, (б) у неё нулевая стоимость обучения и (в) её
поведение легко объяснить инженеру. На стадии прототипа этого
достаточно; LSTM можно подключить позже как drop-in замену
`_predict_failure_hours`.

### 4.7 Уровни тревог и cooldown

Health → уровень тревоги:

| Health  | Уровень          | Цвет     | Действие                              |
|---------|------------------|----------|---------------------------------------|
| ≥ 75    | Норма            | зелёный  | Запись в БД                           |
| 50–74   | Предупреждение   | жёлтый   | Событие в журнал                      |
| 25–49   | Критично         | оранжев. | Push + Telegram + событие             |
| < 25    | Авария           | красный  | Push с requireInteraction + Telegram  |

`MonitoringSystem._fire()` гарантирует, что одинаковые алерты не
спамят: один и тот же уровень повторно срабатывает не чаще, чем раз
в `alert_cooldown = 30` секунд **или** при изменении уровня (тогда
cooldown игнорируется). Это исключает шум при колебаниях около границы.

---

## 5. Быстрый старт

**Требования:**
- Python 3.11 или 3.12
- `pip`, `git`, `make` (последний опционально, но удобно)
- PostgreSQL 14+ — опционально; без него используется встроенный SQLite

Запуск в пять шагов (локально, без Docker):

### Шаг 1 — клонирование и venv

```bash
git clone https://github.com/<owner>/radar.git
cd radar

python3 -m venv .venv
source .venv/bin/activate           # Windows: .venv\Scripts\activate
python -m pip install --upgrade pip
```

### Шаг 2 — зависимости

Все пакеты зафиксированы по SHA256 в `requirements.txt` (регенерируется из
`requirements.in` через `pip-compile`). Установите prod + dev инструменты:

```bash
pip install --require-hashes -r requirements.txt
pip install --require-hashes -r requirements-dev.txt
# или одной командой:
make install-dev
```

Флаг `--require-hashes` гарантирует, что ни один пакет не подменится между
dev-машиной и production — если зеркало отдаст изменённый архив, pip
откажется ставить.

### Шаг 3 — конфигурация

```bash
cp .env.example .env
```

В `.env` обязательно заполните минимум **один** параметр — `SECRET_KEY`
(ключ Flask-сессий и CSRF):

```bash
python -c "import secrets; print(secrets.token_hex(32))"
# скопируйте вывод в .env как SECRET_KEY=...
```

Остальное можно оставить по умолчанию:
- `DATABASE_URL` пуст → встроенный SQLite (`monitoring.db` в корне репо).
- `TELEGRAM_BOT_TOKEN` пуст → бот выключен.
- `VAPID_SUBJECT` можно оставить `mailto:admin@example.com` для локальной
  разработки (для production укажите реальный контакт — см. § 7).

### Шаг 4 — пользователи

```bash
python init_users.py
```

Создаёт три дефолтных аккаунта (`admin` / `engineer` / `operator`) со
**случайными** паролями. Пароли выписываются в файл `.initial_credentials`
в корне репо с правами `0600`:

```bash
cat .initial_credentials      # посмотреть и запомнить
rm  .initial_credentials      # удалить после первого входа
```

| Логин    | Роль          | Права                              |
|----------|---------------|------------------------------------|
| admin    | Администратор | дашборд, отчёты, тест-алерт, аудит |
| engineer | Инженер       | дашборд, отчёты, аудит             |
| operator | Оператор      | только дашборд                     |

При первом входе система **обяжет сменить пароль**.

### Шаг 5 — запуск

```bash
python main.py --web
```

При первом старте сгенерируется self-signed SSL-сертификат
(`cert.pem`/`key.pem`). Откройте:

```
https://localhost:5000
```

Браузер покажет предупреждение — это ожидаемо для self-signed. Нажмите
«Перейти» (в production поставьте реальный сертификат через reverse
proxy, см. § 11).

### Типовые проблемы

- **`ModuleNotFoundError` при старте** — не активирован venv. Проверьте,
  что в терминале в начале строки стоит `(.venv)`.
- **`SECRET_KEY невозможно сохранить`** — процессу не хватает прав записи
  в каталог репо. Либо задайте `SECRET_KEY` через env, либо выставьте
  `FLASK_ENV=development` (тогда ключ эфемерный, допустимо только для
  dev).
- **`cryptography` / `psycopg2-binary` не ставится** — поставьте
  системные заголовки: `apt install libpq-dev build-essential` (Debian),
  `brew install libpq` (macOS).
- **Порт 5000 занят** — `python main.py --web --port 5050`.
- **Входите, но сразу логинит обратно** — cookie не сохраняется из-за
  self-signed HTTPS и браузерных политик. Проверьте `.env`: для dev
  допустимо `FLASK_ENV=development`, для production обязателен валидный
  сертификат.

### Консольный режим (без веба)

Нужен, если хочется посмотреть работу симулятора и детектора без
HTTP-интерфейса:

```bash
python main.py --mode bearing --rate 0.0004 --interval 1.0
```

Параметры:
- `--mode` — сценарий деградации: `bearing` / `seal` / `overload`
- `--rate` — скорость деградации: `0.0004` ≈ отказ за ~40 мин
- `--interval` — период генерации точек, сек

---

## 6. Запуск в Docker

Если нет Python/PostgreSQL локально — проще через Docker Compose.

### Шаг 1 — конфигурация

```bash
cp .env.example .env
```

В `.env` заполните минимум:
- `SECRET_KEY` (см. § 5, шаг 3)
- `POSTGRES_PASSWORD` — пароль для встроенного Postgres-контейнера
- `DATABASE_URL=postgresql://radar:<тот же пароль>@db:5432/radar`
  (`db` — имя сервиса в docker-compose.yml, не `localhost`)

### Шаг 2 — сборка и старт

```bash
docker compose up --build
```

Первый билд: ~2–3 минуты (ставит deps + компилирует `psycopg2-binary`).
Дальше — секунды из кеша слоёв.

Образ пинится по SHA256 digest (`Dockerfile:21,31`), так что билд
воспроизводим между машинами и во времени.

Дашборд: <https://localhost:5000>

### Шаг 3 — первые пользователи

Контейнер автоматически запустит `init_users.py` при первом старте (см.
`Dockerfile:39`). Пароли выпишутся в `.initial_credentials` внутри
контейнера — вытащите их так:

```bash
docker compose exec radar cat /app/.initial_credentials
```

После первого входа удалите файл:

```bash
docker compose exec radar rm /app/.initial_credentials
```

### Остановка / логи / обновление

```bash
docker compose logs -f radar    # живые логи приложения
docker compose down             # остановить, данные Postgres остаются в volume
docker compose down -v          # + удалить данные (полная очистка)
docker compose pull && docker compose up -d --build   # обновить
```

В контейнере используется `gunicorn -c gunicorn.conf.py wsgi:app`
(см. [§ 11](#11-производственное-развёртывание)).

---

## 7. Конфигурация

Все настройки через переменные окружения. См. `.env.example`.

| Переменная           | По умолчанию  | Назначение                              |
|----------------------|---------------|-----------------------------------------|
| `SECRET_KEY`         | (генер.)      | Ключ Flask-сессий и CSRF                |
| `DATABASE_URL`       | (пусто)       | `postgresql://...` или пусто = SQLite   |
| `TELEGRAM_BOT_TOKEN` | —             | Токен Telegram-бота                     |
| `TELEGRAM_CHAT_ID`   | —             | Куда слать алерты                       |
| `MAX_LOGIN_ATTEMPTS` | 5             | Порог брутфорс-защиты                   |
| `LOCKOUT_SECONDS`    | 300           | Длительность блокировки IP              |
| `SESSION_TIMEOUT`    | 1800          | Таймаут сессии, сек                     |
| `BCRYPT_ROUNDS`      | 12            | Cost factor bcrypt                      |
| `DB_RETENTION_HOURS` | 168           | Сколько часов хранить history/events    |
| `TRUST_PROXY`        | 0             | `1` для запуска за reverse proxy        |
| `FLASK_ENV`          | —             | `development` разрешает эфемерный ключ  |
| `VAPID_SUBJECT`      | (placeholder) | Контакт для push-сервисов: `mailto:...` или `https://...` |

VAPID-ключи генерируются **автоматически** при первом старте и кладутся
в `.vapid_keys.json` (права 0600). Ключевая пара живёт всё время работы
инсталляции; удаление файла отвяжет все существующие push-подписки —
пользователям придётся подписаться заново.

`VAPID_SUBJECT` — это email или URL, по которому push-сервисы (FCM,
Mozilla autopush, Apple) свяжутся с владельцем при проблемах. Для
production укажите реальный маршрутизируемый домен, например
`mailto:ops@example.com` или `https://radar.example.com`. Значения с
невалидным префиксом (не `mailto:` и не `https://`) приведут к отказу
запуска — лучше, чем тихо отклоняемые уведомления.

---

## 8. Telegram-бот

1. Создайте бота у [@BotFather](https://t.me/BotFather), получите токен.
2. Узнайте свой `chat_id` у [@userinfobot](https://t.me/userinfobot).
3. Заполните в `.env`:

   ```env
   TELEGRAM_BOT_TOKEN=123456:ABC...
   TELEGRAM_CHAT_ID=123456789
   ```

4. Перезапустите приложение. Бот ответит на `/start`.

**Команды:**
- `/status` — последние значения параметров
- `/health` — текущий индекс и прогноз RUL
- `/events` — последние 5 событий
- `/reset` — сброс состояния детектора
- `/help` — справка

Если `TELEGRAM_BOT_TOKEN` не задан — бот молча отключается.
Если задан только токен без `TELEGRAM_CHAT_ID` — бот отвечает только
на `/help` (защита от использования посторонними).

Все исходящие сообщения экранируются под MarkdownV2, чтобы данные
из аудит-лога с спец-символами не ломали парсер и не давали инъекций
форматирования.

---

## 9. API

Все маршруты, кроме `/login`, требуют аутентификации.

| Метод | Маршрут                    | Роли                      | Назначение                       |
|-------|----------------------------|---------------------------|----------------------------------|
| GET   | `/`                        | все                       | Дашборд                          |
| GET   | `/login`                   | —                         | Форма входа                      |
| POST  | `/login`                   | —                         | Аутентификация                   |
| POST  | `/logout`                  | все                       | Выход (CSRF-защищено)            |
| GET/POST | `/change_password`      | все                       | Смена пароля                     |
| GET   | `/stream`                  | все                       | SSE-стрим измерений              |
| GET   | `/api/data`                | все                       | Снимок in-memory истории         |
| GET   | `/api/events`              | все                       | Последние 50 событий             |
| GET   | `/api/stats`               | все                       | Uptime, счётчики тревог          |
| GET   | `/api/audit`               | admin/engineer            | Последние 100 входов             |
| GET   | `/report`                  | admin/engineer            | PDF-отчёт                        |
| POST  | `/test_alert`              | admin                     | Сгенерировать тестовый алерт     |
| GET   | `/api/push/key`            | все                       | Публичный VAPID-ключ             |
| POST  | `/api/push/subscribe`      | все                       | Подписка браузера на Push        |
| GET   | `/sw.js`                   | —                         | Service Worker                   |
| GET   | `/pwa/icon/<size>`         | —                         | Динамическая PNG-иконка          |
| GET   | `/static/manifest.json`    | —                         | PWA manifest                     |

### SSE-формат

```
data: {"time":"15:32:01","vibration":2.34,"temperature":56.2,...,
       "health":94.8,"status":"Норма","prediction_hours":null}

event: overflow
data: {"reason":"slow_client"}
```

Событие `overflow` означает, что клиент медленнее, чем поток данных,
и часть точек была отброшена. Фронтенд отображает индикатор
"Перегрузка".

---

## 10. Безопасность

**Аутентификация и пароли:**
- bcrypt с pre-hash через SHA-256 + base64. Это разворачивает любой
  пароль в фиксированные 44 байта без `\x00`, что обходит две известные
  проблемы bcrypt: усечение до 72 байт и игнорирование нулевых байтов.
- Constant-time проверка через `bcrypt.checkpw` на dummy-хэше для
  несуществующих пользователей — защита от timing-атак.
- Принудительная смена дефолтного пароля при первом входе.

**Сессии:**
- HttpOnly + SameSite=Lax + Secure (в HTTPS-режиме)
- Время жизни 30 минут, скользящее
- `SECRET_KEY` обязательно сохраняется на диск; в production падаем
  с ошибкой, если не удалось — иначе каждый рестарт выдавал бы новый
  ключ и инвалидировал все сессии.

**CSRF:** Flask-WTF на всех POST-маршрутах + meta-тег для AJAX.

**Брутфорс:** скользящее окно неудачных попыток по IP. После
`MAX_LOGIN_ATTEMPTS` — блокировка на `LOCKOUT_SECONDS`. За reverse
proxy IP читается из `X-Forwarded-For` через ProxyFix (без него
заголовок тривиально подделывается).

**CSP:**

```
default-src 'self'
script-src 'self'         ← без unsafe-inline, без CDN
style-src 'self'          ← без unsafe-inline: все <style> и style="..." вынесены
connect-src 'self'
img-src 'self' data:
font-src 'self'
frame-ancestors 'none'
base-uri 'self'
form-action 'self'
```

XSS-вектор через инъекцию `<style>` или inline-`onclick=...` закрыт
полностью: браузер откажется исполнять что угодно, не пришедшее из
`/static/*`. Chart.js самохостится из `/static/vendor/` — внешних
origin'ов в политике нет, supply-chain поверхность минимальна, PWA
работает полностью офлайн. JS-доступ к `element.style.*` (CSSOM API)
не попадает под `style-src` и остаётся рабочим.

**XSS:** все вставки в DOM через `escapeHtml()`. Поля аудита и событий,
которые могут содержать username с спец-символами, экранируются и в
HTML, и в Telegram (MarkdownV2).

**RBAC:** декоратор `@requires_permission(...)` проверяет роль перед
вызовом обработчика. Роли:

| Роль     | dashboard | stream | report | test_alert | audit_log |
|----------|-----------|--------|--------|------------|-----------|
| admin    | ✓         | ✓      | ✓      | ✓          | ✓         |
| engineer | ✓         | ✓      | ✓      |            | ✓         |
| operator | ✓         | ✓      |        |            |           |

**Аудит:** все попытки входа (успешные и неудачные), смены пароля и
выходы пишутся в `audit_log` с IP, временем и причиной.

---

## 11. Производственное развёртывание

В production используется **gunicorn** вместо встроенного Flask-сервера:

```bash
gunicorn -c gunicorn.conf.py wsgi:app
```

Ключевые настройки `gunicorn.conf.py`:
- `workers = 1` — обязательно один процесс. SSE-broadcast и
  in-memory `_history` живут в памяти процесса; несколько воркеров
  потеряют состояние.
- `worker_class = "gthread"`, `threads = 16` — параллелизм через
  потоки внутри одного процесса.
- `timeout = 0` — отключён worker-timeout, иначе SSE-соединения
  убиваются через 30 сек.
- `worker_exit` хук вызывает `web_dashboard.shutdown()`, который
  останавливает фоновые потоки и закрывает пул БД.

**Reverse proxy.** Поставьте за nginx с TLS-терминацией:

```nginx
server {
    listen 443 ssl http2;
    server_name radar.example.com;

    ssl_certificate     /etc/letsencrypt/live/radar.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/radar.example.com/privkey.pem;

    location / {
        proxy_pass http://127.0.0.1:5000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Real-IP $remote_addr;

        # SSE
        proxy_buffering off;
        proxy_read_timeout 86400;
        chunked_transfer_encoding on;
    }
}
```

В `.env` установите `TRUST_PROXY=1`.

**База данных.** В production используйте PostgreSQL:

```env
DATABASE_URL=postgresql://radar:strong_password@db.example.com:5432/radar
```

DAL автоматически переключится на `psycopg2.pool.ThreadedConnectionPool`
(2–15 соединений). Схема создаётся при старте через `init_schema()`.

**Web Push.** Сгенерируйте VAPID-ключи один раз и положите в `.env`:

```bash
python -c "from py_vapid import Vapid; v = Vapid(); v.generate_keys(); \
    print('PUB:', v.public_key.public_bytes_raw().hex()); \
    print('PRIV:', v.private_key.private_bytes_raw().hex())"
```

---

## 12. Тестирование

Зависимости уже стоят после `make install-dev` (см. § 5, шаг 2).

```bash
make test                # pytest
# или напрямую:
python -m pytest tests/ -v
```

Тесты в `tests/`:
- `test_basic.py` — симулятор (сценарии деградации, диапазоны), детектор
  (Z-score, IF, прогноз RUL).
- `test_web.py` — HTTP-маршруты, авторизация, CSRF, SSE, PDF-отчёт.
- `test_security.py` — CSRF-матрица, брутфорс-блокировка,
  timing-mitigation, ACL admin/engineer/operator, cookie-флаги,
  whitelist push-endpoint.

Симулятор принимает `seed` для воспроизводимости.

### Линтеры и статический анализ

```bash
ruff check .                           # стиль + pyflakes
bandit -r . -c pyproject.toml          # статический security-сканер
```

Конфиги в `pyproject.toml`. Оба интегрированы в CI и падают при регрессиях.

### CI

`.github/workflows/ci.yml` запускает на каждый push/PR в `main` три
параллельных job'а:

| Job          | Проверка                                                    |
|--------------|-------------------------------------------------------------|
| `lint`       | `ruff check .` + `bandit -r . -c pyproject.toml`            |
| `lock-check` | Регенерирует `requirements.txt` из `.in` — diff должен быть пуст |
| `test`       | `pytest tests/ -v` на матрице Python 3.11 / 3.12            |

Все установки в CI идут с `--require-hashes` — воспроизводимость сборки
гарантирована.

### Обновление зависимостей

Правите `requirements.in` или `requirements-dev.in`, потом:

```bash
make lock          # пересобрать lockfile (тот же резолвер, что и было)
make lock-upgrade  # поднять пины до верхних границ и пересобрать
```

Ревью diff'а `requirements*.txt` в PR — достаточная запись об апгрейде.

### Pre-commit хуки

Защита от случайного коммита секретов (`detect-secrets`) и базовая
гигиена:

```bash
pre-commit install                 # один раз
pre-commit run --all-files         # прогнать по всему репо
```

Конфиг — `.pre-commit-config.yaml`, baseline разрешённых findings —
`.secrets.baseline`.

---

## 13. Структура репозитория

```
radar/
├── main.py                 ← точка входа CLI
├── wsgi.py                 ← entrypoint для gunicorn
├── gunicorn.conf.py        ← конфиг production-сервера
├── config.py               ← настройки из env
├── data_simulator.py       ← симулятор насоса
├── anomaly_detector.py     ← Z-score + IF + RUL
├── monitoring_system.py    ← оркестратор + alert callbacks
├── database.py             ← DAL: PostgreSQL/SQLite
├── push_manager.py         ← Web Push (VAPID)
├── telegram_bot.py         ← Telegram-бот
├── web_dashboard.py        ← Flask-приложение
├── init_users.py           ← управление пользователями
├── generate_cert.py        ← self-signed SSL для dev
├── requirements.in         ← источник истины (prod зависимости)
├── requirements.txt        ← lockfile с sha256 (pip-compile)
├── requirements-dev.in     ← dev-зависимости (pytest, ruff, bandit, ...)
├── requirements-dev.txt    ← dev lockfile
├── pyproject.toml          ← конфиги ruff/bandit
├── Makefile                ← make lock / test / install-dev
├── .pre-commit-config.yaml ← detect-secrets + базовая гигиена
├── Dockerfile              ← base image pinned by digest
├── docker-compose.yml
├── templates/
│   ├── index.html          ← дашборд
│   ├── login.html          ← вход / смена пароля
│   └── 403.html
├── static/
│   ├── app.css             ← стили дашборда
│   ├── app.js              ← клиентский код
│   ├── sw.js               ← Service Worker
│   ├── manifest.json       ← PWA manifest
│   └── offline.html        ← офлайн-фолбэк
└── tests/
```

---

## 14. Лицензия

MIT — см. [LICENSE](LICENSE).

---

## Литература

- Liu, F. T., Ting, K. M., & Zhou, Z.-H. (2008). *Isolation Forest*.
  IEEE ICDM.
- Si, X.-S., Wang, W., Hu, C.-H., & Zhou, D.-H. (2011). *Remaining
  useful life estimation — A review on the statistical data driven
  approaches*. European Journal of Operational Research.
- Mobley, R. K. (2002). *An Introduction to Predictive Maintenance*.
  Butterworth-Heinemann.
- ISO 10816-7 — Mechanical vibration — Evaluation of machine vibration
  by measurements on rotating parts. Part 7: Rotodynamic pumps for
  industrial applications.
