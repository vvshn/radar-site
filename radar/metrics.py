"""
radar/metrics.py — Prometheus-метрики для системы РАДАР.

Определяет все метрики в одном месте (single registry):
  * radar_http_requests_total    — счётчик HTTP-запросов (method, path, status).
  * radar_http_request_duration_seconds — гистограмма latency (method, path).
  * radar_pump_health            — gauge: текущий health насоса (pump_id).
  * radar_pump_degradation       — gauge: текущий уровень деградации (pump_id).
  * radar_alerts_total           — счётчик алертов по уровню (pump_id, level).
  * radar_db_write_queue_size    — gauge: размер очереди DB-writer.
  * radar_db_write_dropped_total — счётчик дропнутых записей DB-writer.
  * radar_sse_connections        — gauge: кол-во активных SSE-клиентов.
  * radar_uptime_seconds         — gauge: uptime процесса.
"""

import time
import threading

from prometheus_client import (
    Counter,
    Gauge,
    Histogram,
    CollectorRegistry,
    generate_latest,
    CONTENT_TYPE_LATEST,
)

registry = CollectorRegistry()

http_requests_total = Counter(
    "radar_http_requests_total",
    "Total HTTP requests",
    ["method", "endpoint", "status"],
    registry=registry,
)

http_request_duration_seconds = Histogram(
    "radar_http_request_duration_seconds",
    "HTTP request latency in seconds",
    ["method", "endpoint"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
    registry=registry,
)

pump_health = Gauge(
    "radar_pump_health",
    "Current pump health index (0-100)",
    ["pump_id"],
    registry=registry,
)

pump_degradation = Gauge(
    "radar_pump_degradation",
    "Current pump degradation level (0-1)",
    ["pump_id"],
    registry=registry,
)

alerts_total = Counter(
    "radar_alerts_total",
    "Total alerts by level",
    ["pump_id", "level"],
    registry=registry,
)

db_write_queue_size = Gauge(
    "radar_db_write_queue_size",
    "Current DB write queue size",
    registry=registry,
)

db_write_dropped_total = Counter(
    "radar_db_write_dropped_total",
    "Total dropped DB write entries due to queue overflow",
    registry=registry,
)

sse_connections = Gauge(
    "radar_sse_connections",
    "Current number of active SSE connections",
    registry=registry,
)

uptime_seconds = Gauge(
    "radar_uptime_seconds",
    "Process uptime in seconds",
    registry=registry,
)


def metrics_output():
    """Возвращает (bytes, content_type) для /metrics endpoint."""
    return generate_latest(registry), CONTENT_TYPE_LATEST


# ── Flask request instrumentation ────────────────────────────────────────────

def setup_request_metrics(app):
    """Регистрирует before_request/after_request хуки для подсчёта
    запросов и latency. Метрики.exclude_paths — пути, которые не
    инструментируются (чтобы /metrics не считал сам себя)."""

    _exclude = {"/metrics", "/healthz", "/favicon.ico"}
    _local = threading.local()

    @app.before_request
    def _before():
        from flask import request as _req
        _local.start = time.monotonic()
        _local.method = _req.method
        _local.path = _req.path

    @app.after_request
    def _after(response):
        path = getattr(_local, "path", None)
        if path and path not in _exclude:
            elapsed = time.monotonic() - getattr(_local, "start", time.monotonic())
            method = getattr(_local, "method", "GET")
            http_requests_total.labels(
                method=method,
                endpoint=path,
                status=response.status_code,
            ).inc()
            http_request_duration_seconds.labels(
                method=method,
                endpoint=path,
            ).observe(elapsed)
        return response
