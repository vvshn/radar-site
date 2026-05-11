# ─────────────────────────────────────────────────────────────────────────────
# Base image pinned by digest (manifest-list, multi-arch).
#
#   tag:     python:3.11.15-slim  (PYTHON_VERSION=3.11.15 внутри образа)
#   digest:  sha256:233de06753d30d120b1a3ce359d8d3be8bda78524cd8f520c99883bfe33964cf
#   fixed:   2026-04-19
#
# Тег без digest двигается: `python:3.11-slim` через год укажет на другой
# образ, что сломает воспроизводимость билда. Digest гарантирует байт-в-байт
# идентичный слой-предок между CI и production.
#
# Обновление (вручную, с ревью):
#   TOKEN=$(curl -s "https://auth.docker.io/token?service=registry.docker.io&scope=repository:library/python:pull" \
#     | jq -r .token)
#   curl -sI -H "Authorization: Bearer $TOKEN" \
#     -H "Accept: application/vnd.oci.image.index.v1+json" \
#     https://registry-1.docker.io/v2/library/python/manifests/3.11-slim \
#     | awk 'tolower($1)=="docker-content-digest:"{print $2}'
# Обе FROM-строки должны обновляться синхронно (builder + runtime).
# ─────────────────────────────────────────────────────────────────────────────
FROM python:3.11.15-slim@sha256:233de06753d30d120b1a3ce359d8d3be8bda78524cd8f520c99883bfe33964cf AS builder
RUN apt-get update && apt-get install -y --no-install-recommends \
        gcc libpq-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY requirements.txt .
# --require-hashes: каждая строка в lockfile должна иметь sha256, иначе билд
# падает. Защищает от подмены пакета на зеркале и от коммита ручной правки в
# requirements.txt (lockfile регенерируется через `make lock`).
RUN pip install --no-cache-dir --prefix=/install --require-hashes -r requirements.txt

FROM python:3.11.15-slim@sha256:233de06753d30d120b1a3ce359d8d3be8bda78524cd8f520c99883bfe33964cf
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends libpq5 \
    && rm -rf /var/lib/apt/lists/*
RUN groupadd -r radar && useradd -r -g radar -d /app -s /sbin/nologin radar
WORKDIR /app

COPY --from=builder /install /usr/local
COPY . .

RUN chown -R radar:radar /app
USER radar

EXPOSE 5000

# users.json и SSL сертификаты создаются на entrypoint'е, а не на build-этапе,
# чтобы не вшивать дефолтные пароли и приватные ключи в образ.
HEALTHCHECK --interval=30s --timeout=10s --start-period=20s --retries=3 \
  CMD python -c "\
import urllib.request, ssl;\
ctx = ssl.create_default_context();\
ctx.check_hostname = False;\
ctx.verify_mode = ssl.CERT_NONE;\
urllib.request.urlopen('https://localhost:5000/login', timeout=5, context=ctx)" \
  || exit 1

# Запуск через gunicorn (см. gunicorn.conf.py). Перед стартом инициализируем
# users.json и self-signed SSL — это нужно при первом старте контейнера, а
# дальше работа идёт через WSGI-сервер вместо встроенного Flask.
CMD ["sh", "-c", "export CERT_FILE=${CERT_FILE:-/tmp/cert.pem} KEY_FILE=${KEY_FILE:-/tmp/key.pem} && python -c 'import os; from radar.cli.generate_cert import generate; from radar import config as c; c.CERT_FILE=os.environ[\"CERT_FILE\"]; c.KEY_FILE=os.environ[\"KEY_FILE\"]; generate()' && python -c 'from radar.cli.init_users import create_default_users; create_default_users()' && exec gunicorn -c gunicorn.conf.py radar.wsgi:app"]
