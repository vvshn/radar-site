FROM python:3.11-slim AS builder
RUN apt-get update && apt-get install -y --no-install-recommends \
        gcc libpq-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM python:3.11-slim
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
CMD ["sh", "-c", "python -c 'from main import _ensure_users, _ensure_ssl; _ensure_users(); _ensure_ssl()' && SSL_CERTFILE=cert.pem SSL_KEYFILE=key.pem gunicorn -c gunicorn.conf.py wsgi:app"]
