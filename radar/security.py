"""
radar/security.py — HTTP security headers для всех ответов приложения.

Изолированный модуль: регистрирует @app.after_request хук, проставляющий
защитные заголовки. Политика CSP здесь объявлена как module-level константа,
чтобы её можно было импортировать и в тестах (проверяем наличие директив),
и в будущем csp.py (репорт-эндпоинт ссылается на group name отсюда).

Причины конкретных значений:
  * X-Content-Type-Options nosniff — запрещает MIME-sniffing (защита от
    поставки .txt с JS-payload).
  * X-Frame-Options DENY — резервная защита от clickjacking для браузеров,
    которые игнорируют CSP frame-ancestors.
  * X-XSS-Protection 0 — явно отключаем legacy XSS-аудитор: в Chrome <78
    "1; mode=block" открывал XS-Leaks вместо защиты. Современные браузеры
    игнорируют заголовок; от XSS защищает CSP.
  * Referrer-Policy strict-origin-when-cross-origin — не утекаем путь
    наружу, но при same-origin навигации сохраняем полный Referer.
  * CSP без unsafe-inline: все стили/скрипты отдаются из /static/*, inline
    <style>/on* атрибутов в шаблонах нет (login.html, index.html, 403.html).
  * HSTS выставляется только когда SESSION_COOKIE_SECURE=True: в HTTP-режиме
    (локальная разработка) HSTS закрепил бы HTTPS для origin на год и
    сломал бы последующие HTTP-сессии браузера для того же хоста.
"""

from flask import Flask

from radar import config as cfg


CSP_REPORT_GROUP = "csp-endpoint"
CSP_REPORT_URI = "/api/csp-report"

_CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "connect-src 'self'; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    # report-uri — legacy (широкая совместимость), report-to — современный
    # Reporting API. Оба указаны, чтобы ловить violations во всех браузерах.
    f"report-uri {CSP_REPORT_URI}; "
    f"report-to {CSP_REPORT_GROUP}"
)

_REPORT_TO_HEADER = (
    f'{{"group":"{CSP_REPORT_GROUP}","max_age":10886400,'
    f'"endpoints":[{{"url":"{CSP_REPORT_URI}"}}]}}'
)


def register(app: Flask) -> None:
    """Навешивает after_request-хук на Flask-приложение."""

    @app.after_request
    def add_security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-XSS-Protection"] = "0"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"

        csp = _CSP_POLICY
        if cfg.GRAFANA_URL:
            csp += f"; frame-src {cfg.GRAFANA_URL}"
        response.headers["Content-Security-Policy"] = csp

        response.headers["Report-To"] = _REPORT_TO_HEADER
        # HSTS — только при SESSION_COOKIE_SECURE=True (прокси-признак HTTPS).
        # Читаем из app.config, а не из замыкания: init_app() переключает
        # флаг в http_mode, и хук должен отреагировать без рестарта.
        if app.config.get("SESSION_COOKIE_SECURE"):
            response.headers["Strict-Transport-Security"] = (
                "max-age=31536000; includeSubDomains"
            )
        return response
