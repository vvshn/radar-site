"""
radar/dashboard.py — UI- и JSON-роуты основного дашборда.

Маршруты:
  * GET  /             — HTML-страница (index.html) с флагами прав.
  * GET  /api/data     — снапшот _history + прогноз RUL.
  * GET  /api/events   — последние 50 событий из БД.
  * GET  /api/stats    — uptime, счётчики алертов, статус Telegram-бота.
  * GET  /api/audit    — последние 100 строк audit_log (только audit_log).
  * POST /test_alert   — искусственное событие FAILURE (только test_alert).

register(app, limiter) — log_event импортируется напрямую из radar.workers;
циклической зависимости нет: workers → state/auth/sse, dashboard → state/auth/report/workers.
"""

import logging
import os
import time

from flask import Flask, jsonify, render_template, session

from radar.core.anomaly_detector import AlertLevel
from radar.database import get_db, q

from radar import state
from radar import store
from radar import config as cfg
from radar.auth import _has_permission, login_required, requires_permission
from radar.report import _predict_rul
from radar.state import _session_start
from radar.workers import log_event

logger = logging.getLogger(__name__)


def register(app: Flask, limiter) -> None:
    """Регистрирует роуты дашборда. log_event импортируется на уровне модуля
    из radar.workers — отдельный parameter passing больше не нужен."""

    # Клиентский debug-флаг: включает console.warn/error в app.js. В prod
    # выключен, чтобы не утекали детали ошибок (стек, тело ответа) в
    # DevTools — соседний XSS-уязвимый origin при изоляции через iframe
    # не получит чужие диагностические сообщения. Привязка к FLASK_ENV
    # переиспользует существующий тумблер dev/prod (см. app_init.py).
    client_debug = "1" if os.getenv("FLASK_ENV", "").lower() == "development" else "0"

    @app.route("/")
    @login_required
    @limiter.limit("60 per minute")
    def index():
        return render_template(
            "index.html",
            username=session.get("name", ""),
            role=session.get("role", ""),
            can_report=_has_permission("report"),
            can_test=_has_permission("test_alert"),
            can_audit=_has_permission("audit_log"),
            radar_debug=client_debug,
        )

    @app.route("/api/data")
    @login_required
    @limiter.limit("120 per minute")
    def api_data():
        snapshot = store.history_snapshot(cfg.PUMP_ID)
        if not snapshot:
            return jsonify({"status": "no_data", "pump_id": cfg.PUMP_ID})
        last = snapshot[-1]
        hl   = [r[6] for r in snapshot]
        rul  = _predict_rul(hl)
        return jsonify({
            "pump_id": cfg.PUMP_ID,
            "time": [r[0] for r in snapshot],
            "vibration": [r[1] for r in snapshot],
            "temperature": [r[2] for r in snapshot],
            "pressure": [r[3] for r in snapshot],
            "suction_pressure": [r[4] for r in snapshot],
            "current": [r[5] for r in snapshot],
            "health": hl, "status": last[7],
            "rul_status": rul["status"],
            "rul_hours": rul["hours"],
            "rul_label": rul["label"],
            "degradation": state._simulator.degradation_level if state._simulator else 0,
        })

    @app.route("/api/events")
    @login_required
    @limiter.limit("10 per minute")
    def api_events():
        try:
            with get_db() as cur:
                cur.execute(q("SELECT time, type, message FROM events ORDER BY id DESC LIMIT 50"))
                rows = cur.fetchall()
            return jsonify([dict(r) for r in rows])
        except Exception:
            logger.exception("[api_events]")
            return jsonify({"error": "Ошибка"}), 500

    @app.route("/api/stats")
    @login_required
    @limiter.limit("10 per minute")
    def api_stats():
        total_records = store.history_count(cfg.PUMP_ID)
        counts_snapshot = store.alert_counts_snapshot(cfg.PUMP_ID)
        return jsonify({
            "pump_id": cfg.PUMP_ID,
            "uptime_seconds": int(time.time() - _session_start),
            "total_records": total_records, "alert_counts": counts_snapshot,
            "bot_active": state._bot is not None,
        })

    @app.route("/api/audit")
    @requires_permission("audit_log")
    @limiter.limit("10 per minute")
    def api_audit():
        try:
            with get_db() as cur:
                cur.execute(q("SELECT ts, username, ip, success, reason "
                              "FROM audit_log ORDER BY id DESC LIMIT 100"))
                rows = cur.fetchall()
            return jsonify([dict(r) for r in rows])
        except Exception:
            logger.exception("[api_audit]")
            return jsonify({"error": "Ошибка"}), 500

    @app.route("/test_alert", methods=["POST"])
    @requires_permission("test_alert")
    @limiter.limit("3 per minute")
    def test_alert():
        msg = "\u26a0\ufe0f Тестовое оповещение: Health=28, V=6.1, T=95"
        log_event(AlertLevel.FAILURE.value, msg)
        return jsonify({"message": msg, "status": "ok"})

    @app.route("/api/pumps")
    @login_required
    @limiter.limit("20 per minute")
    def api_pumps():
        """Список всех зарегистрированных насосов (из таблицы pumps)."""
        try:
            with get_db() as cur:
                cur.execute(q("SELECT id, name, description, created_at "
                              "FROM pumps ORDER BY id"))
                rows = cur.fetchall()
            return jsonify([dict(r) for r in rows])
        except Exception:
            logger.exception("[api_pumps]")
            return jsonify({"error": "Ошибка"}), 500
