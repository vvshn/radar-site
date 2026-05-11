# РАДАР — Инструкция по запуску в production

> Это пошаговое руководство описывает полный процесс запуска системы РАДАР на реальных серверах. Написано так, чтобы его мог выполнить человек с базовыми навыками работы с командной строкой. Если что-то непонятно — в каждом разделе есть ссылки на дополнительную информацию.

---

## Содержание

1. [Что нужно перед началом](#1-что-нужно-перед-началом)
2. [Выбор варианта запуска](#2-выбор-варианта-запуска)
3. [Вариант А: Запуск через Docker Compose (проще)](#3-вариант-а-docker-compose)
4. [Вариант Б: Запуск в Kubernetes (масштабируемее)](#4-вариант-б-kubernetes)
5. [Настройка HTTPS и домена](#5-настройка-https-и-домена)
6. [Подключение реальных датчиков](#6-подключение-реальных-датчиков)
7. [Настройка Telegram-бота для алертов](#7-настройка-telegram-бота)
8. [Настройка мониторинга (Grafana)](#8-настройка-мониторинга)
9. [Настройка автоматических бэкапов](#9-настройка-автоматических-бэкапов)
10. [Проверка и первый запуск](#10-проверка-и-первый-запуск)
11. [Что делать каждый день (эксплуатация)](#11-что-делать-каждый-день)
12. [Что делать при проблемах](#12-что-делать-при-проблемах)
13. [Обновление версии](#13-обновление-версии)
14. [Чеклист production-ready](#14-чеклист-production-ready)

---

## 1. Что нужно перед началом

### Железо

| Компонент | Минимум | Рекомендуется |
|-----------|---------|---------------|
| CPU | 2 ядра | 4 ядра |
| RAM | 4 ГБ | 8 ГБ |
| Диск | 20 ГБ SSD | 50 ГБ SSD |
| Сеть | Доступ к интернету (для Docker-образов) | Статический IP + домен |

> Для мониторинга одного насоса достаточно 2 ядер / 4 ГБ. Если планируете мониторить несколько насосов — увеличивайте RAM.

### Программное обеспечение

| Программа | Зачем нужна | Как проверить |
|-----------|------------|---------------|
| Docker + Compose | Запуск всех компонентов | `docker compose version` |
| git | Скачивание кода | `git --version` |
| curl | Проверка работы системы | `curl --version` |

### Для Kubernetes-варианта дополнительно

| Программа | Зачем нужна | Как проверить |
|-----------|------------|---------------|
| kubectl | Управление кластером | `kubectl version` |
| helm | Развёртывание через чарт | `helm version` |
| Доступ к K8s-кластеру | Развёртывание | `kubectl get nodes` |

### Знания

Базовые навыки работы с терминалом (командной строкой):
- Перемещение по папкам (`cd`)
- Редактирование файлов (`nano`, `vim` или любой редактор)
- Копирование файлов (`cp`)

---

## 2. Выбор варианта запуска

```
                         ┌─────────────────────────┐
                         │ Сколько насосов?         │
                         └───────────┬─────────────┘
                                     │
                          ┌──────────┴──────────┐
                          │                     │
                     1–3 насоса              4+ насосов
                          │                     │
                          ▼                     ▼
                  ┌───────────────┐    ┌─────────────────┐
                  │ Docker Compose│    │   Kubernetes     │
                  │ (Вариант А)   │    │   (Вариант Б)    │
                  │               │    │                  │
                  │ Проще вsetup  │    │ Масштабируемее   │
                  │ Один сервер   │    │ HA, auto-scaling │
                  └───────────────┘    └─────────────────┘
```

| Критерий | Docker Compose | Kubernetes |
|----------|---------------|-----------|
| Сложность настройки | Низкая | Средняя–высокая |
| Количество серверов | 1 | 1+ (кластер) |
| Автоматический failover | Нет | Да |
| Масштабирование | Ручное | Автоматическое (HPA) |
| Подходит для | Тестов, малых установок | Production, множество насосов |

---

## 3. Вариант А: Docker Compose

Docker Compose запускает все компоненты системы на одном сервере одной командой. Это самый простой способ запустить РАДАР в production.

### Шаг 1. Подготовка сервера

```bash
# Обновляем систему
sudo apt update && sudo apt upgrade -y

# Устанавливаем Docker
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker $USER

# Перелогиниться, чтобы Docker был доступен без sudo
exit
# (зайти заново по SSH)

# Проверяем
docker --version
docker compose version
```

### Шаг 2. Скачиваем код

```bash
git clone https://github.com/vvshn/radar.git
cd radar
```

### Шаг 3. Создаём файл конфигурации

```bash
cp .env.example .env
nano .env
```

Заполните следующие параметры (обязательные отмечены **[!]**):

```env
# ── [!] ОБЯЗАТЕЛЬНО: секретный ключ ──────────────────────
# Сгенерируйте уникальный ключ:
#   python3 -c "import secrets; print(secrets.token_hex(32))"
SECRET_KEY=вставьте_сюда_64_символа_случайного_текста

# ── [!] ОБЯЗАТЕЛЬНО: пароль базы данных ──────────────────
POSTGRES_DB=radar
POSTGRES_USER=radar
POSTGRES_PASSWORD=придумайте_надёжный_пароль_минимум_16_символов

# ── Идентификация насоса ─────────────────────────────────
PUMP_ID=cn1000-180-3
PUMP_NAME=ЦН-1000-180-3

# ── Telegram-бот (опционально, см. раздел 7) ────────────
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=

# ── Хранение данных ─────────────────────────────────────
DB_RETENTION_HOURS=168

# ── Безопасность ────────────────────────────────────────
MAX_LOGIN_ATTEMPTS=5
LOCKOUT_SECONDS=300
SESSION_TIMEOUT=1800
BCRYPT_ROUNDS=12

# ── Логи ────────────────────────────────────────────────
LOG_FORMAT=json
TRUST_PROXY=0
```

**Важно:** Не используйте простые пароли. Пример генерации:

```bash
openssl rand -base64 24
```

### Шаг 4. Запускаем

```bash
docker compose up -d --build
```

При первом запуске:
- Скачиваются и собираются образы (2–3 минуты)
- Создаётся база данных
- Создаются пользователи с случайными паролями

### Шаг 5. Получаем пароли

```bash
docker compose exec radar cat /app/.initial_credentials
```

Вы увидите что-то вроде:

```
admin    : a7Kx9mPq3mNv...
engineer : b3Ln5tRw8jKf...
operator : c8Yj2vFs5hYp...
```

**Запишите пароли!** После первого входа удалите файл:

```bash
docker compose exec radar rm /app/.initial_credentials
```

### Шаг 6. Проверяем

```bash
# Все сервисы запущены?
docker compose ps

# Должно показать 7 сервисов в состоянии Up (healthy):
#   radar-db, radar-redis, radar-monitor,
#   radar-prometheus, radar-grafana, radar-loki, radar-promtail
```

Откройте в браузере: `https://<IP-сервера>:5000`

> В первый раз браузер покажет предупреждение о самоподписанном сертификате. Для production нужно настроить HTTPS (см. раздел 5).

### Шаг 7. Первый вход

1. Откройте `https://<IP-сервера>:5000`
2. Войдите с логином `admin` и паролем из шага 5
3. Система попросит сменить пароль (минимум 8 символов)
4. Откроется дашборд с живыми данными

### Полезные команды для управления

```bash
# Посмотреть логи приложения
docker compose logs -f radar

# Посмотреть логи базы данных
docker compose logs -f postgres

# Перезапустить только приложение
docker compose restart radar

# Обновить код и пересобрать
git pull
docker compose up -d --build

# Остановить всё (данные сохранятся)
docker compose down

# Остановить и удалить все данные
docker compose down -v

# Статус всех сервисов
docker compose ps

# Использование ресурсов
docker stats --no-stream
```

### Порты (что доступно извне)

| Порт | Сервис | Доступ |
|------|--------|--------|
| 5000 | РАДАР (веб-интерфейс) | Открыт |
| 9090 | Prometheus (метрики) | Только localhost |
| 3000 | Grafana (визуализация) | Только localhost |
| 3100 | Loki (логи) | Только localhost |
| 5432 | PostgreSQL | Закрыт (внутренний) |
| 6379 | Redis | Закрыт (внутренний) |

> Prometheus, Grafana и Loki доступны только с сервера (localhost). Для доступа с компьютера — используйте SSH-туннель:
>
> ```bash
> ssh -L 3000:localhost:3000 user@server-ip
> ```
>
> Затем откройте `http://localhost:3000` на своём компьютере.

---

## 4. Вариант Б: Kubernetes

Kubernetes подходит для production с несколькими насосами, высокой доступностью и автоматическим масштабированием.

### Шаг 1. Подготовка кластера

Убедитесь, что у вас есть:
- Работающий Kubernetes-кластер (версия 1.27+)
- Утилиты `kubectl` и `helm` на рабочей машине
- Доступ к кластеру (`kubectl get nodes` показывает ноды)

### Шаг 2. Создаём namespace

```bash
kubectl create namespace radar
```

### Шаг 3. Генерируем секреты

```bash
# Секретный ключ приложения
SECRET_KEY=$(python3 -c "import secrets; print(secrets.token_hex(32))")

# Пароль базы данных
DB_PASSWORD=$(openssl rand -base64 24)
```

### Шаг 4. Настраиваем values.yaml

Создайте файл `my-values.yaml` с вашими настройками:

```yaml
# my-values.yaml — ваши настройки для production

# ── Образ ──────────────────────────────────────────────────
image:
  repository: ghcr.io/vvshn/radar
  tag: "latest"
  pullPolicy: Always

# ── Реплики ────────────────────────────────────────────────
replicaCount: 1

# ── Идентификация насоса ──────────────────────────────────
pump:
  id: cn1000-180-3
  name: "ЦН-1000-180-3"

# ── База данных (внешняя managed PostgreSQL) ──────────────
postgresql:
  enabled: false

postgres:
  external:
    host: your-db-host.example.com
    port: 5432
    database: radar
    username: radar
    password: ""          # задаётся через --set при установке

# ── Redis (внешний managed Redis) ─────────────────────────
redis:
  enabled: false

redisExternal:
  host: your-redis-host.example.com
  port: 6379
  password: ""            # задаётся через --set при установке

# ── Приложение ────────────────────────────────────────────
app:
  logFormat: json
  logLevel: info
  dbRetentionHours: 168
  trustProxy: true
  gunicornThreads: 16

  telegram:
    botToken: ""
    chatId: ""

# ── Ресурсы ───────────────────────────────────────────────
resources:
  requests:
    cpu: 200m
    memory: 256Mi
  limits:
    cpu: "1"
    memory: 512Mi

# ── Ingress (доступ из интернета) ─────────────────────────
ingress:
  enabled: true
  className: nginx
  hosts:
    - host: radar.example.com
      paths:
        - path: /
          pathType: Prefix
  tls:
    - secretName: radar-tls
      hosts:
        - radar.example.com

# ── Мониторинг ────────────────────────────────────────────
monitoring:
  prometheus:
    enabled: true
  loki:
    enabled: true
  promtail:
    enabled: true
  grafana:
    dashboard:
      enabled: true

# ── Бэкапы (опционально, см. раздел 9) ───────────────────
backup:
  enabled: false
```

### Шаг 5. Устанавливаем Helm-чарт

```bash
# Обновляем зависимости (PostgreSQL, Redis чарты)
helm dependency update ./helm/radar

# Устанавливаем
helm upgrade --install radar ./helm/radar \
  --namespace radar \
  -f my-values.yaml \
  --set secretKey=$SECRET_KEY \
  --set postgres.external.password=$DB_PASSWORD \
  --wait \
  --timeout 5m
```

### Шаг 6. Проверяем

```bash
# Поды запущены?
kubectl get pods -n radar

# Должен быть 1 под radar в состоянии Running
# Пример вывода:
#   radar-7d9f6b4c5-x2k8j   1/1   Running   0   2m

# Проверяем health
kubectl exec -n radar deployment/radar -- \
  wget -qO- http://localhost:5000/readyz

# Должен вернуть:
#   {"status":"ok","checks":{"db":{"status":"ok"},"redis":{"status":"ok"}}}
```

### Шаг 7. Получаем пароли

```bash
POD=$(kubectl get pods -n radar -l app.kubernetes.io/name=radar -o jsonpath='{.items[0].metadata.name}')
kubectl exec -n radar $POD -- cat /app/.initial_credentials
```

Запишите пароли, затем удалите файл:

```bash
kubectl exec -n radar $POD -- rm /app/.initial_credentials
```

### Шаг 8. Настраиваем DNS

Добавьте A-запись в DNS вашего домена:

```
radar.example.com  →  <внешний-IP-кластера>
```

### Шаг 9. Открываем в браузере

```
https://radar.example.com
```

### Полезные команды Kubernetes

```bash
# Статус подов
kubectl get pods -n radar -o wide

# Логи приложения
kubectl logs -n radar -f deployment/radar --tail=100

# Логи предыдущего пода (если упал)
kubectl logs -n radar deployment/radar --previous --tail=100

# Перезапуск
kubectl rollout restart deployment/radar -n radar

# Статус обновления
kubectl rollout status deployment/radar -n radar --timeout=120s

# Ресурсы
kubectl top pods -n radar

# Описание пода (при проблемах)
kubectl describe pod <pod-name> -n radar

# Откат к предыдущей версии
helm rollback radar -n radar

# Удаление
helm uninstall radar -n radar
```

---

## 5. Настройка HTTPS и домена

Самоподписанный сертификат подходит для тестов, но для production нужен настоящий HTTPS.

### Вариант с nginx (Docker Compose)

Установите nginx на сервер и настройте reverse proxy:

```bash
sudo apt install nginx -y
```

Создайте конфигурацию:

```bash
sudo nano /etc/nginx/sites-available/radar
```

Вставьте:

```nginx
server {
    listen 80;
    server_name radar.example.com;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl http2;
    server_name radar.example.com;

    # Сертификаты Let's Encrypt
    ssl_certificate     /etc/letsencrypt/live/radar.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/radar.example.com/privkey.pem;

    # Безопасность
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_ciphers HIGH:!aNULL:!MD5;
    ssl_prefer_server_ciphers on;

    location / {
        proxy_pass https://127.0.0.1:5000;

        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Real-IP $remote_addr;

        # SSE: без буферизации
        proxy_buffering off;
        proxy_read_timeout 86400;
        chunked_transfer_encoding on;
    }
}
```

```bash
# Активируем
sudo ln -s /etc/nginx/sites-available/radar /etc/nginx/sites-enabled/
sudo nginx -t
sudo systemctl reload nginx

# Получаем сертификат Let's Encrypt
sudo apt install certbot python3-certbot-nginx -y
sudo certbot --nginx -d radar.example.com
```

Добавьте в `.env`:

```env
TRUST_PROXY=1
```

Перезапустите:

```bash
docker compose restart radar
```

### Вариант с Kubernetes Ingress + cert-manager

При использовании Kubernetes (Вариант Б) настройте cert-manager:

```bash
# Установите cert-manager в кластер (один раз)
kubectl apply -f https://github.com/cert-manager/cert-manager/releases/download/v1.14.0/cert-manager.yaml
```

В `my-values.yaml`:

```yaml
clusterIssuer:
  enabled: true
  email: your-email@example.com
```

cert-manager автоматически получит и обновит сертификаты Let's Encrypt.

---

## 6. Подключение реальных датчиков

По умолчанию РАДАР работает с симулятором — генератором правдоподобных данных. Для работы с реальным оборудованием нужно подключить драйвер датчиков.

### Что нужно знать

Система ожидает 5 параметров от насоса:

| Параметр | Единица измерения | Что измеряет |
|----------|-------------------|-------------|
| vibration | мм/с | Вибрация подшипников |
| temperature | °C | Температура подшипников |
| pressure | бар | Давление нагнетания |
| suction_pressure | бар | Давление всасывания |
| current | А | Ток двигателя |

### Как подключить

Полная инструкция с примерами драйверов для Modbus, OPC UA, MQTT и других протоколов — в [docs/INTEGRATION.md](INTEGRATION.md).

**Кратко:** нужно изменить два места в `radar/workers.py`:
1. Заменить `PumpSimulator` на ваш драйвер чтения датчиков
2. Убедиться, что драйвер возвращает `dict` с 5 ключами

### Чеклист перед подключением

- [ ] Драйвер возвращает `dict` с 5 ключами (vibration, temperature, pressure, suction_pressure, current)
- [ ] При потере связи с датчиком — возвращает `0.0` или последний замер (не падает)
- [ ] Период опроса соответствует настройке `step_period_seconds`
- [ ] Пороги тревог адаптированы под ваше оборудование
- [ ] Зависимости драйвера добавлены в `requirements.txt`
- [ ] Docker-образ пересобран: `docker compose build`

---

## 7. Настройка Telegram-бота для алертов

Telegram-бот отправляет уведомления, когда здоровье насоса падает.

### Шаг 1. Создаём бота

1. Откройте Telegram и найдите [@BotFather](https://t.me/BotFather)
2. Отправьте команду `/newbot`
3. Придумайте имя бота (например: `Радар ЦН-1000 Мониторинг`)
4. Придумайте username (например: `radar_cn1000_bot`)
5. BotFather пришлёт **токен** — длинная строка вида `123456789:ABCdefGHI...`
6. Скопируйте токен

### Шаг 2. Получаем chat_id

1. Найдите [@userinfobot](https://t.me/userinfobot)
2. Отправьте любое сообщение
3. Бот пришлёт ваш `Id` — число вида `123456789`
4. Скопируйте его

### Шаг 3. Настраиваем

Добавьте в `.env` (Docker Compose) или в секреты (Kubernetes):

```env
TELEGRAM_BOT_TOKEN=123456789:ABCdefGHI...
TELEGRAM_CHAT_ID=123456789
```

Перезапустите приложение.

### Шаг 4. Проверяем

В Telegram найдите своего бота и отправьте `/status`. Если бот отвечает — всё настроено правильно.

### Команды бота

| Команда | Что показывает |
|---------|---------------|
| `/status` | Текущие значения 5 параметров |
| `/health` | Индекс здоровья и прогноз |
| `/events` | Последние 5 событий |
| `/reset` | Сбросить детектор |
| `/help` | Справка |

---

## 8. Настройка мониторинга (Grafana)

Grafana показывает графики здоровья насоса, нагрузки на сервер и другие метрики.

### Доступ к Grafana

**Docker Compose:**

```bash
# Способ 1: SSH-туннель (рекомендуется)
ssh -L 3000:localhost:3000 user@server-ip
# Откройте http://localhost:3000 на своём компьютере

# Способ 2: Изменить порт на публичный (менее безопасно)
# В docker-compose.yml изменить:
#   ports:
#     - "3000:3000"  # вместо "127.0.0.1:3000:3000"
```

**Kubernetes:**

```bash
kubectl port-forward -n radar svc/grafana 3000:3000
# Откройте http://localhost:3000
```

### Первый вход в Grafana

| Поле | Значение |
|------|---------|
| URL | `http://localhost:3000` |
| Логин | `admin` |
| Пароль | `radar2026` (или значение из `GRAFANA_ADMIN_PASSWORD`) |

**Сразу смените пароль после первого входа.**

### Готовый дашборд

Система автоматически создаёт дашборд «РАДАР Overview» с графиками:

- Здоровье насоса (health index) во времени
- Уровень деградации
- Количество алертов по уровням
- HTTP-запросы и задержки
- SSE-подключения
- Очередь записи в БД

### Алерты в Grafana

Для настройки email/Slack-уведомлений из Grafana:

1. Перейдите в Alerting → Contact points
2. Добавьте свой email или Slack webhook
3. В Alerting → Alert rules создайте правила

Предустановленные Prometheus-правила алертов (настроены автоматически):

| Алерт | Условие | Приоритет |
|-------|---------|-----------|
| RadarPumpHealthCritical | Здоровье < 25% | CRITICAL |
| RadarPumpDegradationHigh | Деградация > 80% | CRITICAL |
| RadarHighLatencyCritical | Задержка p95 > 5 сек | CRITICAL |
| RadarHighErrorRateCritical | > 20% ошибок 5xx | CRITICAL |
| RadarDBWritesDropped | Потеря данных | CRITICAL |
| RadarOOMKilled | Контейнер убит по памяти | CRITICAL |
| RadarPostgresDown | БД недоступна | CRITICAL |
| RadarSSEClientsHigh | > 100 SSE-клиентов | WARNING |

---

## 9. Настройка автоматических бэкапов

Бэкапы обеспечивают восстановление данных при авариях.

### Docker Compose: ручные бэкапы

```bash
# Создать бэкап
docker compose exec postgres pg_dump -U radar radar | gzip > backup_$(date +%Y%m%d_%H%M%S).sql.gz

# Посмотреть размер
ls -lh backup_*.sql.gz
```

### Docker Compose: автоматические бэкапы (cron)

```bash
# На сервере добавьте в crontab
crontab -e

# Добавьте строку (бэкап каждый день в 02:00):
0 2 * * * cd /path/to/radar && docker compose exec -T postgres pg_dump -U radar radar | gzip > /path/to/backups/radar_$(date +\%Y\%m\%d).sql.gz

# Создайте папку для бэкапов
mkdir -p /path/to/backups
```

Удаление бэкапов старше 30 дней:

```bash
# Добавьте в crontab (каждое воскресенье в 03:00):
0 3 * * 0 find /path/to/backups -name "radar_*.sql.gz" -mtime +30 -delete
```

### Kubernetes: автоматические бэкапы (CronJob)

Добавьте в `my-values.yaml`:

```yaml
backup:
  enabled: true
  schedule: "0 23 * * *"         # каждый день в 02:00 МСК (23:00 UTC)
  s3:
    endpoint: "http://minio:9000"  # ваш S3/MinIO
    bucket: "radar-backups"
  retentionDays: 30                # хранить 30 дней
  s3:
    credentials:
      accessKeyId: YOUR_ACCESS_KEY
      secretAccessKey: YOUR_SECRET_KEY
```

Примените:

```bash
helm upgrade radar ./helm/radar \
  --namespace radar \
  -f my-values.yaml \
  --reuse-values
```

Проверка:

```bash
# Статус CronJob
kubectl get cronjob -n radar

# Последние запуски
kubectl get jobs -n radar -l app.kubernetes.io/name=radar-backup

# Ручной запуск
kubectl create job manual-backup-$(date +%Y%m%d) --from=cronjob/radar-backup -n radar
```

### Восстановление из бэкапа

**Docker Compose:**

```bash
# Остановить приложение
docker compose stop radar

# Восстановить
gunzip -c backup_20260511.sql.gz | docker compose exec -T postgres psql -U radar radar

# Запустить приложение
docker compose start radar
```

**Kubernetes:** см. [docs/runbook.md](docs/runbook.md#восстановление-бд-из-бэкапа).

---

## 10. Проверка и первый запуск

После настройки проверьте все компоненты системы.

### Чеклист проверки

```bash
# 1. Все сервисы запущены
docker compose ps
# Все 7 сервисов в состоянии Up (healthy)

# 2. Веб-интерфейс доступен
curl -k https://localhost:5000/healthz
# Должен вернуть: {"status":"ok"}

# 3. База данных отвечает
docker compose exec postgres pg_isready -U radar
# Должен вернуть: accepting connections

# 4. Redis отвечает
docker compose exec redis redis-cli PING
# Должен вернуть: PONG

# 5. Health-check (БД + Redis)
curl -k https://localhost:5000/readyz
# Должен вернуть: {"status":"ok","checks":{"db":{"status":"ok"},"redis":{"status":"ok"}}}

# 6. Метрики собираются
curl -k https://localhost:5000/metrics | grep radar_pump_health
# Должен показать текущее здоровье насоса

# 7. Telegram-бот работает (если настроен)
# Отправьте /status в Telegram
```

### Что должно быть видно в браузере

1. Откройте `https://<адрес>:5000`
2. Войдите с логином и паролем
3. Вы должны увидеть:
   - 5 графиков с обновляющимися данными (каждую секунду)
   - Круговую диаграмму «Здоровье» (значение 75–100%)
   - Журнал событий

Если всё это работает — **система запущена успешно**.

---

## 11. Что делать каждый день (эксплуатация)

### Ежедневно

- [ ] Откройте дашборд — убедитесь, что данные обновляются
- [ ] Проверьте индекс здоровья (должен быть 75–100%)
- [ ] Посмотрите журнал событий на наличие предупреждений

### Еженедельно

- [ ] Проверьте бэкапы (последний бэкап не старше 1 дня)
- [ ] Откройте Grafana — посмотрите тренд здоровья за неделю
- [ ] Проверьте свободное место на диске сервера (`df -h`)

### Ежемесячно

- [ ] Обновите Docker-образа (`docker compose pull && docker compose up -d`)
- [ ] Проверьте логи на ошибки (`docker compose logs radar | grep -i error`)
- [ ] Протестируйте Telegram-бот (отправьте `/status`)
- [ ] Проверьте срок действия SSL-сертификата

### При получении алерта

1. Откройте дашборд
2. Проверьте текущие параметры насоса
3. Сравните с нормальными значениями (см. таблицу ниже)
4. Если здоровье ниже 50% — уведомите ответственного инженера
5. Если здоровье ниже 25% — **немедленно** уведомите руководство

| Параметр | Норма | Тревожно | Опасно |
|----------|-------|----------|--------|
| Вибрация | 1.5–3.0 мм/с | > 4.5 | > 7.0 |
| Температура | 40–70 °C | > 80 | > 90 |
| Давление нагнетания | 15–18 бар | < 12 или > 20 | < 10 |
| Давление всасывания | 1.0–3.0 бар | < 0.5 | < 0.2 |
| Ток двигателя | 60–75 А | > 85 | > 95 |

---

## 12. Что делать при проблемах

Подробное руководство — в [docs/runbook.md](docs/runbook.md).

### Быстрая диагностика

```bash
# Все сервисы работают?
docker compose ps

# Логи приложения (последние 100 строк)
docker compose logs radar --tail=100

# Логи с ошибками
docker compose logs radar | grep -iE 'error|exception|traceback'

# Использование ресурсов
docker stats --no-stream

# Перезапустить всё
docker compose restart

# Перезапустить только приложение
docker compose restart radar
```

### Типичные проблемы

| Проблема | Причина | Решение |
|----------|---------|---------|
| Страница не открывается | Приложение не запущено | `docker compose ps` → `docker compose restart radar` |
| Графики не обновляются | SSE-соединение разорвано | Обновить страницу браузера |
| `502 Bad Gateway` | Приложение упало | `docker compose logs radar --tail=50` |
| Данные не пишутся в БД | БД недоступна | `docker compose exec postgres pg_isready -U radar` |
| OOM Killed (память) | Мало RAM | Увеличить `deploy.resources.limits.memory` в docker-compose.yml |
| Медленная работа | Нагрузка | `docker stats` → увеличить ресурсы |

### Kubernetes: диагностика

```bash
# Статус подов
kubectl get pods -n radar -o wide

# Логи
kubectl logs -n radar deployment/radar --tail=100

# Логи упавшего пода
kubectl logs -n radar deployment/radar --previous --tail=100

# Описание пода
kubectl describe pod <pod-name> -n radar

# Ресурсы
kubectl top pods -n radar

# События
kubectl get events -n radar --sort-by='.lastTimestamp' | tail -20
```

---

## 13. Обновление версии

### Docker Compose

```bash
cd /path/to/radar

# Скачать обновлённый код
git pull origin main

# Пересобрать и запустить
docker compose up -d --build

# Проверить
docker compose ps
docker compose logs radar --tail=20
```

### Kubernetes

```bash
# Обновить код
git pull origin main

# Пересобрать образ
helm upgrade radar ./helm/radar \
  --namespace radar \
  -f my-values.yaml \
  --reuse-values \
  --wait \
  --timeout 5m

# Проверить
kubectl get pods -n radar
kubectl rollout status deployment/radar -n radar
```

### Откат (если что-то пошло не так)

**Docker Compose:**

```bash
# Вернуться к предыдущей версии кода
git log --oneline -5          # посмотреть историю
git checkout <предыдущий-коммит>
docker compose up -d --build
```

**Kubernetes:**

```bash
# Откат к предыдущей ревизии
helm rollback radar -n radar

# Проверить
kubectl get pods -n radar
```

---

## 14. Чеклист production-ready

Перед запуском на реальном сервере убедитесь, что все пункты выполнены:

### Безопасность

- [ ] `SECRET_KEY` — уникальный, сгенерированный случайным образом
- [ ] `POSTGRES_PASSWORD` — надёжный пароль (минимум 16 символов)
- [ ] Файл `.env` **не** добавлен в Git
- [ ] Пароли по умолчанию сменены после первого входа
- [ ] Файл `.initial_credentials` удалён
- [ ] HTTPS настроен (Let's Encrypt или собственный сертификат)
- [ ] Доступ к PostgreSQL и Redis закрыт извне (только внутренняя сеть)

### Резервное копирование

- [ ] Бэкапы БД настроены и выполняются автоматически
- [ ] Бэкапы хранятся на отдельном носителе (S3, отдельный диск)
- [ ] Тестовое восстановление из бэкапа выполнено успешно

### Мониторинг

- [ ] Prometheus собирает метрики
- [ ] Grafana показывает дашборд «РАДАР Overview»
- [ ] Алерты настроены и доходят до ответственных
- [ ] Telegram-бот отправляет алерты

### Эксплуатация

- [ ] Runbook (`docs/runbook.md`) доступен дежурным
- [ ] Контактные данные ответственных обновлены
- [ ] Процедура обновления описана и проверена
- [ ] Процедура отката описана и проверена

### Производительность

- [ ] Сервер имеет достаточно ресурсов (минимум 2 CPU / 4 GB RAM)
- [ ] Свободное место на диске отслеживается
- [ ] При нескольких насосах — каждый имеет свой `PUMP_ID`

---

## Краткая шпаргалка команд

```bash
# ── Docker Compose ──────────────────────────────
docker compose up -d --build       # запустить
docker compose ps                  # статус
docker compose logs -f radar       # логи
docker compose restart radar       # перезапуск
docker compose down                # остановить

# ── Бэкап ───────────────────────────────────────
docker compose exec -T postgres pg_dump -U radar radar | gzip > backup.sql.gz

# ── Восстановление ──────────────────────────────
gunzip -c backup.sql.gz | docker compose exec -T postgres psql -U radar radar

# ── Kubernetes ──────────────────────────────────
kubectl get pods -n radar                          # статус
kubectl logs -n radar -f deployment/radar          # логи
kubectl rollout restart deployment/radar -n radar  # перезапуск
helm rollback radar -n radar                       # откат

# ── Проверка здоровья ───────────────────────────
curl -k https://localhost:5000/healthz             # жив?
curl -k https://localhost:5000/readyz              # готов?
curl -k https://localhost:5000/metrics             # метрики
```
