"""
radar/observability.py — Prometheus API proxy + observability config endpoint.

Routes:
  GET /api/observability/config   — returns {prometheus, grafana} URLs (or nulls).
  GET /api/prometheus/query       — proxy: instant query  (?query=...&time=...).
  GET /api/prometheus/range       — proxy: range query    (?query=...&start=...&end=...&step=...).

All routes require login. Proxy routes forward to PROMETHEUS_URL from config.
"""

import logging

import requests
from flask import Flask, Response, jsonify, request as req

from radar import config as cfg
from radar.auth import login_required

logger = logging.getLogger(__name__)

_TIMEOUT = 10


def register(app: Flask, _limiter) -> None:

    @app.route("/api/observability/config")
    @login_required
    @_limiter.limit("20 per minute")
    def obs_config():
        return jsonify({
            "prometheus": cfg.PROMETHEUS_URL or None,
            "grafana": cfg.GRAFANA_PUBLIC_URL or None,
        })

    @app.route("/api/prometheus/query")
    @login_required
    @_limiter.limit("20 per minute")
    def prom_query():
        if not cfg.PROMETHEUS_URL:
            return jsonify({"error": "PROMETHEUS_URL not configured"}), 503
        query = req.args.get("query", "")
        time_ = req.args.get("time", "")
        if not query:
            return jsonify({"error": "query is required"}), 400
        params = {"query": query}
        if time_:
            params["time"] = time_
        try:
            r = requests.get(
                f"{cfg.PROMETHEUS_URL}/api/v1/query",
                params=params,
                timeout=_TIMEOUT,
            )
            return Response(r.content, status=r.status_code,
                            content_type=r.headers.get("Content-Type", "application/json"))
        except requests.RequestException as exc:
            logger.exception("Prometheus query proxy error")
            return jsonify({"error": str(exc)}), 502

    @app.route("/api/prometheus/range")
    @login_required
    @_limiter.limit("20 per minute")
    def prom_range():
        if not cfg.PROMETHEUS_URL:
            return jsonify({"error": "PROMETHEUS_URL not configured"}), 503
        query = req.args.get("query", "")
        start = req.args.get("start", "")
        end = req.args.get("end", "")
        step = req.args.get("step", "60")
        if not query or not start or not end:
            return jsonify({"error": "query, start, end are required"}), 400
        try:
            r = requests.get(
                f"{cfg.PROMETHEUS_URL}/api/v1/query_range",
                params={"query": query, "start": start, "end": end, "step": step},
                timeout=_TIMEOUT,
            )
            return Response(r.content, status=r.status_code,
                            content_type=r.headers.get("Content-Type", "application/json"))
        except requests.RequestException as exc:
            logger.exception("Prometheus range proxy error")
            return jsonify({"error": str(exc)}), 502
