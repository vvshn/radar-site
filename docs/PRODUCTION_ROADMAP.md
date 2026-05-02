# План внедрения РАДАР в production

**Целевая инфраструктура:** Kubernetes  
**Масштаб:** несколько насосных агрегатов  
**Сервер:** пока не подготовлен  

---

## Фаза 1. Фундамент — сделать приложение K8s-ready

*Без этого запускать в K8s бессмысленно.*

| # | Задача | Суть |
|---|--------|------|
| 1.1 | **Externalize state → Redis** | In-memory `_history`, SSE-очереди, счётчики тревог — вынести в Redis. Без этого несколько подов не смогут работать |
| 1.2 | **Модель данных: мульти-насос** | Переработать схему БД: `pump_id`, таблица `pumps`, привязка всех данных/событий к конкретному агрегату |
| 1.3 | **Миграции БД (Alembic)** | Подключить Alembic, создать начальную миграцию. Без этого любое изменение схемы = потеря данных |
| 1.4 | **`/healthz` + `/readyz`** | Endpoint'ы для liveness/readiness проб K8s: проверка подключения к БД, Redis, готовности принимать трафик |
| 1.5 | **Structured logging (JSON)** | K8s-стек (Loki/ELK) требует JSON-логи. Перевести `logging` на JSON-формат |

---

## Фаза 2. Kubernetes-упаковка

*Развёртывание в кластере.*

| # | Задача | Суть |
|---|--------|------|
| 2.1 | **Helm-чарт** | Deployment, Service, ConfigMap, Secret, HPA, PDB — всё параметризованное через `values.yaml` |
| 2.2 | **Redis + PostgreSQL как зависимости** | Подключить Bitnami-чарты через `dependencies` в `Chart.yaml` (или управлять отдельно) |
| 2.3 | **Ingress + cert-manager** | Ingress-контроллер с автоматическим TLS через Let's Encrypt (ClusterIssuer) |
| 2.4 | **NetworkPolicies** | Ограничить трафик: только ingress → app, app → DB/Redis, запретить лишнее |
| 2.5 | **Resource requests/limits** | Задать CPU/memory запросы для гарантированного QoS-класса |

---

## Фаза 3. Наблюдаемость (Observability)

*Видеть, что происходит в кластере.*

| # | Задача | Суть |
|---|--------|------|
| 3.1 | **Prometheus metrics** | `/metrics` endpoint: счётчики запросов, latency, health-pump-gauge, alert counter. Клиент: `prometheus_flask_instrumentator` или ручной `prometheus_client` |
| 3.2 | **Grafana-дашборд** | Дашборд: состояние насосов, алерты, ресурсы подов, latency API |
| 3.3 | **Prometheus alerting rules** | Алерты: pump health < 25%, под restarted, Redis/DB недоступен, высокий latency |
| 3.4 | **Log aggregation (Loki)** | Подключить Loki + Promtail для сбора JSON-логов из K8s-подов |

---

## Фаза 4. CI/CD — автоматизация доставки

*Коммит в main = деплой.*

| # | Задача | Суть |
|---|--------|------|
| 4.1 | **Docker Registry** | Публикация образа в GHCR (`ghcr.io`) при теге/merge в main |
| 4.2 | **CD: GitHub Actions → Helm** | Workflow: тесты → сборка образа → push → `helm upgrade --install` в кластер |
| 4.3 | **Staging-окружение** | Отдельный namespace `staging` с авто-деплоем из ветки `develop` |
| 4.4 | **Rollback strategy** | `helm rollback` + readinessGate: новый под не получает трафик, пока не пройдёт readyz |

---

## Фаза 5. Безопасность

*Упрочнение поверхности атаки.*

| # | Задача | Суть |
|---|--------|------|
| 5.1 | **Sealed Secrets / External Secrets** | Секреты зашифрованы в Git, расшифровываются только в кластере |
| 5.2 | **API rate limiting** (Redis-based) | Ограничить частоту запросов на все API-эндпоинты, не только `/login` |
| 5.3 | **Pod Security Standards** | `securityContext: runAsNonRoot, readOnlyRootFilesystem, drop ALL capabilities` |
| 5.4 | **Trivy-скан образов в CI** | Проверка Docker-образа на CVE перед публикацией |

---

## Фаза 6. Надёжность и эксплуатация

*Готовность к реальным инцидентам.*

| # | Задача | Суть |
|---|--------|------|
| 6.1 | **Бэкапы БД** | CronJob в K8s: `pg_dump` → S3/MinIO, с ротацией |
| 6.2 | **Redis persistence** | AOF/RDB + PersistentVolume, чтобы не терять состояние при рестарте |
| 6.3 | **Нагрузочное тестирование** | Locust/k6: проверить, сколько concurrent SSE-подключений выдержит один под |
| 6.4 | **Runbook** | Документация: что делать при alarm, при падении пода, при потере БД |
| 6.5 | **Integration/E2E тесты** | Тесты с реальной БД и Redis в CI (Testcontainers или сервисы в CI) |

---

## Зависимости между фазами

```
Фаза 1 (фундамент)  ──→  Фаза 2 (K8s)  ──→  Фаза 4 (CI/CD)
                     ╲                    ╲
                      →  Фаза 3 (observ)   →  Фаза 5 (security)
                                                    ↓
                                              Фаза 6 (reliability)
```

**Стартовая точка:** Фаза 1.1–1.3 (Redis + мульти-насос + Alembic) — архитектурные изменения, от которых зависит всё остальное.
