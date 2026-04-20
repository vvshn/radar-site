"""
radar/csp.py — приём и логирование отчётов о нарушениях CSP.

Эндпоинт /api/csp-report вызывается браузером автоматически при срабатывании
Content-Security-Policy. Принимает оба формата: legacy (application/csp-report,
{"csp-report": {...}}) и Reporting API (list of {"type":..., "body":...}).

Регистрация через register(app, csrf, limiter): csrf/limiter живут в
web_dashboard как module-level синглтоны (перенос в state.py отложен — требует
рефакторинга инициализации Flask-extensions). Передаём их явно, чтобы модуль
csp.py оставался листом дерева зависимостей (импортирует только Flask-типы).
"""

import logging
from typing import List

from flask import Flask, request


logger = logging.getLogger(__name__)

# Максимальный размер CSP-отчёта: защита от DoS через гигантские тела.
# Реальные отчёты укладываются в ~1KB, 8KB с большим запасом.
_CSP_REPORT_MAX_BYTES = 8192


def _log_csp_report(report: dict) -> None:
    """Логирует один CSP-violation. Все значения усекаются, чтобы
    злонамеренный клиент не мог забить диск через длинные поля."""
    def _s(v, n: int = 200) -> str:
        return str(v)[:n] if v is not None else ""
    # Legacy (application/csp-report) и Reporting API (reports+json)
    # используют разные имена полей — проверяем оба.
    logger.warning(
        "[csp-violation] uri=%s directive=%s blocked=%s source=%s line=%s ua=%s",
        _s(report.get("document-uri") or report.get("documentURL")),
        _s(report.get("violated-directive") or report.get("effectiveDirective")),
        _s(report.get("blocked-uri")   or report.get("blockedURL")),
        _s(report.get("source-file")   or report.get("sourceFile")),
        _s(report.get("line-number")   or report.get("lineNumber"), 20),
        _s(request.headers.get("User-Agent", ""), 120),
    )


def register(app: Flask, csrf, limiter) -> None:
    """Регистрирует /api/csp-report на app.

    csrf и limiter принимаются параметрами, а не импортируются — чтобы
    избежать циклической зависимости с web_dashboard (который сам создаёт
    эти extension-объекты).
    """

    @app.route("/api/csp-report", methods=["POST"])
    @csrf.exempt
    @limiter.limit("120 per minute")
    def csp_report():
        """
        Приём отчётов о нарушениях Content-Security-Policy.

        Вызывается браузером автоматически при срабатывании CSP, поэтому:
          * login НЕ требуется (у браузера нет session cookie в этом запросе
            при некоторых типах нарушений);
          * CSRF-проверка отключена (отчёт не инициирован пользователем);
          * лимит 120/мин — одна страница может сгенерировать несколько
            отчётов, но больший поток — почти наверняка DoS/флуд, который
            нужно отсечь.
        """
        # Ранний отказ для слишком больших тел (до парсинга).
        cl = request.content_length or 0
        if cl > _CSP_REPORT_MAX_BYTES:
            return "", 413

        data = request.get_json(force=True, silent=True)
        if data is None:
            return "", 400

        # Legacy: {"csp-report": {...}}
        # Reporting API: [{"type": "csp-violation", "body": {...}}, ...]
        reports: List[dict] = []
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict):
                    body = item.get("body") if isinstance(item.get("body"), dict) else item
                    reports.append(body)
        elif isinstance(data, dict):
            if isinstance(data.get("csp-report"), dict):
                reports.append(data["csp-report"])
            else:
                reports.append(data)

        if not reports:
            return "", 400

        for r in reports:
            if isinstance(r, dict):
                _log_csp_report(r)

        return "", 204
