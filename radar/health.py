"""
radar/health.py — K8s liveness/readiness probes + Prometheus /metrics.

  GET /healthz  — liveness: процесс жив (простой ping).
  GET /readyz   — readiness: БД + Redis (если настроен) доступны,
                  приложение готово принимать трафик.
  GET /metrics   — Prometheus metrics (content-type text/plain).

Оба health-эндпоинта:
  * не требуют авторизации;
  * exempt от CSRF (GET);
  * возвращают JSON {status, checks};
  * /readyz возвращает 503 при провале любой проверки.
"""

import logging
import time

from flask import Flask, Response, jsonify

from radar import redis_client
from radar import state
from radar import config as cfg
from radar.database import get_db, q
from radar.metrics import (
    metrics_output,
    pump_health,
    pump_degradation,
    db_write_queue_size,
    db_write_dropped_total,
    sse_connections,
    uptime_seconds,
)

logger = logging.getLogger(__name__)


def _check_db() -> dict:
    try:
        with get_db() as cur:
            cur.execute(q("SELECT 1"))
            cur.fetchone()
        return {"status": "ok"}
    except Exception as exc:
        return {"status": "fail", "error": str(exc)}


def _check_redis() -> dict:
    available = redis_client.is_available()
    if available:
        return {"status": "ok"}
    r = redis_client.get_redis()
    if r is None:
        return {"status": "disabled"}
    return {"status": "fail", "error": "PING failed"}


def _collect_runtime_gauges() -> None:
    """Обновляет gauge-метрики из state перед каждым /metrics scrape."""
    pid = cfg.PUMP_ID
    last = state._history[-1] if state._history else None
    if last is not None:
        pump_health.labels(pump_id=pid).set(last[6])
    if state._simulator is not None:
        pump_degradation.labels(pump_id=pid).set(state._simulator.degradation_level)
    db_write_queue_size.set(state._db_write_queue.qsize())
    db_write_dropped_total._value.set(state._db_write_dropped)
    with state._sse_lock:
        sse_connections.set(len(state._sse_queues))
    if state._session_start:
        uptime_seconds.set(time.time() - state._session_start)


def register(app: Flask, limiter=None) -> None:

    @app.route("/healthz")
    def healthz():
        return jsonify({"status": "ok"})

    @app.route("/readyz")
    def readyz():
        checks = {
            "db": _check_db(),
            "redis": _check_redis(),
        }
        failed = any(
            c["status"] == "fail" for c in checks.values()
        )
        payload = {"status": "fail" if failed else "ok", "checks": checks}
        return jsonify(payload), 503 if failed else 200

    @app.route("/metrics")
    def metrics():
        _collect_runtime_gauges()
        body, content_type = metrics_output()
        return Response(body, content_type=content_type)

    if limiter is not None:
        limiter.exempt(healthz)
        limiter.exempt(readyz)
        limiter.exempt(metrics)
