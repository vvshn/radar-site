"""
radar/health.py — K8s liveness/readiness probes.

  GET /healthz  — liveness: процесс жив (простой ping).
  GET /readyz   — readiness: БД + Redis (если настроен) доступны,
                  приложение готово принимать трафик.

Оба эндпоинта:
  * не требуют авторизации;
  * exempt от CSRF (GET);
  * возвращают JSON {status, checks};
  * /readyz возвращает 503 при провале любой проверки.
"""

import logging

from flask import Flask, jsonify

from radar import redis_client
from radar.database import get_db, q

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


def register(app: Flask) -> None:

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
