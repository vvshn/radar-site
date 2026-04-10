# РАДАР — система мониторинга центробежного насоса ЦН-1000-180-3

Веб-дашборд + Telegram-бот для онлайн-мониторинга агрегата ЦН-1000-180-3:
вибрация, температура, давление нагнетания/всасывания и ток двигателя.
Гибридный детектор аномалий (Z-score + Isolation Forest), прогноз остаточного ресурса,
PWA с push-уведомлениями, ролевая модель доступа и аудит.

## Возможности

- Real-time дашборд (Flask + SSE) с авторизацией и CSRF-защитой
- Гибридное обнаружение аномалий (статистика + ML)
- Прогноз времени до отказа (RUL) по линейной экстраполяции health-индекса
- Telegram-бот: команды `/status`, `/health`, `/events`, `/reset`, `/help` + критические алерты
- Web Push (VAPID) и оффлайн-режим (PWA)
- PDF-отчёты (ReportLab) с графиками
- PostgreSQL (продакшен) или SQLite (разработка) — единый DAL
- Брутфорс-защита, аудит входов, принудительная смена пароля

## Архитектура

```
main.py                — точка входа (CLI)
config.py              — конфигурация из env
data_simulator.py      — симулятор насоса
anomaly_detector.py    — Z-score + Isolation Forest
monitoring_system.py   — оркестратор + callbacks
database.py            — DAL для PostgreSQL / SQLite
push_manager.py        — Web Push (VAPID)
telegram_bot.py        — двусторонний Telegram-бот
web_dashboard.py       — Flask-приложение
init_users.py          — управление пользователями
generate_cert.py       — самоподписанный SSL для разработки
```

## Быстрый старт (локально)

Требования: Python 3.11+, опционально PostgreSQL 14+.

```bash
git clone https://github.com/<owner>/radar.git
cd radar

python -m venv .venv
source .venv/bin/activate           # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env
# отредактируйте .env: SECRET_KEY, DATABASE_URL, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID

python init_users.py                # создаст users.json с дефолтными аккаунтами
python main.py --web                # HTTPS на https://localhost:5000
```

При первом входе система потребует сменить пароль. Дефолтные учётные данные
печатаются в консоль `init_users.py` — **обязательно смените их сразу**.

### Консольный режим (без веба)

```bash
python main.py --mode bearing --rate 0.0004 --interval 1.0
```

## Запуск в Docker

```bash
cp .env.example .env
# заполните SECRET_KEY и POSTGRES_PASSWORD

docker compose up --build
```

Дашборд: <https://localhost:5000>

## Telegram-бот

1. Создайте бота у [@BotFather](https://t.me/BotFather), получите токен.
2. Узнайте свой `chat_id` у [@userinfobot](https://t.me/userinfobot).
3. Заполните в `.env`:

   ```env
   TELEGRAM_BOT_TOKEN=123456:ABC...
   TELEGRAM_CHAT_ID=123456789
   ```

4. Перезапустите приложение. Бот ответит на `/start`.

Если `TELEGRAM_BOT_TOKEN` не задан — бот молча отключается.
Если задан только токен без `TELEGRAM_CHAT_ID` — бот отвечает только на `/help`.

## Тесты

```bash
pip install pytest
python -m pytest tests/ -v
```

## Безопасность

- Все секреты — только через `.env`, **не коммитьте `.env` в git**.
- Перед публичным деплоем замените самоподписанный SSL на сертификат от Let's Encrypt.
- Для продакшена обязательно используйте PostgreSQL и поставьте приложение
  за reverse proxy (nginx) с `TRUST_PROXY=1`.
- Регулярно ротируйте `SECRET_KEY` и пароли пользователей.

## Лицензия

MIT — см. [LICENSE](LICENSE).
