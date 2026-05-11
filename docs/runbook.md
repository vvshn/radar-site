# РАДАР — Оперативное руководство (Runbook)

## Содержание

1. [Общая информация](#общая-информация)
2. [Быстрая диагностика](#быстрая-диагностика)
3. [Алерты Prometheus — действия по каждому](#алерты-prometheus)
4. [Сценарии восстановления](#сценарии-восстановления)
5. [Процедуры обслуживания](#процедуры-обслуживания)

---

## Общая информация

| Параметр | Значение |
|---|---|
| Неймспейс | `radar` (или как указано в release) |
| Deployment | `radar` |
| Port | 5000 (HTTP) |
| Probes | `/healthz` (liveness), `/readyz` (readiness), `/metrics` (Prometheus) |
| БД | PostgreSQL 16, `radar` database |
| Кэш/SSE | Redis, AOF+RDB persistence |
| Monitoring | Prometheus → Grafana, Loki → Promtail |
| Backup | CronJob `radar-backup`, pg_dump → S3/MinIO |

### Ключевые ресурсы K8s

```bash
export NS=radar
kubectl -n $NS get pods -l app.kubernetes.io/name=radar
kubectl -n $NS get pods -l app.kubernetes.io/name=radar-postgresql    # Bitnami
kubectl -n $NS get pods -l app.kubernetes.io/name=radar-redis-master  # Bitnami
kubectl -n $NS get cronjob radar-backup
```

### Полезные алиасы

```bash
alias kr='kubectl -n radar'
alias klf='kr logs -f deployment/radar -c radar --tail=200'
alias klp='kr logs -f statefulset/radar-postgresql --tail=200'
alias klr='kr logs -f statefulset/radar-redis-master --tail=200'
```

---

## Быстрая диагностика

При любом инциденте — выполните эти команды и соберите результат:

```bash
# 1. Общее состояние подов
kr get pods -o wide

# 2. События неймспейса (последние проблемы)
kr get events --sort-by='.lastTimestamp' | tail -30

# 3. Ресурсы (CPU/Memory)
kr top pods

# 4. Логи приложения (последние ошибки)
kr logs deployment/radar --tail=100 | grep -iE 'error|exception|traceback'

# 5. Health-чек
kr exec deployment/radar -- wget -qO- http://localhost:5000/readyz 2>/dev/null
# Или снаружи:
curl -s http://<service>/readyz | python3 -m json.tool

# 6. Описание проблемного пода
kr describe pod <pod-name> | grep -A20 'Events\|State\|Last State'
```

---

## Алерты Prometheus

### RadarPumpHealthCritical — Критическое здоровье насоса

**Условие:** `radar_pump_health < 25%` в течение 1 мин.

**Приоритет:** CRITICAL

**Что произошло:** Индекс здоровья насоса ЦН-1000-180-3 упал ниже 25%. Высокий риск отказа оборудования.

**Действия:**

1. Откройте дашборд РАДАР → проверьте текущие вибрации, температуру, давление
2. Проверьте, не является ли скачок ложным:
   ```bash
   # Запрос в Prometheus / Grafana Explore
   radar_pump_health{pump_id="cn1000-180-3"}
   ```
3. Если health < 25% — **немедленно уведомите ответственного инженера**
4. Проверьте Telegram-канал алертов — есть ли подтверждение от датчиков
5. При реальном отказе — инициируйте остановку насоса по регламенту предприятия
6. Зафиксируйте инцидент: время, значения метрик, действия

**Разрешение:** Алерт снимется автоматически, когда health поднимется выше 25%.

---

### RadarPumpDegradationHigh — Высокая деградация насоса

**Условие:** `radar_pump_degradation > 0.8` в течение 2 мин.

**Приоритет:** CRITICAL

**Что произошло:** Уровень деградации > 80%. Насос близок к полному отказу.

**Действия:**

1. Проверьте `radar_pump_health` — если тоже критический, см. [RadarPumpHealthCritical](#radarpumphealthcritical--критическое-здоровье-насоса)
2. Сравните с историей деградации на дашборде (Grafana → РАДАР Overview)
3. Уведомите руководство о планируемом ТО
4. Подготовьте план замены/ремонта

---

### RadarAlertsCriticalBurst — Критический всплеск алертов

**Условие:** > 3 критических алертов за 5 мин.

**Приоритет:** CRITICAL

**Что произошло:** Система генерирует много критических уведомлений. Возможна каскадная аномалия.

**Действия:**

1. Откройте UI РАДАР — просмотрите список алертов
2. Проверьте, не сбоят ли датчики:
   ```bash
   # Логи data_loop
   klf | grep -i 'data_loop\|anomal'
   ```
3. Сопоставьте с реальными показателями насоса
4. Если алерты ложные — проверьте конфигурацию порогов модели

---

### RadarHighLatencyCritical — Критический latency API

**Условие:** p95 latency > 5s в течение 3 мин.

**Приоритет:** CRITICAL

**Что произошло:** API практически неработоспособен.

**Действия:**

1. Проверьте нагрузку:
   ```bash
   kr top pods
   # Prometheus
   rate(radar_http_request_duration_seconds_count[5m])
   ```
2. Проверьте SSE-соединения — возможна утечка:
   ```bash
   # Текущее кол-во SSE-клиентов
   curl -s http://<service>/metrics | grep radar_sse_connections
   ```
3. Проверьте БД:
   ```bash
   klp | tail -50
   kr exec statefulset/radar-postgresql -- pg_isready
   ```
4. Если CPU/Memory на пределе — увеличьте replicas или resources.limits
5. Временная мера: `kr rollout restart deployment/radar`

---

### RadarHighErrorRateCritical — Критический процент ошибок 5xx

**Условие:** > 20% ответов 5xx в течение 2 мин.

**Приоритет:** CRITICAL

**Действия:**

1. Соберите логи с ошибками:
   ```bash
   klf | grep -E '500|503|ERROR|Traceback' | tail -50
   ```
2. Проверьте `/readyz` — возможно БД или Redis упали:
   ```bash
   curl -s http://<service>/readyz
   ```
3. Если причина в БД — см. [Падение PostgreSQL](#падение-postgresql)
4. Если причина в Redis — см. [Падение Redis](#падение-redis)

---

### RadarDBWritesDropped — Потеря записей

**Условие:** `increase(radar_db_write_dropped_total[5m]) > 0`

**Приоритет:** CRITICAL

**Что произошло:** Очередь записи в БД переполнена — данные теряются.

**Действия:**

1. Проверьте размер очереди:
   ```bash
   curl -s http://<service>/metrics | grep radar_db_write_queue
   ```
2. Проверьте доступность PostgreSQL (см. [Падение PostgreSQL](#падение-postgresql))
3. При восстановлении БД — очередь разгрузится автоматически
4. Оцените объём потерянных данных по метрике `radar_db_write_dropped_total`

---

### RadarOOMKilled — Под убит по OOM

**Условие:** `OOMKilled` (immediate)

**Приоритет:** CRITICAL

**Что произошло:** Контейнер превысил лимит памяти и был убит ядром.

**Действия:**

1. Проверьте текущие лимиты:
   ```bash
   kr describe deployment radar | grep -A5 'Limits\|Requests'
   ```
2. Проверьте потребление памяти:
   ```bash
   kr top pods
   ```
3. Увеличьте memory limit в values.yaml:
   ```yaml
   resources:
     limits:
       memory: 1Gi    # было 512Mi
   ```
4. Примените:
   ```bash
   helm upgrade radar ./helm/radar -f values.yaml
   ```
5. Типичные причины OOM:
   - Генерация PDF-отчёта (matplotlib/reportlab): до ~350 MB
   - Много SSE-клиентов (100+): ~200 MB
   - Обе ситуации одновременно → нужен 1Gi

---

### RadarPostgresDown — PostgreSQL недоступен

**Условие:** `up{job=~"postgres.*"} == 0` в течение 2 мин.

**Приоритет:** CRITICAL

См. [Падение PostgreSQL](#падение-postgresql).

---

### RadarRedisDown — Redis недоступен

**Условие:** `up{job=~"redis.*"} == 0` в течение 2 мин.

**Приоритет:** CRITICAL

См. [Падение Redis](#падение-redis).

---

### RadarPodCrashLooping — CrashLoopBackOff

**Условие:** > 5 рестартов за 15 мин.

**Приоритет:** CRITICAL

См. [CrashLoopBackOff](#crashloopbackoff).

---

### RadarPodRestarted — Частые рестарты

**Условие:** > 3 рестарта за 1 час.

**Приоритет:** WARNING

См. [Частые рестарты пода](#частые-рестарты-пода).

---

### RadarDBWriteQueueOverflow — Очередь записи переполнена

**Условие:** очередь > 500 элементов в течение 2 мин.

**Приоритет:** WARNING

**Действия:**

1. Проверьте БД:
   ```bash
   kr exec statefulset/radar-postgresql -- pg_isready
   ```
2. Проверьте диск БД:
   ```bash
   kr exec statefulset/radar-postgresql -- df -h /bitnami/postgresql
   ```
3. Если диск полон — увеличьте PVC или удалите старые данные

---

### RadarSSEClientsHigh — Много SSE-клиентов

**Условие:** > 100 активных SSE-соединений.

**Приоритет:** WARNING

**Действия:**

1. Проверьте, что клиенты — реальные, а не «зомби»:
   ```bash
   curl -s http://<service>/metrics | grep radar_sse_connections
   ```
2. Если соединения растут бесконтрольно — проверьте фронтенд на утечку EventSource
3. При необходимости включите HPA:
   ```yaml
   autoscaling:
     enabled: true
     minReplicas: 2
     maxReplicas: 5
   ```

---

### RadarHighLatencyWarning — Повышенный latency API

**Условие:** p95 latency > 2s в течение 5 мин.

**Приоритет:** WARNING

**Действия:** См. [RadarHighLatencyCritical](#radarhighlatencycritical--критический-latency-api). Пока сервис работает, но деградирует — подготовьтесь к эскалации.

---

### RadarUptimeLow — Недавний рестарт

**Условие:** `radar_uptime_seconds < 300` (< 5 мин).

**Приоритет:** WARNING

**Действия:** Проверьте, был ли плановый деплой. Если нет — смотрите логи предыдущего пода:
```bash
kr logs deployment/radar --previous --tail=100
```

---

## Сценарии восстановления

### Падение PostgreSQL

**Симптомы:** `/readyz` → `{"db": {"status": "fail"}}`, алерт `RadarPostgresDown`, алерт `RadarDBWritesDropped`.

**Шаги:**

1. Проверьте состояние пода PostgreSQL:
   ```bash
   kr get pods -l app.kubernetes.io/name=radar-postgresql
   kr describe pod <postgres-pod> | grep -A10 'State\|Last State\|Events'
   ```

2. Проверьте логи:
   ```bash
   klp | tail -100
   ```

3. Если под не Running — проверьте PVC:
   ```bash
   kr get pvc data-radar-postgresql-0
   ```

4. Если PVC потерян — см. [Восстановление БД из бэкапа](#восстановление-бд-из-бэкапа)

5. Перезапуск PostgreSQL:
   ```bash
   kr delete pod <postgres-pod>
   # StatefulSet поднимет новый под с тем же PVC
   ```

6. После восстановления проверьте:
   ```bash
   kr exec statefulset/radar-postgresql -- pg_isready
   curl -s http://<radar-service>/readyz
   ```

7. Приложение reconnect-ится автоматически — ручных действий не требуется

---

### Падение Redis

**Симптомы:** `/readyz` → `{"redis": {"status": "fail"}}`, алерт `RadarRedisDown`, SSE-клиенты не получают обновления.

**Шаги:**

1. Проверьте под Redis:
   ```bash
   kr get pods -l app.kubernetes.io/name=radar-redis-master
   kr describe pod <redis-pod> | grep -A10 'State\|Last State\|Events'
   ```

2. Проверьте логи:
   ```bash
   klr | tail -50
   ```

3. Проверьте PVC (AOF/RDB persistence):
   ```bash
   kr get pvc data-radar-redis-master-0
   ```

4. Перезапуск Redis:
   ```bash
   kr delete pod <redis-pod>
   # Redis восстановит данные из AOF/RDB при старте
   ```

5. Проверьте восстановление:
   ```bash
   kr exec statefulset/radar-redis-master -- redis-cli PING
   kr exec statefulset/radar-redis-master -- redis-cli INFO persistence
   ```

6. Приложение работает без Redis (fallback на in-memory), но SSE-клиенты переподключатся автоматически.

**Важно:** При потере PVC Redis данные (history buffer, alert counts) теряются. БД при этом не страдает — Redis только кэш.

---

### CrashLoopBackOff

**Симптомы:** Под постоянно перезапускается, алерт `RadarPodCrashLooping`.

**Шаги:**

1. Посмотрите причину последнего падения:
   ```bash
   kr logs deployment/radar --previous --tail=100
   ```

2. Проверьте Last State:
   ```bash
   kr describe pod <pod> | grep -A5 'Last State'
   ```

3. Типичные причины:
   | Причина | Признак в логах | Решение |
   |---|---|---|
   | OOMKilled | `Last State: Terminated, Reason: OOMKilled` | Увеличить `resources.limits.memory` |
   | Ошибка конфигурации | `KeyError`, `config validation` | Проверить ConfigMap/Secret |
   | БД недоступна при старте | `FATAL: password auth failed`, `connection refused` | Проверить secret, подключение |
   | Ошибка миграции | `alembic`, `migration` | Проверить `kr logs -c radar --previous \| grep alembic` |

4. После исправления:
   ```bash
   helm upgrade radar ./helm/radar -f values.yaml
   ```

---

### Частые рестарты пода

**Симптомы:** > 3 рестарта за час, алерт `RadarPodRestarted`.

**Шаги:**

1. Проверьте pattern рестартов:
   ```bash
   kr get pod <pod> -o jsonpath='{.status.containerStatuses[0].restartCount}'
   ```

2. Liveness probe fails — если `/healthz` не отвечает за 5с × 3 попытки:
   ```bash
   # Проверьте, не перегружен ли под
   kr top pods
   # Проверьте, не заблокирован ли GIL (долгий PDF-отчёт)
   klf | grep -i 'report\|pdf\|matplotlib'
   ```

3. Временное решение — увеличить timeout пробы:
   ```yaml
   livenessProbe:
     timeoutSeconds: 10    # было 5
     failureThreshold: 5   # было 3
   ```

---

### Восстановление БД из бэкапа

**Симптомы:** Полная потеря PostgreSQL PVC или повреждение данных.

**Предварительно:** Убедитесь, что бэкап существует в S3/MinIO.

**Шаги:**

1. Поставьте приложение на паузу (чтобы не писать в восстанавливаемую БД):
   ```bash
   kr scale deployment radar --replicas=0
   ```

2. Список доступных бэкапов:
   ```bash
   aws s3 ls s3://radar-backups/db/ \
     --endpoint-url http://minio:9000 \
     --recursive | sort -r | head -10
   ```

3. Скачайте последний бэкап:
   ```bash
   aws s3 cp s3://radar-backups/db/<YYYYMMDD>/radar_<timestamp>.sql.gz \
     /tmp/radar_restore.sql.gz \
     --endpoint-url http://minio:9000
   gunzip /tmp/radar_restore.sql.gz
   ```

4. Восстановите:
   ```bash
   kr exec -i statefulset/radar-postgresql -- \
     psql -U radar -d radar < /tmp/radar_restore.sql
   ```

   Или через временный под:
   ```bash
   kubectl run db-restore --rm -i --tty --image=postgres:16 \
     --env="PGHOST=radar-postgresql" \
     --env="PGUSER=radar" \
     --env="PGDATABASE=radar" \
     -- /bin/bash
   # Внутри пода:
   # gunzip -c /dev/stdin | psql < /tmp/radar_restore.sql
   ```

5. Запустите миграции (на случай изменения схемы):
   ```bash
   kr exec deployment/radar -- alembic upgrade head
   ```

6. Верните приложение:
   ```bash
   kr scale deployment radar --replicas=1
   ```

7. Проверьте:
   ```bash
   curl -s http://<service>/readyz
   curl -s http://<service>/metrics | grep radar_uptime_seconds
   ```

---

### Потеря Redis PVC

**Симптомы:** Redis стартует «пустым» — нет history, нет alert counts.

**Влияние:** Минимальное. Redis — только кэш. Все постоянные данные в PostgreSQL.

**Что теряется:**
- Ring buffer истории (last N точек) — заполнится заново за несколько секунд
- Счётчики alert counts — обнулятся
- SSE Pub/Sub state — клиенты переподключатся

**Действия:** Перезапуск приложения для очистки stale-ссылок:
```bash
kr rollout restart deployment/radar
```

---

## Процедуры обслуживания

### Обновление версии (Rolling Deploy)

```bash
# 1. Собрать новый образ
docker build -t radar:<new-tag> .
docker push <registry>/radar:<new-tag>

# 2. Обновить release
helm upgrade radar ./helm/radar \
  --set image.tag=<new-tag> \
  -f values.yaml

# 3. Следить за rollout
kr rollout status deployment/radar --timeout=120s

# Стратегия: RollingUpdate maxUnavailable=0, maxSurge=1
# Новый под становится Ready → старый получает SIGTERM → 60с grace period
```

### Откат

```bash
# История релизов
helm history radar

# Откат к предыдущей ревизии
helm rollback radar <revision>

# Или откат deployment
kr rollout undo deployment/radar
kr rollout status deployment/radar
```

### Ручной бэкап БД

```bash
# Если CronJob включён — проверить последний запуск
kr get cronjob radar-backup
kr get jobs -l app.kubernetes.io/name=radar-backup

# Ручной запуск
kr create job manual-backup-$(date +%Y%m%d) --from=cronjob/radar-backup

# Следить за выполнением
kr get jobs -w
kr logs job/manual-backup-$(date +%Y%m%d)
```

### Масштабирование

```bash
# Включить HPA
helm upgrade radar ./helm/radar \
  --set autoscaling.enabled=true \
  --set autoscaling.minReplicas=2 \
  --set autoscaling.maxReplicas=5

# Проверить
kr get hpa
```

### Проверка бэкапов

```bash
# Список бэкапов в S3
aws s3 ls s3://radar-backups/db/ \
  --endpoint-url http://minio:9000 \
  --recursive

# Проверка целостности (скачать и проверить)
aws s3 cp s3://radar-backups/db/<path>/radar_<ts>.sql.gz /tmp/test.sql.gz
gunzip -t /tmp/test.sql.gz && echo "OK" || echo "CORRUPT"
```

### Очистка диска PostgreSQL

Если БД занимает слишком много места (retention не работает):

```bash
# Размер таблиц
kr exec statefulset/radar-postgresql -- \
  psql -U radar -d radar -c "
    SELECT pg_size_pretty(pg_database_size('radar')) as db_size;
    SELECT relname, pg_size_pretty(pg_relation_size(relid))
      FROM pg_stat_user_tables ORDER BY pg_relation_size(relid) DESC LIMIT 5;
  "

# Ручная очистка (retention=168h = 7 дней)
kr exec statefulset/radar-postgresql -- \
  psql -U radar -d radar -c "
    DELETE FROM readings WHERE ts < NOW() - INTERVAL '7 days';
    VACUUM ANALYZE readings;
  "
```

---

## Контакты и эскалация

| Уровень | Когда | Кого звать |
|---|---|---|
| L1 | Алерт WARNING, авто-восстановление | Дежурный инженер (Telegram) |
| L2 | Алерт CRITICAL, падение пода | Ответственный за РАДАР |
| L3 | Потеря данных БД, падение кластера | DevOps + DBA |
| L4 | Физический отказ насоса | Руководство цеха + ОЭЗ |
