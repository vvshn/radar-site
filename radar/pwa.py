"""
radar/pwa.py — PWA-роуты и Web Push API.

Маршруты:
  * GET /sw.js                — Service Worker (отдаётся из static/).
  * GET /pwa/icon/<int:size>  — сгенерированная matplotlib-иконка, кеш в памяти.
  * GET /api/push/key         — публичный VAPID-ключ для подписки.
  * POST /api/push/subscribe  — сохранение подписки клиента.

Регистрация через register(app, limiter) — limiter принимаем параметром, чтобы
не создавать циклическую зависимость с web_dashboard (там живёт экземпляр
flask_limiter). login_required импортируется напрямую из radar.auth, т.к.
модуль auth — лист дерева и импорт безопасен.
"""

from io import BytesIO

import numpy as np
from flask import Flask, jsonify, request, send_file, session
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.patches import Circle

from radar.integrations.push_manager import get_public_key as get_vapid_public_key
from radar.integrations.push_manager import save_subscription

from radar.auth import login_required
from radar.state import _PWA_ICON_CACHE_MAX, _pwa_icon_cache, _pwa_icon_lock


def _render_pwa_icon(size: int) -> bytes:
    fig_s = size / 100
    fig = Figure(figsize=(fig_s, fig_s), dpi=100)
    FigureCanvasAgg(fig)  # привязка backend — без pyplot
    ax = fig.subplots()
    ax.set_xlim(0, 1); ax.set_ylim(0, 1); ax.set_aspect("equal"); ax.axis("off")
    fig.patch.set_facecolor("#0f172a")
    for r in [0.4, 0.3, 0.2]:
        ax.add_patch(Circle((0.5, 0.5), r, fill=False, color="#06b6d4",
                            linewidth=max(1, size/100), alpha=0.4))
    ax.plot(0.5, 0.5, "o", color="#06b6d4", markersize=max(3, size/25))
    angle = np.pi / 4
    ax.plot([0.5, 0.5 + 0.38*np.cos(angle)], [0.5, 0.5 + 0.38*np.sin(angle)],
            color="#3b82f6", linewidth=max(1, size/80), alpha=0.8)
    icon_buf = BytesIO()
    fig.savefig(icon_buf, format="png", bbox_inches="tight", pad_inches=0,
                facecolor="#0f172a", dpi=100)
    return icon_buf.getvalue()


def register(app: Flask, limiter) -> None:
    """Регистрирует PWA/Push-роуты на Flask-приложении."""

    @app.route("/sw.js")
    @limiter.exempt
    def service_worker():
        return app.send_static_file("sw.js"), 200, {
            "Content-Type": "application/javascript",
            "Service-Worker-Allowed": "/", "Cache-Control": "no-cache",
        }

    @app.route("/pwa/icon/<int:size>")
    @limiter.limit("30 per minute")
    def pwa_icon(size):
        size = max(32, min(size, 1024))
        # matplotlib-рендер занимает ~80мс на иконку. Браузеры запрашивают
        # иконки на каждом старте PWA — кешируем результат в памяти процесса.
        # LRU: при hit'е move_to_end, при miss'e вытесняем самый старый,
        # чтобы перебор size ∈ [32..1024] не заполнил память (993 × ~50 КБ).
        with _pwa_icon_lock:
            png = _pwa_icon_cache.get(size)
            if png is not None:
                _pwa_icon_cache.move_to_end(size)
        if png is None:
            png = _render_pwa_icon(size)
            with _pwa_icon_lock:
                _pwa_icon_cache[size] = png
                _pwa_icon_cache.move_to_end(size)
                while len(_pwa_icon_cache) > _PWA_ICON_CACHE_MAX:
                    _pwa_icon_cache.popitem(last=False)
        return send_file(BytesIO(png), mimetype="image/png", max_age=86400)

    @app.route("/api/push/key")
    @login_required
    @limiter.limit("20 per minute")
    def push_public_key():
        try:
            return jsonify({"public_key": get_vapid_public_key()})
        except Exception as e:
            return jsonify({"public_key": None, "error": str(e)}), 500

    @app.route("/api/push/subscribe", methods=["POST"])
    @login_required
    @limiter.limit("10 per minute")
    def push_subscribe():
        data = request.get_json(silent=True)
        if not data:
            return jsonify({"error": "Нет данных"}), 400
        if save_subscription(data, username=session.get("username", "")):
            return jsonify({"status": "subscribed"})
        return jsonify({"error": "Неверный формат"}), 400
